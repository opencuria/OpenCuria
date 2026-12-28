from django.db import migrations

from apps.harness.permissions.scopes import is_permission_scope, permission_scope


def grant_exact_actions(apps, schema_editor):
    """A remembered action with wildcards allowed every action it matches."""
    grants = apps.get_model("harness", "PermissionAllowlist").objects
    for grant in grants.filter(pattern__regex=r"[*?\[]").iterator():
        if not is_permission_scope(grant.pattern):
            grant.pattern = permission_scope(grant.pattern, grant.pattern)
            grant.save(update_fields=["pattern"])


class Migration(migrations.Migration):
    dependencies = [("harness", "0009_unique_client_scheduled_messages")]

    operations = [
        migrations.RunPython(grant_exact_actions, migrations.RunPython.noop)
    ]
