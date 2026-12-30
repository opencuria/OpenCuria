"""Keep when the account whose limit ended a turn is available again."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("harness", "0010_exact_allowlist_grants"),
    ]

    operations = [
        migrations.AddField(
            model_name="harnessmessage",
            name="retry_at",
            field=models.DateTimeField(
                blank=True,
                help_text="When the provider account whose limit ended the turn is "
                "available again; empty when unknown.",
                null=True,
            ),
        ),
    ]
