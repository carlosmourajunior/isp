from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('olt', '0038_olt_operar_olt_permission'),
    ]

    operations = [
        migrations.AddField(
            model_name='oltsysteminfo',
            name='model',
            field=models.CharField(blank=True, default='', max_length=100, verbose_name='Modelo'),
        ),
        migrations.AddField(
            model_name='oltsysteminfo',
            name='cpu_percent',
            field=models.FloatField(blank=True, null=True, verbose_name='CPU (%)'),
        ),
        migrations.AddField(
            model_name='oltsysteminfo',
            name='mem_percent',
            field=models.FloatField(blank=True, null=True, verbose_name='Memória (%)'),
        ),
    ]
