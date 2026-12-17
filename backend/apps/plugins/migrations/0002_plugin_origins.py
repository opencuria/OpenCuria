"""Plugins get an origin (core, catalog, organization, personal) and an icon.

Existing rows take the origin their owner and organization imply; plugins
without either are catalog plugins, except Computer Use, which becomes core:
every workspace has it unless the organization opts out, so its release and
workspace activation rows go away. The OpenCuria plugin keeps its id and
activations as the OpenCuria Control catalog integration; ``post_migrate``
seeding rewrites the shipped definitions afterwards.
"""

import django.db.models.deletion
import uuid
from django.conf import settings
from django.db import migrations, models


#: The Computer Use plugin, a core capability from now on.
COMPUTER_USE_PLUGIN_ID = uuid.UUID("7ca41130-a36a-491d-83fa-cd912bcaaf52")


def _set_origins(apps, schema_editor):
    """Derive each plugin's origin; core plugins need no activation rows."""
    alias = schema_editor.connection.alias
    plugins = apps.get_model("plugins", "Plugin").objects.using(alias)
    plugins.filter(owner__isnull=False).update(origin="personal")
    plugins.filter(organization__isnull=False).update(origin="organization")
    plugins.filter(id=COMPUTER_USE_PLUGIN_ID).update(origin="core")
    for model in ("OrgPluginActivation", "WorkspacePluginActivation"):
        apps.get_model("plugins", model).objects.using(alias).filter(
            plugin_id=COMPUTER_USE_PLUGIN_ID
        ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('organizations', '0001_initial'),
        ('plugins', '0001_initial'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='PluginIcon',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('sha256', models.CharField(max_length=64, unique=True)),
                ('content_type', models.CharField(max_length=64)),
                ('data', models.BinaryField()),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={
                'db_table': 'plugins_icon',
            },
        ),
        migrations.AddField(
            model_name='plugin',
            name='origin',
            field=models.CharField(choices=[('core', 'Core'), ('catalog', 'Catalog'), ('organization', 'Organization'), ('personal', 'Personal')], default='catalog', help_text='Core or catalog for plugins without organization and owner; otherwise organization or personal (kept in step on save).', max_length=16),
        ),
        migrations.AddField(
            model_name='plugin',
            name='registry_name',
            field=models.CharField(blank=True, default='', help_text='MCP Registry server name the plugin was made from.', max_length=255),
        ),
        migrations.AddField(
            model_name='plugin',
            name='registry_version',
            field=models.CharField(blank=True, default='', max_length=64),
        ),
        migrations.AddField(
            model_name='plugin',
            name='repository_url',
            field=models.URLField(blank=True, default='', max_length=2048),
        ),
        migrations.AddField(
            model_name='plugin',
            name='website_url',
            field=models.URLField(blank=True, default='', max_length=2048),
        ),
        migrations.CreateModel(
            name='OrgPluginOptOut',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('disabled_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='org_plugin_opt_outs', to=settings.AUTH_USER_MODEL)),
                ('organization', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='plugin_opt_outs', to='organizations.organization')),
                ('plugin', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='org_opt_outs', to='plugins.plugin')),
            ],
            options={
                'db_table': 'plugins_org_opt_out',
                'ordering': ['-created_at'],
            },
        ),
        migrations.AddField(
            model_name='plugin',
            name='icon',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='plugins', to='plugins.pluginicon'),
        ),
        migrations.RunPython(_set_origins, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name='plugin',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('origin', 'personal'), ('owner__isnull', False)), models.Q(('organization__isnull', False), ('origin', 'organization')), models.Q(('organization__isnull', True), ('origin__in', ('core', 'catalog')), ('owner__isnull', True)), _connector='OR'), name='plugin_origin_matches_scope'),
        ),
        migrations.AddConstraint(
            model_name='orgpluginoptout',
            constraint=models.UniqueConstraint(fields=('organization', 'plugin'), name='unique_org_plugin_opt_out'),
        ),
    ]
