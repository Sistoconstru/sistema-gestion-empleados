"""Causa real del retiro, enviada por Odoo.

Las columnas llevan DEFAULT '' también en la BD (ver 0052): durante el
despliegue conviven procesos con código viejo que hacen INSERT sin conocerlas.
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('employees', '0054_vigencia_publicaciones_30_dias'),
    ]

    operations = [
        migrations.AddField(
            model_name='empleado',
            name='causa_retiro',
            field=models.CharField(
                blank=True, max_length=40,
                choices=[
                    ('renuncia_voluntaria', 'Renuncia voluntaria'),
                    ('mutuo_acuerdo', 'Mutuo acuerdo'),
                    ('abandono_cargo', 'Abandono del cargo'),
                    ('justa_causa', 'Terminación con justa causa'),
                    ('sin_justa_causa', 'Terminación sin justa causa'),
                    ('periodo_prueba', 'No superó el periodo de prueba'),
                    ('vencimiento_termino_fijo', 'Vencimiento de término fijo'),
                    ('fin_obra_labor', 'Fin de obra o labor'),
                    ('fin_aprendizaje', 'Fin de contrato de aprendizaje'),
                    ('pension', 'Pensión'),
                    ('fallecimiento', 'Fallecimiento'),
                    ('otra', 'Otra'),
                ],
                help_text='Causa real del retiro (renuncia, despido…), enviada por Odoo.',
            ),
        ),
        migrations.AddField(
            model_name='empleado',
            name='causa_retiro_detalle',
            field=models.CharField(
                blank=True, max_length=200,
                help_text='Nombre de la causa tal como está en Odoo (p. ej. su razón de salida).',
            ),
        ),
        migrations.RunSQL(
            "ALTER TABLE empleados ALTER COLUMN causa_retiro SET DEFAULT '';"
            "ALTER TABLE empleados ALTER COLUMN causa_retiro_detalle SET DEFAULT '';",
            "ALTER TABLE empleados ALTER COLUMN causa_retiro DROP DEFAULT;"
            "ALTER TABLE empleados ALTER COLUMN causa_retiro_detalle DROP DEFAULT;",
        ),
    ]
