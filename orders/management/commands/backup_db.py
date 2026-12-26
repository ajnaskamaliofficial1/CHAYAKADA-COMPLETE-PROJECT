from django.core.management.base import BaseCommand

from orders.admin_views import make_backup


class Command(BaseCommand):
    help = "Copy the SQLite database into the backups/ folder."

    def handle(self, *args, **options):
        target = make_backup()
        self.stdout.write(self.style.SUCCESS(f"Backup saved: {target}"))
