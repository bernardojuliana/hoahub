from django.db import migrations, models


def mark_existing_approved_inventory_as_deducted(apps, schema_editor):
    BorrowRequest = apps.get_model('assets', 'BorrowRequest')
    BorrowRequest.objects.filter(status='APPROVED').update(inventory_deducted=True)


class Migration(migrations.Migration):
    dependencies = [
        ('assets', '0007_alter_borrowrequest_fee_status'),
    ]

    operations = [
        migrations.AlterField(
            model_name='asset',
            name='rental_fee',
            field=models.DecimalField(
                decimal_places=2,
                default=0.0,
                help_text='Daily rental fee per unit charged to non-homeowner tenants (₱)',
                max_digits=8,
            ),
        ),
        migrations.AddField(
            model_name='borrowrequest',
            name='actual_return_date',
            field=models.DateField(blank=True, help_text='Actual date the asset was returned', null=True),
        ),
        migrations.AddField(
            model_name='borrowrequest',
            name='inventory_deducted',
            field=models.BooleanField(default=False, help_text='Whether this request has already deducted units from available inventory'),
        ),
        migrations.AddField(
            model_name='borrowrequest',
            name='picked_up_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name='borrowrequest',
            name='return_date',
            field=models.DateField(blank=True, help_text='Expected return date selected by the borrower', null=True),
        ),
        migrations.AlterField(
            model_name='borrowrequest',
            name='status',
            field=models.CharField(choices=[('PENDING', 'Pending'), ('APPROVED', 'Approved'), ('PICKED_UP', 'Picked Up'), ('REJECTED', 'Rejected'), ('CANCELLED', 'Cancelled'), ('RETURNED', 'Returned')], default='PENDING', max_length=20),
        ),
        migrations.RunPython(mark_existing_approved_inventory_as_deducted, migrations.RunPython.noop),
    ]
