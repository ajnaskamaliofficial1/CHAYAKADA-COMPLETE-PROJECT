from django.db import migrations


def assign_existing_data(apps, schema_editor):
    Shop = apps.get_model("orders", "Shop")
    Table = apps.get_model("orders", "Table")
    MenuItem = apps.get_model("orders", "MenuItem")
    Bill = apps.get_model("orders", "Bill")

    db_alias = schema_editor.connection.alias

    shop, created = Shop.objects.using(db_alias).get_or_create(
        slug="chayakada",
        defaults={
            "name": "Chayakada",
            "is_active": True,
        },
    )

    Table.objects.using(db_alias).filter(
        shop__isnull=True
    ).update(shop=shop)

    MenuItem.objects.using(db_alias).filter(
        shop__isnull=True
    ).update(shop=shop)

    Bill.objects.using(db_alias).filter(
        shop__isnull=True
    ).update(shop=shop)


class Migration(migrations.Migration):

    dependencies = [
        ("orders", "0004_shop_bill_shop_menuitem_shop_table_shop"),
    ]

    operations = [
        migrations.RunPython(
            assign_existing_data,
            migrations.RunPython.noop,
        ),
    ]
