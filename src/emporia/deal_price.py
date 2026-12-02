"""What a stored deal asks for: its price in cents, and whether it is priced at all (one reader for the relay)."""

from __future__ import annotations

from typing import Any


def price_cents(payment_rules: dict[str, Any]) -> int:
    """The price a session's rules name, in cents; 0 for "0", "0.0", "" or none. ValueError when it is not a number."""
    from decimal import Decimal, InvalidOperation
    price = payment_rules.get("price")
    if price in (None, ""):
        return 0
    try:
        amount = Decimal(str(price).strip())
    except InvalidOperation:
        raise ValueError(f"price {price!r} is not a number") from None
    if not amount.is_finite() or amount < 0:
        raise ValueError(f"price {price!r} is not a number")
    return int(amount * 100)


def is_priced(payment_rules: dict[str, Any]) -> bool:
    """Rules that ask for money: a mode other than free, or a price above zero (an unreadable price counts)."""
    try:
        return payment_rules.get("mode", "free") != "free" or price_cents(payment_rules) > 0
    except ValueError:
        return True
