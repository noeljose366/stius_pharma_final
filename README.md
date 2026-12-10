# Situs Pharma (Django)

A small wholesale pharmacy distributor system. The owner logs in to invoice, track stock and plan next week's purchases.
Retailers (pharmacies and medical stores) get their **own login** and can order online.

## Run it in VS Code

1. Install Python 3.10 or newer. Open this folder in VS Code.
2. Open a terminal (Terminal > New Terminal) and run:

```
python -m venv .venv
.venv\Scripts\activate          (Windows)      source .venv/bin/activate   (Mac/Linux)
pip install -r requirements.txt
python manage.py migrate
python manage.py load_demo
python manage.py runserver
```

3. Open http://127.0.0.1:8000

| Who | Address | Username | Password |
|---|---|---|---|
| Owner (staff) | /login/ | `admin` | `admin123` (change it under Settings) |
| Retailer | /shop/login/ | `indiranagarcar` (and 5 others, printed by `load_demo`) | `retailer123` |

`load_demo` takes about 15 seconds. You can also click "Load sample data" under Settings while the system is empty.
To start again, stop the server, delete `db.sqlite3` and run `migrate` and `load_demo` again.

## What changed from the Flask version

- Rebuilt on **Django** (models, migrations, templates, auth, admin at `/admin/`). Pages look the same.
- **Retailer login and online ordering.** Retailer: browse catalogue, enter quantities, review, choose credit or pay now, send.
  Owner: Orders page > open an order > quantities are trimmed to stock > "Create GST invoice" (or decline with a note).
  The retailer then sees the invoice, their orders and what they owe. Retailers only ever see their own data.
  Create, reset or switch off a retailer's login on that retailer's page.
- **Collections section removed.** Payments are still recorded on each retailer's page.
- **Ready-made data** so you don't type anything: `wholesale/data/medicines.csv` (64 real Indian brands) and
  `wholesale/data/retailers.csv` (40 retailers). Add your own with Settings > "Add many at once" (upload a CSV; only `name` is required),
  or `python manage.py import_csv medicines yourfile.csv`.
- **Graphs.** Sales page: monthly and weekly sales, top products, groups and retailers. Forecast page: weekly demand with next week's
  forecast and safety cushion. Click a product for its own chart and seasonal curve. "How accurate is it?" plots each method's
  prediction against what really shipped. Charts are drawn on the server as SVG, so no internet or chart library is needed.

## About the data (please read before showing it)

- Medicine names, companies, pack sizes and MRPs are real-world brands, compiled by hand and **approximate**. Prices, GST rates and HSN codes are
  placeholders: verify them before using this for anything real.
- The 40 retailers, GSTINs, drug licences and phone numbers are **fictional**.
- All invoices and payments (about 4,800 over two years) are **generated** by a demand model with seasons and trends.
  There is no real sales history here, so forecast accuracy numbers describe this generated data, not real pharmacies.

## The forecast (how it works and its limits)

1. Seasonal exponential smoothing gives each product a baseline from recent weekly sales.
2. A gradient boosting model (scikit-learn `HistGradientBoostingRegressor`), trained on all products at once, predicts how far demand moves
   from that baseline using recent weeks, number of buyers, same week last year, season and product group.
3. A safety cushion (lean/normal/safe = 65/80/90%) is added from recent forecast errors; stock still to ship this week is subtracted;
   the order is rounded to the supplier pack size.

It is used only once there are 52 weeks of history; before that the seasonal average is used. The accuracy page replays the last 8 weeks and
compares six methods. On this generated data the AI model is roughly tied with, and sometimes behind, simple seasonal smoothing.
That is an honest result, not a bug: with about two years of data simple methods are hard to beat. Prophet, ARIMA and LSTM were considered
but not run here. The plan does not know about purchase orders already placed with suppliers. There is no e-invoicing or e-way bill.

## Code walkthrough (useful for a viva)

- `wholesale/models.py` tables; `billing.py` GST, scheme and round-off maths; `services.py` creates and cancels invoices inside one
  database transaction with guarded stock updates; `ledger.py` ageing and dues (payments are applied oldest invoice first).
- `views.py` owner pages; `portal.py` retailer pages (every query filters by the logged-in retailer); `decorators.py` keeps the two logins apart.
- `forecast.py` the planning algorithm and backtest; `charts.py` turns numbers into SVG shapes drawn by `_chart.html`.
- `demo.py` builds the sample data; `imports.py` handles CSV uploads.
- Templates are in `templates/wholesale/`, styles in `static/css/style.css`.

Be ready to explain that you used AI help for parts of this; that is better than being caught out.
