"""Filtros de novedades de nómina compartidos por los reportes.

Los usan el reporte de RRHH (pantalla y Excel) y "Mis novedades" del
empleado, para que los mismos parámetros den los mismos resultados en todos.

Parámetros GET: desde, hasta, estado, area, sede, tipo.
`tipo` acepta un tipo exacto ("hora_extra_nocturna") o una familia
("familia:recargos").
"""
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta


@dataclass
class FiltrosNovedades:
    fecha_desde: date
    fecha_hasta: date
    estado: str = 'todas'
    area_id: str = ''
    sede_id: str = ''
    tipo: str = ''
    partes: list = field(default_factory=list)  # descripción legible


def _fecha(raw, defecto):
    try:
        return datetime.strptime(raw, '%Y-%m-%d').date() if raw else defecto
    except ValueError:
        return defecto


def leer(get, estado_defecto='todas', desde_defecto=None, hasta_defecto=None):
    """Lee los filtros de request.GET. Por defecto, la semana actual (L-D)."""
    hoy = date.today()
    desde_defecto = desde_defecto or (hoy - timedelta(days=hoy.weekday()))
    fecha_desde = _fecha((get.get('desde') or '').strip(), desde_defecto)
    fecha_hasta = _fecha((get.get('hasta') or '').strip(), hasta_defecto or (fecha_desde + timedelta(days=6)))
    if fecha_desde > fecha_hasta:
        fecha_desde, fecha_hasta = fecha_hasta, fecha_desde
    estado = (get.get('estado') or estado_defecto).strip()
    if estado not in ('pendiente', 'aprobada', 'rechazada', 'todas'):
        estado = estado_defecto
    return FiltrosNovedades(
        fecha_desde=fecha_desde, fecha_hasta=fecha_hasta, estado=estado,
        area_id=(get.get('area') or '').strip(), sede_id=(get.get('sede') or '').strip(),
        tipo=(get.get('tipo') or '').strip(),
    )


def tipos_de(tipo):
    """Lista de tipos que abarca el valor del filtro, o None si no filtra."""
    from apps.employees.models import NovedadNomina
    if not tipo:
        return None
    if tipo.startswith('familia:'):
        familia = NovedadNomina.FAMILIAS.get(tipo.split(':', 1)[1])
        return familia[1] if familia else None
    return [tipo] if tipo in dict(NovedadNomina.TIPO_CHOICES) else None


def etiqueta_tipo(tipo):
    from apps.employees.models import NovedadNomina
    if tipo.startswith('familia:'):
        familia = NovedadNomina.FAMILIAS.get(tipo.split(':', 1)[1])
        return f'{familia[0]} (todas)' if familia else ''
    return dict(NovedadNomina.TIPO_CHOICES).get(tipo, '')


def aplicar(qs, filtros, con_estado=True):
    """Aplica los filtros a un queryset de NovedadNomina.

    con_estado=False sirve para los contadores por estado: deben respetar
    fechas, área, sede y tipo, pero mostrar los tres estados.

    El área se filtra con una subconsulta y no con un join: el join a
    historialcargo con .distinct() duplicaba filas al sumar horas si un
    empleado tenía más de un cargo activo.
    """
    from apps.employees.models import Empleado

    filtros.partes = []
    qs = qs.filter(fecha__gte=filtros.fecha_desde, fecha__lte=filtros.fecha_hasta)
    if con_estado and filtros.estado in ('pendiente', 'aprobada', 'rechazada'):
        qs = qs.filter(estado_aprobacion=filtros.estado)
        filtros.partes.append(f'Estado: {filtros.estado}')
    if filtros.area_id:
        qs = qs.filter(empleado__in=Empleado.objects.filter(
            historialcargo__activo=True, historialcargo__cargo__area_id=filtros.area_id,
        ).values('pk'))
        from apps.organizational.models import AreaEmpresa
        area = AreaEmpresa.objects.filter(pk=filtros.area_id).first() if filtros.area_id.isdigit() else None
        if area:
            filtros.partes.append(f'Área: {area.nombre}')
    if filtros.sede_id:
        qs = qs.filter(empleado__sede_id=filtros.sede_id)
        from apps.organizational.models import Sede
        sede = Sede.objects.filter(pk=filtros.sede_id).first()
        if sede:
            filtros.partes.append(f'Sede: {sede.nombre}')
    tipos = tipos_de(filtros.tipo)
    if tipos:
        qs = qs.filter(tipo__in=tipos)
        filtros.partes.append(f'Tipo: {etiqueta_tipo(filtros.tipo)}')
    return qs


def contadores(qs):
    """{'kpis': {estado: n, 'total': n}, 'horas': {estado: h, 'total': h}} de un queryset ya filtrado (sin estado)."""
    from django.db.models import Count, Sum
    kpis = {'pendiente': 0, 'aprobada': 0, 'rechazada': 0, 'total': 0}
    horas = {'pendiente': 0, 'aprobada': 0, 'rechazada': 0, 'total': 0}
    for fila in qs.order_by().values('estado_aprobacion').annotate(n=Count('id'), h=Sum('total_horas')):
        kpis[fila['estado_aprobacion']] = fila['n']
        horas[fila['estado_aprobacion']] = fila['h'] or 0
        kpis['total'] += fila['n']
        horas['total'] += fila['h'] or 0
    return {'kpis': kpis, 'horas': horas}


def opciones_tipo():
    """Para el <select>: [(grupo, [(valor, etiqueta), ...]), ...]."""
    from apps.employees.models import NovedadNomina
    etiquetas = dict(NovedadNomina.TIPO_CHOICES)
    grupos = [('Por familia', [(f'familia:{k}', f'{v[0]} (todas)') for k, v in NovedadNomina.FAMILIAS.items()])]
    for _, (nombre, tipos) in NovedadNomina.FAMILIAS.items():
        if len(tipos) > 1:
            grupos.append((nombre, [(t, etiquetas[t]) for t in tipos]))
    return grupos
