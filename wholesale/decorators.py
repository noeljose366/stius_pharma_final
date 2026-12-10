from functools import wraps

from django.contrib.auth import logout
from django.shortcuts import redirect


def staff_required(view):
    """Only the distributor's own people (staff accounts) may open the back-office pages."""
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not (request.user.is_authenticated and request.user.is_staff):
            return redirect(f"/login/?next={request.path}")
        return view(request, *args, **kwargs)
    return wrapped


def retailer_required(view):
    """Only a retailer with an online login may open the ordering portal."""
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        user = request.user
        if not user.is_authenticated:
            return redirect(f"/shop/login/?next={request.path}")
        retailer = getattr(user, "retailer", None)
        if retailer is None or not retailer.active:
            logout(request)
            return redirect("/shop/login/")
        request.retailer = retailer
        return view(request, *args, **kwargs)
    return wrapped
