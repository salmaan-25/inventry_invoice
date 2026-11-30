"""
Data migration: pre-fill Anifa Traders bank details in CompanySettings.
Safe to run repeatedly — only updates if the fields are blank.
"""

from django.db import migrations


def seed_bank_details(apps, schema_editor):
    CompanySettings = apps.get_model("company", "CompanySettings")
    for cs in CompanySettings.objects.all():
        changed = False
        if not cs.bank_holder_name:
            cs.bank_holder_name = "ANIFA TRADERS"
            changed = True
        if not cs.bank_name:
            cs.bank_name = "AXIS BANK"
            changed = True
        if not cs.bank_account_no:
            cs.bank_account_no = "922020036878937"
            changed = True
        if not cs.bank_ifsc:
            cs.bank_ifsc = "UTIB0003663"
            changed = True
        if changed:
            cs.save()


class Migration(migrations.Migration):

    dependencies = [
        ("company", "0003_companysettings_bank_account_no_and_more"),
    ]

    operations = [
        migrations.RunPython(seed_bank_details, migrations.RunPython.noop),
    ]
