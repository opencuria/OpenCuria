from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("notifications", "0003_activity_reconcile"),
    ]

    operations = [
        migrations.AddField(
            model_name="mobiledevice",
            name="activity_encryption_key",
            field=models.CharField(blank=True, default="", max_length=100),
        ),
        migrations.AddField(
            model_name="mobiledevice",
            name="encrypted_activity_auth_secret",
            field=models.TextField(blank=True, default=""),
        ),
    ]
