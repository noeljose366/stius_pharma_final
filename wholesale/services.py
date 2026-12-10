"""The parts of the business that change several tables at once. Each runs inside one database transaction,
so a failed invoice leaves nothing half-written."""
from datetime import date, datetime, timedelta

from django.db import transaction
from django.db.models import F, Sum

from . import billing
from .conf import get_settings
from .ledger import ageing
from .models import (Invoice, InvoiceItem, Medicine, Order, Payment, Retailer, StockLog)
from .templatetags.pharma import dmy, inr


class InvoiceError(Exception):
    """Something the person can fix: shown to them as a message."""


def is_intra(retailer_state, shop_state):
    return not retailer_state or not shop_state or retailer_state == shop_state


def invoice_number(pk):
    return f"{get_settings()['invoice_prefix']}-{int(pk):05d}"


def now_local():
    return datetime.now().replace(microsecond=0)


def price_lines(retailer, wanted, now=None):
    """Check stock and work out free units for {medicine_id: {"qty", "disc"}}. Returns lines ready for billing."""
    now = now or now_local()
    lines = []
    for mid, want in wanted.items():
        m = Medicine.objects.filter(pk=mid, active=True).first()
        if m is None:
            raise InvoiceError("A medicine on this invoice was removed from stock. Take it off and try again.")
        if m.expiry and m.expiry < now.date():
            raise InvoiceError(f"{m.name} expired on {dmy(m.expiry)} and can't be sold.")
        free = billing.scheme_free(want["qty"], m.scheme_buy, m.scheme_free)
        if m.stock < want["qty"] + free:
            extra = f" + {free} free" if free else ""
            raise InvoiceError(f"Only {m.stock} of {m.name} in stock, but this line needs {want['qty'] + free} "
                               f"({want['qty']} billed{extra}).")
        lines.append({"m": m, "qty": want["qty"], "free": free, "rate": m.ptr, "disc_pct": want["disc"], "gst_rate": m.gst_rate})
    return lines


@transaction.atomic
def create_invoice(retailer_id, wanted, terms, mode, note, user, order=None):
    """Make a GST invoice, take the goods out of stock and (for cash sales) record the payment."""
    if not wanted:
        raise InvoiceError("The invoice is empty. Add at least one medicine before saving.")
    now = now_local()
    shop_state = get_settings()["state"]
    retailer = Retailer.objects.filter(pk=retailer_id, active=True).first()
    if retailer is None:
        raise InvoiceError("Choose the retailer this invoice is for.")
    lines = price_lines(retailer, wanted, now)
    t = billing.invoice_totals(lines, is_intra(retailer.state, shop_state))

    if terms == "Credit":
        if retailer.credit_limit <= 0:
            raise InvoiceError(f"{retailer.name} is set up for cash only. Take payment now, or give them a credit limit on their page.")
        owed = ageing(retailer.id).get(retailer.id, {}).get("outstanding", 0.0)
        if owed + t["total"] > retailer.credit_limit + 0.005:
            raise InvoiceError(f"This invoice would take {retailer.name} to {inr(owed + t['total'], 0)}, above their credit limit of "
                               f"{inr(retailer.credit_limit, 0)}. Collect a payment first, or raise the limit.")
        due = now.date() + timedelta(days=retailer.credit_days)
    else:
        due = now.date()

    inv = Invoice.objects.create(
        retailer=retailer, created_at=now, terms=terms, due_date=due, gross=t["gross"], discount=t["discount"],
        taxable=t["taxable"], cgst=t["cgst"], sgst=t["sgst"], igst=t["igst"], round_off=t["round_off"], total=t["total"],
        place_of_supply=retailer.state or shop_state, note=note, status="active", created_by=user)
    for ln in lines:
        m = ln["m"]
        _, taxable, tax = billing.line_amounts(ln["qty"], ln["rate"], ln["disc_pct"], ln["gst_rate"])
        InvoiceItem.objects.create(
            invoice=inv, medicine=m, name=m.name, hsn=m.hsn, batch=m.batch, expiry=m.expiry, qty=ln["qty"], free_qty=ln["free"],
            mrp=m.mrp, rate=ln["rate"], disc_pct=ln["disc_pct"], gst_rate=ln["gst_rate"], taxable=taxable, tax=tax,
            line_total=billing.r2(taxable + tax))
        shipped = ln["qty"] + ln["free"]
        if Medicine.objects.filter(pk=m.pk, stock__gte=shipped).update(stock=F("stock") - shipped) != 1:
            raise InvoiceError(f"Someone else just sold some of {m.name}. Check the stock and try again.")
        StockLog.objects.create(medicine=m, change=-shipped, reason="sold", note=f"Invoice {invoice_number(inv.pk)}", created_at=now)
    if terms == "Cash":
        Payment.objects.create(retailer=retailer, invoice=inv, amount=t["total"], mode=mode, paid_on=now.date(), created_by=user)
    if order is not None:
        order.status, order.invoice = Order.INVOICED, inv
        order.save(update_fields=["status", "invoice"])
    return inv


@transaction.atomic
def cancel_invoice(inv):
    now = now_local()
    if inv.status != "active":
        raise InvoiceError("That invoice was already cancelled.")
    for it in inv.items.all():
        back = it.qty + it.free_qty
        Medicine.objects.filter(pk=it.medicine_id).update(stock=F("stock") + back)
        StockLog.objects.create(medicine_id=it.medicine_id, change=back, reason="returned",
                                note=f"Invoice {invoice_number(inv.pk)} cancelled", created_at=now)
    inv.payments.update(voided=True)
    inv.status = "cancelled"
    inv.save(update_fields=["status"])
    # an online order that became this invoice goes back to "cancelled" so the retailer sees what happened
    inv.orders.update(status=Order.CANCELLED)


def estimate_order(retailer, wanted):
    """What an online order will cost, for the retailer to see before they send it. Same arithmetic as the invoice."""
    shop_state = get_settings()["state"]
    lines = price_lines(retailer, wanted)
    return billing.invoice_totals(lines, is_intra(retailer.state, shop_state)), lines
