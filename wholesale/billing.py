"""Invoice arithmetic shared by the app and the sample-data loader.

Rules used everywhere:
  * a line's taxable value is quantity x rate, less the line discount, rounded half-up to the paisa;
  * GST is worked out on the taxable value. Sales inside our own state are split into CGST and SGST,
    sales to another state carry IGST;
  * the invoice total is rounded to the nearest rupee and the difference is shown as "round off";
  * a scheme "buy 10, get 1 free" gives free units that leave the warehouse but are not billed.
"""
from decimal import Decimal, ROUND_HALF_UP


def r2(x):
    return float(Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def scheme_free(qty, buy, free):
    if buy and free and buy > 0 and free > 0:
        return (qty // buy) * free
    return 0


def line_amounts(qty, rate, disc_pct, gst_rate):
    gross = r2(qty * rate)
    taxable = r2(qty * rate * (1 - disc_pct / 100.0))
    tax = r2(taxable * gst_rate / 100.0)
    return gross, taxable, tax


def invoice_totals(lines, intra_state):
    """lines: dicts with qty, rate, disc_pct, gst_rate. Returns the totals block for the invoice."""
    gross = taxable = tax = 0.0
    for ln in lines:
        g, t, x = line_amounts(ln["qty"], ln["rate"], ln["disc_pct"], ln["gst_rate"])
        gross, taxable, tax = gross + g, taxable + t, tax + x
    gross, taxable, tax = r2(gross), r2(taxable), r2(tax)
    cgst = sgst = igst = 0.0
    if intra_state:
        cgst = r2(tax / 2)
        sgst = r2(tax - cgst)
    else:
        igst = tax
    raw = r2(taxable + tax)
    total = float(Decimal(str(raw)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return {
        "gross": gross, "discount": r2(gross - taxable), "taxable": taxable,
        "cgst": cgst, "sgst": sgst, "igst": igst,
        "round_off": r2(total - raw), "total": total,
    }


_ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve",
         "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen"]
_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]


def _below_thousand(n):
    words = []
    if n >= 100:
        words.append(_ONES[n // 100] + " Hundred")
        n %= 100
    if n >= 20:
        words.append(_TENS[n // 10] + ((" " + _ONES[n % 10]) if n % 10 else ""))
    elif n:
        words.append(_ONES[n])
    return " ".join(words)


def amount_in_words(amount):
    """1234.50 -> 'Rupees One Thousand Two Hundred Thirty Four and Fifty Paise Only' (Indian grouping)."""
    rupees = int(amount)
    paise = int(round((amount - rupees) * 100))
    parts = []
    for size, label in ((10_000_000, "Crore"), (100_000, "Lakh"), (1000, "Thousand")):
        if rupees >= size:
            parts.append(_below_thousand(rupees // size) + " " + label)
            rupees %= size
    if rupees:
        parts.append(_below_thousand(rupees))
    text = " ".join(parts) or "Zero"
    out = "Rupees " + text
    if paise:
        out += " and " + _below_thousand(paise) + " Paise"
    return out + " Only"
