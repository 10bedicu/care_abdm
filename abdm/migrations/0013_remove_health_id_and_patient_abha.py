from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('abdm', '0012_migrate_abha_addresses_to_auths'),
    ]

    operations = [
        # fail with "lock timeout" instead of waiting silently behind a running
        # app, and instead of queueing a table lock that stalls every query
        migrations.RunSQL("SET LOCAL lock_timeout = '30s'", migrations.RunSQL.noop),
        migrations.RemoveField(
            model_name='consentartefact',
            name='patient_abha',
        ),
        migrations.RemoveField(
            model_name='consentrequest',
            name='patient_abha',
        ),
        migrations.AlterField(
            model_name='abhanumber',
            name='health_id',
            field=models.TextField(blank=True, editable=False, null=True),
        ),
        migrations.RenameField(
            model_name='abhanumber',
            old_name='health_id',
            new_name='abha_address_legacy',
        ),
    ]
