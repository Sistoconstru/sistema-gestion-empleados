from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('employees', '0055_empleado_causa_retiro'),
    ]

    operations = [
        migrations.AddField(
            model_name='solicitudvacacion',
            name='carta_saldo_restante',
            field=models.DecimalField(blank=True, decimal_places=2, help_text='Días que le quedaban al empleado según la carta. Se calcula una sola vez.', max_digits=6, null=True),
        ),
        migrations.AddField(
            model_name='solicitudvacacion',
            name='carta_saldo_corte',
            field=models.DateField(blank=True, help_text='Fecha a la que corresponde carta_saldo_restante.', null=True),
        ),
    ]
