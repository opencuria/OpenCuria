"""One request per message of a client; on its own, as it builds an index."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("harness", "0006_client_message_ids"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="harnesscommand",
            constraint=models.UniqueConstraint(
                condition=models.Q(("client_message_id__isnull", False)),
                fields=("session_id", "client_message_id"),
                name="harness_command_client_message",
            ),
        ),
    ]
