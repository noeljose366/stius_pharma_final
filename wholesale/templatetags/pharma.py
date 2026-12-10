"""Template filters, loaded in every template (see "builtins" in settings.py)."""
from datetime import date, datetime

from django import template

from .. import billing
from ..conf import get_settings

register = template.Library()
EXPIRY_WINDOW_DAYS = 90


def format_inr(value, decimals=2):
    """1234567.5 -> ₹12,34,567.50 (Indian digit grouping)."""
    try:
        value = float(value)
    except (TypeError, ValueError):
        value = 0.0
    negative = value < 0
    text = f"{abs(value):.{int(decimals)}f}"
    whole, _, frac = text.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    out = "₹" + whole + ("." + frac if frac else "")
    return "-" + out if negative else out


def as_date(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


@register.filter
def inr(value, decimals=2):
    return format_inr(value, decimals)


@register.filter
def dmy(value):
    d = as_date(value)
    return d.strftime("%d %b %Y") if d else "-"


@register.filter
def clock(value):
    if not value:
        return ""
    if not isinstance(value, datetime):
        value = datetime.fromisoformat(str(value)[:19])
    return value.strftime("%I:%M %p").lstrip("0").lower()


@register.filter
def inv_no(value):
    return f"{get_settings()['invoice_prefix']}-{int(value):05d}"


@register.filter
def words(value):
    return billing.amount_in_words(value)


@register.filter
def half(value):
    return float(value) / 2


@register.filter
def neg(value):
    return -float(value)


@register.filter
def rounded(value):
    return int(round(float(value)))


@register.filter
def get_item(mapping, key):
    try:
        return mapping.get(key)
    except AttributeError:
        return None


def days_until(value):
    d = as_date(value)
    return (d - date.today()).days if d else None


def stock_state(m):
    """One word for how a medicine is doing on the shelf."""
    left = days_until(m.expiry)
    if left is not None and left < 0:
        return "expired"
    if m.stock <= 0:
        return "out"
    if m.stock <= m.reorder_level:
        return "low"
    if left is not None and left <= EXPIRY_WINDOW_DAYS:
        return "expiring"
    return "ok"


@register.inclusion_tag("wholesale/_state_chip.html")
def state_chip(m):
    return {"state": stock_state(m), "days": days_until(m.expiry)}


@register.filter
def absval(value):
    try:
        return abs(round(float(value)))
    except (TypeError, ValueError):
        return value


@register.filter
def spark(values):
    """Bars for the tiny weekly-sales sparkline under each product name."""
    values = list(values or [])
    top = max(values) if values and max(values) > 0 else 1
    bars = []
    for i, v in enumerate(values):
        h = int(round(v / top * 16))
        bars.append({"x": i * 7, "y": 18 - h, "h": h, "last": i == len(values) - 1})
    return bars


@register.filter
def spark_width(values):
    return len(values or []) * 7
