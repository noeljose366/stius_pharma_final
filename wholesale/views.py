"""The distributor's back office: invoices, retailers, stock, orders, sales graphs and the demand forecast."""
import csv
import json
import secrets
import re
from datetime import date, datetime, timedelta

from django.contrib import messages
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Count, F, Max, Q, Sum
from django.db.models.functions import TruncDate, TruncMonth, TruncWeek
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import charts, forecast
from .conf import get_settings, save_settings
from .dbapi import reader
from .decorators import staff_required
from .demo import is_empty, load_demo
from .imports import import_medicines, import_retailers
from .ledger import ageing, due_to_order
from .models import (DEFAULT_SETTINGS, GST_RATES, PAYMENT_MODES, RETAILER_KINDS, Invoice, InvoiceItem, Medicine, Order,
                     Payment, Retailer, StockLog)
from .services import InvoiceError, cancel_invoice, create_invoice, invoice_number, now_local
from .templatetags.pharma import EXPIRY_WINDOW_DAYS, format_inr, stock_state


def safe_next(request, target, fallback):
    if target and url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}):
        return target
    return fallback


# ---------------------------------------------------------------- sign in / out

def login_view(request):
    if request.user.is_authenticated and request.user.is_staff:
        return redirect("dashboard")
    error = ""
    if request.method == "POST":
        user = authenticate(request, username=request.POST.get("username", "").strip().lower(), password=request.POST.get("password", ""))
        if user is not None and user.is_staff:
            login(request, user)
            return redirect(safe_next(request, request.GET.get("next"), reverse("dashboard")))
        error = "That username and password don't match."
    return render(request, "wholesale/login.html", {"error": error})


@require_POST
def logout_view(request):
    logout(request)
    return redirect("login")


@staff_required
def home(request):
    return redirect("dashboard")


# ---------------------------------------------------------------- overview

@staff_required
def dashboard(request):
    today = date.today()
    start = today - timedelta(days=13)
    active = Invoice.objects.filter(status="active")
    rows = (active.filter(created_at__date__gte=start).annotate(d=TruncDate("created_at")).order_by().values("d")
            .annotate(t=Sum("total"), c=Count("id")))
    by_day = {r["d"]: (r["t"], r["c"]) for r in rows}
    days = []
    for i in range(14):
        d = start + timedelta(days=i)
        total, count = by_day.get(d, (0, 0))
        days.append({"date": d, "total": total, "count": count, "is_today": d == today})
    top = max((d["total"] for d in days), default=0) or 1
    chart_h = 150
    for i, d in enumerate(days):
        d["h"] = round(d["total"] / top * chart_h)
        d["x"] = i * 44 + 8
        d["y"] = chart_h - d["h"]
        d["tx"] = d["x"] + 16

    month_start = today.replace(day=1)
    prev_end = month_start - timedelta(days=1)
    prev_start = prev_end.replace(day=1)
    same_day_last = min(prev_end, prev_start.replace(day=min(today.day, prev_end.day)))
    month_total = active.filter(created_at__date__gte=month_start).aggregate(s=Sum("total"))["s"] or 0
    prev_total = active.filter(created_at__date__range=(prev_start, same_day_last)).aggregate(s=Sum("total"))["s"] or 0
    today_total, today_count = by_day.get(today, (0, 0))
    week_total = sum(d["total"] for d in days[-7:])
    month_diff = round((month_total / prev_total - 1) * 100) if prev_total else None

    ledger = ageing(today=today)
    receivable = sum(v["outstanding"] for v in ledger.values() if v["outstanding"] > 0)
    overdue = sum(v["overdue"] for v in ledger.values())
    overdue_count = sum(1 for v in ledger.values() if v["overdue"] > 0.005)
    worst_ids = sorted(((rid, v) for rid, v in ledger.items() if v["overdue"] > 0.005), key=lambda x: -x[1]["overdue"])[:5]
    names = {r.id: r.name for r in Retailer.objects.filter(id__in=[rid for rid, _ in worst_ids])}
    worst = [{"id": rid, "name": names.get(rid, ""), "overdue": v["overdue"], "oldest": v["oldest_due"]} for rid, v in worst_ids]

    meds = Medicine.objects.filter(active=True)
    in_window = today + timedelta(days=EXPIRY_WINDOW_DAYS)
    expiring = meds.filter(stock__gt=0, expiry__gte=today, expiry__lte=in_window).count()
    expired = meds.filter(stock__gt=0, expiry__lt=today).count()
    out = meds.filter(stock__lte=0).count()
    low = meds.filter(stock__gt=0, stock__lte=F("reorder_level")).count()
    plan = forecast.build_forecast(reader())
    waiting = Order.objects.filter(status=Order.PLACED).count()

    top_sellers = (InvoiceItem.objects.filter(invoice__status="active", invoice__created_at__date__gte=today - timedelta(days=6))
                   .values("medicine_id", "name").annotate(units=Sum(F("qty") + F("free_qty"))).order_by("-units")[:6])
    recent = Invoice.objects.select_related("retailer").order_by("-id")[:6]
    return render(request, "wholesale/dashboard.html", {
        "days": days, "chart_h": chart_h, "chart_w": 632, "chart_total_h": chart_h + 40, "today": today,
        "today_total": today_total, "today_count": today_count, "month_total": month_total, "prev_total": prev_total,
        "month_diff": month_diff, "month_diff_abs": abs(month_diff) if month_diff is not None else 0, "week_total": week_total,
        "receivable": receivable, "overdue": overdue, "overdue_count": overdue_count, "worst": worst, "expiring": expiring,
        "expired": expired, "out": out, "low": low, "plan": plan, "top_sellers": top_sellers, "recent": recent,
        "have_data": meds.exists(), "due": due_to_order(today),
        "waiting_orders": waiting,
        "waiting_order_text": f"{waiting} online order{'s' if waiting != 1 else ''} from retailers {'are' if waiting != 1 else 'is'} waiting for you.",
    })


# ---------------------------------------------------------------- new invoice

def _items_from_request(raw):
    try:
        items = json.loads(raw or "[]")
    except ValueError:
        items = []
    wanted = {}
    for item in items:
        try:
            mid, qty = int(item.get("id")), int(item.get("qty"))
            disc = min(100.0, max(0.0, float(item.get("disc") or 0)))
        except (TypeError, ValueError, AttributeError):
            continue
        if mid > 0 and qty > 0:
            line = wanted.setdefault(mid, {"qty": 0, "disc": disc})
            line["qty"] += qty
            line["disc"] = disc
    return wanted


@staff_required
def new_invoice(request):
    meds = list(Medicine.objects.filter(active=True).order_by("name").values(
        "id", "name", "generic", "category", "ptr", "mrp", "gst_rate", "stock", "reorder_level", "expiry", "scheme_buy",
        "scheme_free", "pack_size"))
    ledger = ageing()
    retailers = []
    for r in Retailer.objects.filter(active=True).order_by("name").values("id", "name", "kind", "city", "state", "credit_limit", "credit_days"):
        r["outstanding"] = ledger.get(r["id"], {}).get("outstanding", 0.0)
        r["overdue"] = ledger.get(r["id"], {}).get("overdue", 0.0)
        retailers.append(r)
    since = date.today() - timedelta(days=30)
    popular = list(InvoiceItem.objects.filter(invoice__status="active", invoice__created_at__date__gte=since)
                   .values("medicine_id").annotate(q=Sum("qty")).order_by("-q").values_list("medicine_id", flat=True)[:12])
    next_no = (Invoice.objects.aggregate(m=Max("id"))["m"] or 0) + 1
    last_ids = Invoice.objects.filter(status="active").values("retailer_id").annotate(m=Max("id")).values_list("m", flat=True)
    last = {}      # each retailer's most recent invoice, so a repeat order is one click
    for r in InvoiceItem.objects.filter(invoice_id__in=list(last_ids)).values("invoice__retailer_id", "medicine_id", "qty"):
        last.setdefault(r["invoice__retailer_id"], []).append({"id": r["medicine_id"], "qty": r["qty"]})
    preselect = request.GET.get("retailer", "")
    data = {"meds": meds, "popular": popular, "retailers": retailers, "shop_state": get_settings()["state"], "last": last,
            "preselect": int(preselect) if preselect.isdigit() else None, "today": date.today().isoformat()}
    return render(request, "wholesale/invoice_new.html", {"data": data, "next_no": next_no, "now": datetime.now()})


@staff_required
@require_POST
def save_invoice(request):
    wanted = _items_from_request(request.POST.get("items"))
    rid = request.POST.get("retailer_id", "")
    terms = "Credit" if request.POST.get("terms") == "Credit" else "Cash"
    mode = request.POST.get("pay_mode", "Bank transfer")
    if mode not in PAYMENT_MODES:
        mode = "Bank transfer"
    try:
        inv = create_invoice(int(rid) if rid.isdigit() else 0, wanted, terms, mode, request.POST.get("note", "").strip()[:200], request.user)
    except InvoiceError as err:
        messages.error(request, str(err))
        return redirect(f"{reverse('new_invoice')}?retailer={rid}" if rid.isdigit() else "new_invoice")
    return redirect(f"{reverse('invoice_view', args=[inv.pk])}?saved=1")


# ---------------------------------------------------------------- invoices

@staff_required
def invoices(request):
    q = request.GET.get("q", "").strip()
    start, end = request.GET.get("from", ""), request.GET.get("to", "")
    qs = Invoice.objects.select_related("retailer")
    if q:
        digits = q.split("-")[-1].lstrip("0") or q
        match = Q(retailer__name__icontains=q) | Q(retailer__city__icontains=q) | Q(retailer__gstin__icontains=q)
        if digits.isdigit():
            match |= Q(id=int(digits))
        qs = qs.filter(match)
    if start:
        qs = qs.filter(created_at__date__gte=start)
    if end:
        qs = qs.filter(created_at__date__lte=end)
    rows = list(qs.order_by("-id")[:300])
    total = sum(r.total for r in rows if r.status == "active")
    return render(request, "wholesale/invoices.html", {"invoices": rows, "q": q, "start": start, "end": end, "total": total})


@staff_required
def invoices_csv(request):
    start = request.GET.get("from") or (date.today() - timedelta(days=30)).isoformat()
    end = request.GET.get("to") or date.today().isoformat()
    rows = Invoice.objects.select_related("retailer").filter(created_at__date__range=(start, end)).order_by("id")
    resp = HttpResponse(content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f"attachment; filename=invoice-register-{start}-to-{end}.csv"
    resp.write("﻿")
    w = csv.writer(resp)
    w.writerow(["Invoice no", "Date", "Retailer", "Retailer GSTIN", "Place of supply", "Terms", "Taxable value",
                "CGST", "SGST", "IGST", "Round off", "Invoice total", "Status"])
    for r in rows:
        w.writerow([invoice_number(r.pk), r.created_at.date().isoformat(), r.retailer.name, r.retailer.gstin, r.place_of_supply, r.terms,
                    r.taxable, r.cgst, r.sgst, r.igst, r.round_off, r.total, r.status])
    return resp


def invoice_context(inv):
    """Everything the tax-invoice sheet needs. Used by the back office and by the retailer's own copy."""
    items = list(inv.items.order_by("id"))
    by_rate = {}
    for it in items:
        row = by_rate.setdefault(it.gst_rate, {"rate": it.gst_rate, "taxable": 0.0, "tax": 0.0})
        row["taxable"] += it.taxable
        row["tax"] += it.tax
    paid = inv.payments.filter(voided=False).aggregate(s=Sum("amount"))["s"] or 0
    return {"inv": inv, "r": inv.retailer, "items": items, "tax_rows": sorted(by_rate.values(), key=lambda r: r["rate"]),
            "paid": paid, "fully_paid": paid >= inv.total - 0.005, "intra": inv.igst == 0}


@staff_required
def invoice_view(request, invoice_id):
    inv = get_object_or_404(Invoice.objects.select_related("retailer"), pk=invoice_id)
    ctx = invoice_context(inv)
    ctx.update(just_saved=bool(request.GET.get("saved")), is_staff=True, base_template="wholesale/base.html")
    return render(request, "wholesale/invoice.html", ctx)


@staff_required
@require_POST
def invoice_cancel(request, invoice_id):
    inv = get_object_or_404(Invoice, pk=invoice_id)
    try:
        cancel_invoice(inv)
        messages.success(request, f"Invoice {invoice_number(inv.pk)} cancelled. The stock went back on the shelf and any payment recorded against it was voided.")
    except InvoiceError as err:
        messages.error(request, str(err))
    return redirect("invoice_view", invoice_id=inv.pk)


# ---------------------------------------------------------------- retailers

def _read_retailer_form(post):
    errors = []
    name = post.get("name", "").strip()
    if not name:
        errors.append("Give the retailer a name.")

    def number(key, label, kind=float, maximum=None):
        raw = post.get(key, "").strip()
        if raw == "":
            return kind(0)
        try:
            v = kind(raw)
        except ValueError:
            errors.append(f"{label} should be a number.")
            return kind(0)
        if v < 0 or (maximum is not None and v > maximum):
            errors.append(f"{label} should be between 0 and {maximum if maximum is not None else 'a larger number'}.")
        return v

    values = {
        "name": name, "kind": post.get("kind") if post.get("kind") in RETAILER_KINDS else "Pharmacy",
        "contact": post.get("contact", "").strip(), "phone": post.get("phone", "").strip(), "email": post.get("email", "").strip(),
        "address": post.get("address", "").strip(), "city": post.get("city", "").strip(), "state": post.get("state", "").strip(),
        "gstin": post.get("gstin", "").strip().upper(), "drug_licence": post.get("drug_licence", "").strip(),
        "credit_limit": number("credit_limit", "Credit limit"), "credit_days": number("credit_days", "Credit days", int, 180),
        "opening_balance": number("opening_balance", "Opening balance"),
    }
    if values["gstin"] and (len(values["gstin"]) != 15 or not values["gstin"].isalnum()):
        errors.append("A GSTIN has 15 letters and digits. Check it, or leave it empty.")
    if values["email"] and "@" not in values["email"]:
        errors.append("The email address doesn't look right.")
    return values, errors


@staff_required
def retailers(request):
    q = request.GET.get("q", "").strip()
    show = request.GET.get("show", "all")
    qs = Retailer.objects.filter(active=True)
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(city__icontains=q) | Q(phone__icontains=q) | Q(gstin__icontains=q) | Q(contact__icontains=q))
    rows = list(qs.order_by("name"))
    ledger = ageing()
    last = dict(Invoice.objects.filter(status="active").values("retailer_id").annotate(d=Max("created_at")).values_list("retailer_id", "d"))
    counts = {"all": len(rows), "owing": 0, "overdue": 0, "over": 0}
    for r in rows:
        info = ledger.get(r.id, {})
        r.outstanding = info.get("outstanding", 0.0)
        r.overdue = info.get("overdue", 0.0)
        r.last_order = last.get(r.id)
        r.over_limit = r.credit_limit > 0 and r.outstanding > r.credit_limit + 0.005
        counts["owing"] += r.outstanding > 0.005
        counts["overdue"] += r.overdue > 0.005
        counts["over"] += r.over_limit
    if show == "owing":
        rows = [r for r in rows if r.outstanding > 0.005]
    elif show == "overdue":
        rows = [r for r in rows if r.overdue > 0.005]
    elif show == "over":
        rows = [r for r in rows if r.over_limit]
    return render(request, "wholesale/retailers.html", {"retailers": rows, "q": q, "show": show, "counts": counts})


@staff_required
def retailer_new(request):
    r, errors = {"kind": "Pharmacy", "state": get_settings()["state"], "credit_limit": 0, "credit_days": 0, "opening_balance": 0}, []
    if request.method == "POST":
        r, errors = _read_retailer_form(request.POST)
        if not errors:
            obj = Retailer.objects.create(created_at=now_local(), **r)
            messages.success(request, f"{obj.name} added.")
            return redirect(safe_next(request, request.GET.get("next"), reverse("retailer_view", args=[obj.pk])))
    return render(request, "wholesale/retailer_form.html", {"r": r, "errors": errors, "is_new": True, "next": request.GET.get("next", "")})


@staff_required
def retailer_edit(request, retailer_id):
    current = get_object_or_404(Retailer, pk=retailer_id, active=True)
    r, errors = current, []
    if request.method == "POST":
        r, errors = _read_retailer_form(request.POST)
        if not errors:
            for k, v in r.items():
                setattr(current, k, v)
            current.save()
            messages.success(request, f"{current.name} updated.")
            return redirect("retailer_view", retailer_id=current.pk)
        r["id"] = retailer_id
    return render(request, "wholesale/retailer_form.html", {"r": r, "errors": errors, "is_new": False, "retailer": current, "next": ""})


@staff_required
@require_POST
def retailer_remove(request, retailer_id):
    r = get_object_or_404(Retailer, pk=retailer_id, active=True)
    owed = ageing(retailer_id).get(retailer_id, {}).get("outstanding", 0.0)
    if abs(owed) > 0.005:
        messages.error(request, f"{r.name} still has {format_inr(owed)} on their account. Settle it before removing them.")
        return redirect("retailer_view", retailer_id=retailer_id)
    r.active = False
    r.save(update_fields=["active"])
    if r.user_id:
        User.objects.filter(pk=r.user_id).update(is_active=False)
    messages.success(request, f"{r.name} removed from your retailer list. Their old invoices are kept.")
    return redirect("retailers")


@staff_required
def retailer_view(request, retailer_id):
    r = get_object_or_404(Retailer.objects.select_related("user"), pk=retailer_id, active=True)
    info = ageing(retailer_id)[retailer_id]
    since = date.today() - timedelta(days=90)
    top = (InvoiceItem.objects.filter(invoice__retailer_id=retailer_id, invoice__status="active", invoice__created_at__date__gte=since)
           .values("medicine_id", "name").annotate(units=Sum(F("qty") + F("free_qty")), value=Sum("line_total")).order_by("-value")[:6])
    stats = Invoice.objects.filter(retailer_id=retailer_id, status="active", created_at__date__gte=since).aggregate(n=Count("id"), value=Sum("total"))
    return render(request, "wholesale/retailer.html", {
        "r": r, "info": info, "invoices": r.invoices.order_by("-id")[:15],
        "payments": r.payments.order_by("-paid_on", "-id")[:15], "top": top,
        "stats": {"n": stats["n"], "value": stats["value"] or 0},
        "available": max(0.0, r.credit_limit - max(info["outstanding"], 0.0)),
        "open_orders": r.orders.filter(status=Order.PLACED).count()})


@staff_required
@require_POST
def retailer_payment(request, retailer_id):
    r = get_object_or_404(Retailer, pk=retailer_id, active=True)
    try:
        amount = round(float(request.POST.get("amount", "")), 2)
    except ValueError:
        amount = 0
    mode = request.POST.get("mode", "Bank transfer")
    paid_on = request.POST.get("paid_on", "") or date.today().isoformat()
    inv_raw = request.POST.get("invoice_id", "")
    inv_id = int(inv_raw) if inv_raw.isdigit() else None
    problem = ""
    if amount <= 0:
        problem = "Enter the amount received, above zero."
    elif mode not in PAYMENT_MODES:
        problem = "Choose how the payment was made."
    else:
        try:
            if date.fromisoformat(paid_on) > date.today():
                problem = "The payment date can't be in the future."
        except ValueError:
            problem = "The payment date isn't valid."
    if not problem and inv_id and not Invoice.objects.filter(pk=inv_id, retailer=r, status="active").exists():
        problem = "That invoice doesn't belong to this retailer."
    if problem:
        messages.error(request, problem)
    else:
        Payment.objects.create(retailer=r, invoice_id=inv_id, amount=amount, mode=mode, reference=request.POST.get("reference", "").strip()[:60],
                               note=request.POST.get("note", "").strip()[:120], paid_on=paid_on, created_by=request.user)
        messages.success(request, f"Recorded {format_inr(amount)} from {r.name}.")
    return redirect(reverse("retailer_view", args=[retailer_id]) + "#account")


@staff_required
@require_POST
def payment_void(request, payment_id):
    p = get_object_or_404(Payment, pk=payment_id)
    p.voided = True
    p.save(update_fields=["voided"])
    messages.success(request, f"The payment of {format_inr(p.amount)} was voided and the balance is back on their account.")
    return redirect(reverse("retailer_view", args=[p.retailer_id]) + "#account")


@staff_required
@require_POST
def retailer_portal_access(request, retailer_id):
    """Give a retailer a login for the ordering portal, reset their password, or switch the login off."""
    r = get_object_or_404(Retailer, pk=retailer_id, active=True)
    action = request.POST.get("action", "")
    if action == "disable":
        if r.user_id:
            User.objects.filter(pk=r.user_id).update(is_active=False)
        messages.success(request, f"Online ordering switched off for {r.name}.")
        return redirect("retailer_view", retailer_id=r.pk)
    password = request.POST.get("password", "").strip() or secrets.token_urlsafe(6)
    if len(password) < 6:
        messages.error(request, "Use at least 6 characters for the password.")
        return redirect("retailer_view", retailer_id=r.pk)
    with transaction.atomic():
        if r.user_id:
            user = r.user
            user.is_active = True
        else:
            base = re.sub(r"[^a-z0-9]+", "", r.name.lower())[:14] or "retailer"
            username, n = base, 1
            while User.objects.filter(username=username).exists():
                n += 1
                username = f"{base}{n}"
            user = User(username=username, first_name=r.name[:30], is_staff=False)
            user.set_unusable_password()
            user.save()
            r.user = user
            r.save(update_fields=["user"])
        user.set_password(password)
        user.save()
    messages.success(request, f"Online login for {r.name}. Username: {user.username}   Password: {password}   Give it to them now, it isn't shown again.")
    return redirect("retailer_view", retailer_id=r.pk)


# ---------------------------------------------------------------- online orders from retailers

@staff_required
def orders(request):
    show = request.GET.get("show", "placed")
    qs = Order.objects.select_related("retailer", "invoice")
    counts = {k: Order.objects.filter(status=k).count() for k in (Order.PLACED, Order.INVOICED, Order.REJECTED, Order.CANCELLED)}
    if show in counts:
        qs = qs.filter(status=show)
    else:
        show = "all"
    rows = list(qs.annotate(lines=Count("items"), units=Sum("items__qty"))[:200])
    return render(request, "wholesale/orders.html", {"orders": rows, "show": show, "counts": counts, "all_count": sum(counts.values())})


@staff_required
def order_detail(request, order_id):
    order = get_object_or_404(Order.objects.select_related("retailer", "invoice"), pk=order_id)
    ledger = ageing(order.retailer_id).get(order.retailer_id, {})
    lines = []
    for it in order.items.select_related("medicine").order_by("id"):
        m = it.medicine
        free = (it.qty // m.scheme_buy) * m.scheme_free if m.scheme_buy and m.scheme_free else 0
        lines.append({"it": it, "m": m, "free": free, "can": it.qty + free <= m.stock, "suggest": it.qty if it.qty + free <= m.stock else _max_fit(m, it.qty)})
    return render(request, "wholesale/order.html", {
        "order": order, "lines": lines, "info": ledger, "r": order.retailer,
        "available": max(0.0, order.retailer.credit_limit - max(ledger.get("outstanding", 0.0), 0.0)) if ledger else 0})


def _max_fit(m, wanted):
    """The largest quantity (up to what was ordered) that still fits in stock once scheme units are added."""
    for q in range(wanted, 0, -1):
        free = (q // m.scheme_buy) * m.scheme_free if m.scheme_buy and m.scheme_free else 0
        if q + free <= m.stock:
            return q
    return 0


@staff_required
@require_POST
def order_invoice(request, order_id):
    order = get_object_or_404(Order, pk=order_id)
    if order.status != Order.PLACED:
        messages.error(request, "That order has already been dealt with.")
        return redirect("order_detail", order_id=order.pk)
    wanted = {}
    for it in order.items.all():
        raw = request.POST.get(f"qty_{it.pk}", "")
        qty = int(raw) if raw.isdigit() else 0
        if qty > 0:
            wanted[it.medicine_id] = {"qty": qty, "disc": 0.0}
    terms = "Credit" if request.POST.get("terms") == "Credit" else "Cash"
    mode = request.POST.get("pay_mode", "Bank transfer")
    if mode not in PAYMENT_MODES:
        mode = "Bank transfer"
    note = f"Online order #{order.pk}" + (f". {order.note}" if order.note else "")
    try:
        inv = create_invoice(order.retailer_id, wanted, terms, mode, note[:200], request.user, order=order)
    except InvoiceError as err:
        messages.error(request, str(err))
        return redirect("order_detail", order_id=order.pk)
    messages.success(request, f"Order #{order.pk} invoiced as {invoice_number(inv.pk)}. The retailer can see it in their portal.")
    return redirect("invoice_view", invoice_id=inv.pk)


@staff_required
@require_POST
def order_decline(request, order_id):
    order = get_object_or_404(Order, pk=order_id)
    if order.status != Order.PLACED:
        messages.error(request, "That order has already been dealt with.")
    else:
        order.status, order.reply = Order.REJECTED, request.POST.get("reply", "").strip()[:200]
        order.save(update_fields=["status", "reply"])
        messages.success(request, f"Order #{order.pk} declined. {order.retailer.name} will see your note.")
    return redirect("orders")


# ---------------------------------------------------------------- stock

@staff_required
def stock(request):
    q = request.GET.get("q", "").strip()
    show = request.GET.get("show", "all")
    qs = Medicine.objects.filter(active=True)
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(generic__icontains=q) | Q(category__icontains=q) | Q(supplier__icontains=q) | Q(batch__icontains=q))
    rows = list(qs.order_by("name"))
    counts = {"all": len(rows), "low": 0, "out": 0, "expiring": 0, "expired": 0}
    for m in rows:
        m.state = stock_state(m)
        if m.state in counts:
            counts[m.state] += 1
    if show in ("low", "out", "expiring", "expired"):
        rows = [m for m in rows if m.state == show]
    return render(request, "wholesale/stock.html", {"meds": rows, "q": q, "show": show, "counts": counts})


def _read_medicine_form(post):
    errors = []
    name = post.get("name", "").strip()
    if not name:
        errors.append("Give the medicine a name.")

    def number(key, label, kind=float, minimum=0):
        raw = post.get(key, "").strip()
        if raw == "":
            return kind(0)
        try:
            value = kind(raw)
        except ValueError:
            errors.append(f"{label} should be a number.")
            return kind(0)
        if value < minimum:
            errors.append(f"{label} can't be below {minimum}.")
        return value

    gst = number("gst_rate", "GST rate")
    values = {
        "name": name, "generic": post.get("generic", "").strip(), "category": post.get("category", "").strip(),
        "supplier": post.get("supplier", "").strip(), "hsn": post.get("hsn", "").strip() or "3004",
        "gst_rate": gst if gst in GST_RATES else 5, "pack_size": max(1, number("pack_size", "Pack size", int, 1) or 1),
        "mrp": number("mrp", "MRP"), "ptr": number("ptr", "Price to retailer"), "cost": number("cost", "Your cost price"),
        "scheme_buy": number("scheme_buy", "Scheme: buy", int), "scheme_free": number("scheme_free", "Scheme: free", int),
        "reorder_level": number("reorder_level", "Minimum stock", int), "batch": post.get("batch", "").strip(),
        "expiry": post.get("expiry", "").strip() or None, "stock": number("stock", "Opening stock", int),
    }
    if bool(values["scheme_buy"]) != bool(values["scheme_free"]):
        errors.append("A scheme needs both numbers, for example buy 10 and get 1 free. Fill in both or leave both empty.")
    if values["expiry"]:
        try:
            values["expiry"] = date.fromisoformat(values["expiry"])
        except ValueError:
            errors.append("The expiry date isn't a valid date.")
            values["expiry"] = None
    return values, errors


def _form_lists():
    cats = Medicine.objects.exclude(category="").order_by("category").values_list("category", flat=True).distinct()
    sups = Medicine.objects.exclude(supplier="").order_by("supplier").values_list("supplier", flat=True).distinct()
    return list(cats), list(sups)


@staff_required
def medicine_new(request):
    med, errors = {"pack_size": 1, "reorder_level": 0, "stock": 0, "gst_rate": 5, "hsn": "3004", "mrp": "", "ptr": "", "cost": "",
                   "scheme_buy": 0, "scheme_free": 0}, []
    if request.method == "POST":
        med, errors = _read_medicine_form(request.POST)
        if not errors:
            with transaction.atomic():
                m = Medicine.objects.create(created_at=now_local(), **med)
                if m.stock:
                    StockLog.objects.create(medicine=m, change=m.stock, reason="opening", note="Opening stock")
            messages.success(request, f"{m.name} added to stock.")
            return redirect("stock")
    cats, sups = _form_lists()
    return render(request, "wholesale/medicine_form.html", {"med": med, "errors": errors, "is_new": True, "cats": cats, "sups": sups})


@staff_required
def medicine_edit(request, med_id):
    current = get_object_or_404(Medicine, pk=med_id, active=True)
    med, errors = current, []
    if request.method == "POST":
        med, errors = _read_medicine_form(request.POST)
        med["stock"] = current.stock
        if not errors:
            for k, v in med.items():
                setattr(current, k, v)
            current.save()
            messages.success(request, f"{current.name} updated.")
            return redirect("stock")
        med["id"] = med_id
    cats, sups = _form_lists()
    return render(request, "wholesale/medicine_form.html", {"med": med, "errors": errors, "is_new": False, "medicine": current, "cats": cats, "sups": sups})


@staff_required
@require_POST
def medicine_remove(request, med_id):
    m = get_object_or_404(Medicine, pk=med_id, active=True)
    m.active = False        # kept so old invoices still show it
    m.save(update_fields=["active"])
    messages.success(request, f"{m.name} removed from your stock list. Past invoices still show it.")
    return redirect("stock")


@staff_required
@require_POST
def stock_count(request, med_id):
    back = safe_next(request, request.POST.get("back"), reverse("stock"))
    raw = request.POST.get("stock", "")
    if not raw.isdigit():
        messages.error(request, "Enter the number of units in the warehouse, zero or more.")
        return redirect(back)
    counted = int(raw)
    with transaction.atomic():
        m = get_object_or_404(Medicine, pk=med_id, active=True)
        diff = counted - m.stock
        was = m.stock
        if diff:
            m.stock = counted
            m.save(update_fields=["stock"])
            StockLog.objects.create(medicine=m, change=diff, reason="counted", note=f"Stock count: {was} to {counted}")
    messages.success(request, f"{m.name}: stock set to {counted} (was {was})." if diff else f"{m.name}: the count already matched.")
    return redirect(back)


@staff_required
def receive(request):
    if request.method == "POST":
        ids, qtys = request.POST.getlist("med_id"), request.POST.getlist("qty")
        batches, expiries, costs = request.POST.getlist("batch"), request.POST.getlist("expiry"), request.POST.getlist("cost")
        note = request.POST.get("note", "").strip()[:120]
        entries, problems = [], []
        for i, raw_id in enumerate(ids):
            if not raw_id and not (qtys[i] if i < len(qtys) else ""):
                continue  # blank row
            try:
                mid, qty = int(raw_id), int(qtys[i])
                if qty <= 0:
                    raise ValueError
            except (ValueError, IndexError):
                problems.append(f"Row {i + 1}: pick a medicine from the list and enter a quantity above zero.")
                continue
            expiry = (expiries[i] if i < len(expiries) else "").strip() or None
            if expiry:
                try:
                    expiry = date.fromisoformat(expiry)
                except ValueError:
                    problems.append(f"Row {i + 1}: the expiry date isn't valid.")
                    continue
            try:
                cost = float(costs[i]) if i < len(costs) and costs[i].strip() else None
            except ValueError:
                problems.append(f"Row {i + 1}: cost should be a number.")
                continue
            entries.append((mid, qty, (batches[i] if i < len(batches) else "").strip(), expiry, cost))
        if not entries and not problems:
            problems.append("Add at least one medicine with a quantity.")
        if problems:
            for p in problems:
                messages.error(request, p)
        else:
            with transaction.atomic():
                for mid, qty, batch, expiry, cost in entries:
                    m = Medicine.objects.filter(pk=mid, active=True).first()
                    if m is None:
                        continue
                    new_expiry = m.expiry
                    if expiry:
                        # one expiry date is kept per medicine: the nearer one while older stock is still in the warehouse
                        new_expiry = min(expiry, m.expiry) if (m.expiry and m.stock > 0) else expiry
                    m.stock += qty
                    m.batch, m.expiry = batch or m.batch, new_expiry
                    if cost is not None:
                        m.cost = cost
                    m.save()
                    StockLog.objects.create(medicine=m, change=qty, reason="received", note=note or "Delivery from supplier")
            messages.success(request, f"Stock updated for {len(entries)} medicine{'s' if len(entries) != 1 else ''}.")
            return redirect("stock")
    meds = list(Medicine.objects.filter(active=True).order_by("name").values("id", "name", "generic", "stock", "batch", "expiry", "cost", "supplier"))
    pre = request.GET.get("id", "")
    return render(request, "wholesale/receive.html", {"meds": meds, "data": {"meds": meds, "preselect": int(pre) if pre.isdigit() else None}})


# ---------------------------------------------------------------- sales graphs

@staff_required
def sales(request):
    today = date.today()
    active = Invoice.objects.filter(status="active")
    first = active.aggregate(m=Max("created_at"))["m"]
    # last 24 months
    month_first = today.replace(day=1)
    months = []
    y, m = month_first.year, month_first.month
    for _ in range(24):
        months.append(date(y, m, 1))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    months.reverse()
    by_month = dict(active.filter(created_at__date__gte=months[0]).annotate(mo=TruncMonth("created_at")).order_by().values("mo")
                    .annotate(t=Sum("total")).values_list("mo", "t"))
    by_month = {(k.year, k.month): v for k, v in by_month.items()}
    month_series = [(d, by_month.get((d.year, d.month), 0.0)) for d in months]

    # last 26 full weeks
    this_monday = today - timedelta(days=today.weekday())
    weeks = [this_monday - timedelta(days=7 * i) for i in range(26, 0, -1)]
    wk = {}
    for r in active.filter(created_at__date__gte=weeks[0], created_at__date__lt=this_monday).values("created_at", "total"):
        d = r["created_at"].date()
        wk[d - timedelta(days=d.weekday())] = wk.get(d - timedelta(days=d.weekday()), 0.0) + r["total"]
    week_series = [(w, wk.get(w, 0.0)) for w in weeks]

    since = today - timedelta(days=90)
    lines = InvoiceItem.objects.filter(invoice__status="active", invoice__created_at__date__gte=since)
    by_group = list(lines.values("medicine__category").annotate(v=Sum("taxable")).order_by("-v")[:8])
    top_products = list(lines.values("medicine_id", "name").annotate(units=Sum(F("qty") + F("free_qty")), v=Sum("taxable")).order_by("-v")[:10])
    top_retailers = list(active.filter(created_at__date__gte=since).values("retailer_id", "retailer__name").annotate(v=Sum("total"), n=Count("id")).order_by("-v")[:8])
    total90 = active.filter(created_at__date__gte=since).aggregate(s=Sum("total"), n=Count("id"))
    for rows, key in ((by_group, "v"), (top_products, "v"), (top_retailers, "v")):
        peak = max((r[key] for r in rows), default=0) or 1
        for r in rows:
            r["pct"] = round(r[key] / peak * 100)
    this_month = sum(v for d, v in month_series[-1:])
    last_month = month_series[-2][1] if len(month_series) > 1 else 0
    return render(request, "wholesale/sales.html", {
        "has_data": first is not None, "month_chart": charts.monthly_sales(month_series), "week_chart": charts.weekly_sales(week_series),
        "by_group": by_group, "top_products": top_products, "top_retailers": top_retailers, "total90": total90,
        "this_month": this_month, "last_month": last_month})


# ---------------------------------------------------------------- forecast

@staff_required
def forecast_view(request):
    level = request.GET.get("level", "normal")
    simple = request.GET.get("method") == "simple"
    db = reader()
    plan = forecast.build_forecast(db, level=level, use_ai=not simple)
    chart = None
    if plan["weeks_of_history"] >= 8:
        chart = charts.demand_outlook(forecast.demand_chart_data(db, level=plan["level"], use_ai=not simple))
    return render(request, "wholesale/forecast.html", {"plan": plan, "level": plan["level"], "simple": simple, "chart": chart})


@staff_required
def forecast_product(request, med_id):
    level = request.GET.get("level", "normal")
    simple = request.GET.get("method") == "simple"
    data = forecast.product_chart_data(reader(), med_id, level=level, use_ai=not simple)
    if data is None:
        raise Http404
    item = data["item"]
    chart = charts.product_outlook(data) if data["actual"] else None
    season = charts.season_curve(data["curve"], data["this_month"], data["next_month"]) if data["curve"] and data["curve_name"] != "flat" else None
    buyers = [b for b in data["buyers"][-8:]]
    return render(request, "wholesale/forecast_product.html", {
        "item": item, "plan": data["plan"], "chart": chart, "season": season, "curve_label": data["curve_label"],
        "level": data["plan"]["level"], "simple": simple, "buyers": buyers, "med": get_object_or_404(Medicine, pk=med_id)})


_ACCURACY = {}   # the check replays eight weeks and takes several seconds, so keep the answer until the data changes


@staff_required
def forecast_accuracy(request):
    db = reader()
    level = request.GET.get("level", "normal")
    if level not in forecast.LEVELS:
        level = "normal"
    key = (forecast.data_signature(db, date.today()), level)
    if key not in _ACCURACY:
        _ACCURACY.clear()
        _ACCURACY[key] = forecast.backtest(db, level=level)
    result = _ACCURACY[key]
    chart = None
    if result.get("ok") and result.get("series"):
        best = result["table"][0]
        chart = charts.backtest_chart(result["series"], best["key"], best["name"])
    return render(request, "wholesale/accuracy.html", {"result": result, "level": level, "ai_after": forecast.MIN_WEEKS, "chart": chart})


# ---------------------------------------------------------------- settings

@staff_required
def settings_view(request):
    return render(request, "wholesale/settings.html", {
        "can_demo": is_empty(), "owner_username": request.user.username,
        "portal_logins": Retailer.objects.filter(active=True, user__isnull=False, user__is_active=True).count()})


@staff_required
@require_POST
def settings_shop(request):
    gstin = request.POST.get("gstin", "").strip().upper()
    if gstin and (len(gstin) != 15 or not gstin.isalnum()):
        messages.error(request, "A GSTIN has 15 letters and digits. Check it, or leave it empty.")
        return redirect("settings")
    values = {}
    for key, default in DEFAULT_SETTINGS.items():
        value = request.POST.get(key, "").strip()
        if key == "gstin":
            value = gstin
        if key in ("shop_name", "invoice_prefix") and not value:
            value = default
        values[key] = value
    save_settings(values)
    messages.success(request, "Business details saved. They now appear on your invoices.")
    return redirect("settings")


@staff_required
@require_POST
def settings_password(request):
    new, again = request.POST.get("new", ""), request.POST.get("again", "")
    if not request.user.check_password(request.POST.get("current", "")):
        messages.error(request, "The current password isn't right.")
    elif len(new) < 6:
        messages.error(request, "Use at least 6 characters for the new password.")
    elif new != again:
        messages.error(request, "The two new passwords don't match.")
    else:
        request.user.set_password(new)
        request.user.save()
        update_session_auth_hash(request, request.user)
        messages.success(request, "Password changed.")
    return redirect("settings")


@staff_required
@require_POST
def settings_demo(request):
    try:
        meds, rets, invs = load_demo()
    except ValueError as err:
        messages.error(request, str(err))
        return redirect("settings")
    messages.success(request, f"Loaded {meds} medicines, {rets} retailers and {invs} invoices with two years of history. "
                              "Open Forecast to see next week's plan, or Sales for the graphs.")
    return redirect("forecast_view")


@staff_required
@require_POST
def settings_import(request):
    """Add many medicines or retailers at once from a CSV file instead of typing them one by one."""
    kind, upload = request.POST.get("kind"), request.FILES.get("file")
    if upload is None or kind not in ("medicines", "retailers"):
        messages.error(request, "Choose what you are importing and pick a CSV file.")
        return redirect("settings")
    try:
        text = upload.read().decode("utf-8-sig")
        added, skipped, problems = (import_medicines if kind == "medicines" else import_retailers)(text)
    except (UnicodeDecodeError, csv.Error, KeyError) as err:
        messages.error(request, f"That file couldn't be read as a {kind} CSV ({err}). Compare it with the sample files in wholesale/data.")
        return redirect("settings")
    messages.success(request, f"Imported {added} {kind}. {skipped} already existed and were skipped.")
    for p in problems[:5]:
        messages.error(request, p)
    return redirect("settings")


@staff_required
def settings_backup(request):
    from django.conf import settings as dj
    path = dj.DATABASES["default"]["NAME"]
    return FileResponse(open(path, "rb"), as_attachment=True, filename=f"situs-pharma-backup-{date.today().isoformat()}.sqlite3")
