"""
Configuración y gestión del planificador de tareas automáticas usando APScheduler.

Este módulo configura las tareas que se ejecutan automáticamente:
- Asignación de evaluaciones de período de prueba a los 30 días
- Activación de empleados después de completar período de prueba (60+ días)
"""

import logging
from datetime import timedelta
from apscheduler.schedulers.background import BackgroundScheduler
from django.core.management import call_command
from django.utils import timezone

logger = logging.getLogger(__name__)

scheduler = None


def start_scheduler():
    """
    Inicia el planificador de tareas automáticas.

    Las tareas que se ejecutan son:
    - 02:00 AM: Asignar evaluaciones de período de prueba (30-60 días)
    - 02:15 AM: Activar empleados que completaron período de prueba (60+ días)
    """
    global scheduler

    if scheduler is not None and scheduler.running:
        # Se devuelve el que ya está corriendo, no None: quien llama suele
        # comprobar `if scheduler and scheduler.running` y con None concluía
        # que había fallado el arranque cuando en realidad estaba todo bien.
        logger.info('Scheduler ya está corriendo')
        return scheduler

    try:
        scheduler = BackgroundScheduler()

        # Tarea 1: Asignar evaluaciones de período de prueba a las 2:00 AM
        scheduler.add_job(
            _asignar_evaluaciones_periodo_prueba,
            'cron',
            hour=2,
            minute=0,
            id='asignar_evaluaciones',
            name='Asignar evaluaciones de período de prueba',
            replace_existing=True,
            misfire_grace_time=600,  # 10 minutos de tolerancia
            coalesce=True,  # Si se pierden múltiples ejecuciones, ejecutar solo una
        )

        # Tarea 2: Activar empleados a las 2:15 AM (15 minutos después)
        scheduler.add_job(
            _activar_empleados_prueba,
            'cron',
            hour=2,
            minute=15,
            id='activar_empleados',
            name='Activar empleados de período de prueba',
            replace_existing=True,
            misfire_grace_time=600,
            coalesce=True,
        )

        # Tarea 3: Limpiar logs antiguos el 1ro de cada mes a las 3:00 AM
        scheduler.add_job(
            _limpiar_logs_antiguos,
            'cron',
            day=1,
            hour=3,
            minute=0,
            id='limpiar_logs',
            name='Limpiar logs de auditoría mayores a 2 años',
            replace_existing=True,
            misfire_grace_time=3600,  # 1 hora de tolerancia
            coalesce=True,
        )

        # Tarea 4: Enviar recordatorios de evaluaciones pendientes a las 4:00 AM
        scheduler.add_job(
            _enviar_recordatorios_evaluaciones,
            'cron',
            hour=4,
            minute=0,
            id='recordatorios_evaluaciones',
            name='Enviar recordatorios de evaluaciones pendientes',
            replace_existing=True,
            misfire_grace_time=600,  # 10 minutos de tolerancia
            coalesce=True,
        )

        # Tarea 5: Enviar recordatorios de seguimientos bimensuales a las 4:15 AM
        scheduler.add_job(
            _enviar_recordatorios_seguimientos,
            'cron',
            hour=4,
            minute=15,
            id='recordatorios_seguimientos',
            name='Enviar recordatorios de seguimientos bimensuales',
            replace_existing=True,
            misfire_grace_time=600,  # 10 minutos de tolerancia
            coalesce=True,
        )

        # Tarea 8: Sincronizar la flota con Odoo, cada 6 horas.
        # Odoo es el dueño del maestro de vehículos; esto trae las altas y
        # bajas, y reintenta las asignaciones que no se pudieron avisar.
        scheduler.add_job(
            _sincronizar_vehiculos,
            'interval',
            hours=6,
            id='sincronizar_vehiculos',
            name='Sincronizar flota con Odoo',
            replace_existing=True,
            misfire_grace_time=1800,
            coalesce=True,
        )

        # Tarea 8b: Cierres de gastos hacia la contabilidad de Odoo, cada 2 h.
        # Más seguido que la flota porque acá lo que espera es plata: un
        # cierre que no llegó es una legalización que el contador no ve.
        scheduler.add_job(
            _enviar_cierres_contabilidad,
            'interval',
            hours=2,
            id='enviar_cierres_contabilidad',
            name='Enviar cierres de gastos a Odoo',
            replace_existing=True,
            misfire_grace_time=1800,
            coalesce=True,
        )

        # Tarea 8c: Avisarle al conductor los servicios que le asignan en
        # Odoo, cada 2 minutos de 5:00 a. m. a 9:00 p. m. (hora de Colombia).
        # Odoo no le avisa a SIGHU, así que se pregunta; más espaciado y el
        # conductor ya habría salido. De noche no se pregunta: lo que se
        # asigne entonces se avisa en la primera vuelta de las 5:00.
        # La zona va explícita porque el contenedor corre en UTC y "5 a 9"
        # se leería cinco horas corrido.
        scheduler.add_job(
            _avisar_servicios_asignados,
            'cron',
            hour='5-20',
            minute='*/2',
            timezone='America/Bogota',
            id='avisar_servicios_asignados',
            name='Avisar servicios asignados a los conductores',
            replace_existing=True,
            misfire_grace_time=60,
            coalesce=True,
            max_instances=1,
        )

        # Tarea 7: Documentos de vehículos por vencer, a las 7:30 AM.
        # Más tarde que el resto a propósito: avisa de un trámite que hay que
        # hacer en horario de oficina, y a las 4 AM nadie lo lee.
        scheduler.add_job(
            _alertar_documentos_vehiculos,
            'cron',
            hour=7,
            minute=30,
            id='alertar_documentos_vehiculos',
            name='Alertas de documentos de vehículos',
            replace_existing=True,
            misfire_grace_time=3600,
            coalesce=True,
        )

        # Tarea 7b: Licencias de conducción, a las 7:35 AM.
        # Aparte del aviso general de documentos porque ese solo mira los
        # aprobados, y en la flota hay licencias que nadie revisó: para esas
        # no existía ningún aviso.
        scheduler.add_job(
            _alertar_licencias_conductores,
            'cron',
            hour=7,
            minute=35,
            id='alertar_licencias_conductores',
            name='Alertas de licencias de conducción',
            replace_existing=True,
            misfire_grace_time=3600,
            coalesce=True,
        )

        # Tarea 6: Cerrar seguimientos con más de 6 meses vencidos, a las 4:30 AM
        scheduler.add_job(
            _cerrar_seguimientos_vencidos,
            'cron',
            hour=4,
            minute=30,
            id='cerrar_seguimientos_vencidos',
            name='Cerrar seguimientos bimensuales muy vencidos',
            replace_existing=True,
            misfire_grace_time=600,
            coalesce=True,
        )

        # DESHABILITADO: Polla Mundial (Mundial 2026 terminó). Reactivar en la
        # próxima copa comentando/eliminando este bloque y descomentando los
        # scheduler.add_job de abajo.
        #
        # scheduler.add_job(
        #     _actualizar_resultados_mundial,
        #     'cron', minute='*/5',
        #     id='actualizar_resultados_mundial',
        #     name='Actualizar resultados Polla Mundial',
        #     replace_existing=True, misfire_grace_time=120, coalesce=True,
        # )
        # scheduler.add_job(
        #     _actualizar_fixture_mundial,
        #     'cron', hour=5, minute=30,
        #     id='actualizar_fixture_mundial',
        #     name='Actualizar fixture y equipos TBD Polla Mundial',
        #     replace_existing=True, misfire_grace_time=3600, coalesce=True,
        # )

        # Recordatorio de sesiones de capacitación: cada 10 min chequea
        # sesiones que arrancan en <=24h o <=30min y avisa vía push a los
        # inscritos que no hayan sido notificados aún.
        scheduler.add_job(
            _recordatorios_sesiones_capacitacion,
            'interval',
            minutes=10,
            id='recordatorios_sesiones',
            name='Recordatorios de sesiones de capacitación',
            replace_existing=True,
            misfire_grace_time=300,
            coalesce=True,
        )

        # Recordatorio a jefes de registrar la asistencia del equipo.
        # Corre L-V a las 8:00 (arranque de jornada). Solo dispara push si el
        # jefe no tiene NINGÚN registro de su equipo hoy y hoy es día hábil
        # (excluye festivos oficiales).
        scheduler.add_job(
            _recordar_asistencia_jefes,
            'cron',
            day_of_week='mon-fri', hour=8, minute=0,
            id='recordar_asistencia_jefes',
            name='Recordatorio asistencia a jefes',
            replace_existing=True,
            misfire_grace_time=1800,
            coalesce=True,
        )

        # Alertas SENA a RRHH: cuota incompleta + aprendices próximos a vencer.
        # Corre L-V a las 9:00. Idempotente por día.
        scheduler.add_job(
            _alertas_aprendices_sena,
            'cron',
            day_of_week='mon-fri', hour=9, minute=0,
            id='alertas_aprendices_sena',
            name='Alertas SENA: cuota + vencimientos',
            replace_existing=True,
            misfire_grace_time=1800,
            coalesce=True,
        )

        # Recordatorio SMMLV en enero: si el año actual no está registrado
        # en SalarioMinimoAnual, avisar a RRHH. Corre los primeros 20 días
        # de enero a las 10:00 (una vez al día — idempotente por día).
        scheduler.add_job(
            _recordar_actualizar_smmlv,
            'cron',
            month=1, day='1-20', hour=10, minute=0,
            id='recordar_smmlv',
            name='Recordatorio actualizar SMMLV',
            replace_existing=True,
            misfire_grace_time=3600,
            coalesce=True,
        )

        # Encuestas: recordatorio 24h antes del vencimiento + auto-cierre.
        # Corre diario 7:00 AM.
        scheduler.add_job(
            _encuestas_mantenimiento_diario,
            'cron',
            hour=7, minute=0,
            id='encuestas_mantenimiento',
            name='Encuestas: recordatorios y auto-cierre',
            replace_existing=True,
            misfire_grace_time=3600,
            coalesce=True,
        )

        # Limpieza de notificaciones antiguas: domingos 3:30 AM.
        # Elimina leídas con >30 días y no leídas con >90 días.
        scheduler.add_job(
            _limpiar_notificaciones_antiguas,
            'cron',
            day_of_week='sun', hour=3, minute=30,
            id='limpiar_notificaciones',
            name='Limpiar notificaciones antiguas',
            replace_existing=True,
            misfire_grace_time=3600,
            coalesce=True,
        )

        # Documentos por vencer: aviso a 30 y 7 días y el día del vencimiento.
        scheduler.add_job(
            _avisar_vencimientos_documentos,
            'cron',
            hour=8, minute=30,
            id='vencimientos_documentos',
            name='Avisar documentos por vencer',
            replace_existing=True,
            misfire_grace_time=3600,
            coalesce=True,
        )

        # Borrado de publicaciones y anuncios vencidos de la cartelera:
        # domingos 3:45 AM. El feed ya las oculta al vencer; esto libera la
        # base y las imágenes en S3.
        scheduler.add_job(
            _limpiar_publicaciones_expiradas,
            'cron',
            day_of_week='sun', hour=3, minute=45,
            id='limpiar_publicaciones',
            name='Borrar publicaciones vencidas de la cartelera',
            replace_existing=True,
            misfire_grace_time=3600,
            coalesce=True,
        )

        # Saldos de vacaciones: diario 2:45 AM, después del cierre de Odoo (2:00).
        # next_run_time: también al arrancar, por si un despliegue se saltó la hora.
        scheduler.add_job(
            _sincronizar_saldos_vacaciones,
            'cron',
            hour=2, minute=45, timezone='America/Bogota',
            id='saldos_vacaciones',
            name='Traer de Odoo los saldos de vacaciones',
            next_run_time=timezone.now() + timedelta(minutes=2),
            replace_existing=True,
            misfire_grace_time=3600,
            coalesce=True,
        )

        scheduler.start()

        logger.info('✅ Scheduler iniciado exitosamente')
        logger.info('Tareas programadas:')
        logger.info('  - 02:00 AM: Asignar evaluaciones de período de prueba')
        logger.info('  - 02:15 AM: Activar empleados completados')
        logger.info('  - 03:00 AM (día 1): Limpiar logs de auditoría antiguos')
        logger.info('  - 04:00 AM: Enviar recordatorios de evaluaciones pendientes')
        logger.info('  - 04:15 AM: Enviar recordatorios de seguimientos bimensuales')
        logger.info('  - 04:30 AM: Cerrar seguimientos bimensuales muy vencidos')
        logger.info('  - 07:30 AM: Alertas de documentos de vehículos')
        logger.info('  - 07:35 AM: Alertas de licencias de conducción')
        logger.info('  - cada 6 h: Sincronizar flota con Odoo')
        logger.info('  - 08:00 (L-V, no festivos): Recordatorio de asistencia a jefes')
        logger.info('  - 09:00 (L-V): Alertas SENA (cuota + vencimientos aprendices)')
        logger.info('  - 10:00 (enero 1-20): Recordatorio actualizar SMMLV del año')
        logger.info('  - 07:00 (diario): Encuestas — recordatorio 24h y auto-cierre')
        logger.info('  - 03:30 AM (domingos): Limpieza de notificaciones antiguas')
        logger.info('  - 03:45 AM (domingos): Borrar publicaciones vencidas de la cartelera')
        logger.info('  - 08:30 (diario): Avisar documentos por vencer')
        # (Polla Mundial deshabilitada — Mundial 2026 terminado)

        return scheduler

    except Exception as e:
        logger.error(f'❌ Error al iniciar scheduler: {e}', exc_info=True)
        return None


def stop_scheduler():
    """Detiene el planificador de tareas."""
    global scheduler

    if scheduler and scheduler.running:
        try:
            scheduler.shutdown(wait=False)
            logger.info('Scheduler detenido')
        except Exception as e:
            logger.error(f'Error al detener scheduler: {e}')


def _asignar_evaluaciones_periodo_prueba():
    """
    Ejecuta el comando de asignación de evaluaciones de período de prueba.

    Este comando:
    - Busca empleados en estado 'p-prue' con 30-60 días de servicio
    - Verifica que no tengan evaluación ya asignada
    - Asigna la evaluación de período de prueba al jefe directo
    - Establece vencimiento de 15 días
    """
    try:
        logger.info('🔄 Iniciando asignación de evaluaciones de período de prueba...')

        call_command(
            'asignar_evaluaciones_periodo_prueba',
            '--dias-minimos', '30',
            '--dias-maximos', '60'
        )

        logger.info('✅ Asignación de evaluaciones completada')

    except Exception as e:
        logger.error(
            f'❌ Error en asignación de evaluaciones: {e}',
            exc_info=True
        )


def _activar_empleados_prueba():
    """
    Ejecuta el comando de activación de empleados de período de prueba.

    Este comando:
    - Busca empleados en estado 'p-prue' con más de 60 días de servicio
    - Verifica que tengan evaluación de período de prueba completada
    - Valida que el puntaje sea satisfactorio (≥ 14/21 puntos)
    - Cambia el estado a ACTIVO
    """
    try:
        logger.info('🔄 Iniciando activación de empleados de período de prueba...')

        call_command(
            'activar_empleados_prueba',
            '--dias-periodo', '60'
        )

        logger.info('✅ Activación de empleados completada')

    except Exception as e:
        logger.error(
            f'❌ Error en activación de empleados: {e}',
            exc_info=True
        )


def _limpiar_logs_antiguos():
    """
    Ejecuta el comando de limpieza de logs de auditoría antiguos.

    Este comando:
    - Busca logs con más de 730 días (2 años) de antigüedad
    - Elimina los registros antiguos para mantener la BD optimizada
    - Registra estadísticas de la operación
    """
    try:
        logger.info('🔄 Iniciando limpieza de logs de auditoría antiguos...')

        call_command(
            'limpiar_logs_antiguos',
            '--dias', '730'
        )

        logger.info('✅ Limpieza de logs completada')

    except Exception as e:
        logger.error(
            f'❌ Error en limpieza de logs: {e}',
            exc_info=True
        )


def _enviar_recordatorios_evaluaciones():
    """
    Ejecuta el comando de envío de recordatorios de evaluaciones pendientes.

    Este comando:
    - Busca evaluaciones en estado 'pendiente' hace 3+ días sin actividad
    - Verifica la última notificación enviada para evitar spam
    - Envía recordatorios al empleado evaluado y al evaluador (jefe directo)
    - Las notificaciones aparecen en el sistema para revisión
    """
    try:
        logger.info('🔄 Iniciando envío de recordatorios de evaluaciones...')

        call_command(
            'enviar_recordatorios_evaluaciones',
            '--dias', '3'
        )

        logger.info('✅ Recordatorios de evaluaciones enviados')

    except Exception as e:
        logger.error(
            f'❌ Error al enviar recordatorios de evaluaciones: {e}',
            exc_info=True
        )


def _sincronizar_vehiculos():
    """
    Refresca la flota desde Odoo y reintenta las asignaciones pendientes.

    Odoo administra el maestro de vehículos; aquí se copian las altas, las
    bajas y los datos de identificación. Los documentos y vencimientos son
    de SIGHU y no se tocan.
    """
    try:
        logger.info('🔄 Sincronizando flota con Odoo...')

        call_command('sincronizar_vehiculos')

        logger.info('✅ Flota sincronizada')

    except Exception as e:
        logger.error(f'❌ Error al sincronizar la flota: {e}', exc_info=True)


def _enviar_cierres_contabilidad():
    """
    Manda a la contabilidad de Odoo los cierres de gastos que no llegaron.

    El envío se intenta al cerrar la cuenta; esto recoge lo que falló por
    red o porque Odoo estaba caído. Los que Odoo rechazó a propósito no se
    reintentan: se resuelven a mano desde el detalle del cierre.

    Ver apps/transporte/management/commands/enviar_cierres_contabilidad.py
    """
    try:
        logger.info('🔄 Enviando cierres de gastos a Odoo...')

        call_command('enviar_cierres_contabilidad')

        logger.info('✅ Cierres de gastos al día')

    except Exception as e:
        logger.error(f'❌ Error al enviar cierres de gastos: {e}', exc_info=True)


def _avisar_servicios_asignados():
    """
    Avisa a los conductores de los servicios y viajes recién asignados.

    Corre cada 2 minutos, así que no escribe nada en el log cuando no hay
    novedades: el comando solo registra lo que avisa y los errores.
    Ver apps/transporte/management/commands/avisar_servicios_asignados.py
    """
    try:
        call_command('avisar_servicios_asignados', stdout=_Silencio())
    except Exception as e:
        logger.error(f'❌ Error al avisar servicios asignados: {e}',
                     exc_info=True)


class _Silencio:
    """Un stdout que no imprime: el comando corre cada 2 minutos."""
    def write(self, *args, **kwargs):
        pass

    def flush(self):
        pass


def _alertar_licencias_conductores():
    """
    Avisa de las licencias de conducción vencidas o próximas a vencer.

    Ver apps/transporte/management/commands/alertar_licencias_conductores.py
    """
    try:
        logger.info('🔄 Revisando licencias de conducción...')
        call_command('alertar_licencias_conductores')
        logger.info('✅ Alertas de licencias de conducción enviadas')
    except Exception as e:
        logger.error(f'❌ Error al alertar licencias de conducción: {e}',
                     exc_info=True)


def _alertar_documentos_vehiculos():
    """
    Avisa de los documentos de vehículos vencidos o próximos a vencer.

    Notifica al conductor del vehículo, a su jefe directo y al jefe de este.
    Solo en hitos (30, 15, 7, 3 y 1 día antes, el día del vencimiento y luego
    semanalmente), para no repetir el mismo aviso cada mañana.
    """
    try:
        logger.info('🔄 Revisando documentos de vehículos...')

        call_command('alertar_documentos_vehiculos')

        logger.info('✅ Alertas de documentos de vehículos enviadas')

    except Exception as e:
        logger.error(
            f'❌ Error al alertar documentos de vehículos: {e}',
            exc_info=True
        )


def _cerrar_seguimientos_vencidos():
    """
    Cierra sin calificación los seguimientos bimensuales que llevan más de
    6 meses vencidos.

    Un bimestre que nadie diligenció en medio año ya no se puede medir, y
    mientras siga abierto deja trabado al resto del plan. Se cierra marcado
    como cerrado por el sistema, sin calificación, para que el plan pueda
    llegar a su evaluación final con los bimestres que sí se registraron.
    """
    try:
        logger.info('🔄 Cerrando seguimientos bimensuales muy vencidos...')

        call_command('cerrar_seguimientos_vencidos', '--meses', '6')

        logger.info('✅ Cierre de seguimientos vencidos completado')

    except Exception as e:
        logger.error(
            f'❌ Error al cerrar seguimientos vencidos: {e}',
            exc_info=True
        )


def _enviar_recordatorios_seguimientos():
    """
    Ejecuta el comando de envío de recordatorios de seguimientos bimensuales.

    Este comando:
    - Busca seguimientos bimensuales pendientes próximos a vencer (5 días antes)
    - Verifica la última notificación enviada para evitar spam
    - Envía recordatorios al supervisor y al empleado evaluado
    - Marca como 'atrasado' los seguimientos que pasaron su fecha límite
    """
    try:
        logger.info('🔄 Iniciando envío de recordatorios de seguimientos bimensuales...')

        call_command(
            'enviar_recordatorios_seguimientos',
            '--dias-anticipacion', '5',
            '--marcar-atrasados'
        )

        logger.info('✅ Recordatorios de seguimientos enviados y seguimientos atrasados actualizados')

    except Exception as e:
        logger.error(
            f'❌ Error al enviar recordatorios de seguimientos: {e}',
            exc_info=True
        )


def _actualizar_resultados_mundial():
    """
    Actualiza resultados de partidos finalizados y recalcula puntos (cada 5 min).

    El comando filtra solo partidos en su ventana de finalización, así que cuando
    no hay partidos terminando no consume API. Es el job de baja latencia: refleja
    el resultado y los puntos de las predicciones a los pocos minutos del pitazo final.

    Corre dentro del servicio Railway, por lo que Django y la red privada están
    disponibles — a diferencia del workflow de GitHub Actions que fallaba en un
    runner externo sin dependencias.
    """
    try:
        logger.info('🔄 Iniciando actualización de resultados Polla Mundial...')
        call_command('actualizar_resultados_mundial', '--verbose')
        logger.info('✅ Resultados Polla Mundial actualizados')
    except Exception as e:
        logger.error(
            f'❌ Error en actualización de resultados Polla Mundial: {e}',
            exc_info=True
        )


def _actualizar_fixture_mundial():
    """
    Actualiza fixture y equipos TBD una vez al día (ahorro de API).

    Estos comandos consumen API en cada corrida (importar siempre hace 1 request;
    equipos TBD hace 1 por cada partido pendiente de definir), por eso van en un
    job diario en vez de cada 5 min:
    1. actualizar_equipos_tbd: resuelve equipos de eliminatorias ya clasificados
    2. importar_partidos_mundial: re-sincroniza el fixture (cambios de calendario)

    Como los equipos de cada ronda se definen al terminar la ronda anterior (con
    días de margen antes de jugarse), una actualización diaria es suficiente.
    """
    try:
        logger.info('🔄 Iniciando actualización de fixture/equipos TBD Polla Mundial...')

        try:
            call_command('actualizar_equipos_tbd')
        except Exception as e:
            logger.warning(f'⚠️ Error actualizando equipos TBD (continuando): {e}')

        try:
            call_command('importar_partidos_mundial', '--season=2026', '--force')
        except Exception as e:
            logger.warning(f'⚠️ Sin nuevos partidos o error importando (continuando): {e}')

        logger.info('✅ Fixture/equipos TBD Polla Mundial actualizado')

    except Exception as e:
        logger.error(
            f'❌ Error en actualización de fixture Polla Mundial: {e}',
            exc_info=True
        )


def get_scheduler_status():
    """
    Obtiene el estado actual del scheduler.

    Returns:
        dict: Información sobre el estado del scheduler y tareas programadas
    """
    global scheduler

    status = {
        'running': scheduler is not None and scheduler.running,
        'next_run_times': []
    }

    if scheduler and scheduler.running:
        for job in scheduler.get_jobs():
            status['next_run_times'].append({
                'nombre': job.name,
                'siguiente_ejecucion': str(job.next_run_time),
            })

    return status


def _recordatorios_sesiones_capacitacion():
    """Envía push a los inscritos cuando su sesión arranca en <=24h y en <=30min.

    Idempotente: marca en `Notificacion.datos_adicionales` qué ventana ya se
    notificó para no duplicar. Corre cada 10 min.
    """
    from datetime import datetime, timedelta, time
    from django.utils import timezone as django_tz
    from apps.training.models import SesionCapacitacion, InscripcionCapacitacion
    from apps.notifications.models import Notificacion
    from apps.notifications.push_utils import send_push

    ahora = datetime.now()
    ventana_24h_desde = ahora + timedelta(hours=23, minutes=45)
    ventana_24h_hasta = ahora + timedelta(hours=24, minutes=15)
    ventana_30m_desde = ahora + timedelta(minutes=20)
    ventana_30m_hasta = ahora + timedelta(minutes=40)

    sesiones = SesionCapacitacion.objects.filter(
        estado__in=('programada', 'en_curso'),
    ).select_related('capacitacion')

    enviadas = 0
    for sesion in sesiones:
        inicio = datetime.combine(sesion.fecha_inicio, sesion.hora_inicio or time.min)
        for tag_kind, desde, hasta, mensaje in (
            ('24h', ventana_24h_desde, ventana_24h_hasta,
             f'Tu sesión "{sesion.capacitacion.nombre}" ({sesion.codigo}) es mañana '
             f'a las {(sesion.hora_inicio.strftime("%H:%M") if sesion.hora_inicio else "primera hora")} en {sesion.lugar}.'),
            ('30m', ventana_30m_desde, ventana_30m_hasta,
             f'Tu sesión "{sesion.capacitacion.nombre}" empieza en menos de 30 min '
             f'en {sesion.lugar}.'),
        ):
            if not (desde <= inicio <= hasta):
                continue
            for insc in InscripcionCapacitacion.objects.filter(
                sesion=sesion,
            ).select_related('empleado__usuario'):
                if insc.empleado is None or insc.empleado.usuario is None:
                    continue
                tag = f'sesion-{sesion.pk}-{tag_kind}'
                # Idempotencia: si ya hay una notif con este tag para este user, saltar
                ya_enviada = Notificacion.objects.filter(
                    usuario=insc.empleado.usuario,
                    datos_adicionales__contains={'push_tag': tag},
                ).exists()
                if ya_enviada:
                    continue
                enviadas_i, _ = send_push(
                    insc.empleado.usuario,
                    'Sesión de capacitación',
                    mensaje,
                    url=f'/capacitaciones/sesiones/{sesion.pk}/',
                    tag=tag,
                    tag_group='sesion-capacitacion',
                    actions=[
                        {'action': 'ver', 'title': 'Ver sesión'},
                    ],
                    action_urls={'ver': f'/capacitaciones/sesiones/{sesion.pk}/'},
                )
                Notificacion.objects.create(
                    usuario=insc.empleado.usuario,
                    titulo='Sesión de capacitación',
                    mensaje=mensaje,
                    datos_adicionales={'push_tag': tag, 'sesion_id': str(sesion.pk)},
                )
                if enviadas_i:
                    enviadas += 1
    if enviadas:
        logger.info(f'Recordatorios sesiones capacitación: {enviadas} push enviadas.')


def _recordar_asistencia_jefes():
    """Envía push a los jefes que hoy no han registrado NINGÚN dato de asistencia
    de su equipo. Solo corre en días hábiles (L-V no festivos). Idempotente
    por día vía tag en Notificacion.datos_adicionales.
    """
    from datetime import date as _date
    from apps.employees.models import AsistenciaDiaria, Empleado, HistorialCargo
    from apps.employees.utils.dias_habiles import es_festivo_oficial
    from apps.notifications.models import Notificacion, TipoNotificacion
    from apps.notifications.push_utils import send_push

    hoy = _date.today()
    if hoy.weekday() >= 5 or es_festivo_oficial(hoy):
        logger.info('Hoy no es día laboral — no se envía recordatorio a jefes.')
        return

    tipo_notif, _ = TipoNotificacion.objects.get_or_create(
        codigo='recordatorio_asistencia',
        defaults={
            'nombre': 'Recordatorio de asistencia del equipo',
            'descripcion': 'Aviso al jefe cuando no ha registrado la asistencia de su equipo en el día.',
            'plantilla_titulo': 'Falta registrar la asistencia de tu equipo',
            'plantilla_mensaje': 'Aún no has registrado la asistencia hoy.',
            'enviar_email': False,
            'enviar_push': True,
            'activo': True,
        },
    )

    # Jefes activos: empleados que son jefe_directo de al menos un
    # HistorialCargo activo. Reuso el mismo criterio que el reporte RRHH.
    jefes_ids = HistorialCargo.objects.filter(
        activo=True, jefe_directo__isnull=False,
    ).values_list('jefe_directo', flat=True).distinct()
    # Solo excluimos a quienes NO gestionan asistencia (típicamente el
    # gerente). Los directores SÍ deben recibir el recordatorio para
    # registrar la asistencia de su equipo.
    jefes = Empleado.objects.filter(
        pk__in=list(jefes_ids),
        usuario__isnull=False, usuario__is_active=True,
    ).exclude(
        historialcargo__activo=True,
        historialcargo__cargo__excluido_gestion_asistencia=True,
    ).select_related('usuario')

    enviadas = 0
    saltados_ya_notificados = 0
    saltados_ya_registro = 0
    for jefe in jefes:
        # ¿Su equipo tiene AL MENOS 1 registro hoy?
        tiene_registro = AsistenciaDiaria.objects.filter(
            fecha=hoy,
            empleado__historialcargo__activo=True,
            empleado__historialcargo__jefe_directo=jefe,
        ).exists()
        if tiene_registro:
            saltados_ya_registro += 1
            continue

        # ¿Tiene subordinados activos (elegibles para registro)?
        # Si no tiene equipo elegible hoy, no molestar.
        tiene_equipo = Empleado.objects.filter(
            historialcargo__activo=True,
            historialcargo__jefe_directo=jefe,
            estado__codigo__in=['999', 'p-prue'],
        ).exists()
        if not tiene_equipo:
            continue

        # Idempotencia: no repetir si ya se envió hoy
        tag = f'asistencia-recordatorio-{jefe.pk}-{hoy.isoformat()}'
        ya = Notificacion.objects.filter(
            usuario=jefe.usuario,
            datos_adicionales__contains={'push_tag': tag},
        ).exists()
        if ya:
            saltados_ya_notificados += 1
            continue

        titulo = 'Recuerda registrar la asistencia de tu equipo'
        cuerpo = (
            f'Hoy {hoy:%d/%m/%Y} debes registrar la asistencia de tu equipo. '
            f'Puedes hacerlo desde el módulo de asistencia.'
        )
        enviadas_i, _ = send_push(
            jefe.usuario, titulo, cuerpo,
            url='/empleados/asistencia/',
            tag=tag,
            tag_group='asistencia-recordatorio',
            actions=[{'action': 'ir', 'title': 'Ir a registrar'}],
            action_urls={'ir': '/empleados/asistencia/'},
        )
        Notificacion.objects.create(
            usuario=jefe.usuario,
            tipo_notificacion=tipo_notif,
            titulo=titulo,
            mensaje=cuerpo,
            datos_adicionales={'push_tag': tag, 'jefe_id': str(jefe.pk), 'fecha': hoy.isoformat()},
        )
        if enviadas_i:
            enviadas += 1

    logger.info(
        f'Recordatorio asistencia a jefes: {enviadas} push enviadas · '
        f'{saltados_ya_registro} con registro · {saltados_ya_notificados} ya notificados hoy.'
    )


def _alertas_aprendices_sena():
    """Envía push a RRHH (staff) sobre estado SENA. Corre L-V a las 9am.

    Dos tipos de alerta:
    1. Cuota incompleta: si hay resolución vigente y faltan aprendices.
    2. Aprendices próximos a vencer (≤ 60 días para fin estimado).

    Idempotente por día vía tag en Notificacion.datos_adicionales — cada
    alerta se envía una sola vez al día por destinatario.
    """
    from datetime import date as _date
    from django.contrib.auth import get_user_model
    from apps.reports.aprendices_sena import calcular_estado
    from apps.notifications.models import Notificacion, TipoNotificacion
    from apps.notifications.push_utils import send_push

    hoy = _date.today()
    estado = calcular_estado(hoy)

    tipo_notif, _ = TipoNotificacion.objects.get_or_create(
        codigo='alerta_sena',
        defaults={
            'nombre': 'Alertas SENA',
            'descripcion': 'Cuota SENA incompleta o aprendices próximos a terminar.',
            'plantilla_titulo': 'Alerta SENA',
            'plantilla_mensaje': 'Revisar cuota de aprendices.',
            'enviar_email': False,
            'enviar_push': True,
            'activo': True,
        },
    )

    User = get_user_model()
    destinatarios = User.objects.filter(is_active=True, is_staff=True)
    if not destinatarios.exists():
        logger.info('Alertas SENA: sin usuarios staff activos, no se envía nada.')
        return

    enviadas_cuota = 0
    enviadas_venc = 0

    # -- Alerta 1: cuota incompleta ---------------------------------------
    if estado.resolucion and not estado.cumple:
        titulo = f'Cuota SENA incompleta: faltan {estado.faltantes} aprendiz(es)'
        cuerpo = (
            f'Actual: {estado.aprendices_actuales}/{estado.cuota_requerida}. '
            f'Sanción mensual estimada: ${estado.sancion_mensual_estimada:,.0f}.'
        ).replace(',', '.')
        for u in destinatarios:
            tag = f'sena-cuota-{u.pk}-{hoy.isoformat()}'
            if Notificacion.objects.filter(
                usuario=u, datos_adicionales__contains={'push_tag': tag},
            ).exists():
                continue
            envi, _ = send_push(
                u, titulo, cuerpo,
                url='/reportes/aprendices-sena/',
                tag=tag, tag_group='sena-cuota',
                actions=[{'action': 'ver', 'title': 'Ver detalle'}],
                action_urls={'ver': '/reportes/aprendices-sena/'},
            )
            Notificacion.objects.create(
                usuario=u, tipo_notificacion=tipo_notif,
                titulo=titulo, mensaje=cuerpo,
                datos_adicionales={'push_tag': tag, 'fecha': hoy.isoformat(),
                                   'tipo': 'cuota', 'faltantes': estado.faltantes},
            )
            if envi:
                enviadas_cuota += 1

    # -- Alerta 2: aprendices próximos a vencer ---------------------------
    for a in estado.proximos_a_vencer:
        titulo = f'Aprendiz SENA termina en {a.dias_restantes} días'
        cuerpo = (
            f'{a.empleado.nombre_completo} ({a.cargo.nombre}) termina el '
            f'{a.fecha_fin_estimada:%d/%m/%Y}. Planifica su reemplazo.'
        )
        for u in destinatarios:
            tag = f'sena-venc-{a.empleado.pk}-{u.pk}-{hoy.isoformat()}'
            if Notificacion.objects.filter(
                usuario=u, datos_adicionales__contains={'push_tag': tag},
            ).exists():
                continue
            envi, _ = send_push(
                u, titulo, cuerpo,
                url='/reportes/aprendices-sena/',
                tag=tag, tag_group='sena-venc',
            )
            Notificacion.objects.create(
                usuario=u, tipo_notificacion=tipo_notif,
                titulo=titulo, mensaje=cuerpo,
                datos_adicionales={'push_tag': tag, 'fecha': hoy.isoformat(),
                                   'tipo': 'vencimiento',
                                   'empleado_id': str(a.empleado.pk),
                                   'dias_restantes': a.dias_restantes},
            )
            if envi:
                enviadas_venc += 1

    # -- Alerta 3: reemplazos por conseguir (aprendices salen en <=30 días) --
    enviadas_reemp = 0
    if estado.reemplazos_faltantes > 0:
        titulo = f'Faltan {estado.reemplazos_faltantes} aprendiz(es) por conseguir'
        cuerpo = (
            f'{len(estado.salidas_proximas)} aprendices terminan en los próximos 30 días '
            f'y solo hay {estado.reemplazos_conseguidos} candidato(s) identificado(s). '
            f'Actualiza el contador cuando consigas más.'
        )
        for u in destinatarios:
            tag = f'sena-reemp-{u.pk}-{hoy.isoformat()}'
            if Notificacion.objects.filter(
                usuario=u, datos_adicionales__contains={'push_tag': tag},
            ).exists():
                continue
            envi, _ = send_push(
                u, titulo, cuerpo,
                url='/reportes/aprendices-sena/',
                tag=tag, tag_group='sena-reemp',
                actions=[{'action': 'ir', 'title': 'Actualizar'}],
                action_urls={'ir': '/reportes/aprendices-sena/'},
            )
            Notificacion.objects.create(
                usuario=u, tipo_notificacion=tipo_notif,
                titulo=titulo, mensaje=cuerpo,
                datos_adicionales={'push_tag': tag, 'fecha': hoy.isoformat(),
                                   'tipo': 'reemplazos',
                                   'faltantes': estado.reemplazos_faltantes,
                                   'requeridos': len(estado.salidas_proximas)},
            )
            if envi:
                enviadas_reemp += 1

    logger.info(
        f'Alertas SENA enviadas: cuota={enviadas_cuota} '
        f'vencimientos={enviadas_venc} reemplazos={enviadas_reemp}'
    )


def _recordar_actualizar_smmlv():
    """Alerta a RRHH en enero cuando el SMMLV del año en curso aún no está
    registrado en la BD. Idempotente por día vía tag en Notificacion.
    """
    from datetime import date as _date
    from django.contrib.auth import get_user_model
    from apps.organizational.models import SalarioMinimoAnual
    from apps.notifications.models import Notificacion, TipoNotificacion
    from apps.notifications.push_utils import send_push

    hoy = _date.today()
    if SalarioMinimoAnual.objects.filter(year=hoy.year).exists():
        return  # ya está actualizado

    tipo_notif, _ = TipoNotificacion.objects.get_or_create(
        codigo='smmlv_pendiente',
        defaults={
            'nombre': 'SMMLV pendiente de actualizar',
            'descripcion': 'El SMMLV del año en curso no está registrado.',
            'plantilla_titulo': 'Actualizar SMMLV',
            'plantilla_mensaje': 'Registrar el nuevo SMMLV del año.',
            'enviar_email': False,
            'enviar_push': True,
            'activo': True,
        },
    )

    User = get_user_model()
    staff = User.objects.filter(is_active=True, is_superuser=True)
    if not staff.exists():
        staff = User.objects.filter(is_active=True, is_staff=True)

    titulo = f'Actualiza el SMMLV {hoy.year}'
    cuerpo = (
        f'El decreto del salario mínimo {hoy.year} aún no está registrado. '
        f'Cálculos legales (sanción SENA, etc.) siguen usando el último año conocido.'
    )
    enviados = 0
    for u in staff:
        tag = f'smmlv-recordar-{hoy.year}-{u.pk}-{hoy.isoformat()}'
        if Notificacion.objects.filter(
            usuario=u, datos_adicionales__contains={'push_tag': tag},
        ).exists():
            continue
        envi, _ = send_push(
            u, titulo, cuerpo,
            url='/admin/organizational/salariominimoanual/add/',
            tag=tag, tag_group='smmlv',
            actions=[{'action': 'ir', 'title': 'Registrar ahora'}],
            action_urls={'ir': '/admin/organizational/salariominimoanual/add/'},
        )
        Notificacion.objects.create(
            usuario=u, tipo_notificacion=tipo_notif,
            titulo=titulo, mensaje=cuerpo,
            datos_adicionales={'push_tag': tag, 'fecha': hoy.isoformat(), 'year': hoy.year},
        )
        if envi:
            enviados += 1
    logger.info(f'Recordatorio SMMLV enero: {enviados} push enviadas.')


def _encuestas_mantenimiento_diario():
    """Corre diario a las 7 AM.

    1) Cierra (activa=False) las encuestas cuya fecha_fin ya pasó.
    2) Avisos (apps/surveys/avisos.py): publicación de las que abren hoy,
       recordatorio a mitad de plazo y en la víspera del cierre, con aviso a
       los jefes de quienes siguen pendientes. Idempotente por día.
    """
    from datetime import date as _date
    from apps.surveys import avisos
    from apps.surveys.models import Encuesta

    hoy = _date.today()

    cerradas = Encuesta.objects.filter(
        activa=True, fecha_fin__lt=hoy,
    ).update(activa=False)
    avisos.mantenimiento_diario(hoy)
    logger.info(f'Encuestas mantenimiento: {cerradas} cerradas.')


def _limpiar_notificaciones_antiguas():
    """Corre los domingos a las 3:30 AM.

    Elimina notificaciones leídas con más de 30 días desde fecha_leida y
    no leídas con más de 90 días desde fecha_creacion. Evita acumulación
    indefinida en la tabla de notificaciones.
    """
    try:
        call_command('limpiar_notificaciones_antiguas', '--apply')
        logger.info('Limpieza de notificaciones antiguas completada.')
    except Exception as exc:
        logger.error(f'Error en limpieza de notificaciones: {exc}', exc_info=True)


def _limpiar_publicaciones_expiradas():
    """Corre los domingos a las 3:45 AM.

    Borra las publicaciones de empleados que pasaron sus 30 días y los anuncios
    cuya fecha_fin ya pasó, junto con sus imágenes.
    """
    try:
        call_command('limpiar_publicaciones_expiradas')
        logger.info('Limpieza de publicaciones vencidas completada.')
    except Exception as exc:
        logger.error(f'Error en limpieza de publicaciones: {exc}', exc_info=True)


def _sincronizar_saldos_vacaciones():
    """Corre diario a las 2:45 AM y al arrancar el scheduler."""
    try:
        from apps.employees.vacaciones_carta import fijar_cartas_pendientes
        from apps.integraciones.odoo.services import sincronizar_saldos_vacaciones
        # Primero las cartas: se calculan con el saldo más cercano a su época,
        # y la sincronización lo reemplaza por el de hoy.
        fijar_cartas_pendientes()
        total = sincronizar_saldos_vacaciones()
        logger.info(f'Saldos de vacaciones actualizados: {total}')
    except Exception as exc:
        logger.error(f'Error trayendo saldos de vacaciones: {exc}', exc_info=True)


def _avisar_vencimientos_documentos():
    """Corre diario a las 8:30. Ver apps/documents/vencimientos.py."""
    try:
        from apps.documents.vencimientos import avisar_vencimientos
        avisar_vencimientos()
    except Exception as exc:
        logger.error(f'Error avisando vencimientos de documentos: {exc}', exc_info=True)
