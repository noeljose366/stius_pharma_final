from django.contrib import admin

from . import models

for model in (models.Retailer, models.Medicine, models.Invoice, models.Payment, models.Order, models.Setting):
    admin.site.register(model)
