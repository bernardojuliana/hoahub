from django.db import migrations


def backfill_email_verified(apps, schema_editor):
    # All users created before email verification was introduced are trusted —
    # they never had the option to verify, so mark them as verified.
    CustomUser = apps.get_model('accounts', 'CustomUser')
    CustomUser.objects.all().update(email_verified=True)


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0004_add_email_verified'),
    ]

    operations = [
        migrations.RunPython(backfill_email_verified, migrations.RunPython.noop),
    ]
