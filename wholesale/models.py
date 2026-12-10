"""Database tables.

Money is stored as floats and rounded half-up in billing.py, the same way the invoice is printed.
Table names are set explicitly so the forecasting module's SQL reads naturally.
"""
from datetime import date

from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone

PAYMENT_MODES = ("Bank transfer", "UPI", "Cheque", "Cash")
RETAILER_KINDS = ("Pharmacy", "Medical store", "Hospital pharmacy", "Clinic")
GST_RATES = (0, 5, 12, 18)
STATES = [
    "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chhattisgarh", "Goa", "Gujarat", "Haryana",
    "Himachal Pradesh", "Jharkhand", "Karnataka", "Kerala", "Madhya Pradesh", "Maharashtra", "Manipur",
    "Meghalaya", "Mizoram", "Nagaland", "Odisha", "Punjab", "Rajasthan", "Sikkim", "Tamil Nadu", "Telangana",
    "Tripura", "Uttar Pradesh", "Uttarakhand", "West Bengal", "Andaman and Nicobar Islands", "Chandigarh",
    "Dadra and Nagar Haveli and Daman and Diu", "Delhi", "Jammu and Kashmir", "Ladakh", "Lakshadweep", "Puducherry",
]
STATE_CODES = {  # first two digits of a GSTIN
    "Jammu and Kashmir": "01", "Himachal Pradesh": "02", "Punjab": "03", "Chandigarh": "04", "Uttarakhand": "05",
    "Haryana": "06", "Delhi": "07", "Rajasthan": "08", "Uttar Pradesh": "09", "Bihar": "10", "Sikkim": "11",
    "Arunachal Pradesh": "12", "Nagaland": "13", "Manipur": "14", "Mizoram": "15", "Tripura": "16", "Meghalaya": "17",
    "Assam": "18", "West Bengal": "19", "Jharkhand": "20", "Odisha": "21", "Chhattisgarh": "22", "Madhya Pradesh": "23",
    "Gujarat": "24", "Maharashtra": "27", "Andhra Pradesh": "37", "Karnataka": "29", "Goa": "30", "Kerala": "32",
    "Tamil Nadu": "33", "Puducherry": "34", "Telangana": "36",
}


class Retailer(models.Model):
    """A pharmacy or medical store we sell to. `user` is their login for the online ordering portal."""
    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=30, default="Pharmacy")
    contact = models.CharField(max_length=80, blank=True, default="")
    phone = models.CharField(max_length=30, blank=True, default="")
    email = models.CharField(max_length=120, blank=True, default="")
    address = models.CharField(max_length=200, blank=True, default="")
    city = models.CharField(max_length=80, blank=True, default="")
    state = models.CharField(max_length=60, blank=True, default="")
    gstin = models.CharField(max_length=15, blank=True, default="")
    drug_licence = models.CharField(max_length=60, blank=True, default="")
    credit_limit = models.FloatField(default=0)          # 0 means cash only
    credit_days = models.IntegerField(default=0)
    opening_balance = models.FloatField(default=0)       # what they already owed when you started using this app
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)
    user = models.OneToOneField(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="retailer")

    class Meta:
        db_table = "retailers"
        ordering = ["name"]

    def __str__(self):
        return self.name


class Medicine(models.Model):
    name = models.CharField(max_length=160)
    generic = models.CharField(max_length=160, blank=True, default="")
    category = models.CharField(max_length=60, blank=True, default="")
    supplier = models.CharField(max_length=120, blank=True, default="")   # the company or stockist we buy from
    hsn = models.CharField(max_length=10, default="3004")
    gst_rate = models.FloatField(default=5)
    pack_size = models.IntegerField(default=1)           # the supplier sells in multiples of this
    mrp = models.FloatField(default=0)
    ptr = models.FloatField(default=0)                   # price to retailer, before GST
    cost = models.FloatField(default=0)                  # what we pay the supplier, before GST
    scheme_buy = models.IntegerField(default=0)          # scheme: buy this many ...
    scheme_free = models.IntegerField(default=0)         # ... and get this many free
    stock = models.IntegerField(default=0)
    reorder_level = models.IntegerField(default=0)
    batch = models.CharField(max_length=40, blank=True, default="")
    expiry = models.DateField(null=True, blank=True)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "medicines"
        ordering = ["name"]

    def __str__(self):
        return self.name


class StockLog(models.Model):
    medicine = models.ForeignKey(Medicine, on_delete=models.CASCADE, related_name="log")
    change = models.IntegerField()
    reason = models.CharField(max_length=20)             # opening, received, sold, counted, returned
    note = models.CharField(max_length=200, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "stock_log"


class Order(models.Model):
    """An order a retailer placed in the online portal. The distributor turns it into an invoice, or declines it."""
    PLACED, INVOICED, REJECTED, CANCELLED = "placed", "invoiced", "rejected", "cancelled"
    STATUS_LABELS = {PLACED: "Waiting for us", INVOICED: "Invoiced", REJECTED: "Declined", CANCELLED: "Cancelled"}

    retailer = models.ForeignKey(Retailer, on_delete=models.CASCADE, related_name="orders")
    created_at = models.DateTimeField(default=timezone.now)
    terms = models.CharField(max_length=10, default="Cash")          # what the retailer asked for
    note = models.CharField(max_length=200, blank=True, default="")
    status = models.CharField(max_length=12, default=PLACED)
    reply = models.CharField(max_length=200, blank=True, default="")  # our note when declining
    invoice = models.ForeignKey("Invoice", null=True, blank=True, on_delete=models.SET_NULL, related_name="orders")

    class Meta:
        db_table = "orders"
        ordering = ["-id"]

    @property
    def status_label(self):
        return self.STATUS_LABELS.get(self.status, self.status)


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    medicine = models.ForeignKey(Medicine, on_delete=models.PROTECT)
    qty = models.IntegerField()

    class Meta:
        db_table = "order_items"


class Invoice(models.Model):
    retailer = models.ForeignKey(Retailer, on_delete=models.PROTECT, related_name="invoices")
    created_at = models.DateTimeField(default=timezone.now)
    terms = models.CharField(max_length=10, default="Cash")          # Cash or Credit
    due_date = models.DateField()
    gross = models.FloatField()                                       # before discount and tax
    discount = models.FloatField(default=0)
    taxable = models.FloatField()
    cgst = models.FloatField(default=0)
    sgst = models.FloatField(default=0)
    igst = models.FloatField(default=0)
    round_off = models.FloatField(default=0)
    total = models.FloatField()
    place_of_supply = models.CharField(max_length=60, blank=True, default="")
    note = models.CharField(max_length=200, blank=True, default="")
    status = models.CharField(max_length=12, default="active")       # active or cancelled
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        db_table = "invoices"
        indexes = [models.Index(fields=["created_at"], name="idx_inv_created")]


class InvoiceItem(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="items")
    medicine = models.ForeignKey(Medicine, on_delete=models.PROTECT, related_name="sold_lines")
    name = models.CharField(max_length=160)                           # copied at sale time so old invoices never change
    hsn = models.CharField(max_length=10, blank=True, default="")
    batch = models.CharField(max_length=40, blank=True, default="")
    expiry = models.DateField(null=True, blank=True)
    qty = models.IntegerField()
    free_qty = models.IntegerField(default=0)
    mrp = models.FloatField(default=0)
    rate = models.FloatField()                                        # price to retailer used on this invoice
    disc_pct = models.FloatField(default=0)
    gst_rate = models.FloatField(default=0)
    taxable = models.FloatField()
    tax = models.FloatField()
    line_total = models.FloatField()

    class Meta:
        db_table = "invoice_items"


class Payment(models.Model):
    retailer = models.ForeignKey(Retailer, on_delete=models.PROTECT, related_name="payments")
    invoice = models.ForeignKey(Invoice, null=True, blank=True, on_delete=models.SET_NULL, related_name="payments")
    amount = models.FloatField()
    mode = models.CharField(max_length=20, default="Bank transfer")
    reference = models.CharField(max_length=60, blank=True, default="")
    note = models.CharField(max_length=120, blank=True, default="")
    paid_on = models.DateField(default=date.today)
    voided = models.BooleanField(default=False)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        db_table = "payments"


class Setting(models.Model):
    key = models.CharField(max_length=40, primary_key=True)
    value = models.CharField(max_length=400, blank=True, default="")

    class Meta:
        db_table = "settings"


DEFAULT_SETTINGS = {
    "shop_name": "Situs Pharma",
    "address": "",
    "phone": "",
    "email": "",
    "drug_licence": "",
    "gstin": "",
    "state": "Karnataka",
    "invoice_prefix": "SP",
    "bank_details": "",
    "invoice_note": "Please check quantities, batch numbers and expiry dates at delivery. Report any shortage or damage within 48 hours.",
}
