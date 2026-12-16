from __future__ import annotations

import logging
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from ninja import Router
from ninja.errors import HttpError

from checkout.models import Order, OrderEvent, PaymentIntent
from checkout.order_state import mark_order_paid, refresh_refund_status
from checkout.services import finalize_paid_order


from . import montonio

logger = logging.getLogger(__name__)

router = Router(tags=["payments"])


def _restore_gc(order) -> None:
    """Best-effort gift-card debit reversal — never break a webhook."""
    try:
        from giftcards.services import restore_card_debits_for_order
        restore_card_debits_for_order(order=order)
    except Exception:
        logger.exception("gift card restore failed for order %s", order.id)


@router.post("/montonio/webhook")
def montonio_webhook(request):
    """Montonio Stargate order webhook — verifies the signed orderToken JWT.

    Always answers 200/201 for handled events so Montonio doesn't retry for
    48h; 400 only on a malformed/invalid signature payload.
    """
    import json

    try:
        body = json.loads(request.body or b"{}")
    except Exception:
        raise HttpError(400, "Invalid JSON body")

    order_token = (body.get("orderToken") or "").strip()
    refund_token = (body.get("refundToken") or "").strip()

    if not order_token and not refund_token:
        raise HttpError(400, "Missing orderToken")

    # Refund webhooks arrive on the same endpoint.
    if refund_token and not order_token:
        try:
            decoded_refund = montonio.decode_refund_token(refund_token)
        except Exception:
            raise HttpError(400, "Invalid token signature")
        _handle_refund_webhook(decoded_refund, refund_token=refund_token)
        return {"status": "ok"}

    try:
        decoded = montonio.decode_order_token(order_token)
    except Exception:
        raise HttpError(400, "Invalid token signature")

    merchant_reference = str(decoded.get("merchantReference") or "").strip()
    payment_status = str(decoded.get("paymentStatus") or "").strip().upper()
    order_uuid = str(decoded.get("uuid") or "")

    if not merchant_reference.isdigit():
        # Surcharge references look like "{order_id}-sur-{surcharge_id}".
        import re
        m = re.match(r"^(\d+)-sur-(\d+)$", merchant_reference)
        if m:
            _handle_surcharge_webhook(
                surcharge_id=int(m.group(2)),
                payment_status=payment_status,
                order_uuid=order_uuid,
                decoded=decoded,
                order_token=order_token,
            )
            return {"status": "ok", "surcharge_id": int(m.group(2))}
        # Not our reference format — ack to stop retries.
        return {"status": "ok", "ignored": "unknown_reference"}

    order_id = int(merchant_reference)

    with transaction.atomic():
        pi = (
            PaymentIntent.objects.select_for_update()
            .select_related("order")
            .filter(order_id=order_id, provider=PaymentIntent.Provider.MONTONIO)
            .first()
        )
        if pi is None:
            return {"status": "ok", "ignored": "no_intent"}

        try:
            decoded = montonio.decode_order_token(
                order_token, shop_id=pi.order.shop_id
            )
        except Exception:
            raise HttpError(400, "Invalid token signature")

        pi.raw_response = {**(pi.raw_response or {}), "last_webhook": decoded}
        if order_uuid and not pi.external_id:
            pi.external_id = order_uuid

        if pi.status == PaymentIntent.Status.SUCCEEDED:
            pi.save(update_fields=["raw_response", "external_id", "updated_at"])
            return {"status": "ok", "already": "succeeded"}

        if payment_status == "PAID":
            pi.status = PaymentIntent.Status.SUCCEEDED
            pi.save(update_fields=["status", "raw_response", "external_id", "updated_at"])
            if pi.order.payment_status not in Order.PAID_PAYMENT_STATUSES:
                mark_order_paid(pi.order)
            finalize_paid_order(order_id=pi.order_id)
            result = {"status": "ok", "order_id": order_id, "marked": "paid"}
        elif payment_status in {"VOIDED", "ABANDONED", "FAILED"}:
            pi.status = PaymentIntent.Status.FAILED
            pi.save(update_fields=["status", "raw_response", "external_id", "updated_at"])
            try:
                from giftcards.services import restore_card_debits_for_order
                restore_card_debits_for_order(order=pi.order)
            except Exception:
                pass
            result = {"status": "ok", "order_id": order_id, "marked": "failed"}
        else:
            pi.save(update_fields=["raw_response", "external_id", "updated_at"])
            result = {"status": "ok", "order_id": order_id, "payment_status": payment_status}

    try:
        OrderEvent.objects.create(
            order_id=order_id,
            kind=OrderEvent.Kind.PAYMENT,
            name="montonio_webhook",
            payload={
                "payment_status": payment_status,
                "uuid": order_uuid,
                "provider_name": decoded.get("paymentProviderName"),
                "sender_iban": decoded.get("senderIban"),
                "at": timezone.now().isoformat(),
            },
        )
    except Exception:
        pass

    return result


def _handle_refund_webhook(decoded: dict, *, refund_token: str = "") -> None:
    """Apply a refundToken webhook to the matching refund surcharge.

    Token fields: refundUuid, refundStatus, refundStatusDescription,
    refundAmount, orderUuid. A refund with no matching surcharge (issued
    from the Montonio dashboard) gets a resolved surcharge row so the
    order balance stays truthful.
    """
    from checkout.models import Surcharge

    refund_uuid = str(decoded.get("refundUuid") or "").strip()
    refund_status = str(decoded.get("refundStatus") or "").strip().upper()
    description = str(decoded.get("refundStatusDescription") or "")
    order_uuid = str(decoded.get("orderUuid") or "").strip()

    s = None
    if refund_uuid:
        s = Surcharge.objects.filter(
            external_id=refund_uuid,
            direction=Surcharge.Direction.REFUND,
        ).select_related("order").first()
    if s is None:
        # Refund created outside ops (Montonio dashboard) — find the order
        # via the original payment intent and record a resolved row.
        pi = (
            PaymentIntent.objects.select_related("order")
            .filter(external_id=order_uuid)
            .first()
        )
        if pi is None:
            logger.warning("refund webhook: no order for %s", order_uuid)
            return
        if refund_token:
            try:
                decoded = montonio.decode_refund_token(
                    refund_token, shop_id=pi.order.shop_id
                )
            except Exception:
                raise HttpError(400, "Invalid token signature")
        try:
            amount = Decimal(str(decoded.get("refundAmount") or 0))
        except Exception:
            amount = Decimal("0")
        status = (
            Surcharge.Status.RESOLVED if refund_status == "SUCCESSFUL"
            else Surcharge.Status.FAILED if refund_status == "REJECTED"
            else Surcharge.Status.PENDING
        )
        s = Surcharge.objects.create(
            order_id=pi.order_id,
            direction=Surcharge.Direction.REFUND,
            source=Surcharge.Source.MANUAL,
            method=Surcharge.Method.MONTONIO,
            status=status,
            amount_gross=amount,
            currency=pi.currency or "EUR",
            external_id=refund_uuid,
            reason="Montonio dashboard refund",
            raw_response={"refund_webhook": decoded},
            paid_at=timezone.now() if status == Surcharge.Status.RESOLVED else None,
        )
        refresh_refund_status(s.order)
        from checkout.customer_emails import on_commit, send_refund_issued
        on_commit(send_refund_issued, s)
        return

    if refund_token:
        try:
            decoded = montonio.decode_refund_token(
                refund_token, shop_id=s.order.shop_id
            )
        except Exception:
            raise HttpError(400, "Invalid token signature")

    with transaction.atomic():
        s = Surcharge.objects.select_for_update().get(id=s.id)
        s.raw_response = {**(s.raw_response or {}), "refund_webhook": decoded}
        update = ["raw_response", "updated_at"]
        if refund_status == "SUCCESSFUL" and s.status != Surcharge.Status.RESOLVED:
            s.status = Surcharge.Status.RESOLVED
            s.paid_at = timezone.now()
            update += ["status", "paid_at"]
        elif refund_status == "REJECTED":
            s.status = Surcharge.Status.FAILED
            update += ["status"]
        elif refund_status == "CANCELED":
            # Refund cancelled before processing — obligation stays open,
            # clear the provider link so it can be submitted again.
            s.status = Surcharge.Status.PENDING
            s.external_id = ""
            update += ["status", "external_id"]
        s.save(update_fields=update)
        refresh_refund_status(s.order)
        from checkout.customer_emails import on_commit, send_refund_issued
        on_commit(send_refund_issued, s)

    try:
        OrderEvent.objects.create(
            order_id=s.order_id,
            kind=OrderEvent.Kind.PAYMENT,
            name="montonio_refund_webhook",
            payload={
                "surcharge_id": s.id,
                "refund_uuid": refund_uuid,
                "refund_status": refund_status,
                "description": description,
                "at": timezone.now().isoformat(),
            },
        )
    except Exception:
        pass


def _handle_surcharge_webhook(*, surcharge_id: int, payment_status: str,
                              order_uuid: str, decoded: dict,
                              order_token: str = "") -> None:
    from checkout.models import Surcharge

    with transaction.atomic():
        s = (
            Surcharge.objects.select_for_update()
            .select_related("order")
            .filter(id=surcharge_id, method=Surcharge.Method.MONTONIO)
            .first()
        )
        if s is None:
            return
        if order_token:
            try:
                decoded = montonio.decode_order_token(
                    order_token, shop_id=s.order.shop_id
                )
            except Exception:
                raise HttpError(400, "Invalid token signature")
        s.raw_response = {**(s.raw_response or {}), "last_webhook": decoded}
        if order_uuid and not s.external_id:
            s.external_id = order_uuid
        if s.status == Surcharge.Status.PAID:
            s.save(update_fields=["raw_response", "external_id", "updated_at"])
            return
        if payment_status == "PAID":
            s.status = Surcharge.Status.PAID
            s.paid_at = timezone.now()
            s.save(update_fields=[
                "status", "paid_at", "raw_response", "external_id", "updated_at"])
        elif payment_status in {"VOIDED", "ABANDONED", "FAILED"}:
            s.status = Surcharge.Status.FAILED
            s.save(update_fields=[
                "status", "raw_response", "external_id", "updated_at"])
        else:
            s.save(update_fields=["raw_response", "external_id", "updated_at"])


def _inbank_message(request) -> tuple[dict | None, str]:
    """Verified e-POS message (callback / customer return) or None."""
    import json

    from payments import inbank as inbank_svc

    data = request.POST if request.method == "POST" else request.GET
    message = (data.get("message") or "").strip()
    timestamp = (data.get("timestamp") or "").strip()
    hmac_value = (data.get("hmac") or "").strip()
    if not inbank_svc.verify_callback(
            timestamp=timestamp, message=message, hmac_value=hmac_value):
        return None, "signature"
    try:
        decoded = json.loads(message)
    except Exception:
        return None, "message"
    if not isinstance(decoded, dict):
        return None, "message"
    return decoded, ""


def _inbank_intent(*, session_uuid: str, purchase_ref: str):
    pi = None
    if session_uuid:
        pi = (
            PaymentIntent.objects.select_related("order")
            .filter(external_id=session_uuid,
                    provider=PaymentIntent.Provider.INBANK)
            .first()
        )
    if pi is None and purchase_ref.isdigit():
        pi = (
            PaymentIntent.objects.select_related("order")
            .filter(order_id=int(purchase_ref),
                    provider=PaymentIntent.Provider.INBANK)
            .first()
        )
    return pi


def _inbank_confirm_completed(pi) -> tuple[bool, dict]:
    """Re-reads the session from Inbank before fulfilment (like the PS module).

    Returns (ok, info). API unavailability falls back to the HMAC-verified
    callback; a mismatching status or amount blocks fulfilment.
    """
    from payments import inbank as inbank_svc

    try:
        sess = inbank_svc.get_pos_session(pi.external_id)
    except inbank_svc.InbankError as exc:
        logger.warning("inbank session re-check failed for %s: %s",
                       pi.external_id, exc)
        return True, {"recheck": "unavailable"}
    info = {
        "status": str(sess.get("status") or ""),
        "credit_contract_uuid": str(sess.get("credit_contract_uuid") or ""),
        "total_amount": str(sess.get("total_amount") or ""),
    }
    if info["status"].lower() != "completed":
        return False, {**info, "reason": "status_mismatch"}
    try:
        if info["total_amount"] and Decimal(info["total_amount"]).quantize(
                Decimal("0.01")) != Decimal(pi.amount_gross).quantize(Decimal("0.01")):
            return False, {**info, "reason": "amount_mismatch"}
    except Exception:
        pass
    return True, info


@router.post("/inbank/callback")
def inbank_callback(request):
    """Inbank e-POS server-to-server callback (form-urlencoded).

    Fields: message (urlencoded JSON {uuid, status, purchase_reference}),
    timestamp, hmac (SHA512 over "{timestamp}.{message}" with the API key).
    """
    decoded, err = _inbank_message(request)
    if decoded is None:
        raise HttpError(400, "Invalid callback signature"
                        if err == "signature" else "Invalid callback message")

    session_uuid = str(decoded.get("uuid") or "").strip()
    session_status = str(decoded.get("status") or "").strip().lower()
    purchase_ref = str(decoded.get("purchase_reference")
                       or decoded.get("purchaseReference") or "").strip()

    pi = _inbank_intent(session_uuid=session_uuid, purchase_ref=purchase_ref)
    if pi is None:
        logger.warning("inbank callback: no intent for %s/%s",
                       session_uuid, purchase_ref)
        return {"status": "ok", "ignored": "no_intent"}
    if session_uuid and pi.external_id and session_uuid != pi.external_id:
        logger.warning("inbank callback: session mismatch for order %s",
                       pi.order_id)
        return {"status": "ok", "ignored": "session_mismatch"}

    check: dict = {}
    if session_status == "completed" and pi.status != PaymentIntent.Status.SUCCEEDED:
        ok, check = _inbank_confirm_completed(pi)
        if not ok:
            logger.error("inbank callback: completed not confirmed for order %s: %s",
                         pi.order_id, check.get("reason"))
            session_status = "unconfirmed"

    result = {"status": "ok"}
    with transaction.atomic():
        pi = PaymentIntent.objects.select_for_update().get(id=pi.id)
        raw = {**(pi.raw_response or {}), "last_callback": decoded}
        if check:
            raw["session_check"] = check
        if check.get("credit_contract_uuid"):
            raw["contract_uuid"] = check["credit_contract_uuid"]
        pi.raw_response = raw
        update = ["raw_response", "updated_at"]

        if pi.status == PaymentIntent.Status.SUCCEEDED:
            pi.save(update_fields=update)
            return {"status": "ok", "already": "succeeded"}
        if raw.get("contract_cancel"):
            pi.save(update_fields=update)
            return {"status": "ok", "ignored": "refunded"}
        if session_status == "completed" and not check:
            session_status = "unconfirmed"

        if session_status == "completed":
            # Contract activated — merchant is paid; fulfil the order.
            pi.status = PaymentIntent.Status.SUCCEEDED
            pi.save(update_fields=["status"] + update)
            if pi.order.payment_status not in Order.PAID_PAYMENT_STATUSES:
                mark_order_paid(pi.order)
            finalize_paid_order(order_id=pi.order_id)
            result = {"status": "ok", "order_id": pi.order_id,
                      "marked": "paid"}
        elif session_status == "cancelled":
            pi.status = PaymentIntent.Status.CANCELLED
            pi.save(update_fields=["status"] + update)
            _restore_gc(pi.order)
            result = {"status": "ok", "order_id": pi.order_id,
                      "marked": "cancelled"}
        elif session_status in {"declined", "failed", "expired"}:
            pi.status = PaymentIntent.Status.FAILED
            pi.save(update_fields=["status"] + update)
            _restore_gc(pi.order)
            result = {"status": "ok", "order_id": pi.order_id,
                      "marked": "failed"}
        else:
            # pending/granted/positive/signed/unconfirmed/…
            pi.save(update_fields=update)
            result = {"status": "ok", "order_id": pi.order_id,
                      "session_status": session_status}

    try:
        OrderEvent.objects.create(
            order_id=pi.order_id,
            kind=OrderEvent.Kind.PAYMENT,
            name="inbank_callback",
            payload={
                "session_uuid": session_uuid,
                "session_status": session_status,
                "at": timezone.now().isoformat(),
            },
        )
    except Exception:
        pass

    return result


def _inbank_redirect(request, *, cancelled: bool):
    """Customer return/cancel from e-POS → storefront order page.

    Inbank posts the signed message; the session UUID (unguessable) is
    handed to the storefront which loads the order via
    `GET /checkout/orders/lookup?session_uuid=`.
    """
    from urllib.parse import urlencode

    from django.conf import settings
    from django.http import HttpResponseRedirect

    target = (getattr(settings, "INBANK_STOREFRONT_RETURN_URL", "")
              or getattr(settings, "MONTONIO_RETURN_URL", "") or "/").strip()
    decoded, _err = _inbank_message(request)
    params = {}
    if decoded is not None:
        uuid = str(decoded.get("uuid") or "").strip()
        if uuid:
            params["session_uuid"] = uuid
    if cancelled:
        params["cancelled"] = "1"
    if params:
        target += ("&" if "?" in target else "?") + urlencode(params)
    return HttpResponseRedirect(target)


@router.api_operation(["GET", "POST"], "/inbank/return", include_in_schema=False)
def inbank_return(request):
    return _inbank_redirect(request, cancelled=False)


@router.api_operation(["GET", "POST"], "/inbank/cancel", include_in_schema=False)
def inbank_cancel(request):
    return _inbank_redirect(request, cancelled=True)


INBANK_CALC_RATE_LIMIT = 120  # per IP per 10 min
INBANK_CALC_CACHE_TTL = 6 * 3600


def _inbank_calc_rate_limited(request) -> bool:
    import ipaddress

    from django.core.cache import cache

    from api.client_ip import client_ip

    ip = client_ip(request)
    try:
        if not ip or ipaddress.ip_address(ip).is_private or ipaddress.ip_address(ip).is_loopback:
            return False
    except ValueError:
        return False
    key = f"inbank-calc-rl:{ip}"
    cache.add(key, 0, 600)
    try:
        return cache.incr(key) > INBANK_CALC_RATE_LIMIT
    except ValueError:
        return False


def _num(v):
    try:
        return float(Decimal(str(v)))
    except Exception:
        return None


@router.get("/inbank/calculation")
def inbank_calculation(request, amount: str, period: int = 0):
    """Public server-side proxy for the Inbank installment calculator.

    Used by PDP ("nuo X €/mėn") and checkout; no login required. The API
    key stays on the backend; responses are cached per (amount, period)
    and the endpoint is rate-limited per IP. ``period`` defaults to the
    product's default period (24). Out-of-range amounts → 422.
    """
    from django.core.cache import cache

    from payments import inbank as inbank_svc

    if not inbank_svc.is_configured():
        raise HttpError(503, "Inbank is not configured")
    try:
        amt = Decimal(str(amount)).quantize(Decimal("0.01"))
    except Exception:
        raise HttpError(400, "Invalid amount")
    if amt <= 0:
        raise HttpError(400, "Invalid amount")

    if _inbank_calc_rate_limited(request):
        raise HttpError(429, "Too many requests")

    limits = inbank_svc.default_limits() or {}
    lo, hi = limits.get("min_amount"), limits.get("max_amount")
    if (lo is not None and amt < Decimal(str(lo))) or (
            hi is not None and amt > Decimal(str(hi))):
        raise HttpError(422, "Amount out of range")
    periods = limits.get("allowed_periods") or []
    period = int(period or 0) or int(limits.get("default_period") or 24)
    if periods and period not in periods:
        period = min(periods, key=lambda p: (abs(p - period), p))
    period = max(1, min(period, 120))

    key = f"inbank:calc:{inbank_svc.product_code()}:{amt}:{period}"
    body = cache.get(key)
    if body is None:
        try:
            body = inbank_svc.calculate(amount=amt, period=period)
        except inbank_svc.InbankError as exc:
            if exc.status == 422:
                raise HttpError(422, "Amount out of range")
            logger.warning("inbank calculation failed: %s", exc)
            raise HttpError(502, "Payment provider error")
        cache.set(key, body, INBANK_CALC_CACHE_TTL)

    adv = body.get("advanced") or {}
    apr = _num(body.get("credit_cost_rate_annual"))
    interest = _num(body.get("interest_rate_annual"))
    admin_prc = _num(adv.get("admin_fee_prc"))
    return {
        "amount": _num(body.get("amount")),
        "period": body.get("period"),
        "currency": body.get("currency", "EUR"),
        "monthly_payment": _num(body.get("payment_amount_monthly")),
        "interest_rate_annual": interest,
        "credit_cost_rate_annual": apr,
        "total_cost": _num(body.get("total_cost")),
        "total_cost_of_credit": _num(body.get("total_cost_of_credit")),
        "down_payment_minimum_amount": _num(
            body.get("down_payment_minimum_amount")),
        "min_amount": lo,
        "max_amount": hi,
        "allowed_periods": periods,
        # Reprezentatyvus pavyzdys (vartojimo kredito reklamai): procentai
        # jau padauginti iš 100.
        "representative_example": {
            "amount": _num(body.get("amount")),
            "period": body.get("period"),
            "interest_rate_annual_pct": (
                round(interest * 100, 2) if interest is not None else None),
            "apr_pct": round(apr * 100, 2) if apr is not None else None,
            "contract_fee": _num(adv.get("contract_fee_amount_total")),
            "admin_fee_monthly": _num(adv.get("admin_fee_amount_monthly")),
            "admin_fee_pct": (
                round(admin_prc * 100, 2) if admin_prc is not None else None),
            "total_repayable": _num(
                adv.get("repayments_amount_total") or body.get("total_cost")),
            "monthly_payment": _num(body.get("payment_amount_monthly")),
            "currency": body.get("currency", "EUR"),
        },
    }
