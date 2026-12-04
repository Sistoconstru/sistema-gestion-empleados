from django.db import migrations

CODIGO = 'vacacion_comp_rechazada'


def crear_tipo(apps, schema_editor):
    apps.get_model('notifications', 'TipoNotificacion').objects.update_or_create(
        codigo=CODIGO,
        defaults={
            'nombre': 'Vacaciones en dinero rechazadas',
            'descripcion': 'RRHH rechazó una solicitud de vacaciones en dinero.',
            'plantilla_titulo': 'Vacaciones en dinero rechazadas',
            'plantilla_mensaje': (
                'RRHH rechazó la solicitud de {dias} día(s) de vacaciones en dinero. '
                'Motivo: {motivo}'
            ),
            'enviar_email': False,
            'enviar_push': True,
            'activo': True,
        },
    )


def borrar_tipo(apps, schema_editor):
    apps.get_model('notifications', 'TipoNotificacion').objects.filter(codigo=CODIGO).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('notifications', '0005_tipos_beneficios_retencion'),
    ]

    operations = [
        migrations.RunPython(crear_tipo, borrar_tipo),
    ]
