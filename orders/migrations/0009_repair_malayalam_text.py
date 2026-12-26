"""Repair Malayalam text that was saved with the wrong encoding.

Some existing menu item names look like "α┤òα┤ƒα╡ü..." instead of Malayalam.
That happens when UTF-8 bytes are read as cp437 (a Windows console code page).
The damage is exactly reversible, so we convert it back. Only text that
  * contains no Malayalam letters now, and
  * turns into Malayalam when reversed
is changed; everything else is left untouched. Safe to run more than once.
"""
import re

from django.db import migrations

MALAYALAM = re.compile("[\u0d00-\u0d7f]")


def _repair(text):
    if not text or MALAYALAM.search(text):
        return text
    try:
        fixed = text.encode("cp437").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return text
    return fixed if MALAYALAM.search(fixed) else text


def repair(apps, schema_editor):
    for model_name, fields in (
        ("MenuItem", ("name", "category")),
        ("Shop", ("name", "address")),
    ):
        Model = apps.get_model("orders", model_name)
        for obj in Model.objects.all():
            changed = []
            for field in fields:
                if not hasattr(obj, field):
                    continue
                old = getattr(obj, field) or ""
                new = _repair(old)
                if new != old:
                    setattr(obj, field, new)
                    changed.append(field)
            if changed:
                obj.save(update_fields=changed)


class Migration(migrations.Migration):

    dependencies = [
        ("orders", "0008_phase2_table_active_notification"),
    ]

    operations = [
        migrations.RunPython(repair, migrations.RunPython.noop),
    ]
