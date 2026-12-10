"""The retailer portal: a separate login where pharmacies and medical stores browse the catalogue and order online.

A retailer only ever sees their own orders, invoices and account. Orders land in the distributor's Orders page,
where they are turned into GST invoices (or declined)."""
import json
from datetime import date

from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from .decorators import retailer_required
from .ledger import ageing
from .models import Invoice, Medicine, Order, OrderItem
from .services import InvoiceError, estimate_order
from .templatetags.pharma import format_inr, stock_state
from .views import invoice_context, safe_next

BASE = "wholesale/portal/base.html"


def portal_login(request):
    user = request.user
    if user.is_authenticated and getattr(user, "retailer", None) is not None:
        return redirect("portal_home")
    error = ""
    if request.method == "POST":
        user = authenticate(request, username=request.POST.get("username", "").strip().lower(), password=request.POST.get("password", ""))
        retailer = getattr(user, "retailer", None) if user else None
        if retailer is not None and retailer.active and not user.is_staff:
            login(request, user)
            return redirect(safe_next(request, request.GET.get("next"), reverse("portal_home")))
        error = "That username and password don't match, or online ordering isn't switched on for your shop. Call us if you need a login."
    return render(request, "wholesale/portal/login.html", {"error": error})


@require_POST
def portal_logout(request):
    logout(request)
    return redirect("portal_login")


def _account(retailer):
    info = ageing(retailer.id).get(retailer.id, {})
    owed = max(info.get("outstanding", 0.0), 0.0)
    return info, owed, max(0.0, retailer.credit_limit - owed)


def _availability(m):
    if m.stock <= 0:
        return "out", "Out of stock"
    if m.stock <= m.reorder_level:
        return "low", f"Only {m.stock} left"
    return "ok", "In stock"


@retailer_required
def portal_home(request):
    r = request.retailer
    q = request.GET.get("q", "").strip()
    cat = request.GET.get("category", "")
    qs = Medicine.objects.filter(active=True)
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(generic__icontains=q) | Q(supplier__icontains=q))
    if cat:
        qs = qs.filter(category=cat)
    meds = []
    for m in qs.order_by("category", "name"):
        state = stock_state(m)
        if state == "expired":
            continue
        m.avail_cls, m.avail = _availability(m)
        meds.append(m)
    cats = list(Medicine.objects.filter(active=True).exclude(category="").order_by("category").values_list("category", flat=True).distinct())
    info, owed, available = _account(r)
    last = r.orders.exclude(status=Order.CANCELLED).first()
    again = {str(i.medicine_id): i.qty for i in last.items.all()} if last else {}
    return render(request, "wholesale/portal/catalogue.html", {
        "r": r, "meds": meds, "q": q, "category": cat, "cats": cats, "owed": owed, "available": available, "again": again,
        "again_json": json.dumps(again), "data": {"ptr": {m.id: m.ptr for m in meds}, "gst": {m.id: m.gst_rate for m in meds}}})


def _wanted_from_post(post):
    wanted = {}
    for key, value in post.items():
        if key.startswith("qty_") and value.strip().isdigit() and int(value) > 0:
            mid = key[4:]
            if mid.isdigit():
                wanted[int(mid)] = {"qty": int(value), "disc": 0.0}
    return wanted


def _check_credit(retailer, terms, total):
    if terms != "Credit":
        return None
    if retailer.credit_limit <= 0:
        return "Credit isn't set up for your shop yet, so please choose to pay now, or call us."
    info, owed, available = _account(retailer)
    if total > available + 0.005:
        return (f"This order ({format_inr(total, 0)}) is above the credit you have available ({format_inr(available, 0)}). "
                "Pay some of what you owe, reduce the order, or choose to pay now.")
    return None


@retailer_required
@require_POST
def portal_review(request):
    r = request.retailer
    wanted = _wanted_from_post(request.POST)
    if not wanted:
        messages.error(request, "Enter a quantity for at least one product.")
        return redirect("portal_home")
    try:
        totals, lines = estimate_order(r, wanted)
    except InvoiceError as err:
        messages.error(request, str(err))
        return redirect("portal_home")
    info, owed, available = _account(r)
    rows = [{"m": ln["m"], "qty": ln["qty"], "free": ln["free"], "rate": ln["rate"],
             "amount": round(ln["qty"] * ln["rate"] * (1 + ln["gst_rate"] / 100.0), 2)} for ln in lines]
    items = [{"id": ln["m"].id, "qty": ln["qty"]} for ln in lines]
    return render(request, "wholesale/portal/review.html", {
        "r": r, "rows": rows, "totals": totals, "items_json": json.dumps(items), "available": available, "owed": owed,
        "can_credit": r.credit_limit > 0, "credit_ok": totals["total"] <= available + 0.005})


@retailer_required
@require_POST
def portal_place(request):
    r = request.retailer
    try:
        items = json.loads(request.POST.get("items") or "[]")
        wanted = {int(i["id"]): {"qty": int(i["qty"]), "disc": 0.0} for i in items if int(i["qty"]) > 0}
    except (ValueError, KeyError, TypeError):
        wanted = {}
    terms = "Credit" if request.POST.get("terms") == "Credit" else "Cash"
    if not wanted:
        messages.error(request, "Your order was empty.")
        return redirect("portal_home")
    try:
        totals, lines = estimate_order(r, wanted)
        problem = _check_credit(r, terms, totals["total"])
        if problem:
            raise InvoiceError(problem)
    except InvoiceError as err:
        messages.error(request, str(err))
        return redirect("portal_home")
    with transaction.atomic():
        order = Order.objects.create(retailer=r, terms=terms, note=request.POST.get("note", "").strip()[:200])
        for ln in lines:
            OrderItem.objects.create(order=order, medicine=ln["m"], qty=ln["qty"])
    messages.success(request, f"Order #{order.pk} sent. We will confirm it and send your invoice, usually within the working day.")
    return redirect("portal_order", order_id=order.pk)


@retailer_required
def portal_orders(request):
    rows = request.retailer.orders.select_related("invoice").prefetch_related("items")
    return render(request, "wholesale/portal/orders.html", {"r": request.retailer, "orders": rows[:100]})


@retailer_required
def portal_order(request, order_id):
    order = get_object_or_404(Order.objects.select_related("invoice"), pk=order_id, retailer=request.retailer)
    return render(request, "wholesale/portal/order.html", {"r": request.retailer, "order": order, "items": order.items.select_related("medicine")})


@retailer_required
@require_POST
def portal_order_cancel(request, order_id):
    order = get_object_or_404(Order, pk=order_id, retailer=request.retailer)
    if order.status == Order.PLACED:
        order.status = Order.CANCELLED
        order.save(update_fields=["status"])
        messages.success(request, f"Order #{order.pk} cancelled.")
    else:
        messages.error(request, "We have already dealt with that order, so it can't be cancelled here. Please call us.")
    return redirect("portal_order", order_id=order.pk)


@retailer_required
def portal_invoices(request):
    rows = request.retailer.invoices.order_by("-id")[:100]
    return render(request, "wholesale/portal/invoices.html", {"r": request.retailer, "invoices": rows})


@retailer_required
def portal_invoice(request, invoice_id):
    inv = get_object_or_404(Invoice.objects.select_related("retailer"), pk=invoice_id, retailer=request.retailer)
    ctx = invoice_context(inv)
    ctx.update(just_saved=False, is_staff=False, base_template=BASE)
    return render(request, "wholesale/invoice.html", ctx)


@retailer_required
def portal_account(request):
    r = request.retailer
    info, owed, available = _account(r)
    return render(request, "wholesale/portal/account.html", {
        "r": r, "info": info, "owed": owed, "available": available,
        "payments": r.payments.filter(voided=False).order_by("-paid_on", "-id")[:15]})
