"""Generación de la carta de vacaciones en PDF.

Ver docs/INTEGRACION_ODOO_VACACIONES.md para el modelo de datos subyacente.
La carta funciona como constancia impresa de la solicitud aprobada que el
empleado descarga habiendo aceptado un checkbox de consentimiento.
"""

import io
from datetime import date, timedelta
from decimal import Decimal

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


def _actualizar_saldo_desde_odoo(empleado):
    """Trae el saldo vigente de Odoo antes de imprimir la carta.

    Sin esto la carta dependía de que el empleado hubiera abierto alguna vez
    "Mis vacaciones" (el único otro sitio que consulta el saldo): si no, salía
    sin la nota. Si Odoo no responde, se usa el último saldo guardado.
    """
    from apps.integraciones.odoo.services import obtener_saldo_vacaciones_odoo

    if obtener_saldo_vacaciones_odoo(empleado).get('ok'):
        empleado.refresh_from_db(fields=[
            'saldo_vacaciones_dias',
            'saldo_vacaciones_fecha_corte',
            'saldo_vacaciones_actualizado',
        ])


def _saldo_restante_al_dia(empleado):
    """Saldo de vacaciones que le queda al empleado, o None si no se conoce.

    Es el saldo de Odoo menos las solicitudes aprobadas que empiezan DESPUÉS
    del corte de ese saldo. Las anteriores ya las descontó Odoo, incluida la de
    la propia carta: restarla siempre le quitaba esos días dos veces.

    Odoo lleva el saldo en días hábiles, así que los festivos no consumen.
    """
    from .models import SolicitudVacacion

    fecha_corte = empleado.saldo_vacaciones_fecha_corte
    if empleado.saldo_vacaciones_dias is None or fecha_corte is None:
        return None

    restante = Decimal(empleado.saldo_vacaciones_dias)
    for s in SolicitudVacacion.objects.filter(empleado=empleado, estado_local='aprobada_rrhh'):
        if s.tipo == 'tiempo' and s.fecha_inicio and s.fecha_fin:
            if s.fecha_inicio > fecha_corte:
                restante -= clasificar_rango(s.fecha_inicio, s.fecha_fin)['habiles']
        elif s.tipo == 'pago_dinero' and s.fecha_lote_nomina:
            if s.fecha_lote_nomina > fecha_corte:
                restante -= s.dias_compensados or 0

    # No mostramos saldos negativos en la carta: Odoo maneja las reglas duras.
    return max(restante, Decimal(0))


def buscar_compensacion_del_periodo(solicitud):
    """Retorna una SolicitudVacacion de tipo=pago_dinero cercana en el tiempo
    a la solicitud de tiempo dada, o None si no hay.

    Cercanía: la fecha_lote_nomina de la compensación cae a menos de
    DIAS_CERCANIA_COMPENSACION días de fecha_inicio o fecha_fin de la solicitud.
    """
    from .models import SolicitudVacacion

    if solicitud.tipo != 'tiempo' or not solicitud.fecha_inicio:
        return None

    ventana_ini = solicitud.fecha_inicio - timedelta(days=DIAS_CERCANIA_COMPENSACION)
    ventana_fin = (solicitud.fecha_fin or solicitud.fecha_inicio) + timedelta(days=DIAS_CERCANIA_COMPENSACION)

    return (
        SolicitudVacacion.objects
        .filter(
            empleado=solicitud.empleado,
            tipo='pago_dinero',
            estado_local='aprobada_rrhh',
            fecha_lote_nomina__gte=ventana_ini,
            fecha_lote_nomina__lte=ventana_fin,
        )
        .order_by('-fecha_creacion')
        .first()
    )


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
    hoy = date.today()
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
    story.append(Paragraph(f'{ciudad}, {_fecha_larga(hoy)}', st['meta']))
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
    _actualizar_saldo_desde_odoo(empleado)
    restante = _saldo_restante_al_dia(empleado)
    if restante is not None:
        saldo_txt = f'{restante:.1f}'.rstrip('0').rstrip('.')
        story.append(Paragraph(
            f'<b>NOTA:</b> Recuerde que le quedan <b>{saldo_txt} días</b> '
            f'hábiles por pagar y disfrutar.',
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
        f'el {hoy.strftime("%d/%m/%Y")} como constancia de la solicitud '
        f'{solicitud.pk}. El empleado declaró estar al tanto de sus '
        f'vacaciones aprobadas al descargar este documento.</i></font>'
    )
    story.append(Paragraph(pie_texto, st['firma_label']))

    doc.build(story)
    return buf.getvalue()
