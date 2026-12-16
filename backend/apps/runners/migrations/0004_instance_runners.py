"""Workspaces own their organization so runners can serve every organization.

Existing workspaces take the organization of their runner; afterwards a runner
without an organization is an instance runner.
"""

import django.db.models.deletion
from django.db import migrations, models
from django.db.models import OuterRef, Subquery


def _organization_of_runner(apps, schema_editor):
    """Give every existing workspace the organization of its runner."""
    workspace_model = apps.get_model("runners", "Workspace")
    runner_model = apps.get_model("runners", "Runner")
    workspace_model.objects.using(schema_editor.connection.alias).update(
        organization_id=Subquery(
            runner_model.objects.filter(pk=OuterRef("runner_id")).values(
                "organization_id"
            )[:1]
        )
    )


class Migration(migrations.Migration):

    dependencies = [
        ('organizations', '0001_initial'),
        ('runners', '0003_workspace_sharing'),
    ]

    operations = [
        migrations.AddField(
            model_name='workspace',
            name='organization',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.RESTRICT, related_name='workspaces', to='organizations.organization'),
        ),
        migrations.RunPython(_organization_of_runner, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='workspace',
            name='organization',
            field=models.ForeignKey(help_text='The organization the workspace belongs to. Instance runners host workspaces of every organization.', on_delete=django.db.models.deletion.RESTRICT, related_name='workspaces', to='organizations.organization'),
        ),
        migrations.AlterField(
            model_name='runner',
            name='organization',
            field=models.ForeignKey(blank=True, help_text='The organization that owns the runner. Null: an instance runner, managed by the instance admins and used by every organization.', null=True, on_delete=django.db.models.deletion.CASCADE, related_name='runners', to='organizations.organization'),
        ),
        migrations.RemoveConstraint(
            model_name='imagedeletionrequest',
            name='unique_live_image_deletion',
        ),
        migrations.AlterField(
            model_name='imagedeletionrequest',
            name='organization',
            field=models.ForeignKey(blank=True, help_text='The organization owning the target. Null: an instance-owned target, a global recipe\'s build on an instance runner.', null=True, on_delete=django.db.models.deletion.PROTECT, to='organizations.organization'),
        ),
        migrations.AddConstraint(
            model_name='imagedeletionrequest',
            constraint=models.UniqueConstraint(condition=models.Q(('phase__in', ['completed', 'cancelled']), _negated=True), fields=('target_type', 'target_id'), name='unique_live_image_deletion'),
        ),
    ]
