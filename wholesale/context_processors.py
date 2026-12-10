from datetime import date

from .conf import get_settings
from .models import GST_RATES, PAYMENT_MODES, RETAILER_KINDS, STATES, Order
from .templatetags.pharma import EXPIRY_WINDOW_DAYS


def common(request):
    user = request.user
    ctx = {
        "shop": get_settings(), "today_iso": date.today().isoformat(), "STATES": STATES, "GST_RATES": GST_RATES,
        "PAYMENT_MODES": PAYMENT_MODES, "RETAILER_KINDS": RETAILER_KINDS, "EXPIRY_WINDOW_DAYS": EXPIRY_WINDOW_DAYS,
        "user_name": user.get_full_name() or user.username if user.is_authenticated else "",
    }
    if user.is_authenticated and user.is_staff:
        ctx["new_orders"] = Order.objects.filter(status=Order.PLACED).count()
    return ctx
