from __future__ import annotations

from .shared import *


@router.get("/payments", response=OpsPaymentListOut, auth=_auth)
def ops_list_payments(
    request,
    status: str = "",
    provider: str = "",
    order_id: int | None = None,
    page: int = 1,
    page_size: int = 50,
):
    _ensure_shop_context_if_strict(request)
    _require_ops_user(request)
    shop_id = _request_shop_id(request)
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 50), 100))
    offset = (page - 1) * page_size

    qs = PaymentIntent.objects.select_related("order")
    if shop_id is not None:
        qs = qs.filter(order__shop_id=shop_id)
    else:
        qs = qs.filter(order__shop__isnull=True)
    if status:
        qs = qs.filter(status=status)
    if provider:
        qs = qs.filter(provider=provider)
    if order_id is not None:
        qs = qs.filter(order_id=order_id)

    total_count = qs.count()
    rows = list(qs.order_by("-created_at", "-id")[offset : offset + page_size])
    out = [ops_payment_out(pi) for pi in rows]
    return OpsPaymentListOut(page=page, page_size=page_size, total_count=total_count, results=out)


@router.get("/payments/{payment_id}", response=OpsPaymentOut, auth=_auth)
def ops_payment_detail(request, payment_id: int):
    _ensure_shop_context_if_strict(request)
    _require_ops_user(request)
    shop_id = _request_shop_id(request)
    qs = PaymentIntent.objects.select_related("order").filter(id=payment_id)
    if shop_id is not None:
        qs = qs.filter(order__shop_id=shop_id)
    else:
        qs = qs.filter(order__shop__isnull=True)
    pi = qs.first()
    if pi is None:
        raise HttpError(404, "Payment not found")
    return ops_payment_out(pi)


@router.post("/payments/{payment_id}/reconcile", response=OpsActionResultOut, auth=_auth)
def ops_payment_reconcile(request, payment_id: int, payload: OpsPaymentActionIn):
    _ensure_shop_context_if_strict(request)
    user = _require_ops_user(request)
    shop_id = _request_shop_id(request)
    qs = PaymentIntent.objects.select_related("order").filter(id=payment_id)
    if shop_id is not None:
        qs = qs.filter(order__shop_id=shop_id)
    else:
        qs = qs.filter(order__shop__isnull=True)
    pi = qs.first()
    if pi is None:
        raise HttpError(404, "Payment not found")

    pi.raw_response = {
        **(pi.raw_response or {}),
        "ops_reconcile": {
            "note": payload.note,
            "by_user_id": int(user.id),
            "at": timezone.now().isoformat(),
        },
    }
    pi.save(update_fields=["raw_response", "updated_at"])
    _track_order_event(
        order=pi.order,
        user=user,
        kind=OrderEvent.Kind.PAYMENT,
        name="ops_payment_reconciled",
        payload={"payment_id": int(pi.id), "note": payload.note},
    )
    return OpsActionResultOut(ok=True, message="Payment reconciled", updated_ids=[pi.id], failed_ids=[])


@router.post("/payments/{payment_id}/mark-paid", response=OpsActionResultOut, auth=_auth)
def ops_payment_mark_paid(request, payment_id: int, payload: OpsPaymentActionIn):
    _ensure_shop_context_if_strict(request)
    user = _require_ops_user(request)
    shop_id = _request_shop_id(request)
    qs = PaymentIntent.objects.select_related("order").filter(id=payment_id)
    if shop_id is not None:
        qs = qs.filter(order__shop_id=shop_id)
    else:
        qs = qs.filter(order__shop__isnull=True)
    pi = qs.first()
    if pi is None:
        raise HttpError(404, "Payment not found")

    with transaction.atomic():
        pi.status = PaymentIntent.Status.SUCCEEDED
        pi.save(update_fields=["status", "updated_at"])
        mark_order_paid(pi.order)
        finalize_paid_order(order_id=pi.order_id)

    _track_order_event(
        order=pi.order,
        user=user,
        kind=OrderEvent.Kind.PAYMENT,
        name="ops_payment_mark_paid",
        payload={"payment_id": int(pi.id), "note": payload.note},
    )
    return OpsActionResultOut(ok=True, message="Payment marked as paid", updated_ids=[pi.id], failed_ids=[])


def _cancel_inbank_contract(pi) -> dict:
    """Cancels the Inbank credit contract before the order is refunded.

    Inbank returns the money to the customer's loan; without a contract
    UUID nothing can be cancelled, so the refund is refused (502) rather
    than silently marking the order refunded.
    """
    from payments import inbank as inbank_svc

    contract_uuid = str((pi.raw_response or {}).get("contract_uuid") or "")
    try:
        if not contract_uuid and pi.external_id:
            try:
                sess = inbank_svc.get_pos_session(pi.external_id)
            except inbank_svc.InbankError as exc:
                if exc.status != 404:
                    raise
                sess = {}
            contract_uuid = str(sess.get("credit_contract_uuid") or "")
        if not contract_uuid:
            raise HttpError(409, "Inbank contract not found")
        body = inbank_svc.cancel_contract(contract_uuid)
    except inbank_svc.InbankError as exc:
        raise HttpError(502, f"Inbank contract cancel failed: {exc}") from exc
    return {"contract_uuid": contract_uuid,
            "status": str((body or {}).get("status") or "cancelled"),
            "at": timezone.now().isoformat()}


@router.post("/payments/{payment_id}/refund", response=OpsActionResultOut, auth=_auth)
def ops_payment_refund(request, payment_id: int, payload: OpsPaymentActionIn):
    _ensure_shop_context_if_strict(request)
    user = _require_ops_user(request)
    shop_id = _request_shop_id(request)
    qs = PaymentIntent.objects.select_related("order").filter(id=payment_id)
    if shop_id is not None:
        qs = qs.filter(order__shop_id=shop_id)
    else:
        qs = qs.filter(order__shop__isnull=True)
    pi = qs.first()
    if pi is None:
        raise HttpError(404, "Payment not found")

    inbank_cancel = None
    if (pi.provider == PaymentIntent.Provider.INBANK
            and pi.status == PaymentIntent.Status.SUCCEEDED):
        inbank_cancel = _cancel_inbank_contract(pi)

    with transaction.atomic():
        was_paid = pi.status == PaymentIntent.Status.SUCCEEDED
        if inbank_cancel:
            pi.raw_response = {**(pi.raw_response or {}),
                               "contract_cancel": inbank_cancel}
        pi.status = PaymentIntent.Status.CANCELLED
        pi.save(update_fields=["status", "raw_response", "updated_at"])
        mark_order_cancelled(pi.order, refunded=was_paid)
        from checkout.customer_emails import on_commit, send_order_cancelled
        on_commit(send_order_cancelled, pi.order, reason="refunded" if was_paid else "other")
        release_coupon_for_order(order_id=pi.order_id)
        release_inventory_for_order(order_id=pi.order_id)
        try:
            from giftcards.services import restore_card_debits_for_order
            restore_card_debits_for_order(order=pi.order)
        except Exception:
            pass

    _track_order_event(
        order=pi.order,
        user=user,
        kind=OrderEvent.Kind.PAYMENT,
        name="ops_payment_refund",
        payload={"payment_id": int(pi.id), "note": payload.note},
    )
    return OpsActionResultOut(ok=True, message="Refund processed", updated_ids=[pi.id], failed_ids=[])
