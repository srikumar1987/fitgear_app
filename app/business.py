"""Business details (shown on quotations, receipts, statements, sheets), WhatsApp links and item templates."""
from __future__ import annotations

import json
import re
from urllib.parse import quote

FIELDS = [("name", "Business name"), ("phone", "Phone / WhatsApp"), ("email", "Email"), ("address", "Address"),
          ("upi", "UPI ID"), ("bank", "Bank details"), ("terms", "Quotation terms")]


def get_business() -> dict:
    from .models import get_setting

    data = json.loads(get_setting("business") or "{}")
    data.setdefault("name", "TUR fitgear")
    return {key: data.get(key, "") for key, _ in FIELDS}


def save_business(values: dict) -> None:
    from .models import set_setting

    set_setting("business", json.dumps({k: (values.get(k) or "").strip()[:500] for k, _ in FIELDS}))


def contact_line() -> str:
    b = get_business()
    return " · ".join(x for x in [b["name"], b["phone"], b["email"]] if x)


def wa_link(phone: str | None, text: str) -> str:
    """WhatsApp click-to-chat link. 10-digit Indian numbers get +91; no number opens WhatsApp to pick a chat."""
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 10:
        digits = "91" + digits
    elif len(digits) == 11 and digits.startswith("0"):
        digits = "91" + digits[1:]
    return f"https://wa.me/{digits}?text={quote(text)}" if digits else f"https://wa.me/?text={quote(text)}"


def templates() -> list[dict]:
    from .models import get_setting

    return json.loads(get_setting("item_templates") or "[]")


def save_templates(items: list[dict]) -> None:
    from .models import set_setting

    set_setting("item_templates", json.dumps(items[:100]))
