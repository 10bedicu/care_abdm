from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('abdm', '0014_inboundcallback_notify_callbacks'),
    ]

    operations = [
        migrations.AlterField(
            model_name='carecontext',
            name='via',
            field=models.CharField(choices=[('hip_initiated', 'Hip Initiated'), ('user_initiated', 'User Initiated'), ('consent_artefact', 'Consent Artefact')], default='hip_initiated', max_length=20),
        ),
    ]
