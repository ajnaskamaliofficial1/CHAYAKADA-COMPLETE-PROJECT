import secrets

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from orders.admin_views import STARTER_MENU
from orders.models import MenuItem, Shop, ShopMembership, Table


class Command(BaseCommand):
    help = "Create a ready-to-try demo shop (menu with stock, 5 tables, owner account)."

    def handle(self, *args, **options):
        User = get_user_model()
        shop, created = Shop.objects.get_or_create(slug="demo-chaya-kada", defaults={"name": "Demo Chaya Kada"})
        password = None
        owner = User.objects.filter(username="demo_owner").first()
        if not owner:
            password = secrets.token_urlsafe(9)
            owner = User.objects.create_user("demo_owner", password=password)
        ShopMembership.objects.get_or_create(shop=shop, user=owner, defaults={"role": "owner"})
        for n in range(1, 6):
            Table.objects.get_or_create(shop=shop, number=n)
        for name, cat, price in STARTER_MENU:
            item, _ = MenuItem.objects.get_or_create(shop=shop, name=name, defaults={"category": cat, "price": price})
            if item.stock == 0:
                item.stock = 40
                item.save(update_fields=["stock"])
        self.stdout.write(self.style.SUCCESS("Demo shop ready: Demo Chaya Kada (slug demo-chaya-kada)"))
        self.stdout.write("Customer page:  /chaya.html?shop=demo-chaya-kada&table=1")
        if password:
            self.stdout.write(f"Owner login:    demo_owner / {password}   (shown only once)")
        else:
            self.stdout.write("Owner login:    demo_owner (password was shown when first created)")
