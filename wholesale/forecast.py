"""Demand forecast for next week.

We sell to pharmacies in bulk, so demand arrives as a few large, uneven orders. That makes it hard
to forecast one medicine at a time. The method used here is a hybrid:

  1. a seasonal exponential-smoothing forecast gives every medicine a sensible starting point;
  2. gradient boosted trees (scikit-learn's HistGradientBoostingRegressor), trained on all medicines
     at once, learn how far real demand tends to drift from that starting point. Inputs are recent
     weekly sales, how many different retailers bought lately, the same week last year, a season
     table for the Indian year (monsoon fevers, winter colds, summer ORS and so on), time of year and
     the medicine's group;
  3. the safety margin is read from the forecast's own recent misses: the plan covers demand in
     65 / 80 / 90 of every 100 weeks, depending on the cushion you choose.

The model needs to have seen each season at least once, so it switches on after a year of invoices.
Before that, or if scikit-learn isn't installed, the page uses the seasonal smoothing estimate and says so.

backtest() replays the last few weeks and compares the model with simpler methods on your own
invoices, so you can see whether it deserves your trust.
"""
import math
import threading
from datetime import date, datetime, timedelta
from functools import lru_cache

try:
    import numpy as np
    from sklearn.ensemble import HistGradientBoostingRegressor
    ML_READY = True
except Exception:  # scikit-learn or numpy not installed
    np = None
    HistGradientBoostingRegressor = None
    ML_READY = False
try:
    from threadpoolctl import threadpool_limits
except Exception:
    threadpool_limits = None

LEVELS = {"lean": 0.65, "normal": 0.80, "safe": 0.90}
Z_FOR = {0.65: 0.39, 0.80: 0.84, 0.90: 1.28}   # normal-curve cushion, used only when a product has very little history
MIN_WEEKS = 52          # weeks of invoices before the AI model switches on (it has to see every season once)
MIN_SKU_WEEKS = 8       # weeks of history one medicine needs before it gets an AI forecast
MIN_ROWS = 120          # training examples needed
BACKTEST_MIN_WEEKS = 36  # the accuracy check needs at least this many weeks of invoices

# ------------------------------------------------------------------ season table
# Month-by-month demand multipliers (January to December) for groups of medicines.
# These are general assumptions about India, not measurements from your business. Edit them if
# your region behaves differently. The model uses them as a hint and learns from your invoices
# how much to trust them.
SEASON_CURVES = {
    "flat":    [1.00, 1.00, 1.00, 1.00, 1.00, 1.00, 1.00, 1.00, 1.00, 1.00, 1.00, 1.00],
    "cold":    [1.25, 1.10, 0.95, 0.85, 0.80, 0.90, 1.05, 1.05, 1.00, 1.00, 1.10, 1.25],
    "fever":   [0.95, 0.90, 0.90, 0.95, 0.95, 1.00, 1.15, 1.20, 1.15, 1.05, 0.95, 0.95],
    "infect":  [1.00, 0.95, 0.95, 1.00, 1.00, 1.05, 1.12, 1.15, 1.10, 1.00, 0.95, 1.00],
    "stomach": [0.90, 0.90, 1.00, 1.10, 1.15, 1.10, 1.10, 1.10, 1.00, 0.95, 0.90, 0.90],
    "hydrate": [0.70, 0.75, 1.00, 1.40, 1.60, 1.30, 0.90, 0.85, 0.90, 0.90, 0.75, 0.70],
    "vitamin": [1.10, 1.00, 0.95, 0.90, 0.90, 0.95, 1.00, 1.00, 1.00, 1.00, 1.05, 1.10],
}
CURVE_LABELS = {
    "cold": "Cold, cough and allergy", "fever": "Fever and pain", "infect": "Antibiotics",
    "stomach": "Stomach", "hydrate": "Hydration and ORS", "vitamin": "Vitamins",
}
CURVE_ORDER = list(SEASON_CURVES)
# the first word found in a category name decides which curve it uses
CATEGORY_WORDS = [
    ("hydrat", "hydrate"), ("electrolyte", "hydrate"),
    ("cough", "cold"), ("cold", "cold"), ("allerg", "cold"), ("flu", "cold"), ("respir", "cold"), ("asthma", "cold"),
    ("fever", "fever"), ("pain", "fever"), ("analges", "fever"),
    ("antibio", "infect"), ("infect", "infect"),
    ("stomach", "stomach"), ("gastr", "stomach"), ("antacid", "stomach"), ("digest", "stomach"),
    ("vitamin", "vitamin"), ("supplement", "vitamin"),
]
for _name, _curve in SEASON_CURVES.items():          # scale every curve to an average of 1
    _mean_value = sum(_curve) / 12
    SEASON_CURVES[_name] = [v / _mean_value for v in _curve]


def curve_name(category):
    text = (category or "").lower()
    for word, curve in CATEGORY_WORDS:
        if word in text:
            return curve
    return "flat"


@lru_cache(maxsize=None)
def _season_value(curve, ordinal):
    d = date.fromordinal(ordinal)
    pos = (d.month - 1) + (d.day - 1) / 30.0 - 0.5          # month centres sit at 0.5, 1.5, ...
    i0 = math.floor(pos)
    frac = pos - i0
    c = SEASON_CURVES[curve]
    return c[i0 % 12] * (1 - frac) + c[(i0 + 1) % 12] * frac


def season_index(category, d):
    return _season_value(curve_name(category), d.toordinal())


def season_name(d):
    if d.month in (12, 1, 2):
        return "winter"
    if d.month in (3, 4, 5):
        return "summer"
    if d.month in (6, 7, 8, 9):
        return "monsoon"
    return "post-monsoon"


# ------------------------------------------------------------------ history

def monday_of(d):
    return d - timedelta(days=d.weekday())


def _mean(xs):
    return sum(xs) / len(xs) if xs else 0.0


def _pstdev(xs):
    if len(xs) < 2:
        return 0.0
    m = _mean(xs)
    return math.sqrt(sum((v - m) ** 2 for v in xs) / len(xs))


class History:
    """Weekly units shipped per medicine. Index 0 is the first week with an invoice."""

    def __init__(self, today):
        self.today = today
        self.first_week = None
        self.W = 0
        self.y, self.buyers, self.start = {}, {}, {}
        self.category, self.cat_code = {}, {}

    def week_mid(self, idx):
        return self.first_week + timedelta(days=7 * idx + 3)


def load_history(db, today):
    this_monday = monday_of(today)
    hist = History(today)
    first = db.execute("SELECT MIN(date(created_at)) FROM invoices WHERE status = 'active'").fetchone()[0]
    meds = db.execute("SELECT id, category, created_at FROM medicines WHERE active = 1").fetchall()
    cats = sorted({(m["category"] or "").lower() for m in meds})
    if first:
        hist.first_week = monday_of(date.fromisoformat(first))
        last_full = this_monday - timedelta(days=7)
        hist.W = (last_full - hist.first_week).days // 7 + 1 if hist.first_week <= last_full else 0
    else:
        hist.first_week = this_monday
    for m in meds:
        mid = m["id"]
        hist.y[mid] = [0.0] * hist.W
        hist.buyers[mid] = [0.0] * hist.W
        created = monday_of(date.fromisoformat(str(m["created_at"])[:10]))
        hist.start[mid] = max(0, (created - hist.first_week).days // 7)
        hist.category[mid] = m["category"] or ""
        hist.cat_code[mid] = cats.index((m["category"] or "").lower())
    if hist.W:
        rows = db.execute(
            """SELECT ii.medicine_id AS mid, date(i.created_at, 'weekday 0', '-6 days') AS wk,
                      SUM(ii.qty + ii.free_qty) AS units, COUNT(DISTINCT i.retailer_id) AS buyers
               FROM invoice_items ii JOIN invoices i ON i.id = ii.invoice_id
               WHERE i.status = 'active' AND date(i.created_at) < ?
               GROUP BY ii.medicine_id, wk""", (this_monday.isoformat(),)).fetchall()
        for r in rows:
            if r["mid"] not in hist.y:
                continue
            idx = (date.fromisoformat(r["wk"]) - hist.first_week).days // 7
            if 0 <= idx < hist.W:
                hist.y[r["mid"]][idx] = float(r["units"])
                hist.buyers[r["mid"]][idx] = float(r["buyers"])
    return hist


def sold_this_week(db, today):
    rows = db.execute(
        """SELECT ii.medicine_id AS mid, SUM(ii.qty + ii.free_qty) AS units
           FROM invoice_items ii JOIN invoices i ON i.id = ii.invoice_id
           WHERE i.status = 'active' AND date(i.created_at) >= ? GROUP BY ii.medicine_id""",
        (monday_of(today).isoformat(),)).fetchall()
    return {r["mid"]: r["units"] for r in rows}


# ------------------------------------------------------------------ simple methods and features

def _ses(series, alpha=0.3):
    level = series[0]
    for v in series[1:]:
        level = alpha * v + (1 - alpha) * level
    return level


def _season_ratio(h, mid, o, tw):
    """How much the season should move demand between the last 4 weeks and week `tw`."""
    cat = h.category[mid]
    recent = _mean([season_index(cat, h.week_mid(o - k)) for k in range(4)])
    return season_index(cat, h.week_mid(tw)) / recent


def _simple(h, mid, o, tw):
    """Seasonal exponential smoothing: the starting point every forecast builds on."""
    s = h.y[mid][h.start[mid]:o + 1]
    return _ses(s) * _season_ratio(h, mid, o, tw) if s else 0.0


def _quantile(xs, q):
    xs = sorted(xs)
    if not xs:
        return 0.0
    pos = q * (len(xs) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] * (1 - (pos - lo)) + xs[hi] * (pos - lo)


def _margin(h, mid, c, horizon, q, span=26):
    """Safety margin in units. Looks at how far the seasonal smoothing forecast missed in each of the last
    `span` weeks (using only what was known at the time) and takes the miss that was exceeded in only
    (1 - q) of those weeks. A medicine that has been jumpy gets a bigger margin automatically."""
    s, errs = h.start[mid], []
    for tw in range(max(s + 7 + horizon, c - span + 1), c + 1):
        o = tw - horizon
        errs.append(h.y[mid][tw] - _ses(h.y[mid][s:o + 1]) * _season_ratio(h, mid, o, tw))
    if len(errs) < 6:
        return Z_FOR.get(q, 0.84) * _pstdev(h.y[mid][s:c + 1][-12:])
    return max(0.0, _quantile(errs, q))


def _features(h, mid, o, tw):
    """Everything the model may use, known at the end of week `o`, to predict week `tw`.
    Returns (features, base). `base` is the seasonal smoothing forecast; the model learns how far
    reality tends to drift from it, so it can only add to a sensible starting point."""
    y, s, buy = h.y[mid], h.start[mid], h.buyers[mid]
    ratio = _season_ratio(h, mid, o, tw)
    base = _ses(y[s:o + 1]) * ratio
    lb = math.log1p(base)
    last8, last13 = y[max(s, o - 7):o + 1], y[max(s, o - 12):o + 1]
    m4, m8, m13 = _mean(y[max(s, o - 3):o + 1]), _mean(last8), _mean(last13)
    nan = float("nan")
    ly_i = tw - 52
    ly3 = _mean(y[ly_i - 1:ly_i + 2]) if ly_i - 1 >= s and ly_i + 1 <= o else None
    base_i = o - 52
    ly_base = _mean(y[base_i - 3:base_i + 1]) if base_i - 3 >= s else None
    when = h.week_mid(tw)
    angle = 2 * math.pi * when.timetuple().tm_yday / 365.25
    cat = h.category[mid]
    features = [
        math.log1p(y[o]) - lb, math.log1p(y[o - 1]) - lb, math.log1p(y[o - 2]) - lb,
        math.log1p(y[o - 3]) - lb, math.log1p(y[o - 7]) - lb,
        math.log1p(m4) - lb, math.log1p(m8) - lb, math.log1p(m13) - lb,
        math.log1p(m13),                                         # size of the medicine, which sets how noisy it is
        _pstdev(last8) / (m8 + 1.0),
        sum(1 for v in last8 if v == 0) / len(last8),
        _mean(buy[max(s, o - 3):o + 1]),
        (math.log1p(ly3) - lb) if ly3 is not None else nan,
        (math.log1p(ly3) - math.log1p(ly_base)) if (ly3 is not None and ly_base is not None) else nan,
        math.log(ratio),
        math.sin(angle), math.cos(angle), float(when.month),
        float(CURVE_ORDER.index(curve_name(cat))), float(h.cat_code[mid]),
        float(min(o - s, 156)),
    ]
    return features, base


# ------------------------------------------------------------------ the model

def _row_table(h, horizon):
    """One row per (medicine, target week): (week, medicine, features, base, target)."""
    rows = []
    for mid in h.y:
        s = h.start[mid]
        for tw in range(s + 7 + horizon, h.W):
            f, base = _features(h, mid, tw - horizon, tw)
            rows.append((tw, mid, f, base, math.log1p(h.y[mid][tw]) - math.log1p(base)))
    return rows


def _select(rows, cutoff):
    """Training examples whose outcome was already known at the end of week `cutoff`."""
    sel = [r for r in rows if r[0] <= cutoff]
    X = [r[2] for r in sel]
    y = [r[4] for r in sel]
    w = [max(0.15, 0.5 ** ((cutoff - r[0]) / 39.0)) for r in sel]      # newer weeks count more
    return X, y, w


class _Fitted:
    """A fitted model plus the columns it was trained on. Columns that carry no information
    (for example "same week last year" when there is under a year of history) are left out."""

    def __init__(self, model, keep):
        self.model, self.keep = model, keep

    def predict(self, X):
        return self.model.predict(X[:, self.keep])


def _fit(X, y, w):
    Xa, ya, wa = np.array(X, dtype=float), np.array(y, dtype=float), np.array(w, dtype=float)
    keep = [j for j in range(Xa.shape[1]) if len(np.unique(Xa[~np.isnan(Xa[:, j]), j])) >= 2]
    model = HistGradientBoostingRegressor(
        loss="absolute_error", learning_rate=0.05, max_iter=60, max_leaf_nodes=6,
        min_samples_leaf=max(25, len(y) // 40), l2_regularization=2.0,
        early_stopping=False, random_state=0)
    if threadpool_limits is not None:          # tiny data: one thread is faster than coordinating several
        with threadpool_limits(limits=1):
            model.fit(Xa[:, keep], ya, sample_weight=wa)
    else:
        model.fit(Xa[:, keep], ya, sample_weight=wa)
    return _Fitted(model, keep)


def _predict(model, feature_rows, bases):
    out = model.predict(np.array(feature_rows, dtype=float))
    return [max(0.0, math.expm1(p + math.log1p(b))) for p, b in zip(out, bases)]


_LOCK = threading.RLock()
_MODELS = {}
_ROWS = {}
_RESULTS = {}


def data_signature(db, today):
    """Changes only when a new week completes or old invoices change, so models are not retrained on every sale."""
    cut = monday_of(today).isoformat()
    inv = db.execute(
        "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(SUM(total), 0) FROM invoices "
        "WHERE status = 'active' AND date(created_at) < ?", (cut,)).fetchone()
    med = db.execute("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM medicines WHERE active = 1").fetchone()
    return (inv[0], inv[1], round(inv[2], 2), med[0], med[1], cut)


def _rows_for(db, h, horizon):
    key = (data_signature(db, h.today), horizon)
    with _LOCK:
        if key not in _ROWS:
            for old in [k for k in _ROWS if k[0] != key[0]]:
                del _ROWS[old]
            _ROWS[key] = _row_table(h, horizon)
        return _ROWS[key]


def _models_for(db, h, horizon):
    key = (data_signature(db, h.today), horizon)
    with _LOCK:
        if key not in _MODELS:
            for old in [k for k in _MODELS if k[0] != key[0]]:
                del _MODELS[old]
            X, y, w = _select(_rows_for(db, h, horizon), h.W - 1)
            _MODELS[key] = _fit(X, y, w) if len(y) >= MIN_ROWS else None
        return _MODELS[key]


# ------------------------------------------------------------------ the forecast page

def _ceil_to(x, step):
    step = max(int(step), 1)
    return int(math.ceil(x / step - 1e-9) * step)


def _describe(it):
    if it["method"] == "none":
        return "Nothing has been invoiced for this one yet, so the suggestion uses the minimum stock level you set."
    parts = []
    if it["recent_avg"] >= 1 or it["likely"] >= 1:
        diff = ""
        if it["recent_avg"] >= 1:
            pct = round((it["likely"] / it["recent_avg"] - 1) * 100)
            if abs(pct) >= 8:
                diff = f", {abs(pct)}% {'above' if pct > 0 else 'below'} its recent weekly average of {it['recent_avg']}"
            else:
                diff = f", in line with its recent weekly average of {it['recent_avg']}"
        parts.append(f"Likely demand next week is about {it['likely']} units{diff}.")
    else:
        parts.append("Very little demand expected next week.")
    if abs(it["season_pct"]) >= 5:
        parts.append(f"Season: {it['season_label'].lower()} usually {'rises' if it['season_pct'] > 0 else 'falls'} about "
                     f"{abs(it['season_pct'])}% at this time of year.")
    if it["last_year"] is not None and it["last_year"] >= 1:
        parts.append(f"Same week last year: {it['last_year']} units.")
    if it["start_stock"] <= 0:
        parts.append("It is expected to run out before Monday.")
    else:
        parts.append(f"About {it['start_stock']} should be left on Monday.")
    return " ".join(parts)


def build_forecast(db, level="normal", today=None, use_ai=True):
    today = today or date.today()
    level = level if level in LEVELS else "normal"
    q = LEVELS[level]
    live = db.execute("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM invoices").fetchone()
    shelf = db.execute("SELECT COALESCE(SUM(stock), 0), COUNT(*), COALESCE(SUM(cost + pack_size + reorder_level), 0) "
                       "FROM medicines WHERE active = 1").fetchone()
    cache_key = (data_signature(db, today), tuple(live), tuple(shelf), level, use_ai, today.isoformat())
    if cache_key in _RESULTS:
        return _RESULTS[cache_key]

    h = load_history(db, today)
    sold = sold_this_week(db, today)
    meds = db.execute("SELECT * FROM medicines WHERE active = 1").fetchall()
    this_monday = monday_of(today)
    next_monday = this_monday + timedelta(days=7)
    W = h.W

    engine, why, m1, m2 = "simple", "", None, None
    if not use_ai:
        why = "You switched the AI model off, so this is the seasonal average."
    elif not ML_READY:
        why = "scikit-learn isn't installed, so this is the simpler estimate. Run pip install -r requirements.txt to switch the AI model on."
    elif W < MIN_WEEKS:
        why = (f"There are only {W} full week{'s' if W != 1 else ''} of invoices so far. The AI model switches on after "
               f"{MIN_WEEKS} weeks, once it has seen every season, and until then this page uses a seasonal average.")
    else:
        m1 = _models_for(db, h, 1)
        m2 = _models_for(db, h, 2)
        if m1 is None or m2 is None:
            why = "There isn't enough sales history to train the model yet, so this is the simpler estimate."
        else:
            engine = "ai"

    o = W - 1                       # the last full week; "this week" is o + 1 and "next week" is o + 2
    ai_ids = [m["id"] for m in meds if W and o - h.start[m["id"]] >= MIN_SKU_WEEKS - 1]
    ai_out = {}
    if engine == "ai" and ai_ids:
        f1, b1 = zip(*[_features(h, mid, o, o + 1) for mid in ai_ids])
        f2, b2 = zip(*[_features(h, mid, o, o + 2) for mid in ai_ids])
        p1, p2 = _predict(m1, f1, b1), _predict(m2, f2, b2)
        for i, mid in enumerate(ai_ids):
            ai_out[mid] = (p1[i], p2[i], p2[i] + _margin(h, mid, o, 2, q))

    items = []
    for m in meds:
        mid, pack, stock = m["id"], max(m["pack_size"], 1), m["stock"]
        has_hist = W > 0 and o - h.start[mid] >= 0
        series = h.y[mid][h.start[mid]:] if W else []
        so_far = sold.get(mid, 0)
        if mid in ai_out:
            method = "ai"
            this_week, likely, plan = ai_out[mid]
        elif has_hist and sum(series) > 0:
            method = "simple"
            this_week = _simple(h, mid, o, o + 1)
            likely = _simple(h, mid, o, o + 2)
            plan = likely + _margin(h, mid, o, 2, q)
        else:
            method = "none"
            this_week = likely = plan = 0.0

        left = max(0.0, this_week - so_far)          # what we still expect to ship before Monday
        start_stock = stock - left
        if method == "none":
            order = _ceil_to(max(0, m["reorder_level"] * 2 - stock), pack) if (m["reorder_level"] and stock <= m["reorder_level"]) else 0
            status = "soon" if order else "nodata"
        else:
            need = plan - max(start_stock, 0)
            order = _ceil_to(need, pack) if need > 0.5 else 0
            if order and start_stock <= 0.25 * likely:
                status = "now"
            elif order:
                status = "soon"
            elif plan > 0 and start_stock >= 3 * plan:
                status = "plenty"
            else:
                status = "ok"

        cat = m["category"]
        season_pct = 0
        if has_hist and curve_name(cat) != "flat":
            season_pct = round((_season_ratio(h, mid, o, o + 2) - 1) * 100)
        last_year = None
        if has_hist and o + 2 - 52 >= h.start[mid]:
            last_year = int(round(h.y[mid][o + 2 - 52]))
        recent = h.y[mid][max(h.start[mid], o - 3):o + 1] if has_hist else []
        item = {
            "id": mid, "name": m["name"], "generic": m["generic"], "category": cat, "supplier": m["supplier"],
            "pack_size": pack, "cost": m["cost"], "stock": stock, "method": method, "status": status,
            "sold_so_far": int(so_far), "this_week_left": int(round(left)),
            "start_stock": int(round(start_stock)), "likely": int(round(likely)), "plan_for": int(round(plan)),
            "order_qty": order, "season_pct": season_pct, "season_label": CURVE_LABELS.get(curve_name(cat), ""),
            "last_year": last_year, "recent_avg": int(round(_mean(recent))),
            "weekly": [int(v) for v in series[-8:]] if series else [], "history_weeks": len(series),
        }
        item["reason"] = _describe(item)
        items.append(item)

    rank = {"now": 0, "soon": 1, "ok": 2, "plenty": 3, "nodata": 4}
    items.sort(key=lambda i: (rank[i["status"]], (i["start_stock"] / i["likely"]) if i["likely"] else 99, i["name"].lower()))
    to_order = [i for i in items if i["order_qty"] > 0]

    outlook = {}
    for i in items:
        c = curve_name(i["category"])
        if c != "flat" and i["method"] != "none":
            outlook.setdefault(c, i["season_pct"])
    result = {
        "engine": engine, "why": why, "level": level, "quantile": q, "weeks_of_history": W,
        "this_monday": this_monday, "next_monday": next_monday, "next_sunday": next_monday + timedelta(days=6),
        "season": season_name(next_monday + timedelta(days=3)),
        "outlook": [(CURVE_LABELS[c], pct) for c, pct in outlook.items() if abs(pct) >= 5],
        "items": items, "order_count": len(to_order),
        "order_cost": sum(i["order_qty"] * i["cost"] for i in to_order),
        "urgent_count": sum(1 for i in items if i["status"] == "now"),
        "ai_count": sum(1 for i in items if i["method"] == "ai"),
    }
    with _LOCK:
        _RESULTS.clear()
        _RESULTS[cache_key] = result
    return result


# ------------------------------------------------------------------ accuracy check

METHOD_NOTES = {
    "last": ("Same as last week", "Next week will match last week."),
    "ma4": ("4-week average", "Average of the last four weeks."),
    "ses": ("Exponential smoothing", "A running average that favours recent weeks."),
    "ses_season": ("Smoothing with season", "Exponential smoothing multiplied by the seasonal table."),
    "ly": ("Same week last year", "Repeat what happened this time last year."),
    "gbm": ("Gradient boosting (AI)", "The model used on the Forecast page."),
}


def backtest(db, level="normal", weeks=8, horizon=2, today=None):
    """Replay the last `weeks` weeks: forecast each one `horizon` weeks ahead using only
    what was known then, and compare every method with what really shipped."""
    today = today or date.today()
    h = load_history(db, today)
    q = LEVELS.get(level, 0.8)
    if not ML_READY:
        return {"ok": False, "why": "scikit-learn isn't installed. Run pip install -r requirements.txt first."}
    if h.W < BACKTEST_MIN_WEEKS:
        return {"ok": False, "why": f"The check needs about {BACKTEST_MIN_WEEKS} weeks of invoices and you have {h.W}."}

    err = {k: 0.0 for k in METHOD_NOTES}
    bias = {k: 0.0 for k in METHOD_NOTES}
    actual_total, points, covered, short, extra = 0.0, 0, 0, 0.0, 0.0
    by_week = {}      # per held-out week: what really shipped and what each method said, summed over all products
    rows = _row_table(h, horizon)
    for t in range(h.W - weeks, h.W):
        c = t - horizon
        X, y, w = _select(rows, c)
        if len(y) < MIN_ROWS:
            continue
        model = _fit(X, y, w)
        today_rows = [r for r in rows if r[0] == t]
        feats, bases = [r[2] for r in today_rows], [r[3] for r in today_rows]
        gbm = _predict(model, feats, bases)
        for i, r in enumerate(today_rows):
            mid = r[1]
            ys, s = h.y[mid], h.start[mid]
            actual = ys[t]
            m4 = _mean(ys[max(s, c - 3):c + 1])
            ses = _ses(ys[s:c + 1])
            preds = {
                "last": ys[c], "ma4": m4, "ses": ses, "ses_season": r[3],
                "ly": ys[t - 52] if t - 52 >= s else m4, "gbm": gbm[i],
            }
            wk = by_week.setdefault(t, {"actual": 0.0, "preds": {k: 0.0 for k in METHOD_NOTES}})
            wk["actual"] += actual
            for k, p in preds.items():
                err[k] += abs(p - actual)
                bias[k] += p - actual
                wk["preds"][k] += p
            actual_total += actual
            points += 1
            plan = gbm[i] + _margin(h, mid, c, horizon, q)
            covered += actual <= plan + 1e-9
            short += max(0.0, actual - plan)
            extra += max(0.0, plan - actual)
    if not points or actual_total <= 0:
        return {"ok": False, "why": "Not enough sales in the last few weeks to measure."}
    table = [{"key": k, "name": METHOD_NOTES[k][0], "note": METHOD_NOTES[k][1],
              "wape": err[k] / actual_total * 100, "bias": bias[k] / actual_total * 100} for k in METHOD_NOTES]
    table.sort(key=lambda r: r["wape"])
    return {
        "ok": True, "weeks": weeks, "horizon": horizon, "points": points, "level": level, "quantile": q,
        "table": table, "best": table[0]["key"], "history_weeks": h.W,
        "coverage": covered / points * 100, "short_pct": short / actual_total * 100, "extra_pct": extra / actual_total * 100,
        "series": [{"week": h.first_week + timedelta(days=7 * t), "actual": v["actual"], "preds": v["preds"]}
                   for t, v in sorted(by_week.items())],
    }


# ------------------------------------------------------------------ data for the charts

def demand_chart_data(db, level="normal", use_ai=True, weeks=26, today=None):
    """All products added together: units shipped each of the last `weeks` full weeks, the same weeks a year
    earlier, and what next week is expected to need (the plan's total, with and without the cushion)."""
    today = today or date.today()
    h = load_history(db, today)
    plan = build_forecast(db, level=level, today=today, use_ai=use_ai)
    total = [sum(series[w] for series in h.y.values()) for w in range(h.W)]
    start = max(0, h.W - weeks)
    idx = list(range(start, h.W))
    return {
        "dates": [h.first_week + timedelta(days=7 * w) for w in idx],
        "actual": [total[w] for w in idx],
        "last_year": [total[w - 52] if w - 52 >= 0 else None for w in idx],
        "this_monday": plan["this_monday"], "next_monday": plan["next_monday"],
        "expected": float(sum(i["likely"] for i in plan["items"])),
        "with_cushion": float(sum(i["plan_for"] for i in plan["items"])),
        "engine": plan["engine"], "weeks": h.W,
    }


def product_chart_data(db, med_id, level="normal", use_ai=True, weeks=52, today=None):
    """One product: weekly units for the last `weeks`, the same weeks last year, next week's expected demand and
    the plan with its cushion, and the month-by-month season curve the model was given for this product's group."""
    today = today or date.today()
    h = load_history(db, today)
    plan = build_forecast(db, level=level, today=today, use_ai=use_ai)
    item = next((i for i in plan["items"] if i["id"] == med_id), None)
    if item is None or med_id not in h.y:
        return None
    s = h.start[med_id]
    first = max(s, h.W - weeks)
    idx = list(range(first, h.W))
    curve = curve_name(item["category"])
    return {
        "item": item, "plan": plan,
        "dates": [h.first_week + timedelta(days=7 * w) for w in idx],
        "actual": [h.y[med_id][w] for w in idx],
        "last_year": [h.y[med_id][w - 52] if w - 52 >= s else None for w in idx],
        "buyers": [h.buyers[med_id][w] for w in idx],
        "next_monday": plan["next_monday"],
        "curve_name": curve, "curve_label": CURVE_LABELS.get(curve, "No seasonal pattern"),
        "curve": SEASON_CURVES.get(curve),
        "this_month": today.month, "next_month": plan["next_monday"].month,
    }
