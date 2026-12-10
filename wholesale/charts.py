"""Charts drawn as plain SVG on the server. There is no chart library to install and nothing is loaded from the internet.

Every function returns a dict that templates/wholesale/_chart.html turns into an <svg>.
Positions are worked out here; the template only draws them.
"""
import math

W, H = 680, 260
PAD_L, PAD_R, PAD_T, PAD_B = 76, 16, 16, 40


def _nice_max(value):
    """Round a maximum up to a tidy number for the top of the y axis."""
    if value <= 0:
        return 1.0
    exp = 10 ** math.floor(math.log10(value))
    for step in (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        if value <= step * exp:
            return step * exp
    return 10 * exp


def short_number(v, money=False):
    """12,34,567 -> 12.3 lakh, in the units people say them in India."""
    a = abs(v)
    prefix = "₹" if money else ""
    if a >= 1e7:
        return f"{prefix}{v / 1e7:.1f} cr"
    if a >= 1e5:
        return f"{prefix}{v / 1e5:.0f} lakh" if money else f"{v / 1e3:.0f}k"
    if a >= 1e4 and not money:
        return f"{v / 1e3:.1f}k"
    if a >= 1e3:
        return f"{prefix}{v / 1e3:.0f}k" if money else f"{v:,.0f}"
    return f"{prefix}{v:,.0f}"


class Chart:
    def __init__(self, labels, ymax, money=False, title="", width=W, height=H, label_every=1, pad_l=PAD_L, ylabel=None):
        self.n = len(labels)
        self.labels, self.money, self.title = labels, money, title
        self.w, self.h = width, height
        self.pad_l = pad_l
        self.ymax = _nice_max(ymax)
        self.pw = width - pad_l - PAD_R
        self.ph = height - PAD_T - PAD_B
        self.label_every = max(1, label_every)
        self.ylabel = ylabel or (lambda v: short_number(v, money))
        self.bars, self.lines, self.areas, self.marks, self.legend, self.texts = [], [], [], [], [], []

    # coordinates ---------------------------------------------------------
    def x(self, i):
        return round(self.pad_l + (i + 0.5) * self.pw / max(self.n, 1), 1)

    def y(self, v):
        return round(PAD_T + self.ph - (v / self.ymax) * self.ph, 1)

    # shapes --------------------------------------------------------------
    def add_bars(self, values, cls, title_fmt, gap=0.25, offset=0):
        slot = self.pw / max(self.n, 1)
        bw = max(2.0, slot * (1 - gap))
        for i, v in enumerate(values):
            if v is None:
                continue
            top = self.y(v)
            self.bars.append({"x": round(self.pad_l + i * slot + (slot - bw) / 2 + offset, 1), "y": top,
                              "w": round(bw, 1), "h": round(PAD_T + self.ph - top, 1), "cls": cls,
                              "title": title_fmt(i, v)})

    def add_line(self, values, cls, name, title_fmt=None, dots=True, dash=False):
        pts, dot = [], []
        segments, current = [], []
        for i, v in enumerate(values):
            if v is None:
                if current:
                    segments.append(current)
                    current = []
                continue
            current.append((self.x(i), self.y(v)))
            if dots:
                dot.append({"x": self.x(i), "y": self.y(v), "title": title_fmt(i, v) if title_fmt else ""})
        if current:
            segments.append(current)
        self.lines.append({"paths": [" ".join(f"{x},{y}" for x, y in seg) for seg in segments], "cls": cls, "dash": dash,
                           "dots": dot if dots and len(dot) <= 60 else []})
        if name:
            self.legend.append({"cls": cls, "name": name, "kind": "line", "dash": dash})

    def add_band(self, lows, highs, cls, name=None, indices=None):
        idx = indices if indices is not None else range(self.n)
        top = [(self.x(i), self.y(h)) for i, h in zip(idx, highs)]
        bottom = [(self.x(i), self.y(l)) for i, l in zip(idx, lows)]
        pts = top + bottom[::-1]
        self.areas.append({"points": " ".join(f"{x},{y}" for x, y in pts), "cls": cls})
        if name:
            self.legend.append({"cls": cls, "name": name, "kind": "band"})

    def add_marker(self, i, label, cls="now"):
        self.marks.append({"x": self.x(i), "label": label, "cls": cls})

    def add_legend_bar(self, cls, name):
        self.legend.append({"cls": cls, "name": name, "kind": "bar"})

    def done(self, aria):
        ticks = []
        for k in range(5):
            v = self.ymax * k / 4
            ticks.append({"y": self.y(v), "label": self.ylabel(v)})
        xt = [{"x": self.x(i), "label": lab} for i, lab in enumerate(self.labels) if i % self.label_every == 0 and lab]
        return {"w": self.w, "h": self.h, "pad_l": self.pad_l, "pad_r": PAD_R, "base": PAD_T + self.ph, "yticks": ticks, "xticks": xt,
                "bars": self.bars, "lines": self.lines, "areas": self.areas, "marks": self.marks, "legend": self.legend,
                "aria": aria, "title": self.title}


def _peak(*series):
    return max((v for s in series for v in s if v is not None), default=0)


# ------------------------------------------------------------------ the specific charts

def monthly_sales(months):
    """months: [(date of first day, invoiced total)]. Bars."""
    vals = [v for _, v in months]
    c = Chart([m.strftime("%b") + ("" if m.month != 1 else m.strftime(" %y")) for m, _ in months], _peak(vals) * 1.05, money=True,
              label_every=1 if len(months) <= 14 else 2)
    c.add_bars(vals, "bar", lambda i, v: f"{months[i][0].strftime('%B %Y')}: ₹{v:,.0f}")
    return c.done("Bar chart of invoiced value for each month")


def weekly_sales(weeks, rolling=4):
    """weeks: [(monday, invoiced total)]. Line with a rolling average."""
    vals = [v for _, v in weeks]
    avg = []
    for i in range(len(vals)):
        chunk = vals[max(0, i - rolling + 1):i + 1]
        avg.append(sum(chunk) / len(chunk))
    c = Chart([w.strftime("%d %b") for w, _ in weeks], _peak(vals) * 1.08, money=True, label_every=max(1, len(weeks) // 8))
    c.add_bars(vals, "bar soft", lambda i, v: f"Week of {weeks[i][0].strftime('%d %b %Y')}: ₹{v:,.0f}", gap=0.2)
    c.add_line(avg, "l-ink", f"{rolling}-week average", dots=False)
    c.add_legend_bar("bar soft", "Each week")
    return c.done("Weekly invoiced value with a four week average")


def demand_outlook(data):
    """All products together: weekly units actually shipped, last year's pattern, and next week's expected demand with its cushion."""
    n = len(data["dates"])
    labels = [d.strftime("%d %b") for d in data["dates"]] + ["", data["next_monday"].strftime("%d %b")]
    actual = list(data["actual"]) + [None, None]
    last_year = list(data["last_year"]) + [None, None]
    top = _peak(actual, last_year, [data["with_cushion"]]) * 1.1
    c = Chart(labels, top, label_every=max(1, len(labels) // 9))
    c.add_bars(actual, "bar soft", lambda i, v: f"Week of {data['dates'][i].strftime('%d %b %Y')}: {v:,.0f} units")
    if any(v is not None for v in last_year):
        c.add_line(last_year, "l-grey", "Same week last year", lambda i, v: f"{data['dates'][i].strftime('%d %b')} last year: {v:,.0f} units",
                   dots=False, dash=True)
    fi = n + 1
    c.add_band([data["expected"]], [data["with_cushion"]], "band-fc", None, indices=[fi])
    slot = c.pw / c.n
    bw = max(6.0, slot * 0.75)
    c.bars.append({"x": round(c.x(fi) - bw / 2, 1), "y": c.y(data["expected"]), "w": round(bw, 1),
                   "h": round(PAD_T + c.ph - c.y(data["expected"]), 1), "cls": "bar fc",
                   "title": f"Expected next week: {data['expected']:,.0f} units"})
    c.bars.append({"x": round(c.x(fi) - bw / 2, 1), "y": c.y(data["with_cushion"]), "w": round(bw, 1),
                   "h": round(c.y(data["expected"]) - c.y(data["with_cushion"]), 1), "cls": "bar fc-cushion",
                   "title": f"With the safety cushion: {data['with_cushion']:,.0f} units"})
    c.add_marker(n, "This week", "now")
    c.add_legend_bar("bar fc", "Expected next week")
    c.add_legend_bar("bar fc-cushion", "Safety cushion on top")
    return c.done("Weekly units shipped for the last weeks, with next week's expected demand")


def product_outlook(data):
    """One product, the same idea as demand_outlook but with buyers shown as a dotted line."""
    d = dict(data)
    d["expected"] = float(data["item"]["likely"])
    d["with_cushion"] = float(data["item"]["plan_for"])
    return demand_outlook(d)


def season_curve(curve, this_month, next_month):
    """The 12 monthly multipliers (1.0 = an average month) the forecast was given for this product's group."""
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    top = max(curve) * 1.1
    c = Chart(months, top, width=440, height=210, ylabel=lambda v: f"{v:.1f}x")
    c.add_bars(curve, "bar soft", lambda i, v: f"{months[i]}: {v:.2f}x an average month")
    # bars for the months we are in and heading for
    for b_i in (next_month - 1,):
        c.bars[b_i]["cls"] = "bar fc"
    c.add_marker(this_month - 1, "Now", "now")
    return c.done("Monthly seasonal multipliers")


def backtest_chart(series, best_key, best_name):
    """Held-out weeks: what really shipped against what the AI model and the best simple method had said two weeks earlier."""
    labels = [s["week"].strftime("%d %b") for s in series]
    actual = [s["actual"] for s in series]
    ai = [s["preds"]["gbm"] for s in series]
    simple_key = best_key if best_key != "gbm" else "ses_season"
    simple = [s["preds"][simple_key] for s in series]
    c = Chart(labels, _peak(actual, ai, simple) * 1.12)
    fmt = lambda who: (lambda i, v: f"{labels[i]}: {who} {v:,.0f} units")
    c.add_line(actual, "l-ink", "What really shipped", fmt("shipped"))
    c.add_line(ai, "l-green", "AI model (gradient boosting)", fmt("AI said"))
    if simple_key != "gbm":
        c.add_line(simple, "l-amber", best_name if best_key != "gbm" else "Seasonal smoothing", fmt("smoothing said"), dash=True)
    return c.done("Weekly units shipped against what the AI model and the best simple method forecast")
