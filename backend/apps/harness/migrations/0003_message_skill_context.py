"""Bind selected skills to their message instead of the whole chat."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("harness", "0002_pending_gate_indexes"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="harnesssession",
            name="skill_ids",
        ),
        migrations.AddField(
            model_name="harnessmessage",
            name="skill_context",
            field=models.TextField(
                blank=True,
                default="",
                help_text="Instructions of those skills as sent ahead of the message.",
            ),
        ),
        migrations.AlterField(
            model_name="harnessmessage",
            name="skill_ids",
            field=models.JSONField(
                blank=True,
                default=list,
                help_text="Skill UUIDs the user selected for this message.",
            ),
        ),
    ]
