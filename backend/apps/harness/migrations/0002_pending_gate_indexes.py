"""Index the few open permission and question requests among all history."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("harness", "0001_initial"),
    ]

    operations = [
        migrations.AddIndex(
            model_name="permissionrequest",
            index=models.Index(
                condition=models.Q(("status", "pending")),
                fields=["session_id"],
                name="harness_perm_pending_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="questionrequest",
            index=models.Index(
                condition=models.Q(("status", "pending")),
                fields=["session_id"],
                name="harness_question_pending_idx",
            ),
        ),
    ]
