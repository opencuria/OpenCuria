"""The scheduler's lease is an advisory lock; its row only served SQLite."""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('scheduled_tasks', '0001_initial'),
    ]

    operations = [
        migrations.DeleteModel(
            name='ScheduledTaskSchedulerLease',
        ),
    ]
