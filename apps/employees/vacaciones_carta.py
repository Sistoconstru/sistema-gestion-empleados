"""Generación de la carta de vacaciones en PDF.

Ver docs/INTEGRACION_ODOO_VACACIONES.md para el modelo de datos subyacente.
La carta funciona como constancia impresa de la solicitud aprobada que el
empleado descarga habiendo aceptado un checkbox de consentimiento.
"""

import io
from datetime import date, datetime, timedelta, timezone as dt_timezone
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
    KeepTogether,
)

from .utils.dias_habiles import clasificar_rango, proximo_dia_habil


# Rango en días para considerar que una compensación en dinero pertenece al
# mismo período que la solicitud de tiempo (para combinarlas en una sola carta).
DIAS_CERCANIA_COMPENSACION = 15

# Días hábiles de vacaciones que se acumulan por año trabajado.
DIAS_POR_ANIO = Decimal(15)


MESES_ES = [
    '', 'enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio',
    'julio', 'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre',
]


def _fecha_larga(d):
    """Formato 'DD de MES del AAAA' (ej: '21 de julio del 2026')."""
    if not d:
        return '—'
    return f'{d.day:02d} de {MESES_ES[d.month]} del {d.year}'


def _fecha_larga_may(d):
    """Formato con mes/año en MAYÚSCULAS (ej: '03 DE AGOSTO DE 2026')."""
    if not d:
        return '—'
    return f'{d.day:02d} DE {MESES_ES[d.month].upper()} DE {d.year}'


def _momento_aprobacion(solicitud):
    """Cuándo aprobó RRHH, según Odoo; si no vino, cuándo se registró en SIGHU."""
    respuesta = solicitud.respuesta_odoo
    texto = str((respuesta.get('fecha_estado') if isinstance(respuesta, dict) else '') or '')
    try:
        if len(texto) == 10:  # solo el día: hora local, para no correrlo
            return timezone.make_aware(datetime.fromisoformat(texto))
        momento = datetime.fromisoformat(texto.replace('Z', '+00:00'))
    except ValueError:
        momento = solicitud.fecha_creacion
    if timezone.is_naive(momento):
        momento = momento.replace(tzinfo=dt_timezone.utc)  # Odoo guarda en UTC
    return momento


def fecha_aprobacion(solicitud):
    return timezone.localtime(_momento_aprobacion(solicitud)).date()


def _inicio(solicitud):
    """Primer día de disfrute; una compensación en dinero cuenta al aprobarse."""
    if solicitud.tipo == 'tiempo' and solicitud.fecha_inicio:
        return solicitud.fecha_inicio
    return fecha_aprobacion(solicitud)


def _dias_de_saldo(solicitud):
    """Días que consume del saldo: los festivos y domingos no cuentan."""
    if solicitud.tipo == 'tiempo':
        if not (solicitud.fecha_inicio and solicitud.fecha_fin):
            return 0
        return clasificar_rango(solicitud.fecha_inicio, solicitud.fecha_fin)['habiles']
    return solicitud.dias_compensados or 0


def _corte_de_la_carta(solicitud):
    """Fecha de aprobación, sin pasar del día anterior al disfrute."""
    aprobada = fecha_aprobacion(solicitud)
    if solicitud.tipo == 'tiempo' and solicitud.fecha_inicio:
        return min(aprobada, solicitud.fecha_inicio - timedelta(days=1))
    return aprobada


def _orden(solicitud):
    """Orden en que las solicitudes de un empleado comprometen su saldo.

    Es el de aprobación, no el de disfrute: así una solicitud aprobada después
    no cambia lo que dice una carta anterior, aunque se disfrute primero.
    """
    return _corte_de_la_carta(solicitud), _momento_aprobacion(solicitud), _inicio(solicitud), solicitud.pk


def _calcular_saldo_restante(solicitud, corte):
    """Días que le quedaban al empleado, contando ya esta solicitud, en `corte`.

    Parte del saldo de Odoo que tenga SIGHU, que puede ser de otra fecha, y lo
    lleva al corte: quita lo acumulado entre las dos fechas, devuelve lo que
    Odoo descontó por solicitudes aprobadas después y resta lo de esta (y las
    aprobadas antes) que aún no haya descontado. Odoo descuenta el día en que
    empieza el disfrute, no al aprobar.
    """
    from .models import SolicitudVacacion

    empleado = solicitud.empleado
    fecha_saldo = empleado.saldo_vacaciones_fecha_corte
    if empleado.saldo_vacaciones_dias is None or fecha_saldo is None:
        return None

    restante = empleado.saldo_vacaciones_dias - DIAS_POR_ANIO * (fecha_saldo - corte).days / 365
    compensacion = buscar_compensacion_del_periodo(solicitud)
    incluidas = {solicitud.pk, compensacion.pk if compensacion else None}
    for s in SolicitudVacacion.objects.filter(empleado=empleado, estado_local='aprobada_rrhh'):
        en_la_carta = s.pk in incluidas or _orden(s) <= _orden(solicitud)
        ya_descontada = max(_inicio(s), fecha_aprobacion(s)) <= fecha_saldo
        if en_la_carta and not ya_descontada:
            restante -= _dias_de_saldo(s)
        elif ya_descontada and not en_la_carta:
            restante += _dias_de_saldo(s)

    # No mostramos saldos negativos en la carta: Odoo maneja las reglas duras.
    return max(restante, Decimal(0)).quantize(Decimal('0.01'))


def fijar_saldo_carta(solicitud):
    """Calcula el saldo de la carta y lo guarda; si ya estaba, no lo toca.

    Solo consulta a Odoo (que únicamente da el saldo de hoy) si eso acerca más
    a la época de la carta que el último saldo guardado.
    """
    from apps.integraciones.odoo.services import obtener_saldo_vacaciones_odoo
    from .models import SolicitudVacacion

    if solicitud.carta_saldo_restante is not None:
        return

    empleado = solicitud.empleado
    corte = _corte_de_la_carta(solicitud)
    guardado = empleado.saldo_vacaciones_fecha_corte
    if (empleado.saldo_vacaciones_dias is None or guardado is None
            or abs(guardado - corte) > abs(timezone.localdate() - corte)):
        if obtener_saldo_vacaciones_odoo(empleado).get('ok'):
            empleado.refresh_from_db(fields=['saldo_vacaciones_dias', 'saldo_vacaciones_fecha_corte'])

    restante = _calcular_saldo_restante(solicitud, corte)
    if restante is not None:
        SolicitudVacacion.objects.filter(pk=solicitud.pk, carta_saldo_restante__isnull=True).update(
            carta_saldo_restante=restante, carta_saldo_corte=corte)
        solicitud.refresh_from_db(fields=['carta_saldo_restante', 'carta_saldo_corte'])


def solicitud_cambio_en_odoo(solicitud):
    """Odoo aprobó, canceló o corrigió la solicitud: su carta se fija de nuevo.

    Una compensación en dinero se imprime en la carta de sus vacaciones, así
    que esa también.
    """
    from apps.surveys.avisos import en_segundo_plano
    from .models import SolicitudVacacion

    afectadas = [solicitud]
    if solicitud.tipo == 'pago_dinero':
        vacaciones = _vacaciones_de_la_compensacion(solicitud)
        if vacaciones:
            afectadas.append(vacaciones)
    ids = [s.pk for s in afectadas]
    SolicitudVacacion.objects.filter(pk__in=ids).update(carta_saldo_restante=None, carta_saldo_corte=None)
    # En segundo plano: consulta a Odoo, que está esperando nuestra respuesta.
    transaction.on_commit(lambda: en_segundo_plano(_fijar_saldos, ids))


def _fijar_saldos(ids):
    from .models import SolicitudVacacion

    for s in SolicitudVacacion.objects.filter(pk__in=ids, estado_local='aprobada_rrhh').select_related('empleado'):
        fijar_saldo_carta(s)


def fijar_cartas_pendientes():
    """Fija el saldo de las cartas aprobadas que aún no lo tienen."""
    from .models import SolicitudVacacion

    _fijar_saldos(list(
        SolicitudVacacion.objects
        .filter(estado_local='aprobada_rrhh', carta_saldo_restante__isnull=True)
        .values_list('pk', flat=True)
    ))


def _vacaciones_de_la_compensacion(compensacion):
    """Única solicitud de tiempo en cuya carta se imprime la compensación.

    Con varias vacaciones cercanas, es la más próxima al lote de nómina entre
    las ya aprobadas; si no había ninguna, la primera que se apruebe. Así no se
    repite en dos cartas ni se pasa de una a otra.
    """
    from .models import SolicitudVacacion

    lote = compensacion.fecha_lote_nomina
    if not lote:
        return None
    margen = timedelta(days=DIAS_CERCANIA_COMPENSACION)
    pagada = _momento_aprobacion(compensacion)

    def prioridad(s):
        if _momento_aprobacion(s) > pagada:
            return 1, _momento_aprobacion(s), s.pk
        distancia = max(s.fecha_inicio - lote, lote - s.fecha_fin, timedelta(0))
        return 0, distancia, s.pk

    return min(SolicitudVacacion.objects.filter(
        empleado=compensacion.empleado, tipo='tiempo', estado_local='aprobada_rrhh',
        fecha_inicio__lte=lote + margen, fecha_fin__gte=lote - margen,
    ), key=prioridad, default=None)


def buscar_compensacion_del_periodo(solicitud):
    """Retorna una SolicitudVacacion de tipo=pago_dinero cercana en el tiempo
    a la solicitud de tiempo dada, o None si no hay.

    Cercanía: la fecha_lote_nomina de la compensación cae a menos de
    DIAS_CERCANIA_COMPENSACION días de fecha_inicio o fecha_fin de la solicitud,
    y no le corresponde a otras vacaciones cercanas.
    """
    from .models import SolicitudVacacion

    if solicitud.tipo != 'tiempo' or not solicitud.fecha_inicio:
        return None

    ventana_ini = solicitud.fecha_inicio - timedelta(days=DIAS_CERCANIA_COMPENSACION)
    ventana_fin = (solicitud.fecha_fin or solicitud.fecha_inicio) + timedelta(days=DIAS_CERCANIA_COMPENSACION)

    compensaciones = (
        SolicitudVacacion.objects
        .filter(
            empleado=solicitud.empleado,
            tipo='pago_dinero',
            estado_local='aprobada_rrhh',
            fecha_lote_nomina__gte=ventana_ini,
            fecha_lote_nomina__lte=ventana_fin,
        )
        .order_by('-fecha_creacion')
    )
    return next((c for c in compensaciones if _vacaciones_de_la_compensacion(c) == solicitud), None)


def _construir_estilos():
    base = getSampleStyleSheet()
    return {
        'body': ParagraphStyle(
            'body', parent=base['BodyText'],
            fontSize=11, leading=15, alignment=TA_JUSTIFY, spaceAfter=8,
        ),
        'meta': ParagraphStyle(
            'meta', parent=base['Normal'],
            fontSize=11, leading=14,
        ),
        'destinatario': ParagraphStyle(
            'destinatario', parent=base['Normal'],
            fontSize=11, leading=14,
        ),
        'asunto': ParagraphStyle(
            'asunto', parent=base['Normal'],
            fontSize=12, leading=15, alignment=TA_CENTER,
            spaceBefore=14, spaceAfter=14, fontName='Helvetica-Bold',
        ),
        'linea_desglose': ParagraphStyle(
            'linea_desglose', parent=base['Normal'],
            fontSize=11, leading=16, spaceAfter=2,
        ),
        'total': ParagraphStyle(
            'total', parent=base['Normal'],
            fontSize=12, leading=16, spaceBefore=6, spaceAfter=12,
            fontName='Helvetica-Bold',
        ),
        'nota': ParagraphStyle(
            'nota', parent=base['BodyText'],
            fontSize=10.5, leading=14, alignment=TA_JUSTIFY, spaceAfter=8,
        ),
        'firma_label': ParagraphStyle(
            'firma_label', parent=base['Normal'],
            fontSize=10, leading=13, alignment=TA_CENTER,
        ),
    }


def generar_carta_vacaciones(solicitud):
    """Genera el PDF de la carta de vacaciones. Retorna bytes.

    La solicitud debe estar en estado 'aprobada_rrhh'. Si es tipo=tiempo y
    existe una compensación en dinero del mismo período, se incluye como
    línea adicional.
    """
    empleado = solicitud.empleado
    ciudad = (empleado.sede.nombre if empleado.sede else 'Caldas').strip()

    # Desglose
    if solicitud.tipo == 'tiempo' and solicitud.fecha_inicio and solicitud.fecha_fin:
        clas = clasificar_rango(solicitud.fecha_inicio, solicitud.fecha_fin)
        dias_habiles = clas['habiles']
        dias_no_habiles = clas['festivos']
        fecha_regreso = proximo_dia_habil(solicitud.fecha_fin)
    else:
        dias_habiles = 0
        dias_no_habiles = 0
        fecha_regreso = None

    # Compensación en dinero del mismo período (si aplica)
    compensacion = buscar_compensacion_del_periodo(solicitud) if solicitud.tipo == 'tiempo' else None
    dias_dinero = Decimal('0')
    valor_dinero = Decimal('0')
    fecha_lote = None
    if solicitud.tipo == 'pago_dinero':
        dias_dinero = solicitud.dias_compensados or Decimal('0')
        valor_dinero = solicitud.valor_compensacion or Decimal('0')
        fecha_lote = solicitud.fecha_lote_nomina
    elif compensacion:
        dias_dinero = compensacion.dias_compensados or Decimal('0')
        valor_dinero = compensacion.valor_compensacion or Decimal('0')
        fecha_lote = compensacion.fecha_lote_nomina

    total_dias = Decimal(dias_habiles) + Decimal(dias_no_habiles) + dias_dinero

    # Documento
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=LETTER,
        leftMargin=2.5 * cm, rightMargin=2.5 * cm,
        topMargin=2.5 * cm, bottomMargin=2.5 * cm,
        title=f'Carta vacaciones {empleado.nombre_completo}',
        author='Construinmuniza — SIGHU',
    )
    st = _construir_estilos()
    story = []

    # Encabezado: ciudad + fecha
    story.append(Paragraph(f'{ciudad}, {_fecha_larga(fecha_aprobacion(solicitud))}', st['meta']))
    story.append(Spacer(1, 0.8 * cm))

    # Destinatario
    doc_num = empleado.numero_documento
    story.append(Paragraph('Señor(a)', st['destinatario']))
    story.append(Paragraph(f'<b>{empleado.nombre_completo.upper()}</b>', st['destinatario']))
    story.append(Paragraph(f'<b>CC {doc_num}</b>', st['destinatario']))

    # Asunto
    if solicitud.tipo == 'pago_dinero':
        asunto = 'Asunto: Compensación de vacaciones en dinero'
    elif compensacion:
        asunto = 'Asunto: Vacaciones disfrutadas en dinero y/o hábiles'
    else:
        asunto = 'Asunto: Vacaciones disfrutadas'
    story.append(Paragraph(asunto, st['asunto']))

    # Cuerpo principal
    if solicitud.tipo == 'tiempo':
        rango_txt = (
            f'({_fecha_larga(solicitud.fecha_inicio)} al '
            f'{_fecha_larga(solicitud.fecha_fin)})'
        )
        parrafo = (
            f'Por medio de la presente se le informa que según su solicitud de '
            f'vacaciones serán otorgadas <b>{dias_habiles}</b> días hábiles '
            f'distribuidos así {rango_txt}'
        )
        if compensacion and dias_dinero > 0:
            parrafo += (
                f' y <b>{int(dias_dinero):02d}</b> días en dinero según la '
                f'verificación correspondiente, los cuales serán pagados '
                f'en el lote de nómina del <b>{_fecha_larga(fecha_lote)}</b>'
            )
        parrafo += '. '
        if fecha_regreso:
            parrafo += f'Regresa el <b>{_fecha_larga_may(fecha_regreso)}</b> en su horario habitual.'
        story.append(Paragraph(parrafo, st['body']))
    else:
        # tipo=pago_dinero (compensación pura, sin días de tiempo)
        parrafo = (
            f'Por medio de la presente se le informa que se le aplicó una '
            f'compensación de vacaciones en dinero por <b>{int(dias_dinero):02d}</b> '
            f'días, por valor de <b>${valor_dinero:,.0f}</b>, en el lote de '
            f'nómina del <b>{_fecha_larga(fecha_lote)}</b>.'
        ).replace(',', '.')
        story.append(Paragraph(parrafo, st['body']))

    story.append(Spacer(1, 0.3 * cm))

    # Desglose de días
    if solicitud.tipo == 'tiempo':
        story.append(Paragraph(f'<b>{dias_habiles:02d}</b>&nbsp;&nbsp;días hábiles', st['linea_desglose']))
        story.append(Paragraph(f'<b>{dias_no_habiles:02d}</b>&nbsp;&nbsp;días festivos', st['linea_desglose']))
    if dias_dinero > 0:
        story.append(Paragraph(f'<b>{int(dias_dinero):02d}</b>&nbsp;&nbsp;días en dinero', st['linea_desglose']))
    story.append(Paragraph(f'<b>Total: {int(total_dias)} días</b>', st['total']))

    # Nota del saldo restante
    fijar_saldo_carta(solicitud)
    if solicitud.carta_saldo_restante is not None:
        saldo_txt = f'{solicitud.carta_saldo_restante:.1f}'.rstrip('0').rstrip('.')
        story.append(Paragraph(
            f'<b>NOTA:</b> Recuerde que al corte del '
            f'{_fecha_larga(solicitud.carta_saldo_corte)} le quedan '
            f'<b>{saldo_txt} días</b> hábiles por pagar y disfrutar. '
            f'Este valor es estimado y puede variar.',
            st['nota'],
        ))

    story.append(Spacer(1, 1.5 * cm))

    # Firmas — dos columnas
    firma_data = [
        [
            Paragraph('Firma RRHH', st['firma_label']),
            Paragraph('Firma empleado', st['firma_label']),
        ],
        [
            Paragraph('&nbsp;', st['firma_label']),
            Paragraph('&nbsp;', st['firma_label']),
        ],
        [
            Paragraph('_______________________', st['firma_label']),
            Paragraph('_______________________', st['firma_label']),
        ],
        [
            Paragraph('<b>Talento Humano</b>', st['firma_label']),
            Paragraph(f'<b>{empleado.nombre_completo}</b><br/>CC {doc_num}', st['firma_label']),
        ],
    ]
    firma_tbl = Table(firma_data, colWidths=[8 * cm, 8 * cm])
    firma_tbl.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LEFTPADDING', (0, 0), (-1, -1), 6),
        ('RIGHTPADDING', (0, 0), (-1, -1), 6),
    ]))
    story.append(KeepTogether(firma_tbl))

    # Pie discreto con constancia
    story.append(Spacer(1, 1.2 * cm))
    pie_texto = (
        f'<font size=8 color="#6c757d"><i>Documento generado por SIGHU '
        f'como constancia de la solicitud '
        f'{solicitud.pk}. El empleado declaró estar al tanto de sus '
        f'vacaciones aprobadas al descargar este documento.</i></font>'
    )
    story.append(Paragraph(pie_texto, st['firma_label']))

    doc.build(story)
    return buf.getvalue()
