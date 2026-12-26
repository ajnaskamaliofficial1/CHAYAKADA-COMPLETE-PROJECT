from django.core.management.base import BaseCommand

from orders.chat_views import purge_chat_data


class Command(BaseCommand):
    help = "Delete old customer chat data (messages, photos, presences, old reports)."

    def handle(self, *args, **options):
        purge_chat_data()
        self.stdout.write(self.style.SUCCESS("Old chat data deleted."))
