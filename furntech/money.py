"""Naira formatting and amount-in-words helpers."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction

KOBO = Decimal("0.01")


def to_decimal(value) -> Decimal:
    """Convert a number, string or fraction such as "1/13" to Decimal."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, Fraction):
        return Decimal(value.numerator) / Decimal(value.denominator)
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    text = str(value).strip().replace(",", "").replace("₦", "")
    if not text:
        raise ValueError("empty number")
    if "/" in text:
        num, den = text.split("/", 1)
        return Decimal(num.strip()) / Decimal(den.strip())
    return Decimal(text)


def kobo(value) -> Decimal:
    """Round to two decimal places (kobo), half up."""
    return to_decimal(value).quantize(KOBO, rounding=ROUND_HALF_UP)


def naira(value, symbol: bool = True) -> str:
    """Format as ₦#,##0.00 (negative values use a leading minus)."""
    amount = kobo(value)
    sign = "-" if amount < 0 else ""
    text = f"{abs(amount):,.2f}"
    return f"{sign}{'₦' if symbol else ''}{text}"


def round_up_to(value, step) -> Decimal:
    """Round up to the next multiple of step (e.g. ₦5,000). step 0 = no rounding."""
    amount = to_decimal(value)
    step = to_decimal(step)
    if step <= 0:
        return kobo(amount)
    units = (amount / step).to_integral_value(rounding="ROUND_CEILING")
    return kobo(units * step)


_ONES = [
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight",
    "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
    "sixteen", "seventeen", "eighteen", "nineteen",
]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_SCALES = [(10**12, "trillion"), (10**9, "billion"), (10**6, "million"), (1000, "thousand")]


def _under_thousand(n: int) -> str:
    parts = []
    hundreds, rest = divmod(n, 100)
    if hundreds:
        parts.append(f"{_ONES[hundreds]} hundred")
    if rest:
        if hundreds:
            parts.append("and")
        if rest < 20:
            parts.append(_ONES[rest])
        else:
            tens, ones = divmod(rest, 10)
            parts.append(_TENS[tens] + (f"-{_ONES[ones]}" if ones else ""))
    return " ".join(parts)


def int_to_words(n: int) -> str:
    if n < 0:
        return "minus " + int_to_words(-n)
    if n == 0:
        return "zero"
    parts = []
    for scale, name in _SCALES:
        if n >= scale:
            count, n = divmod(n, scale)
            parts.append(f"{int_to_words(count)} {name}")
    if n:
        if parts and n < 100:
            parts.append("and")
        parts.append(_under_thousand(n))
    return " ".join(parts)


def naira_in_words(value) -> str:
    """e.g. 1,250.50 -> 'One thousand two hundred and fifty naira and fifty kobo only'."""
    amount = kobo(value)
    whole = int(abs(amount))
    k = int((abs(amount) - whole) * 100)
    words = f"{int_to_words(whole)} naira"
    if k:
        words += f" and {int_to_words(k)} kobo"
    words += " only"
    if amount < 0:
        words = "minus " + words
    return words[0].upper() + words[1:]
