"""Show a client by its own id that a message arrived or is scheduled."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("harness", "0007_unique_client_messages"),
    ]

    operations = [
        migrations.AddField(
            model_name="harnessmessage",
            name="client_message_ids",
            field=models.JSONField(blank=True, db_default=[], default=list),
        ),
        migrations.AddField(
            model_name="harnessscheduledmessage",
            name="client_message_id",
            field=models.UUIDField(blank=True, null=True),
        ),
    ]
