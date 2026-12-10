"""Fills an empty database with a working wholesale business, so every page has something to show.

What is real and what is made up:
  * real      the medicines (well-known Indian brands and generics), the companies that make them and the
              product groups come from data/medicines.csv. MRPs are approximate and GST rates are placeholders:
              check both before using any of it for real billing.
  * invented  the retailers (names, addresses, GSTINs, licence numbers and phone numbers), and every invoice and
              payment. No real sales history is included, so two years of orders are generated from a model:
              each product has a weekly demand, a seasonal pattern for its group, a little growth, and each
              retailer orders at its own rhythm and pays at its own pace.

    python manage.py load_demo
"""
import csv
import math
import random
from datetime import date, datetime, timedelta
from pathlib import Path

from django.contrib.auth.models import User
from django.db import transaction

from . import billing
from .forecast import curve_name, season_index
from .models import (STATE_CODES, Invoice, InvoiceItem, Medicine, Order, OrderItem, Payment, Retailer, StockLog)
from .services import now_local

DATA = Path(__file__).resolve().parent / "data"
HOME_STATE = "Karnataka"
DAYS_BACK = 735
LANES = ["MG Road", "Temple Street", "Market Road", "Station Road", "Lake View Road", "Main Bazaar", "Hospital Road", "Ring Road"]
PORTAL_PASSWORD = "retailer123"
PORTAL_LOGINS = 6      # how many demo retailers get an online login


def is_empty():
    return not (Medicine.objects.exists() or Retailer.objects.exists() or Invoice.objects.exists())


def _gstin(rng, state):
    code = STATE_CODES.get(state, "29")
    pan = "".join(rng.choice("ABCDEFGHJKLMNPRSTUVWXYZ") for _ in range(5)) + str(rng.randint(1000, 9999)) + rng.choice("ABCDEFGHJKLMNPRSTUVWXYZ")
    return f"{code}{pan}1Z{rng.choice('ABCDEFGHJKLMNPRSTUVWXYZ0123456789')}"


def _read(name):
    with open(DATA / name, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


@transaction.atomic
def load_demo(seed=7):
    """Insert the sample business. Returns (medicines, retailers, invoices)."""
    if not is_empty():
        raise ValueError("Sample data can only be loaded into an empty system.")
    rng = random.Random(seed)
    now = now_local()
    today = now.date()
    created = datetime.combine(today - timedelta(days=DAYS_BACK), datetime.min.time()).replace(hour=8)

    meds = []
    for row in _read("medicines.csv"):
        pack, mrp = int(row["pack_size"]), float(row["mrp"])
        weekly, cat = float(row["weekly_demand"]), row["category"]
        ptr = round(mrp * 0.76, 2)
        stock = pack * round(weekly * float(row["stock_weeks"]) / pack)
        shelf = int(row["shelf_days"]) if row["shelf_days"] else None
        buy, free = int(row["scheme_buy"]), int(row["scheme_free"])
        m = Medicine.objects.create(
            name=row["name"], generic=row["generic"], category=cat, supplier=row["supplier"], hsn=row["hsn"],
            gst_rate=float(row["gst_rate"]), pack_size=pack, mrp=mrp, ptr=ptr, cost=round(ptr * 0.91, 2), scheme_buy=buy,
            scheme_free=free, stock=stock, reorder_level=int(weekly * 0.5), batch=f"B{rng.randint(1000, 9999)}",
            expiry=(today + timedelta(days=shelf)) if shelf else None, created_at=created)
        StockLog.objects.create(medicine=m, change=stock, reason="opening", note="Sample data", created_at=created)
        meds.append({"obj": m, "id": m.id, "cat": cat, "pack": pack, "ptr": ptr, "weekly": weekly, "gst": m.gst_rate,
                     "buy": buy, "free": free, "season_on": curve_name(cat) != "flat", "strength": rng.uniform(0.7, 1.4),
                     "shift": rng.randint(-21, 21), "growth": rng.uniform(0.0, 0.15)})

    retailers = []
    for row in _read("retailers.csv"):
        phone = f"9{rng.randint(1000, 9999)}{rng.randint(10000, 99999)}"
        state = row["state"]
        r = Retailer.objects.create(
            name=row["name"], kind=row["kind"], contact=rng.choice(["Mr. Reddy", "Mrs. Shetty", "Mr. Khan", "Mr. Iyer", "Ms. D'Souza", "Mr. Patel"]),
            phone=f"{phone[:5]} {phone[5:]}", address=row["address"], city=row["city"], state=state, gstin=_gstin(rng, state),
            drug_licence=f"KA-{rng.randint(100, 999)}/{rng.randint(10, 99)}-{rng.randint(1000, 9999)}",
            credit_limit=float(row["credit_limit"]), credit_days=int(row["credit_days"]), created_at=created)
        retailers.append({"obj": r, "id": r.id, "state": state, "size": float(row["size"]), "cadence": float(row["days_between_orders"]),
                          "p_day": min(0.9, 7.0 / (6.0 * float(row["days_between_orders"]))), "credit_days": int(row["credit_days"]),
                          "limit": float(row["credit_limit"]), "habit": int(row["days_late"])})

    mean_size = sum(r["size"] for r in retailers) / len(retailers)
    orders_per_week = sum(7.0 / r["cadence"] for r in retailers)
    for m in meds:          # how often a product appears on an order, and how many packs when it does
        per_order_packs = m["weekly"] / (orders_per_week * m["pack"])
        m["q"] = min(0.9, per_order_packs)
        m["mean_packs"] = per_order_packs / m["q"]

    invoices, items, payments = [], [], []
    inv_id = 0
    week_shock = {}
    for back in range(DAYS_BACK, -1, -1):
        day = today - timedelta(days=back)
        if day.weekday() == 6:
            continue        # closed on Sundays
        shock = week_shock.setdefault(day - timedelta(days=day.weekday()), math.exp(rng.gauss(0, 0.08)))
        for r in retailers:
            if rng.random() >= r["p_day"]:
                continue
            stamp = datetime(day.year, day.month, day.day, rng.randint(9, 18), rng.randint(0, 59), rng.randint(0, 59))
            if stamp > now:
                continue
            lines = []
            for m in meds:
                if rng.random() >= m["q"]:
                    continue
                season = 1.0
                if m["season_on"]:
                    season = 1 + m["strength"] * (season_index(m["cat"], day + timedelta(days=m["shift"])) - 1)
                trend = 1 + m["growth"] * ((DAYS_BACK - back) / 365.0)
                mu = m["mean_packs"] * (r["size"] / mean_size) * season * trend * shock
                packs = max(1, int(round(rng.gauss(mu, 0.45 * mu))))
                qty = packs * m["pack"]
                disc = rng.choice([0, 0, 0, 2, 5]) if rng.random() < 0.25 else 0
                lines.append({"m": m, "qty": qty, "free": billing.scheme_free(qty, m["buy"], m["free"]), "rate": m["ptr"],
                              "disc_pct": disc, "gst_rate": m["gst"]})
            if not lines:
                continue
            t = billing.invoice_totals(lines, r["state"] == HOME_STATE)
            on_credit = r["limit"] > 0 and rng.random() < 0.9
            due = day + timedelta(days=r["credit_days"] if on_credit else 0)
            inv_id += 1
            invoices.append(Invoice(id=inv_id, retailer_id=r["id"], created_at=stamp, terms="Credit" if on_credit else "Cash", due_date=due,
                                    gross=t["gross"], discount=t["discount"], taxable=t["taxable"], cgst=t["cgst"], sgst=t["sgst"],
                                    igst=t["igst"], round_off=t["round_off"], total=t["total"], place_of_supply=r["state"], status="active"))
            for ln in lines:
                m = ln["m"]
                _, taxable, tax = billing.line_amounts(ln["qty"], ln["rate"], ln["disc_pct"], ln["gst_rate"])
                o = m["obj"]
                items.append(InvoiceItem(invoice_id=inv_id, medicine_id=m["id"], name=o.name, hsn=o.hsn, batch=o.batch, expiry=o.expiry,
                                         qty=ln["qty"], free_qty=ln["free"], mrp=o.mrp, rate=ln["rate"], disc_pct=ln["disc_pct"],
                                         gst_rate=ln["gst_rate"], taxable=taxable, tax=tax, line_total=billing.r2(taxable + tax)))
            pay_day = day if not on_credit else day + timedelta(days=max(1, int(rng.gauss(r["credit_days"] + r["habit"], 6))))
            if pay_day <= today:
                mode = "Cash" if not on_credit else rng.choices(["Bank transfer", "UPI", "Cheque"], weights=[55, 30, 15])[0]
                payments.append(Payment(retailer_id=r["id"], invoice_id=inv_id, amount=t["total"], mode=mode, paid_on=pay_day))
    Invoice.objects.bulk_create(invoices, batch_size=500)
    InvoiceItem.objects.bulk_create(items, batch_size=500)
    Payment.objects.bulk_create(payments, batch_size=500)

    _fit_credit_limits(retailers)
    _portal_logins_and_orders(retailers, meds, rng, now)
    return len(meds), len(retailers), len(invoices)


def _fit_credit_limits(retailers):
    """Generated history can leave a shop above the limit typed in the CSV. Raise each limit to roughly 1.4x what the
    shop owes today, so the demo starts healthy and the over-limit warning can still be seen by ordering more."""
    from .ledger import ageing
    owed = ageing(today=date.today())
    for r in retailers:
        if r["limit"] <= 0:
            continue
        now_owed = max(owed.get(r["id"], {}).get("outstanding", 0.0), 0.0)
        need = int(-(-now_owed * 1.4 // 25000) * 25000)
        if need > r["limit"]:
            Retailer.objects.filter(pk=r["id"]).update(credit_limit=need)


def username_for(name):
    import re
    return re.sub(r"[^a-z0-9]+", "", name.lower())[:14] or "retailer"


def _portal_logins_and_orders(retailers, meds, rng, now):
    """A few retailers get an online login, and three of them have an order waiting, so the portal isn't empty."""
    chosen = [r for r in retailers if r["limit"] > 0][:PORTAL_LOGINS]
    for r in chosen:
        user = User(username=username_for(r["obj"].name), first_name=r["obj"].name[:30])
        user.set_password(PORTAL_PASSWORD)
        user.save()
        r["obj"].user = user
        r["obj"].save(update_fields=["user"])
    popular = [m for m in meds if m["weekly"] >= 400 and m["obj"].stock > 200]
    for r in chosen[:3]:
        order = Order.objects.create(retailer=r["obj"], created_at=now - timedelta(hours=rng.randint(1, 20)),
                                     terms="Credit", note="Please deliver before Friday")
        for m in rng.sample(popular, 5):
            OrderItem.objects.create(order=order, medicine=m["obj"], qty=m["pack"] * rng.randint(2, 8))
