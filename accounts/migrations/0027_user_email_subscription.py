from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("accounts", "0026_retire_webauthn_state")]

    operations = [
        migrations.AddField(
            model_name="user",
            name="email_subscription",
            field=models.BooleanField(default=True),
        ),
    ]
