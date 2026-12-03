"""Saldo de vacaciones: sincronización diaria y lo que ven jefe y empleado."""
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.employees.models import Empleado
from apps.integraciones.odoo.services import sincronizar_saldos_vacaciones
from apps.integraciones.odoo.tests import _crear_empleado_minimo


class SaldosVacacionesTests(TestCase):

    def setUp(self):
        self.emp = _crear_empleado_minimo()

    @override_settings(SIGHU_ODOO_SALDOS_URL='https://odoo.test/saldos', SIGHU_ODOO_WEBHOOK_TOKEN='t0k')
    def test_sincroniza_por_uuid_y_por_cedula(self):
        for llave in ({'sighu_uuid': str(self.emp.pk)},
                      {'sighu_uuid': False, 'cedula': self.emp.numero_documento}):
            Empleado.objects.update(saldo_vacaciones_dias=None)
            with patch('apps.integraciones.odoo.services.requests.get') as get:
                get.return_value.json.return_value = {'fecha_corte': '2026-12-03', 'saldos': [
                    {**llave, 'saldo_dias_disponibles': 14.63},
                    {'sighu_uuid': 'otro', 'cedula': 'no-existe', 'saldo_dias_disponibles': 5},
                ]}
                self.assertEqual(sincronizar_saldos_vacaciones(), 1)
            self.emp.refresh_from_db()
            self.assertEqual(self.emp.saldo_vacaciones_dias, Decimal('14.63'))
            self.assertEqual(self.emp.saldo_vacaciones_fecha_corte, date(2026, 12, 3))

    def test_jefe_y_empleado_ven_el_mismo_saldo(self):
        usuario = get_user_model().objects.create_user('jefe', password='x-9slek31')
        Empleado.objects.filter(pk=self.emp.pk).update(
            usuario=usuario, saldo_vacaciones_dias=Decimal('14.63'),
            saldo_vacaciones_fecha_corte=date(2026, 12, 3), saldo_vacaciones_actualizado=timezone.now())
        self.client.force_login(usuario)
        with patch('apps.employees.views._equipo_del_jefe', return_value=Empleado.objects.all()):
            equipo = self.client.get(reverse('employees:vacaciones_equipo'))
        self.assertContains(equipo, 'Días disponibles')
        self.assertContains(equipo, 'Mi equipo (1)')
        with patch('apps.integraciones.odoo.services.obtener_saldo_vacaciones_odoo') as odoo:
            propio = self.client.get(reverse('employees:mis_vacaciones'))
        odoo.assert_not_called()  # el guardado es de hoy
        for r in (equipo, propio):
            self.assertContains(r, '14,63')
