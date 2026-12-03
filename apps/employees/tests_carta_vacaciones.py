"""Carta de vacaciones: la nota de días disponibles."""
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.employees.models import Empleado, SolicitudVacacion
from apps.employees.vacaciones_carta import _saldo_restante_al_dia
from apps.integraciones.odoo.tests import _crear_empleado_minimo

ODOO = 'apps.integraciones.odoo.services.obtener_saldo_vacaciones_odoo'


class CartaVacacionesTests(TestCase):

    def setUp(self):
        self.rrhh = get_user_model().objects.create_superuser('rrhh', 'r@x.co', 'x-9slek31')
        self.emp = _crear_empleado_minimo()
        self.client.force_login(self.rrhh)

    def solicitud(self, **campos):
        return SolicitudVacacion.objects.create(
            empleado=self.emp, estado_local='aprobada_rrhh', creado_por=self.rrhh, **campos)

    def saldo(self, dias, corte):
        Empleado.objects.filter(pk=self.emp.pk).update(
            saldo_vacaciones_dias=Decimal(dias), saldo_vacaciones_fecha_corte=corte)
        self.emp.refresh_from_db()

    def descargar(self, s):
        return self.client.get(reverse('employees:descargar_carta_vacaciones_rrhh', args=[s.pk]))

    def test_la_carta_de_rrhh_trae_el_saldo_de_odoo(self):
        """El empleado nunca abrió "Mis vacaciones": antes salía sin nota."""
        s = self.solicitud(tipo='tiempo', fecha_inicio=date(2026, 11, 9), fecha_fin=date(2026, 11, 20))

        def odoo(empleado):
            Empleado.objects.filter(pk=empleado.pk).update(
                saldo_vacaciones_dias=Decimal('5.5'), saldo_vacaciones_fecha_corte=date(2026, 12, 3))
            return {'ok': True}

        with patch(ODOO, side_effect=odoo), \
                patch('apps.employees.vacaciones_carta.Paragraph', wraps=__import__(
                    'reportlab.platypus', fromlist=['Paragraph']).Paragraph) as parrafo:
            r = self.descargar(s)
        self.assertEqual(r['Content-Type'], 'application/pdf')
        textos = ' '.join(c.args[0] for c in parrafo.call_args_list)
        self.assertIn('le quedan <b>5.5 días</b>', textos)

    def test_sin_saldo_avisa_a_rrhh(self):
        s = self.solicitud(tipo='tiempo', fecha_inicio=date(2026, 11, 9), fecha_fin=date(2026, 11, 20))
        with patch(ODOO, return_value={'ok': False, 'motivo': 'timeout'}):
            self.assertEqual(self.descargar(s)['Content-Type'], 'application/pdf')
        panel = self.client.get(reverse('employees:vacaciones_admin_panel'))
        self.assertContains(panel, 'salió sin la nota de días disponibles')

    def test_vacaciones_anteriores_al_corte_no_se_restan_otra_vez(self):
        self.solicitud(tipo='tiempo', fecha_inicio=date(2026, 7, 9), fecha_fin=date(2026, 7, 9))
        self.solicitud(tipo='pago_dinero', fecha_lote_nomina=date(2026, 7, 1), dias_compensados=7)
        self.saldo('9.63', date(2026, 9, 23))
        self.assertEqual(_saldo_restante_al_dia(self.emp), Decimal('9.63'))

    def test_vacaciones_futuras_si_se_restan(self):
        # Lunes a sábado: 6 hábiles.
        self.solicitud(tipo='tiempo', fecha_inicio=date(2026, 12, 14), fecha_fin=date(2026, 12, 19))
        self.saldo('15', date(2026, 12, 3))
        self.assertEqual(_saldo_restante_al_dia(self.emp), Decimal('9'))
