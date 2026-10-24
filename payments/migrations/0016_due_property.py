
import django.db.models.deletion
from django.db import migrations, models


def link_existing_monthly_dues(apps, schema_editor):
    Due = apps.get_model('payments', 'Due')
    Property = apps.get_model('accounts', 'Property')
    db_alias = schema_editor.connection.alias

    dues = (
        Due.objects.using(db_alias)
        .filter(due_type='MONTHLY', property__isnull=True)
        .select_related('member')
        .iterator()
    )

    for due in dues:
        homeowner = due.member

        # Only link a due if exactly one property belongs to its member.
        properties = Property.objects.using(db_alias).filter(
            homeowner_id=homeowner.pk,
            is_active=True,
        )

        if properties.count() == 1:
            due.property_id = properties.first().pk
            due.save(using=db_alias, update_fields=['property'])


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0010_property'),
        ('payments', '0015_alter_due_due_type'),
    ]

    operations = [
        migrations.AddField(
            model_name='due',
            name='property',
            field=models.ForeignKey(
                blank=True,
                help_text='Property this due belongs to',
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name='dues',
                to='accounts.property',
            ),
        ),
        migrations.RunPython(
            link_existing_monthly_dues,
            migrations.RunPython.noop,
        ),
    ]
