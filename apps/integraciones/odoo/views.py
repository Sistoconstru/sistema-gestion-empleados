import logging
import os

from django.utils.dateparse import parse_datetime
from django.db.models import Q
from rest_framework import mixins, viewsets, status
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.employees.models import Empleado
from apps.employees.vacaciones_carta import solicitud_cambio_en_odoo

from .auth import OdooServiceTokenAuthentication
from .serializers import OdooEmpleadoSerializer

logger = logging.getLogger(__name__)


class OdooPagination(PageNumberPagination):
    page_size = 100
    page_size_query_param = 'page_size'
    max_page_size = 500


class OdooEmpleadoViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Endpoint read-only para que Odoo sincronice empleados.

    Contrato: docs/INTEGRACION_ODOO.md §3.3 y §3.4.
    """
    authentication_classes = [OdooServiceTokenAuthentication]
    permission_classes = [IsAuthenticated]
    serializer_class = OdooEmpleadoSerializer
    pagination_class = OdooPagination
    lookup_field = 'id'

    def get_queryset(self):
        qs = Empleado.objects.select_related(
            'tipo_documento', 'estado', 'sede', 'escolaridad',
            'ciudad_nacimiento__departamento',
        ).prefetch_related(
            'historialcargo_set__cargo__area',
            'historialcargo_set__jefe_directo',
        )

        # Por defecto INCLUIMOS inactivos: el pull es la red de seguridad cuando el
        # push síncrono falla, y los cambios de estado (activo↔inactivo/retirado)
        # tienen que poder reconciliarse desde aquí. Odoo decide qué hacer con
        # cada estado vía empleado.estado.codigo en el payload.
        # `?incluir_inactivos=false` se mantiene como opt-out por compatibilidad.
        incluir_inactivos = self.request.query_params.get('incluir_inactivos', 'true').lower() == 'true'
        if not incluir_inactivos:
            qs = qs.filter(estado__permite_acceso_sistema=True)

        modified_since_raw = self.request.query_params.get('modified_since')
        if modified_since_raw:
            modified_since = parse_datetime(modified_since_raw)
            if modified_since:
                qs = qs.filter(
                    Q(fecha_actualizacion__gte=modified_since)
                    | Q(historialcargo__fecha_actualizacion__gte=modified_since, historialcargo__activo=True)
                ).distinct()

        return qs.order_by('fecha_actualizacion')


class OdooHealthcheckView(APIView):
    """Endpoint público para que Odoo verifique conectividad antes del cron."""
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        return Response({'status': 'ok'}, status=status.HTTP_200_OK)


# Mapeo del valor `estado` que envía Odoo → estado_local en SIGHU.
# Solo aceptamos los tres eventos terminales: aprobada, rechazada, cancelada.
ESTADO_ODOO_A_SIGHU = {
    'aprobada': 'aprobada_rrhh',
    'rechazada': 'rechazada_rrhh',
    'cancelada': 'cancelada_rrhh',
}

# Mapa (tipo_solicitud, estado_local) → código del TipoNotificacion.
# Ver migraciones notifications.0002_tipos_vacaciones y 0003_tipos_compensacion.
ESTADO_A_TIPO_NOTIFICACION = {
    ('tiempo', 'aprobada_rrhh'): 'vacacion_aprobada',
    ('tiempo', 'rechazada_rrhh'): 'vacacion_rechazada',
    ('tiempo', 'cancelada_rrhh'): 'vacacion_cancelada',
    ('pago_dinero', 'aprobada_rrhh'): 'vacacion_comp_aprobada',
    ('pago_dinero', 'rechazada_rrhh'): 'vacacion_comp_rechazada',
    ('pago_dinero', 'cancelada_rrhh'): 'vacacion_comp_cancelada',
}


def _notificar_empleado_vacacion(solicitud, motivo=''):
    """Crea la notificación in-app para el empleado dueño de la solicitud.

    No falla el callback si la notificación no se puede crear (el estado ya se
    guardó y Odoo espera un 200); registra el error y sigue.
    """
    import logging
    logger = logging.getLogger(__name__)

    try:
        from apps.notifications.models import Notificacion, TipoNotificacion

        clave = (solicitud.tipo, solicitud.estado_local)
        codigo_tipo = ESTADO_A_TIPO_NOTIFICACION.get(clave)
        if not codigo_tipo:
            return
        usuario = getattr(solicitud.empleado, 'usuario', None)
        if not usuario:
            logger.info(
                f"Vacación {solicitud.pk}: empleado {solicitud.empleado} sin usuario, "
                f"se omite notificación."
            )
            return

        tipo_notif = TipoNotificacion.objects.filter(codigo=codigo_tipo, activo=True).first()
        if not tipo_notif:
            logger.warning(f"TipoNotificacion '{codigo_tipo}' no existe o está inactivo.")
            return

        # Preparar datos según el tipo de vacación
        datos = {
            'motivo': motivo or solicitud.motivo_rechazo or 'No especificado',
            'empleado': solicitud.empleado.nombre_completo,
        }
        if solicitud.tipo == 'tiempo':
            datos['fecha_inicio'] = solicitud.fecha_inicio.strftime('%d/%m/%Y') if solicitud.fecha_inicio else '—'
            datos['fecha_fin'] = solicitud.fecha_fin.strftime('%d/%m/%Y') if solicitud.fecha_fin else '—'
        else:
            datos['dias'] = str(solicitud.dias_compensados or '—')
            valor = solicitud.valor_compensacion
            datos['valor'] = f'${valor:,.0f}'.replace(',', '.') if valor is not None else '—'
            datos['fecha_lote'] = (
                solicitud.fecha_lote_nomina.strftime('%d/%m/%Y')
                if solicitud.fecha_lote_nomina else '—'
            )

        Notificacion.objects.create(
            usuario=usuario,
            tipo_notificacion=tipo_notif,
            titulo=tipo_notif.plantilla_titulo.format(**datos),
            mensaje=tipo_notif.plantilla_mensaje.format(**datos),
            datos_adicionales={
                'solicitud_id': str(solicitud.pk),
                'leave_id_odoo': solicitud.leave_id_odoo,
                'compensacion_id_odoo': solicitud.compensacion_id_odoo,
                'estado_local': solicitud.estado_local,
                'tipo': solicitud.tipo,
                **datos,
            },
        )
    except Exception as e:
        logger.exception(f"Error notificando vacación {solicitud.pk}: {e}")


class OdooVacacionEstadoView(APIView):
    """Recibe el estado final de una solicitud de vacaciones desde Odoo.

    Contrato:
    - Auth: `Authorization: Token <SIGHU_ODOO_TOKEN>`.
    - Body JSON: { leave_id, estado, motivo?, aprobada_por?, fecha_estado? }
    - Idempotente: misma notificación dos veces → `status: ya_procesado`.
    - Identificación por `leave_id` (entero) → `SolicitudVacacion.leave_id_odoo`.
    """
    authentication_classes = [OdooServiceTokenAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from apps.employees.models import SolicitudVacacion

        data = request.data if isinstance(request.data, dict) else {}

        leave_id = data.get('leave_id')
        if leave_id in (None, ''):
            return Response(
                {'error': 'leave_id requerido'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            leave_id = int(leave_id)
        except (TypeError, ValueError):
            return Response(
                {'error': 'leave_id debe ser entero'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        estado_str = (data.get('estado') or '').strip()
        nuevo_estado = ESTADO_ODOO_A_SIGHU.get(estado_str)
        if not nuevo_estado:
            return Response(
                {'error': f"estado invalido: '{estado_str}'. Permitidos: {sorted(ESTADO_ODOO_A_SIGHU)}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            solicitud = SolicitudVacacion.objects.get(leave_id_odoo=leave_id)
        except SolicitudVacacion.DoesNotExist:
            return Response(
                {'error': f'leave_id {leave_id} no encontrado en SIGHU'},
                status=status.HTTP_404_NOT_FOUND,
            )

        # Idempotencia: si ya está en el estado destino, no hacer nada.
        if solicitud.estado_local == nuevo_estado:
            return Response(
                {'status': 'ya_procesado', 'leave_id': leave_id},
                status=status.HTTP_200_OK,
            )

        solicitud.estado_local = nuevo_estado
        motivo = (data.get('motivo') or '').strip()
        if motivo:
            solicitud.motivo_rechazo = motivo
        # Guardar el payload completo para auditoría (sobreescribe el push inicial)
        solicitud.respuesta_odoo = data
        solicitud.save(update_fields=['estado_local', 'motivo_rechazo', 'respuesta_odoo', 'fecha_actualizacion'])
        solicitud_cambio_en_odoo(solicitud)

        # Notificar al empleado. La idempotencia del callback (chequeo de estado
        # igual arriba) garantiza que solo se dispara una vez por transición.
        _notificar_empleado_vacacion(solicitud, motivo=motivo)

        return Response(
            {'status': 'recibido', 'leave_id': leave_id, 'estado_local': nuevo_estado},
            status=status.HTTP_200_OK,
        )


# Estados que Odoo puede enviar por el endpoint de importación (vacaciones
# nacidas en Odoo por RRHH, sin pasar por SIGHU).
ESTADO_ODOO_IMPORTAR_A_SIGHU = {
    # 'pendiente' viene del flujo B: RRHH creó la vacación en Odoo y aún no
    # la aprueba. Es solo informativo para el empleado y el jefe ("en trámite
    # por Odoo"); no dispara ninguna acción en SIGHU. Se mapea al mismo estado
    # que usa el flujo del jefe cuando está en trámite.
    'pendiente': 'enviada_pendiente_rrhh',
    'aprobada': 'aprobada_rrhh',
    'rechazada': 'rechazada_rrhh',
    'cancelada': 'cancelada_rrhh',
}

TIPO_ODOO_A_SIGHU = {
    'tiempo': 'tiempo',
    'pago_dinero': 'pago_dinero',
    'dinero': 'pago_dinero',  # sinónimo aceptado desde Odoo
}


def _actualizar_saldo_empleado(empleado, data):
    """Si el payload trae saldo_dias_disponibles, lo guarda en el empleado.

    Odoo es la fuente autoritativa del saldo (considera tiempo + dinero).
    SIGHU solo persiste el valor y la fecha del update para mostrarlo.
    """
    from decimal import Decimal, InvalidOperation
    from django.utils import timezone
    from apps.employees.models import Empleado

    raw = data.get('saldo_dias_disponibles')
    if raw is None or raw == '':
        return
    try:
        saldo = Decimal(str(raw))
    except (InvalidOperation, TypeError):
        return
    Empleado.objects.filter(pk=empleado.pk).update(
        saldo_vacaciones_dias=saldo,
        saldo_vacaciones_actualizado=timezone.now(),
    )


class OdooVacacionImportarView(APIView):
    """Importa/actualiza en SIGHU una vacación creada directamente en Odoo por RRHH.

    Soporta dos tipos:
    - tipo='tiempo': vacación con rango de fechas, upsert por `leave_id`.
    - tipo='dinero' (sinónimo: 'pago_dinero'): compensación en dinero, sin fechas,
      upsert por `compensacion_id`. NO usa leave_id porque puede ser null.
      Si trae `solicitud_sighu_id`, la pidió un jefe en SIGHU y se busca por ese id.

    Opcionalmente el payload puede traer `saldo_dias_disponibles` — SIGHU lo
    guarda en el empleado como el valor autoritativo de Odoo. SIGHU no calcula
    saldo, solo persiste lo que Odoo envía.

    Ver docs/INTEGRACION_ODOO_VACACIONES.md para el contrato completo.
    """
    authentication_classes = [OdooServiceTokenAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from datetime import date
        from decimal import Decimal, InvalidOperation
        from django.contrib.auth import get_user_model
        from django.core.exceptions import ValidationError
        from django.utils import timezone
        from apps.employees.models import SolicitudVacacion

        data = request.data if isinstance(request.data, dict) else {}

        # --- Validación tipo ---
        tipo_raw = (data.get('tipo') or 'tiempo').strip()
        tipo = TIPO_ODOO_A_SIGHU.get(tipo_raw)
        if not tipo:
            return Response(
                {'error': f"tipo invalido: '{tipo_raw}'. Permitidos: {sorted(TIPO_ODOO_A_SIGHU)}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        solicitud_sighu_id = str(data.get('solicitud_sighu_id') or '').strip()

        # --- Validación clave de idempotencia según tipo ---
        # tipo=tiempo → leave_id; tipo=pago_dinero → compensacion_id
        if tipo == 'tiempo':
            leave_id = data.get('leave_id')
            if leave_id in (None, ''):
                return Response(
                    {'error': 'leave_id requerido cuando tipo=tiempo'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            try:
                leave_id = int(leave_id)
            except (TypeError, ValueError):
                return Response({'error': 'leave_id debe ser entero'}, status=status.HTTP_400_BAD_REQUEST)
            compensacion_id = None
        else:
            compensacion_id = data.get('compensacion_id') or None
            # Una solicitud de SIGHU que RRHH no aprobó no tiene compensación en Odoo.
            if compensacion_id is None and (not solicitud_sighu_id or data.get('estado') == 'aprobada'):
                return Response(
                    {'error': 'compensacion_id requerido cuando tipo=dinero'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            try:
                compensacion_id = int(compensacion_id) if compensacion_id is not None else None
            except (TypeError, ValueError):
                return Response(
                    {'error': 'compensacion_id debe ser entero'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            leave_id = None

        # --- Validación estado ---
        estado_str = (data.get('estado') or '').strip()
        nuevo_estado = ESTADO_ODOO_IMPORTAR_A_SIGHU.get(estado_str)
        if not nuevo_estado:
            return Response(
                {'error': f"estado invalido: '{estado_str}'. Permitidos: {sorted(ESTADO_ODOO_IMPORTAR_A_SIGHU)}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        motivo = (data.get('motivo') or '').strip()

        # --- Datos de la compensación (sin fechas, con valor y lote) ---
        campos_dinero = {}
        if tipo == 'pago_dinero':
            valor_raw = data.get('valor')
            try:
                valor = Decimal(str(valor_raw)).quantize(Decimal('0.01')) if valor_raw not in (None, '') else None
            except (InvalidOperation, TypeError):
                return Response(
                    {'error': "valor invalido; debe ser numérico"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            dias_raw = data.get('dias')
            try:
                dias = Decimal(str(dias_raw)).quantize(Decimal('0.01')) if dias_raw not in (None, '') else None
            except (InvalidOperation, TypeError):
                dias = None
            fecha_lote_str = (data.get('fecha') or '').strip()
            fecha_lote = None
            if fecha_lote_str:
                try:
                    fecha_lote = date.fromisoformat(fecha_lote_str)
                except (TypeError, ValueError):
                    return Response(
                        {'error': "fecha invalida; formato YYYY-MM-DD"},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
            campos_dinero = dict(
                compensacion_id_odoo=compensacion_id,
                valor_compensacion=valor,
                dias_compensados=dias,
                fecha_lote_nomina=fecha_lote,
            )

        # --- Upsert según tipo ---
        if tipo == 'tiempo':
            solicitud = SolicitudVacacion.objects.filter(leave_id_odoo=leave_id).first()
        elif solicitud_sighu_id:
            # Nació en SIGHU: se actualiza esa, nunca se crea otra.
            try:
                solicitud = SolicitudVacacion.objects.filter(pk=solicitud_sighu_id, tipo=tipo).first()
            except ValidationError:
                solicitud = None
            if solicitud is None:
                return Response(
                    {'error': f'solicitud_sighu_id {solicitud_sighu_id} no encontrada en SIGHU'},
                    status=status.HTTP_404_NOT_FOUND,
                )
        else:
            solicitud = SolicitudVacacion.objects.filter(compensacion_id_odoo=compensacion_id).first()

        if solicitud is None:
            # --- CREAR ---
            sighu_uuid = (data.get('sighu_uuid') or '').strip()
            cedula = (data.get('cedula') or '').strip()
            empleado = None
            if sighu_uuid:
                empleado = Empleado.objects.filter(pk=sighu_uuid).first()
            if not empleado and cedula:
                empleado = Empleado.objects.filter(numero_documento=cedula).first()
            if not empleado:
                return Response(
                    {'error': 'Empleado no encontrado por sighu_uuid ni cedula'},
                    status=status.HTTP_404_NOT_FOUND,
                )

            aprobada_por = (data.get('aprobada_por') or '').strip()
            # Odoo puede enviar `registrada_por` con el usuario RRHH que creó
            # la solicitud (útil cuando el estado inicial es "pendiente" y aún
            # no hay `aprobada_por`).
            registrada_por = (data.get('registrada_por') or '').strip()
            User = get_user_model()
            creador_sistema = User.objects.filter(is_superuser=True).first()

            campos_base = dict(
                empleado=empleado,
                jefe_solicitante=None,
                tipo=tipo,
                estado_local=nuevo_estado,
                motivo_rechazo=motivo,
                respuesta_odoo=data,
                creado_por=creador_sistema,
            )

            if tipo == 'tiempo':
                # Fechas requeridas
                try:
                    fecha_inicio = date.fromisoformat(data.get('fecha_inicio', ''))
                    fecha_fin = date.fromisoformat(data.get('fecha_fin', ''))
                except (TypeError, ValueError):
                    return Response(
                        {'error': 'fecha_inicio y fecha_fin requeridas para tipo=tiempo (YYYY-MM-DD)'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                if fecha_fin < fecha_inicio:
                    return Response(
                        {'error': 'fecha_fin no puede ser anterior a fecha_inicio'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                observaciones = 'Origen: Odoo (RRHH).'
                if registrada_por:
                    observaciones += f' Registrada por: {registrada_por}.'
                if aprobada_por:
                    observaciones += f' Aprobada por: {aprobada_por}.'
                campos_base.update(
                    fecha_inicio=fecha_inicio, fecha_fin=fecha_fin,
                    leave_id_odoo=leave_id,
                    observaciones=observaciones,
                )
            else:
                observaciones = motivo or 'Compensación de vacaciones en dinero aplicada por RRHH.'
                if registrada_por:
                    observaciones += f' Registrada por: {registrada_por}.'
                if aprobada_por:
                    observaciones += f' Aprobada por: {aprobada_por}.'
                campos_base.update(campos_dinero, observaciones=observaciones)

            solicitud = SolicitudVacacion.objects.create(**campos_base)
            _actualizar_saldo_empleado(empleado, data)
            solicitud_cambio_en_odoo(solicitud)
            _notificar_empleado_vacacion(solicitud, motivo=motivo)
            respuesta = {
                'status': 'creado',
                'sighu_uuid': str(solicitud.pk),
                'estado_local': nuevo_estado,
            }
            if tipo == 'tiempo':
                respuesta['leave_id'] = leave_id
            else:
                respuesta['compensacion_id'] = compensacion_id
            return Response(respuesta, status=status.HTTP_201_CREATED)

        # --- ACTUALIZAR (upsert) ---
        # Para tipo=tiempo, si Odoo re-envía con la misma leave_id pero cambian
        # las fechas o los días (RRHH corrigió la solicitud sin cancelar),
        # actualizamos esos datos también. Antes solo mirábamos el estado y
        # respondíamos ya_procesado cuando coincidía.
        campos_a_guardar = set()
        datos_cambiados = False

        if tipo == 'tiempo':
            try:
                nueva_fi = date.fromisoformat(data.get('fecha_inicio', '')) if data.get('fecha_inicio') else None
                nueva_ff = date.fromisoformat(data.get('fecha_fin', '')) if data.get('fecha_fin') else None
            except (TypeError, ValueError):
                return Response(
                    {'error': 'fecha_inicio/fecha_fin en formato YYYY-MM-DD'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if nueva_fi and nueva_ff and nueva_ff < nueva_fi:
                return Response(
                    {'error': 'fecha_fin no puede ser anterior a fecha_inicio'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if nueva_fi and solicitud.fecha_inicio != nueva_fi:
                solicitud.fecha_inicio = nueva_fi
                campos_a_guardar.add('fecha_inicio')
                datos_cambiados = True
            if nueva_ff and solicitud.fecha_fin != nueva_ff:
                solicitud.fecha_fin = nueva_ff
                campos_a_guardar.add('fecha_fin')
                datos_cambiados = True

        for campo, valor_nuevo in campos_dinero.items():
            if valor_nuevo is not None and getattr(solicitud, campo) != valor_nuevo:
                setattr(solicitud, campo, valor_nuevo)
                campos_a_guardar.add(campo)
                datos_cambiados = True

        estado_cambio = solicitud.estado_local != nuevo_estado

        if not estado_cambio and not datos_cambiados:
            # Nada material cambió — solo refrescamos saldo si vino
            _actualizar_saldo_empleado(solicitud.empleado, data)
            respuesta = {
                'status': 'ya_procesado',
                'sighu_uuid': str(solicitud.pk),
            }
            if tipo == 'tiempo':
                respuesta['leave_id'] = leave_id
            else:
                respuesta['compensacion_id'] = compensacion_id
            return Response(respuesta, status=status.HTTP_200_OK)

        if estado_cambio:
            solicitud.estado_local = nuevo_estado
            campos_a_guardar.add('estado_local')
        if motivo or estado_cambio:
            solicitud.motivo_rechazo = motivo
            campos_a_guardar.add('motivo_rechazo')
        if not data.get('fecha_estado'):
            # La carta usa la fecha de aprobación, y no siempre viene.
            anterior = solicitud.respuesta_odoo if isinstance(solicitud.respuesta_odoo, dict) else {}
            fecha_estado = timezone.now().isoformat() if estado_cambio else anterior.get('fecha_estado')
            data = {**data, 'fecha_estado': fecha_estado}
        solicitud.respuesta_odoo = data
        campos_a_guardar.add('respuesta_odoo')
        campos_a_guardar.add('fecha_actualizacion')
        solicitud.save(update_fields=list(campos_a_guardar))
        _actualizar_saldo_empleado(solicitud.empleado, data)
        solicitud_cambio_en_odoo(solicitud)
        # Notificar solo si cambió el estado (una corrección de fechas en el
        # mismo estado no requiere reenviar la notificación al empleado).
        if estado_cambio:
            _notificar_empleado_vacacion(solicitud, motivo=motivo)
        respuesta = {
            'status': 'actualizado',
            'sighu_uuid': str(solicitud.pk),
            'estado_local': nuevo_estado,
        }
        if tipo == 'tiempo':
            respuesta['leave_id'] = leave_id
        else:
            respuesta['compensacion_id'] = compensacion_id
        return Response(respuesta, status=status.HTTP_200_OK)


# Motivos de retiro aceptados desde Odoo (deben coincidir con
# Empleado.MOTIVOS_RETIRO).
MOTIVOS_RETIRO_ODOO = {
    'terminacion_contrato',
    'vencimiento_termino_fijo',
    'fin_aprendizaje',
    'otro',
}

# Estado terminal al que se envía el empleado tras el retiro.
ESTADO_RETIRO_CODIGO = 'RETIRADO'


class OdooEmpleadoInactivarView(APIView):
    """Registra el retiro/inactivación de un empleado, disparado desde Odoo.

    Contrato:
    - Auth: `Authorization: Token <SIGHU_ODOO_TOKEN>`.
    - Body JSON:
        {
          "sighu_uuid": "<uuid>",
          "numero_documento": "<cedula>",   # respaldo/conciliación
          "fecha_retiro": "YYYY-MM-DD",
          "motivo": "terminacion_contrato" | "vencimiento_termino_fijo"
                    | "fin_aprendizaje" | "otro",
          "observacion": "texto libre (opcional)",
          "causa": "renuncia_voluntaria" | ... (opcional, Empleado.CAUSAS_RETIRO),
          "causa_detalle": "nombre de la causa en Odoo (opcional)",
          "origen": "odoo"
        }
    - Empleado se busca por `sighu_uuid`; si no aparece, se intenta por
      `numero_documento` como conciliación.
    - Idempotente: si ya está en RETIRADO con la misma fecha_retiro, responde
      200 con `ya_inactivo: true`. Si la fecha cambia (corrección de RRHH),
      actualiza en 200.
    - `fecha_retiro` puede ser del pasado — Odoo suele registrar retiros con
      días de atraso.

    Ver docs/INTEGRACION_ODOO_RETIROS.md.
    """
    authentication_classes = [OdooServiceTokenAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from datetime import date as _date
        from apps.employees.models import EstadoEmpleado

        data = request.data if isinstance(request.data, dict) else {}

        sighu_uuid = (data.get('sighu_uuid') or '').strip()
        numero_documento = (data.get('numero_documento') or '').strip()
        fecha_retiro_raw = (data.get('fecha_retiro') or '').strip()
        motivo = (data.get('motivo') or '').strip()
        observacion = (data.get('observacion') or '').strip()
        origen = (data.get('origen') or '').strip()
        # Opcionales: la causa real (renuncia, despido…). `motivo` solo dice
        # cómo terminó el contrato y no distingue una renuncia de un despido.
        causa = (data.get('causa') or '').strip()
        causa_detalle = (data.get('causa_detalle') or '').strip()[:200]

        # --- Validaciones ---
        if not sighu_uuid and not numero_documento:
            return Response(
                {'ok': False, 'error': 'sighu_uuid o numero_documento requerido'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if origen != 'odoo':
            return Response(
                {'ok': False, 'error': "origen debe ser 'odoo'"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not fecha_retiro_raw:
            return Response(
                {'ok': False, 'error': 'fecha_retiro requerida (YYYY-MM-DD)'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            fecha_retiro = _date.fromisoformat(fecha_retiro_raw)
        except (TypeError, ValueError):
            return Response(
                {'ok': False, 'error': 'fecha_retiro debe tener formato YYYY-MM-DD'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if motivo not in MOTIVOS_RETIRO_ODOO:
            return Response(
                {'ok': False,
                 'error': f"motivo invalido: '{motivo}'. Permitidos: {sorted(MOTIVOS_RETIRO_ODOO)}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        causas_validas = dict(Empleado.CAUSAS_RETIRO)
        if causa and causa not in causas_validas:
            # Error explícito y no "otra" en silencio: si la lista de Odoo y la
            # de SIGHU se desalinean, que se vea al primer retiro.
            return Response(
                {'ok': False,
                 'error': f"causa invalida: '{causa}'. Permitidas: {sorted(causas_validas)}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # --- Buscar empleado: sighu_uuid primero, fallback numero_documento ---
        empleado = None
        if sighu_uuid:
            empleado = Empleado.objects.filter(pk=sighu_uuid).first()
        if not empleado and numero_documento:
            empleado = Empleado.objects.filter(numero_documento=numero_documento).first()
        if not empleado:
            return Response(
                {'ok': False, 'error': 'empleado no encontrado'},
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            estado_retirado = EstadoEmpleado.objects.get(codigo=ESTADO_RETIRO_CODIGO)
        except EstadoEmpleado.DoesNotExist:
            return Response(
                {'ok': False,
                 'error': f"EstadoEmpleado con codigo='{ESTADO_RETIRO_CODIGO}' no existe en SIGHU"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        ya_retirado = (
            empleado.estado_id == estado_retirado.pk
            and empleado.fecha_retiro == fecha_retiro
            and empleado.motivo_retiro == motivo
            and empleado.causa_retiro == causa
            and empleado.causa_retiro_detalle == causa_detalle
        )

        if ya_retirado:
            return Response(
                {'ok': True, 'ya_inactivo': True,
                 'sighu_uuid': str(empleado.pk),
                 'estado': ESTADO_RETIRO_CODIGO,
                 'fecha_retiro': fecha_retiro.isoformat()},
                status=status.HTTP_200_OK,
            )

        # Update (sobreescribe si RRHH corrige la fecha o el motivo).
        Empleado.objects.filter(pk=empleado.pk).update(
            estado=estado_retirado,
            fecha_retiro=fecha_retiro,
            motivo_retiro=motivo,
            observacion_retiro=observacion,
            causa_retiro=causa,
            causa_retiro_detalle=causa_detalle,
        )

        return Response(
            {'ok': True,
             'sighu_uuid': str(empleado.pk),
             'estado': ESTADO_RETIRO_CODIGO,
             'fecha_retiro': fecha_retiro.isoformat()},
            status=status.HTTP_200_OK,
        )


class OdooReciboGastoView(APIView):
    """Entrega el soporte de un gasto de vehículo para que Odoo lo archive.

    El cierre de gastos le manda a Odoo un enlace a esta vista por cada
    renglón, en vez de la URL de S3 o del archivo en base64:

    - La URL del bucket va firmada y caduca en una hora. Un soporte
      contable tiene que poder abrirse cuando lo pida la revisoría, no
      solo el día que se envió.
    - En base64 tampoco: un cierre puede traer cuarenta fotos de recibo y
      el payload pesaría más que la contabilidad del mes. Odoo descarga el
      que necesite, cuando lo necesite.

    Es `GET` autenticado con el mismo `SIGHU_ODOO_TOKEN` de los demás
    endpoints entrantes. El archivo se lee por el storage, no armando una
    ruta con lo que venga en la URL: lo único que se recibe es el id del
    gasto.
    """
    authentication_classes = [OdooServiceTokenAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request, gasto_id):
        from django.http import FileResponse

        from apps.transporte.models import GastoVehiculo

        gasto = GastoVehiculo.objects.filter(pk=gasto_id).first()
        if gasto is None:
            return Response({'detail': 'No existe ese gasto.'},
                            status=status.HTTP_404_NOT_FOUND)
        if not gasto.recibo:
            return Response({'detail': 'Ese gasto no tiene recibo cargado.'},
                            status=status.HTTP_404_NOT_FOUND)

        try:
            archivo = gasto.recibo.open('rb')
        except (FileNotFoundError, OSError) as e:
            logger.warning('Recibo del gasto %s ilegible: %s', gasto_id, e)
            return Response({'detail': 'El recibo no se pudo leer.'},
                            status=status.HTTP_404_NOT_FOUND)

        nombre = os.path.basename(gasto.recibo.name) or f'recibo-{gasto_id}'
        respuesta = FileResponse(archivo, as_attachment=True, filename=nombre)
        # Para que el asiento quede trazable sin abrir el archivo.
        respuesta['X-SIGHU-Gasto'] = str(gasto.pk)
        return respuesta
