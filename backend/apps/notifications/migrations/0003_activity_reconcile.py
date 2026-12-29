import django.db.models.deletion
from django.db import migrations, models
from django.utils import timezone


def delete_activity_deliveries(apps, schema_editor):
    """Live Activities no longer go through the outbox; their devices come due."""
    apps.get_model("notifications", "PushDelivery").objects.filter(
        kind="activity"
    ).delete()


def refresh_shown_activities(apps, schema_editor):
    """The worker takes over the activities the previous release showed."""
    apps.get_model("notifications", "MobileDevice").objects.exclude(
        encrypted_activity_handle=""
    ).update(activity_due_at=timezone.now())


def forget_start_handles(apps, schema_editor):
    """The previous app sent them unasked: a start makes the iPhone vibrate."""
    apps.get_model("notifications", "MobileDevice").objects.update(
        encrypted_activity_start_handle="", activity_start_hash=""
    )


def check_changed_devices(apps, schema_editor):
    """Run the foreign key checks a device's second update left pending.

    PostgreSQL creates no index on a table with pending checks, and the new
    columns' indexes come last in this migration.
    """
    schema_editor.connection.check_constraints()


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0002_login_sessions"),
        ("notifications", "0002_live_activity_start"),
    ]

    operations = [
        migrations.RunPython(delete_activity_deliveries, migrations.RunPython.noop),
        migrations.RemoveConstraint(
            model_name="pushdelivery",
            name="mobile_delivery_event_uniq",
        ),
        migrations.RemoveField(
            model_name="pushdelivery",
            name="kind",
        ),
        migrations.AddConstraint(
            model_name="pushdelivery",
            constraint=models.UniqueConstraint(
                fields=("device", "event_key"), name="mobile_delivery_event_uniq"
            ),
        ),
        migrations.AddField(
            model_name="mobiledevice",
            name="activity_attempts",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="mobiledevice",
            name="activity_dismissed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="mobiledevice",
            name="activity_due_at",
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
        migrations.AddField(
            model_name="mobiledevice",
            name="activity_handle_hash",
            field=models.CharField(
                blank=True, db_index=True, default="", max_length=64
            ),
        ),
        migrations.AddField(
            model_name="mobiledevice",
            name="activity_hidden_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="mobiledevice",
            name="activity_locked_until",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="mobiledevice",
            name="activity_phases_digest",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
        migrations.AddField(
            model_name="mobiledevice",
            name="activity_state_digest",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
        migrations.AddField(
            model_name="mobiledevice",
            name="login_session",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="+",
                to="accounts.loginsession",
            ),
        ),
        migrations.RunPython(refresh_shown_activities, migrations.RunPython.noop),
        migrations.RunPython(forget_start_handles, migrations.RunPython.noop),
        migrations.RunPython(check_changed_devices, migrations.RunPython.noop),
    ]
