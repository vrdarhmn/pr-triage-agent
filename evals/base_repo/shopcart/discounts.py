"""Discount codes. Each code takes a percentage off the subtotal."""

DISCOUNTS = {
    "WELCOME10": 10,
    "SPRING15": 15,
    "STAFF30": 30,
}

MAX_PERCENT = 50


class InvalidDiscount(ValueError):
    pass


def percent_for(code: str) -> int:
    code = code.strip().upper()
    if code not in DISCOUNTS:
        raise InvalidDiscount(f"unknown discount code: {code}")
    return min(DISCOUNTS[code], MAX_PERCENT)
