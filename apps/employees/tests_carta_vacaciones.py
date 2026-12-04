"""Carta de vacaciones: dice lo mismo sin importar cuándo se descargue."""
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from reportlab.platypus import Paragraph

from apps.employees.models import Empleado, SolicitudVacacion
from apps.employees.vacaciones_carta import buscar_compensacion_del_periodo, fijar_saldo_carta
from apps.integraciones.odoo.tests import _crear_empleado_minimo

ODOO = 'apps.integraciones.odoo.services.obtener_saldo_vacaciones_odoo'
SIN_ODOO = {'ok': False, 'motivo': 'timeout'}


class CartaVacacionesTests(TestCase):

    def setUp(self):
        self.rrhh = get_user_model().objects.create_superuser('rrhh', 'r@x.co', 'x-9slek31')
        self.emp = _crear_empleado_minimo()
        self.client.force_login(self.rrhh)

    def solicitud(self, aprobada, **campos):
        campos.setdefault('tipo', 'tiempo')
        return SolicitudVacacion.objects.create(
            empleado=self.emp, estado_local='aprobada_rrhh', creado_por=self.rrhh,
            respuesta_odoo={'fecha_estado': f'{aprobada}T15:00:00Z'}, **campos)

    def saldo(self, dias, corte):
        Empleado.objects.filter(pk=self.emp.pk).update(
            saldo_vacaciones_dias=Decimal(dias), saldo_vacaciones_fecha_corte=corte)

    def fijar(self, s):
        s = SolicitudVacacion.objects.get(pk=s.pk)
        with patch(ODOO, return_value=SIN_ODOO):
            fijar_saldo_carta(s)
        return s.carta_saldo_restante, s.carta_saldo_corte

    def carta(self, s):
        """Textos impresos en el PDF."""
        with patch(ODOO, return_value=SIN_ODOO), \
                patch('apps.employees.vacaciones_carta.Paragraph', wraps=Paragraph) as p:
            r = self.client.get(reverse('employees:descargar_carta_vacaciones_rrhh', args=[s.pk]))
        self.assertEqual(r['Content-Type'], 'application/pdf')
        return ' '.join(c.args[0] for c in p.call_args_list)

    def test_resta_las_vacaciones_aprobadas_que_no_han_empezado(self):
        # Lunes a sábado: 6 hábiles.
        s = self.solicitud('2026-11-05', fecha_inicio=date(2026, 11, 23), fecha_fin=date(2026, 11, 28))
        self.saldo('20', date(2026, 11, 5))
        self.assertEqual(self.fijar(s), (Decimal('14'), date(2026, 11, 5)))

    def test_la_carta_no_cambia_con_el_tiempo(self):
        s = self.solicitud('2026-11-05', fecha_inicio=date(2026, 11, 23), fecha_fin=date(2026, 11, 28))
        self.saldo('20', date(2026, 11, 5))
        primera = self.carta(s)
        self.assertIn('al corte del 05 de noviembre del 2026 le quedan <b>14 días</b>', primera)
        self.assertIn('estimado y puede variar', primera)
        self.saldo('3', date(2027, 6, 1))
        self.assertEqual(self.carta(s), primera)

    def test_estima_la_epoca_con_un_saldo_posterior(self):
        """Saldo un año después: 14 + 15 acumulados - 6 de otras vacaciones."""
        s = self.solicitud('2026-11-05', fecha_inicio=date(2026, 11, 23), fecha_fin=date(2026, 11, 28))
        self.solicitud('2027-02-01', fecha_inicio=date(2027, 2, 8), fecha_fin=date(2027, 2, 13))
        self.saldo('23', date(2027, 11, 5))
        self.assertEqual(self.fijar(s), (Decimal('14'), date(2026, 11, 5)))

    def test_aprobada_despues_de_empezar_usa_corte_anterior_al_inicio(self):
        s = self.solicitud('2026-07-21', fecha_inicio=date(2026, 7, 9), fecha_fin=date(2026, 7, 9))
        self.saldo('10', date(2026, 7, 21))
        restante, corte = self.fijar(s)
        self.assertEqual(corte, date(2026, 7, 8))
        self.assertEqual(restante, Decimal('9.47'))  # 10 - 13 días de acumulación

    def test_incluye_los_dias_en_dinero_del_mismo_periodo(self):
        s = self.solicitud('2026-11-05', fecha_inicio=date(2026, 11, 23), fecha_fin=date(2026, 11, 28))
        self.solicitud('2026-11-10', tipo='pago_dinero', fecha_lote_nomina=date(2026, 11, 15), dias_compensados=7)
        self.saldo('20', date(2026, 11, 5))
        self.assertEqual(self.fijar(s)[0], Decimal('7'))

    def test_varias_solicitudes_descuentan_en_orden_de_aprobacion(self):
        """La de febrero se aprobó antes el mismo día, aunque se disfrute después."""
        febrero = self.solicitud('2026-11-05', fecha_inicio=date(2027, 2, 8), fecha_fin=date(2027, 2, 13))
        self.saldo('20', date(2026, 11, 5))
        sola = self.fijar(febrero)
        noviembre = self.solicitud('2026-11-05', fecha_inicio=date(2026, 11, 23), fecha_fin=date(2026, 11, 28))
        noviembre.respuesta_odoo = {'fecha_estado': '2026-11-05T16:00:00Z'}
        noviembre.save()
        self.assertEqual(self.fijar(noviembre)[0], Decimal('8'))
        # La de febrero dice lo mismo si se calcula cuando ya existen las dos.
        SolicitudVacacion.objects.filter(pk=febrero.pk).update(carta_saldo_restante=None)
        self.assertEqual(self.fijar(febrero), sola)
        self.assertEqual(sola[0], Decimal('14'))

    def test_el_dinero_sale_en_una_sola_carta(self):
        lejana = self.solicitud('2026-11-05', fecha_inicio=date(2026, 11, 9), fecha_fin=date(2026, 11, 10))
        cercana = self.solicitud('2026-11-05', fecha_inicio=date(2026, 11, 23), fecha_fin=date(2026, 11, 28))
        pago = self.solicitud('2026-11-10', tipo='pago_dinero', fecha_lote_nomina=date(2026, 11, 20), dias_compensados=7)
        # Aprobada después del pago: no se lo quita a la carta que ya lo tenía.
        posterior = self.solicitud('2026-11-18', fecha_inicio=date(2026, 11, 20), fecha_fin=date(2026, 11, 21))
        self.assertEqual(buscar_compensacion_del_periodo(cercana), pago)
        self.assertIsNone(buscar_compensacion_del_periodo(lejana))
        self.assertIsNone(buscar_compensacion_del_periodo(posterior))

    def test_sin_saldo_avisa_a_rrhh(self):
        s = self.solicitud('2026-11-05', fecha_inicio=date(2026, 11, 23), fecha_fin=date(2026, 11, 28))
        self.assertNotIn('NOTA', self.carta(s))
        panel = self.client.get(reverse('employees:vacaciones_admin_panel'))
        self.assertContains(panel, 'salió sin la nota de días disponibles')

    @override_settings(SIGHU_ODOO_TOKEN='t0k')
    def test_al_aprobar_odoo_se_fija_el_saldo(self):
        s = SolicitudVacacion.objects.create(
            empleado=self.emp, tipo='tiempo', estado_local='enviada_pendiente_rrhh', creado_por=self.rrhh,
            leave_id_odoo=77, fecha_inicio=date(2026, 11, 23), fecha_fin=date(2026, 11, 28))
        self.saldo('20', date(2026, 11, 5))
        with patch(ODOO, return_value=SIN_ODOO), \
                patch('apps.surveys.avisos.en_segundo_plano', side_effect=lambda f, *a: f(*a)), \
                self.captureOnCommitCallbacks(execute=True):
            r = self.client.post(
                '/api/v1/odoo/vacaciones/estado/',
                {'leave_id': 77, 'estado': 'aprobada', 'fecha_estado': '2026-11-05T15:00:00Z'},
                content_type='application/json', HTTP_AUTHORIZATION='Token t0k')
        self.assertEqual(r.status_code, 200)
        s.refresh_from_db()
        self.assertEqual(s.carta_saldo_restante, Decimal('14'))
