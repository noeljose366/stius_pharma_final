from django.core.management.base import BaseCommand, CommandError

from wholesale.imports import import_medicines, import_retailers


class Command(BaseCommand):
    help = "Add medicines or retailers from a CSV file:  python manage.py import_csv medicines my_medicines.csv"

    def add_arguments(self, parser):
        parser.add_argument("kind", choices=["medicines", "retailers"])
        parser.add_argument("path")

    def handle(self, *args, **options):
        try:
            with open(options["path"], encoding="utf-8-sig") as f:
                text = f.read()
        except OSError as err:
            raise CommandError(str(err))
        func = import_medicines if options["kind"] == "medicines" else import_retailers
        added, skipped, problems = func(text)
        self.stdout.write(f"Imported {added} {options['kind']}, skipped {skipped} that already existed.")
        for p in problems:
            self.stdout.write("  " + p)
