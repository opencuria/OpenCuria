"""Workspaces no longer clone repositories; no repository URL stays stored.

Users clone repositories themselves inside their workspace. The column goes
first, so the data step only touches lifecycle commands afterwards.
"""

from django.db import migrations


def _drop_repository_urls(apps, schema_editor):
    """Remove the repository URLs that create commands carried to the runner."""
    command_model = apps.get_model("runners", "LifecycleCommand")
    commands = command_model.objects.using(schema_editor.connection.alias).filter(
        payload__has_key="repos"
    )
    for command in commands.iterator():
        command.payload.pop("repos", None)
        command.save(update_fields=["payload"])


class Migration(migrations.Migration):

    dependencies = [
        ('runners', '0004_instance_runners'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='workspace',
            name='repos',
        ),
        migrations.RunPython(_drop_repository_urls, migrations.RunPython.noop),
    ]
