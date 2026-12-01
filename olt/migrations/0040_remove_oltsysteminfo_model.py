from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('olt', '0039_oltsysteminfo_model_cpu_mem'),
    ]

    operations = [
        # O modelo (FX-4/FX-8) passou a ser calculado dos slots da OLT, não guardado.
        migrations.RemoveField(model_name='oltsysteminfo', name='model'),
    ]
