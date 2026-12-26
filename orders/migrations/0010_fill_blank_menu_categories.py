"""Menu items with an empty category all landed under 'Snacks'.
Give each blank one a category from its name (tea/drinks -> Chaya, rest -> Snacks).
Only blank categories are touched; anything the owner already chose stays."""
import re

from django.db import migrations

DRINK = re.compile(r"chaya|chai|tea|coffee|sulaimani|kappi|ചായ|കാപ്പി|സുലൈമാനി", re.I)


def fill(apps, schema_editor):
    MenuItem = apps.get_model("orders", "MenuItem")
    for item in MenuItem.objects.filter(category=""):
        item.category = "Chaya" if DRINK.search(item.name) else "Snacks"
        item.save(update_fields=["category"])


class Migration(migrations.Migration):

    dependencies = [("orders", "0009_repair_malayalam_text")]

    operations = [migrations.RunPython(fill, migrations.RunPython.noop)]
