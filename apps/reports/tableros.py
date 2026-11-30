"""Datos de los tableros interactivos de reportes.

Cada función devuelve filas planas (dicts) con las dimensiones por las que se
puede filtrar en el navegador (área, sede, cargo, mes, tipo...). La página las
recibe con json_script y static/js/tablero_interactivo.js hace el cruce: así
filtrar con un clic es instantáneo, como en Power BI. Con el tamaño de la
empresa (≈300 empleados, miles de registros) el volumen es manejable.
"""
import calendar
from collections import defaultdict
from datetime import date, datetime, timedelta

from django.urls import reverse
from django.utils import timezone

PERIODOS = [
    ('mes', 'Este mes'),
    ('mes_anterior', 'Mes anterior'),
    ('trimestre', 'Este trimestre'),
    ('semestre', 'Este semestre'),
    ('anio', 'Este año'),
    ('12m', 'Últimos 12 meses'),
    ('personalizado', 'Personalizado'),
]

MESES = ['', 'ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sep', 'oct', 'nov', 'dic']


def periodo_de(request, defecto='anio'):
    """Rango de fechas según ?periodo= (y ?desde/?hasta si es personalizado)."""
    hoy = timezone.localdate()
    clave = request.GET.get('periodo') or defecto
    if clave not in dict(PERIODOS):
        clave = defecto

    def fin_de_mes(d):
        return d.replace(day=calendar.monthrange(d.year, d.month)[1])

    if clave == 'mes':
        desde, hasta = hoy.replace(day=1), fin_de_mes(hoy)
    elif clave == 'mes_anterior':
        hasta = hoy.replace(day=1) - timedelta(days=1)
        desde = hasta.replace(day=1)
    elif clave == 'trimestre':
        mes0 = 3 * ((hoy.month - 1) // 3) + 1
        desde = date(hoy.year, mes0, 1)
        hasta = fin_de_mes(date(hoy.year, mes0 + 2, 1))
    elif clave == 'semestre':
        mes0 = 1 if hoy.month <= 6 else 7
        desde = date(hoy.year, mes0, 1)
        hasta = fin_de_mes(date(hoy.year, mes0 + 5, 1))
    elif clave == '12m':
        desde = (hoy.replace(day=1) - timedelta(days=335)).replace(day=1)
        hasta = fin_de_mes(hoy)
    elif clave == 'personalizado':
        def leer(nombre, por_defecto):
            try:
                return datetime.strptime(request.GET.get(nombre, ''), '%Y-%m-%d').date()
            except ValueError:
                return por_defecto
        desde = leer('desde', hoy.replace(month=1, day=1))
        hasta = leer('hasta', hoy)
        if desde > hasta:
            desde, hasta = hasta, desde
    else:  # anio
        desde, hasta = date(hoy.year, 1, 1), date(hoy.year, 12, 31)

    return {
        'clave': clave, 'desde': desde, 'hasta': hasta, 'opciones': PERIODOS,
        'texto': f'{desde:%d/%m/%Y} – {hasta:%d/%m/%Y}',
    }


def etiqueta_mes(clave):
    """'2026-03' -> 'mar 2026'."""
    anio, mes = clave.split('-')
    return f'{MESES[int(mes)]} {anio}'


def meses_entre(desde, hasta):
    """Claves 'YYYY-MM' de cada mes del rango, en orden (para el eje X)."""
    claves, d = [], desde.replace(day=1)
    while d <= hasta:
        claves.append(f'{d:%Y-%m}')
        d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    return claves


def _cargos_por_empleado(ids=None):
    """{empleado_id: (cargo, área)}. Usa el cargo activo; si no hay (retirados),
    el más reciente."""
    from apps.employees.models import HistorialCargo
    qs = HistorialCargo.objects.select_related('cargo__area').order_by('empleado_id', '-activo', '-fecha_inicio')
    if ids is not None:
        qs = qs.filter(empleado_id__in=ids)
    resultado = {}
    for hc in qs:
        if hc.empleado_id not in resultado:
            area = hc.cargo.area.nombre if hc.cargo and hc.cargo.area_id else 'Sin área'
            resultado[hc.empleado_id] = (hc.cargo.nombre if hc.cargo else 'Sin cargo', area)
    return resultado


def _base_empleado(emp, cargos):
    cargo, area = cargos.get(emp.pk, ('Sin cargo', 'Sin área'))
    return {
        'empleado': emp.nombre_completo,
        'documento': emp.numero_documento,
        'area': area,
        'cargo': cargo,
        'sede': emp.sede.nombre if emp.sede_id else 'Sin sede',
        'url': reverse('employees:empleado_detail', args=[emp.pk]),
    }


def _rango_antiguedad(dias):
    if dias < 183:
        return '< 6 meses'
    if dias < 365:
        return '6-12 meses'
    if dias < 730:
        return '1-2 años'
    if dias < 1825:
        return '2-5 años'
    if dias < 3650:
        return '5-10 años'
    return '10+ años'


ORDEN_ANTIGUEDAD = ['< 6 meses', '6-12 meses', '1-2 años', '2-5 años', '5-10 años', '10+ años']
ORDEN_EDAD = ['< 25', '25-34', '35-44', '45-54', '55+', 'Sin dato']


def _rango_edad(nacimiento, hoy):
    if not nacimiento:
        return 'Sin dato', None
    edad = (hoy - nacimiento).days / 365.25
    for limite, etiqueta in ((25, '< 25'), (35, '25-34'), (45, '35-44'), (55, '45-54')):
        if edad < limite:
            return etiqueta, round(edad, 1)
    return '55+', round(edad, 1)


# ---------------------------------------------------------------------------
# Planta de personal
# ---------------------------------------------------------------------------

def planta_filas():
    from apps.employees.models import ESTADOS_NO_VIGENTES, Empleado
    hoy = timezone.localdate()
    empleados = list(
        Empleado.objects.exclude(estado__codigo__in=ESTADOS_NO_VIGENTES)
        .select_related('sede', 'estado')
    )
    cargos = _cargos_por_empleado([e.pk for e in empleados])
    filas = []
    for e in empleados:
        dias = (hoy - e.fecha_ingreso).days if e.fecha_ingreso else 0
        edad_rango, edad = _rango_edad(e.fecha_nacimiento, hoy)
        filas.append({
            **_base_empleado(e, cargos),
            'estado': e.estado.nombre if e.estado_id else 'Sin estado',
            'antiguedad': _rango_antiguedad(dias),
            'antiguedad_anios': round(dias / 365.25, 1),
            'edad_rango': edad_rango,
            'edad': edad,
            'sexo': {'M': 'Masculino', 'F': 'Femenino'}.get(e.sexo_biologico, 'Sin dato'),
            'fecha_ingreso': e.fecha_ingreso.isoformat() if e.fecha_ingreso else '',
        })
    return filas


# ---------------------------------------------------------------------------
# Rotación
# ---------------------------------------------------------------------------

def rotacion_datos(desde, hasta):
    """Ingresos (fecha_ingreso) y retiros (fecha_retiro) del período."""
    from apps.employees.models import ESTADOS_NO_VIGENTES, Empleado
    motivos = dict(Empleado._meta.get_field('motivo_retiro').choices)
    ingresos = list(Empleado.objects.filter(fecha_ingreso__range=(desde, hasta)).select_related('sede'))
    retiros = list(Empleado.objects.filter(fecha_retiro__range=(desde, hasta)).select_related('sede'))
    cargos = _cargos_por_empleado({e.pk for e in ingresos + retiros})

    filas = []
    causas = dict(Empleado.CAUSAS_RETIRO)
    for e in ingresos:
        filas.append({
            **_base_empleado(e, cargos), 'tipo': 'Ingreso', 'fecha': e.fecha_ingreso.isoformat(),
            'mes': f'{e.fecha_ingreso:%Y-%m}', 'motivo': '—', 'causa': '—', 'grupo': '—', 'antiguedad': '—',
        })
    for e in retiros:
        dias = (e.fecha_retiro - e.fecha_ingreso).days if e.fecha_ingreso else 0
        filas.append({
            **_base_empleado(e, cargos), 'tipo': 'Retiro', 'fecha': e.fecha_retiro.isoformat(),
            'mes': f'{e.fecha_retiro:%Y-%m}',
            # Motivo = cómo terminó el contrato; causa = por qué (renuncia,
            # despido…). La causa la empezó a enviar Odoo después: los retiros
            # anteriores quedan "sin causa".
            'motivo': motivos.get(e.motivo_retiro, 'Sin motivo registrado'),
            'causa': causas.get(e.causa_retiro) or e.causa_retiro_detalle or 'Sin causa (Odoo no la envió)',
            'grupo': e.grupo_causa_retiro or 'Sin clasificar',
            'antiguedad': _rango_antiguedad(dias),
        })
    sin_fecha = Empleado.objects.filter(estado__codigo__in=ESTADOS_NO_VIGENTES, fecha_retiro__isnull=True).count()
    return {'filas': filas, 'sin_fecha': sin_fecha, 'meses': meses_entre(desde, hasta)}


# ---------------------------------------------------------------------------
# Documentos
# ---------------------------------------------------------------------------

def _rango_dias_pendiente(dias):
    if dias < 30:
        return '< 30 días'
    if dias < 90:
        return '30-90 días'
    if dias < 180:
        return '90-180 días'
    return '> 180 días'


ORDEN_PENDIENTE = ['< 30 días', '30-90 días', '90-180 días', '> 180 días']


def documentos_datos():
    """Completitud de documentos requeridos por empleado vigente.

    Requeridos = tipos obligatorios generales + los asignados a su cargo
    (misma regla que la ficha de documentos del empleado).
    """
    from apps.documents.models import DocumentoEmpleado, TipoDocumentoCargo, TipoDocumentoEmpleado
    from apps.employees.models import ESTADOS_NO_VIGENTES, Empleado, HistorialCargo

    hoy = timezone.localdate()
    empleados = list(Empleado.objects.exclude(estado__codigo__in=ESTADOS_NO_VIGENTES).select_related('sede'))
    ids = [e.pk for e in empleados]
    cargos = _cargos_por_empleado(ids)
    cargo_id_de = dict(HistorialCargo.objects.filter(empleado_id__in=ids, activo=True).values_list('empleado_id', 'cargo_id'))

    tipos = {t.pk: t.nombre for t in TipoDocumentoEmpleado.objects.filter(activo=True)}
    obligatorios = set(TipoDocumentoEmpleado.objects.filter(activo=True, obligatorio=True).values_list('pk', flat=True))
    por_cargo = defaultdict(set)
    for tipo_id, cargo_id in TipoDocumentoCargo.objects.filter(tipo_documento__activo=True).values_list('tipo_documento_id', 'cargo_id'):
        por_cargo[cargo_id].add(tipo_id)

    docs = defaultdict(dict)  # empleado -> {tipo: documento}
    for d in DocumentoEmpleado.objects.filter(empleado_id__in=ids).select_related('cargado_por'):
        docs[d.empleado_id][d.tipo_documento_id] = d

    empleados_filas, faltantes, pendientes, vencimientos = [], [], [], []
    for e in empleados:
        base = _base_empleado(e, cargos)
        base['url'] = reverse('documents:empleado_documentos', args=[e.pk])
        requeridos = obligatorios | por_cargo.get(cargo_id_de.get(e.pk), set())
        suyos = docs.get(e.pk, {})
        aprobados = sum(1 for t in requeridos if t in suyos and suyos[t].estado_aprobacion == 'aprobado')
        falta = [tipos[t] for t in requeridos if t not in suyos and t in tipos]
        empleados_filas.append({
            **base,
            'requeridos': len(requeridos), 'aprobados': aprobados, 'faltantes': len(falta),
            'pendientes': sum(1 for d in suyos.values() if d.estado_aprobacion == 'pendiente'),
            'completitud': round(100 * aprobados / len(requeridos)) if requeridos else 100,
            'faltan': ', '.join(sorted(falta)),
        })
        faltantes.extend({**base, 'tipo': nombre} for nombre in falta)
        for d in suyos.values():
            nombre_tipo = tipos.get(d.tipo_documento_id, 'Otro')
            if d.estado_aprobacion == 'pendiente':
                dias = (hoy - d.fecha_carga.date()).days
                pendientes.append({
                    **base, 'tipo': nombre_tipo, 'dias': dias, 'antiguedad': _rango_dias_pendiente(dias),
                    'cargado': d.fecha_carga.date().isoformat(),
                    'cargado_por': (d.cargado_por.get_full_name() or d.cargado_por.username) if d.cargado_por_id else '',
                    'url': reverse('documents:documento_view', args=[d.pk]),
                })
            if d.fecha_vencimiento and d.fecha_vencimiento <= hoy + timedelta(days=30):
                vencimientos.append({
                    **base, 'tipo': nombre_tipo, 'vence': d.fecha_vencimiento.isoformat(),
                    'situacion': 'Vencido' if d.fecha_vencimiento < hoy else 'Vence en 30 días',
                })
    return {'empleados': empleados_filas, 'faltantes': faltantes, 'pendientes': pendientes, 'vencimientos': vencimientos}


# ---------------------------------------------------------------------------
# Vacaciones
# ---------------------------------------------------------------------------

def vacaciones_filas(desde, hasta):
    from apps.employees.models import SolicitudVacacion
    estados = dict(SolicitudVacacion._meta.get_field('estado_local').choices)
    tipos = dict(SolicitudVacacion._meta.get_field('tipo').choices)
    qs = (SolicitudVacacion.objects
          .filter(fecha_inicio__lte=hasta, fecha_fin__gte=desde)
          .exclude(estado_local__in=['borrador'])
          .select_related('empleado__sede'))
    solicitudes = list(qs)
    cargos = _cargos_por_empleado({s.empleado_id for s in solicitudes})
    filas = []
    for s in solicitudes:
        if s.tipo == 'pago_dinero':
            dias = float(s.dias_compensados or 0)
        else:
            dias = (s.fecha_fin - s.fecha_inicio).days + 1
        filas.append({
            **_base_empleado(s.empleado, cargos),
            'inicio': s.fecha_inicio.isoformat(), 'fin': s.fecha_fin.isoformat(),
            'mes': f'{s.fecha_inicio:%Y-%m}', 'dias': dias,
            'estado': estados.get(s.estado_local, s.estado_local),
            'estado_codigo': s.estado_local,
            'tipo': tipos.get(s.tipo, s.tipo),
            'tipo_codigo': s.tipo,
        })
    return filas


# ---------------------------------------------------------------------------
# Capacitaciones
# ---------------------------------------------------------------------------

def capacitaciones_filas(desde, hasta):
    from apps.training.models import ESTADOS_FINALIZADOS, InscripcionCapacitacion
    hoy = timezone.localdate()
    inscripciones = list(
        InscripcionCapacitacion.objects
        .filter(fecha_inscripcion__date__range=(desde, hasta))
        .select_related('empleado__sede', 'capacitacion')
    )
    cargos = _cargos_por_empleado({i.empleado_id for i in inscripciones})
    filas = []
    for i in inscripciones:
        if i.estado in ESTADOS_FINALIZADOS:
            resultado = 'Finalizada'
        elif i.estado == 'reprobado':
            resultado = 'Reprobada'
        elif i.estado == 'cancelado':
            resultado = 'Cancelada'
        elif i.estado == 'vencido' or (i.fecha_limite and i.fecha_limite < hoy):
            resultado = 'Vencida'
        elif i.estado in ('en_progreso', 'pendiente_validacion'):
            resultado = 'En curso'
        else:
            resultado = 'Sin iniciar'
        filas.append({
            **_base_empleado(i.empleado, cargos),
            'capacitacion': i.capacitacion.nombre,
            'resultado': resultado,
            'obligatoria': 'Obligatoria' if i.obligatoria else 'Voluntaria',
            'mes': f'{i.fecha_inscripcion:%Y-%m}',
            'inscripcion': i.fecha_inscripcion.date().isoformat(),
            'limite': i.fecha_limite.isoformat() if i.fecha_limite else '',
            'avance': i.porcentaje_completado or 0,
        })
    return filas


# ---------------------------------------------------------------------------
# Encuestas
# ---------------------------------------------------------------------------

def encuestas_filas(desde, hasta):
    from apps.surveys.models import ParticipacionEncuesta
    participaciones = list(
        ParticipacionEncuesta.objects
        .filter(encuesta__fecha_inicio__lte=hasta, encuesta__fecha_fin__gte=desde)
        .select_related('empleado__sede', 'encuesta')
    )
    cargos = _cargos_por_empleado({p.empleado_id for p in participaciones if p.empleado_id})
    filas = []
    for p in participaciones:
        if p.empleado_id:
            base = _base_empleado(p.empleado, cargos)
        else:
            base = {'empleado': 'Anónimo', 'documento': '', 'area': 'Anónima', 'cargo': '', 'sede': '', 'url': ''}
        filas.append({
            **base,
            'encuesta': p.encuesta.nombre,
            'estado': 'Completada' if p.completada else 'Pendiente',
            'mes': f'{p.encuesta.fecha_inicio:%Y-%m}',
            'completada_el': timezone.localtime(p.fecha_completada).strftime('%Y-%m-%d') if p.fecha_completada else '',
        })
    return filas


# ---------------------------------------------------------------------------
# Resumen (dashboard)
# ---------------------------------------------------------------------------

def resumen_datos():
    """Indicadores y series del dashboard. Cada gráfico lleva a su reporte
    filtrado (drill-through) al hacer clic."""
    from django.db.models import Sum
    from apps.documents.models import DocumentoEmpleado
    from apps.employees.models import ESTADOS_NO_VIGENTES, Empleado, NovedadNomina
    from apps.evaluations.models import AsignacionEvaluacion
    from apps.reports.aprendices_sena import calcular_estado

    hoy = timezone.localdate()
    inicio_mes = hoy.replace(day=1)
    vigentes = Empleado.objects.exclude(estado__codigo__in=ESTADOS_NO_VIGENTES)

    # Movimientos de los últimos 12 meses
    desde_12 = (inicio_mes - timedelta(days=335)).replace(day=1)
    meses = meses_entre(desde_12, hoy)
    ingresos = defaultdict(int)
    retiros = defaultdict(int)
    for f in Empleado.objects.filter(fecha_ingreso__gte=desde_12).values_list('fecha_ingreso', flat=True):
        ingresos[f'{f:%Y-%m}'] += 1
    for f in Empleado.objects.filter(fecha_retiro__gte=desde_12).values_list('fecha_retiro', flat=True):
        retiros[f'{f:%Y-%m}'] += 1

    # Distribución por área (vigentes)
    cargos = _cargos_por_empleado(list(vigentes.values_list('pk', flat=True)))
    por_area = defaultdict(int)
    for pk in vigentes.values_list('pk', flat=True):
        por_area[cargos.get(pk, ('', 'Sin área'))[1]] += 1
    areas = sorted(por_area.items(), key=lambda x: -x[1])

    # Horas extras de las últimas 8 semanas (lunes a domingo), sin rechazadas
    lunes = hoy - timedelta(days=hoy.weekday())
    semanas = []
    tipos_he = NovedadNomina.FAMILIAS['horas_extras'][1]
    for i in range(7, -1, -1):
        ini = lunes - timedelta(weeks=i)
        fin = ini + timedelta(days=6)
        horas = (NovedadNomina.objects.filter(fecha__range=(ini, fin), tipo__in=tipos_he)
                 .exclude(estado_aprobacion='rechazada').aggregate(h=Sum('total_horas'))['h'] or 0)
        semanas.append({'desde': ini.isoformat(), 'hasta': fin.isoformat(),
                        'etiqueta': f'{ini:%d/%m}', 'horas': float(horas)})

    retiros_mes = Empleado.objects.filter(fecha_retiro__gte=inicio_mes).count()
    total_vigentes = vigentes.count()
    sena = calcular_estado()
    evaluaciones_abiertas = AsignacionEvaluacion.objects.filter(estado__in=['pendiente', 'en_progreso'])

    return {
        'kpis': {
            'vigentes': total_vigentes,
            'en_prueba': vigentes.filter(estado__codigo='p-prue').count(),
            'ingresos_mes': Empleado.objects.filter(fecha_ingreso__gte=inicio_mes).count(),
            'retiros_mes': retiros_mes,
            'rotacion_mes': round(100 * retiros_mes / total_vigentes, 1) if total_vigentes else 0,
            'documentos_pendientes': DocumentoEmpleado.objects.filter(estado_aprobacion='pendiente').count(),
            'novedades_pendientes': NovedadNomina.objects.filter(estado_aprobacion='pendiente').count(),
            'horas_extras_mes': float(
                NovedadNomina.objects.filter(fecha__gte=inicio_mes, tipo__in=tipos_he)
                .exclude(estado_aprobacion='rechazada').aggregate(h=Sum('total_horas'))['h'] or 0),
            'evaluaciones_vencidas': evaluaciones_abiertas.filter(fecha_vencimiento__lt=hoy).count(),
            'evaluaciones_abiertas': evaluaciones_abiertas.count(),
            'sena_actuales': sena.aprendices_actuales if sena.resolucion else None,
            'sena_cuota': sena.cuota_requerida if sena.resolucion else None,
            'sena_cumple': sena.cumple if sena.resolucion else None,
        },
        'movimientos': {
            'meses': meses, 'etiquetas': [etiqueta_mes(m) for m in meses],
            'ingresos': [ingresos[m] for m in meses], 'retiros': [retiros[m] for m in meses],
        },
        'areas': {'nombres': [a for a, _ in areas], 'valores': [n for _, n in areas]},
        'horas_extras': semanas,
    }
