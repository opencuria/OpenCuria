"""One scheduled message per message of a client; on its own, as it builds an index."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("harness", "0008_messages_carry_client_ids"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="harnessscheduledmessage",
            constraint=models.UniqueConstraint(
                condition=models.Q(("client_message_id__isnull", False)),
                fields=("session", "client_message_id"),
                name="harness_sched_msg_client",
            ),
        ),
    ]
