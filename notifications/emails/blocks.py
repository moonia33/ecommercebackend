"""Laiško turinio blokai. Tas pats blokų sąrašas virsta HTML (base.html)
ir tekstine versija (render_text), todėl abi versijos visada sutampa."""
from __future__ import annotations


def heading(text) -> dict:
    return {"type": "heading", "text": text}


def paragraph(text, *, muted: bool = False) -> dict | None:
    return {"type": "paragraph", "text": text, "muted": muted} if text else None


def button(label, url) -> dict | None:
    return {"type": "button", "label": label, "url": url} if url else None


def code(text) -> dict | None:
    return {"type": "code", "text": text} if text else None


def details(rows) -> dict | None:
    rows = [{"label": label, "value": value} for label, value in rows if value]
    return {"type": "details", "rows": rows} if rows else None


def items(lines, totals=()) -> dict | None:
    if not lines:
        return None
    return {"type": "items", "lines": list(lines),
            "totals": [{"label": label, "value": value, "strong": strong}
                       for label, value, strong in totals if value]}


def notice(title, rows=(), text="") -> dict | None:
    rows = [{"label": label, "value": value} for label, value in rows if value]
    if not rows and not text:
        return None
    return {"type": "notice", "title": title, "rows": rows, "text": text}


def address(title, lines) -> dict | None:
    lines = [x for x in lines if x]
    return {"type": "address", "title": title, "lines": lines} if lines else None


def compact(blocks) -> list[dict]:
    return [b for b in blocks if b]


def _text(block: dict) -> str:
    kind = block["type"]
    if kind == "heading":
        return str(block["text"])
    if kind == "paragraph":
        return str(block["text"])
    if kind == "button":
        return f"{block['label']}:\n{block['url']}"
    if kind == "code":
        return f"    {block['text']}"
    if kind == "details":
        return "\n".join(f"{r['label']}: {r['value']}" for r in block["rows"])
    if kind == "items":
        out = [
            f"- {ln['name']} × {ln['qty']}" + (f" — {ln['amount']}" if ln.get("amount") else "")
            for ln in block["lines"]
        ]
        if block["totals"]:
            out.append("")
            out += [f"{t['label']}: {t['value']}" for t in block["totals"]]
        return "\n".join(out)
    if kind == "notice":
        out = [str(block["title"])] if block.get("title") else []
        out += [f"{r['label']}: {r['value']}" for r in block["rows"]]
        if block.get("text"):
            out.append(str(block["text"]))
        return "\n".join(out)
    if kind == "address":
        return "\n".join([str(block["title"]), *map(str, block["lines"])])
    return ""


def render_text(blocks: list[dict]) -> str:
    return "\n\n".join(t for t in (_text(b) for b in blocks) if t)
