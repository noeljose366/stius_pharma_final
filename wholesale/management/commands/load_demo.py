from django.core.management.base import BaseCommand

from wholesale.demo import PORTAL_PASSWORD, load_demo, username_for
from wholesale.models import Retailer


class Command(BaseCommand):
    help = "Load the sample wholesale business: real medicines, fictional retailers and two years of generated history."

    def handle(self, *args, **options):
        try:
            m, r, n = load_demo()
        except ValueError as err:
            self.stdout.write(str(err))
            return
        self.stdout.write(f"Loaded {m} medicines, {r} retailers and {n} invoices.")
        self.stdout.write("Retailer logins (password for all: %s):" % PORTAL_PASSWORD)
        for ret in Retailer.objects.filter(user__isnull=False):
            self.stdout.write(f"  {ret.user.username:<16} {ret.name}")
