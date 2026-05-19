from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('assets', '0003_asset_disposal_status_asset_expected_lifespan_months_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='borrowrequest',
            name='deposit_return_method',
            field=models.CharField(blank=True, help_text='How the refundable deposit was returned, e.g. GCash, bank transfer, or cash', max_length=50),
        ),
        migrations.AddField(
            model_name='borrowrequest',
            name='deposit_return_reference',
            field=models.CharField(blank=True, help_text='Reference number or transaction ID for the returned deposit', max_length=100),
        ),
        migrations.AddField(
            model_name='borrowrequest',
            name='deposit_return_proof',
            field=models.FileField(blank=True, help_text='Optional proof that the deposit was returned', null=True, upload_to='assets/deposit_returns/'),
        ),
        migrations.AddField(
            model_name='borrowrequest',
            name='deposit_return_remarks',
            field=models.TextField(blank=True, help_text='Admin note about the deposit return'),
        ),
        migrations.AddField(
            model_name='borrowrequest',
            name='deposit_returned_at',
            field=models.DateTimeField(blank=True, help_text='When the deposit was marked as returned', null=True),
        ),
    ]
