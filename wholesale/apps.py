from django.apps import AppConfig


class WholesaleConfig(AppConfig):
    name = "wholesale"
    verbose_name = "Situs Pharma wholesale"

    def ready(self):
        from django.db.models.signals import post_migrate

        post_migrate.connect(create_owner, sender=self)


def create_owner(sender, **kwargs):
    """First run: make the owner account (admin / admin123) so there is something to sign in with."""
    from django.contrib.auth.models import User

    if not User.objects.filter(is_staff=True).exists():
        User.objects.create_superuser("admin", "", "admin123", first_name="Owner")
