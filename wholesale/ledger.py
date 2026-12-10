"""Who owes what: the account of each retailer, worked out from invoices and payments.

A payment recorded against an invoice clears that invoice. A payment "on account" clears the oldest
invoices first. Whatever is left is split by how many days past its due date it is.
"""
import statistics
from datetime import date, timedelta

from django.db.models import Sum

from .models import Invoice, Payment, Retailer


def ageing(retailer_id=None, today=None):
    """{retailer_id: {outstanding, overdue, not_due, b1, b2, b3, oldest_due, open, advance}}.

    outstanding is negative when a retailer has paid in advance. b1, b2 and b3 are the amounts 1 to 30,
    31 to 60 and over 60 days late. open lists the invoices still unpaid."""
    today = today or date.today()
    retailers = Retailer.objects.filter(active=True)
    if retailer_id:
        retailers = retailers.filter(pk=retailer_id)
    retailers = list(retailers.values("id", "opening_balance", "created_at"))
    out = {r["id"]: {"outstanding": 0.0, "overdue": 0.0, "not_due": 0.0, "b1": 0.0, "b2": 0.0, "b3": 0.0,
                     "oldest_due": None, "open": [], "advance": 0.0} for r in retailers}
    if not out:
        return out

    invoices = Invoice.objects.filter(status="active")
    payments = Payment.objects.filter(voided=False)
    if retailer_id:
        invoices, payments = invoices.filter(retailer_id=retailer_id), payments.filter(retailer_id=retailer_id)
    invoices = invoices.order_by("created_at", "id").values("id", "retailer_id", "created_at", "due_date", "total")
    direct = dict(payments.filter(invoice__isnull=False).order_by().values("invoice_id")
                  .annotate(s=Sum("amount")).values_list("invoice_id", "s"))
    pool = dict(payments.filter(invoice__isnull=True).order_by().values("retailer_id")
                .annotate(s=Sum("amount")).values_list("retailer_id", "s"))

    per = {rid: [] for rid in out}
    for r in retailers:
        if r["opening_balance"] > 0:
            d = r["created_at"].date()
            per[r["id"]].append({"id": None, "label": "Opening balance", "date": d, "due": d,
                                 "total": r["opening_balance"], "open": r["opening_balance"]})
    for inv in invoices:
        if inv["retailer_id"] not in per:
            continue
        paid = direct.get(inv["id"], 0.0)
        per[inv["retailer_id"]].append({"id": inv["id"], "label": None, "date": inv["created_at"].date(),
                                        "due": inv["due_date"], "total": inv["total"], "open": max(0.0, inv["total"] - paid)})
        if paid > inv["total"]:
            pool[inv["retailer_id"]] = pool.get(inv["retailer_id"], 0.0) + (paid - inv["total"])

    for rid, items in per.items():
        left = pool.get(rid, 0.0)
        info = out[rid]
        for it in items:
            use = min(it["open"], left)
            it["open"] = round(it["open"] - use, 2)
            left -= use
            if it["open"] <= 0.005:
                continue
            late = (today - it["due"]).days
            it["days_over"] = late
            info["open"].append(it)
            info["outstanding"] += it["open"]
            if late <= 0:
                info["not_due"] += it["open"]
            else:
                info["overdue"] += it["open"]
                info["b1" if late <= 30 else "b2" if late <= 60 else "b3"] += it["open"]
            if info["oldest_due"] is None or it["due"] < info["oldest_due"]:
                info["oldest_due"] = it["due"]
        if left > 0.005:
            info["advance"] = round(left, 2)
            info["outstanding"] -= left
        info["outstanding"] = round(info["outstanding"], 2)
    return out


def due_to_order(today, limit=6):
    """Retailers whose usual rhythm says they should have ordered by now."""
    since = today - timedelta(days=240)
    rows = (Invoice.objects.filter(status="active", retailer__active=True, created_at__date__gte=since)
            .order_by("retailer_id", "created_at").values("retailer_id", "created_at", "total", "retailer__name", "retailer__city"))
    grouped = {}
    for r in rows:
        grouped.setdefault(r["retailer_id"], []).append(r)
    out = []
    for rid, items in grouped.items():
        if len(items) < 4:
            continue
        days = [i["created_at"].date() for i in items]
        gaps = [(b - a).days for a, b in zip(days, days[1:]) if (b - a).days > 0]
        if not gaps:
            continue
        usual = statistics.median(gaps)
        since_last = (today - days[-1]).days
        if since_last >= max(2, 1.2 * usual) and since_last <= 6 * usual + 14:
            out.append({"id": rid, "name": items[0]["retailer__name"], "city": items[0]["retailer__city"],
                        "usual": round(usual), "since": since_last,
                        "typical": sum(i["total"] for i in items[-5:]) / len(items[-5:]), "ratio": since_last / usual})
    out.sort(key=lambda x: -x["ratio"])
    return out[:limit]
