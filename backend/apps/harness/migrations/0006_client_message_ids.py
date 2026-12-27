"""Let a client repeat a message: its request carries the client's own id of it."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("harness", "0005_consumed_answers"),
    ]

    operations = [
        migrations.AddField(
            model_name="harnesscommand",
            name="client_message_id",
            field=models.UUIDField(blank=True, null=True),
        ),
    ]
