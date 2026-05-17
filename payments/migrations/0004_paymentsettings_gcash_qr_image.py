from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('payments', '0003_paymentsettings_monthly_due_rate_per_sqm_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='paymentsettings',
            name='gcash_qr_image',
            field=models.ImageField(
                blank=True,
                help_text='Upload the official GCash QR code shown to members',
                null=True,
                upload_to='payments/qr_codes/',
            ),
        ),
    ]
