from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('assets', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='asset',
            name='rental_fee',
            field=models.DecimalField(decimal_places=2, default=0.0, help_text='Rental fee per unit charged to non-homeowner tenants (₱)', max_digits=8),
        ),
        migrations.AddField(
            model_name='asset',
            name='security_deposit',
            field=models.DecimalField(decimal_places=2, default=0.0, help_text='Refundable security deposit per unit charged to homeowners (₱)', max_digits=8),
        ),
        migrations.AddField(
            model_name='borrowrequest',
            name='fee_type',
            field=models.CharField(blank=True, choices=[('RENTAL_FEE', 'Rental Fee'), ('SECURITY_DEPOSIT', 'Security Deposit')], help_text='Type of fee: rental fee (tenant) or security deposit (homeowner)', max_length=20),
        ),
        migrations.AddField(
            model_name='borrowrequest',
            name='fee_amount',
            field=models.DecimalField(decimal_places=2, default=0.0, help_text='Total fee/deposit amount for this request', max_digits=8),
        ),
        migrations.AddField(
            model_name='borrowrequest',
            name='fee_status',
            field=models.CharField(choices=[('NOT_APPLICABLE', 'Not Applicable'), ('PENDING', 'Pending Payment'), ('PAID', 'Paid'), ('REFUNDED', 'Deposit Refunded')], default='NOT_APPLICABLE', help_text='Payment status of the fee/deposit', max_length=20),
        ),
    ]
