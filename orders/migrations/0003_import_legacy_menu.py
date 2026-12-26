from django.db import migrations


MENU = {
    "Kadakk Chaya (α┤òα┤ƒα╡üα┤¬α╡ìα┤¬α╡╗)": 10,
    "Elakka Chaya (α┤Åα┤▓α┤òα╡ìα┤ò)": 15,
    "Inji Chaya (α┤çα┤₧α╡ìα┤Üα┤┐)": 15,
    "Masala Chai": 20,
    "Sulaimani (α┤╕α╡üα┤▓α╡êα┤«α┤╛α┤¿α┤┐)": 15,
    "Pazhampori (α┤¬α┤┤α┤éα┤¬α╡èα┤░α┤┐)": 12,
    "Uzhunnuvada (α┤ëα┤┤α╡üα┤¿α╡ìα┤¿α╡üα┤╡α┤ƒ)": 10,
    "Parippuvada (α┤¬α┤░α┤┐α┤¬α╡ìα┤¬α╡üα┤╡α┤ƒ)": 10,
    "Unnakaya (α┤ëα┤¿α╡ìα┤¿α┤òα╡ìα┤òα┤╛α┤»)": 15,
    "Samosa": 12,
    "Banana Chips": 20,
}


def import_legacy_menu(apps, schema_editor):
    MenuItem = apps.get_model("orders", "MenuItem")

    for name, price in MENU.items():
        MenuItem.objects.get_or_create(
            name=name,
            defaults={
                "price": price,
                "stock": 0,
                "total_added": 0,
                "total_sold": 0,
                "is_available": True,
            },
        )


class Migration(migrations.Migration):

    dependencies = [
        ("orders", "0002_menuitem_order_stock_deducted_alter_bill_method_and_more"),
    ]

    operations = [
        migrations.RunPython(
            import_legacy_menu,
            migrations.RunPython.noop,
        ),
    ]