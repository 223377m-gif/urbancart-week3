"""T3: parse the POS values. Every function raises ValueError for a value it can't accept."""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Tashkent")

# The business day starts at 04:00, so shifting a time back 4 hours gives its business date.
DAY_START = dt.timedelta(hours=4)

# strptime() alone is too forgiving (it accepts "5.12.2026" or "2026-12-05 9:5:1"), so the exact
# shape is checked with a regex first. [0-9] and not \d: \d also matches non-Latin digits.
LOCAL_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}")
EU_TIME = re.compile(r"[0-9]{2}\.[0-9]{2}\.[0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2}")
OFFSET_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(Z|[+-][0-9]{2}:[0-9]{2})"
)

# An optional minus, digits, and optionally ONE separator followed by digits.
NUMBER = re.compile(r"-?[0-9]+([.,][0-9]+)?")


def parse_sold_at(text: str) -> dt.datetime:
    """'2026-12-05 14:40:47', '05.12.2026 14:40:47' (Tashkent), '2026-12-05T09:40:47Z',
    '2026-12-05T14:40:47+05:00'  ->  timezone-aware datetime in Asia/Tashkent."""
    text = text or ""
    # No offset: it is already Tashkent time, so only attach the zone.
    if LOCAL_TIME.fullmatch(text):
        return dt.datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=TZ)
    if EU_TIME.fullmatch(text):
        return dt.datetime.strptime(text, "%d.%m.%Y %H:%M:%S").replace(tzinfo=TZ)
    # With an offset (%z understands both "Z" and "+05:00"): convert to Tashkent time.
    if OFFSET_TIME.fullmatch(text):
        return dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%S%z").astimezone(TZ)
    raise ValueError(f"bad timestamp: {text!r}")


def business_date_of(ts: dt.datetime) -> dt.date:
    """The business day of a timestamp: it runs from 04:00 to 03:59:59 next day, Tashkent time."""
    return (ts.astimezone(TZ) - DAY_START).date()


def parse_decimal(text: str) -> Decimal:
    """'12500' -> 12500, '0,848' -> 0.848, '-2' -> -2. Anything else -> ValueError."""
    if not NUMBER.fullmatch(text or ""):
        raise ValueError(f"not a number: {text!r}")
    return Decimal(text.replace(",", "."))


def parse_qty(text: str, unit: str) -> Decimal:
    """Not 0; a whole number when unit == 'pcs'. Negative = refund."""
    qty = parse_decimal(text)
    if qty == 0:
        raise ValueError("quantity is 0")
    if unit == "pcs" and qty != qty.to_integral_value():
        raise ValueError(f"a fraction of a piece: {text!r}")
    return qty


def parse_price(text: str) -> Decimal:
    """Greater than 0."""
    price = parse_decimal(text)
    if price <= 0:
        raise ValueError(f"price must be greater than 0: {text!r}")
    return price


def parse_discount(text: str) -> Decimal:
    """'' -> 0, '0.15' / '0,15' / '15%' -> 0.15. Must be >= 0 and < 1."""
    if not text:
        return Decimal(0)
    if text.endswith("%"):
        discount = parse_decimal(text[:-1]) / 100
    else:
        discount = parse_decimal(text)
    if not 0 <= discount < 1:
        raise ValueError(f"discount outside [0, 1): {text!r}")
    return discount
