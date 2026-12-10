"""Bulk-add medicines and retailers from CSV text, so nobody has to type them in one by one.

The columns are described by the sample files in wholesale/data/. Only `name` is required; everything else
falls back to a sensible default. Rows whose name already exists are skipped.
"""
import csv
import io
import random
from datetime import date, timedelta

from .models import GST_RATES, RETAILER_KINDS, STATES, Medicine, Retailer, StockLog
from .services import now_local


def _num(row, key, kind=float, default=0):
    raw = (row.get(key) or "").strip()
    if raw == "":
        return default
    return kind(float(raw)) if kind is int else kind(raw)


def import_medicines(text, rng=None):
    """Returns (added, skipped, problems)."""
    rng = rng or random.Random()
    reader = csv.DictReader(io.StringIO(text))
    if "name" not in (reader.fieldnames or []):
        raise KeyError("a 'name' column is required")
    existing = {n.lower() for n in Medicine.objects.values_list("name", flat=True)}
    added, skipped, problems = 0, 0, []
    now = now_local()
    for n, row in enumerate(reader, start=2):
        name = (row.get("name") or "").strip()
        if not name:
            continue
        if name.lower() in existing:
            skipped += 1
            continue
        try:
            pack = max(1, _num(row, "pack_size", int, 1))
            mrp = _num(row, "mrp")
            ptr = _num(row, "ptr") or round(mrp * 0.76, 2)
            cost = _num(row, "cost") or round(ptr * 0.91, 2)
            gst = _num(row, "gst_rate", float, 5.0)
            weekly = _num(row, "weekly_demand")
            stock = _num(row, "stock", int, -1)
            if stock < 0:
                stock = pack * round(weekly * _num(row, "stock_weeks", float, 0) / pack) if weekly else 0
            shelf = _num(row, "shelf_days", int, 0)
            expiry = (now.date() + timedelta(days=shelf)) if shelf else (date.fromisoformat(row["expiry"]) if (row.get("expiry") or "").strip() else None)
            med = Medicine.objects.create(
                name=name, generic=(row.get("generic") or "").strip(), category=(row.get("category") or "").strip(),
                supplier=(row.get("supplier") or "").strip(), hsn=(row.get("hsn") or "3004").strip() or "3004",
                gst_rate=gst if gst in GST_RATES else 5, pack_size=pack, mrp=mrp, ptr=ptr, cost=cost,
                scheme_buy=_num(row, "scheme_buy", int), scheme_free=_num(row, "scheme_free", int), stock=stock,
                reorder_level=_num(row, "reorder_level", int) or int(weekly * 0.5), batch=(row.get("batch") or f"B{rng.randint(1000, 9999)}").strip(),
                expiry=expiry, created_at=now)
        except (ValueError, TypeError) as err:
            problems.append(f"Row {n} ({name}): {err}")
            continue
        if med.stock:
            StockLog.objects.create(medicine=med, change=med.stock, reason="opening", note="Imported", created_at=now)
        existing.add(name.lower())
        added += 1
    return added, skipped, problems


def import_retailers(text):
    """Returns (added, skipped, problems)."""
    reader = csv.DictReader(io.StringIO(text))
    if "name" not in (reader.fieldnames or []):
        raise KeyError("a 'name' column is required")
    existing = {n.lower() for n in Retailer.objects.values_list("name", flat=True)}
    added, skipped, problems = 0, 0, []
    now = now_local()
    for n, row in enumerate(reader, start=2):
        name = (row.get("name") or "").strip()
        if not name:
            continue
        if name.lower() in existing:
            skipped += 1
            continue
        try:
            kind = (row.get("kind") or "Pharmacy").strip()
            state = (row.get("state") or "").strip()
            Retailer.objects.create(
                name=name, kind=kind if kind in RETAILER_KINDS else "Pharmacy", contact=(row.get("contact") or "").strip(),
                phone=(row.get("phone") or "").strip(), email=(row.get("email") or "").strip(),
                address=(row.get("address") or "").strip(), city=(row.get("city") or "").strip(),
                state=state if state in STATES else "", gstin=(row.get("gstin") or "").strip().upper(),
                drug_licence=(row.get("drug_licence") or "").strip(), credit_limit=_num(row, "credit_limit"),
                credit_days=_num(row, "credit_days", int), opening_balance=_num(row, "opening_balance"), created_at=now)
        except (ValueError, TypeError) as err:
            problems.append(f"Row {n} ({name}): {err}")
            continue
        existing.add(name.lower())
        added += 1
    return added, skipped, problems
