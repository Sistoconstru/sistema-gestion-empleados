"""Solicitar vacaciones: fecha final y de regreso a partir de los días."""
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.employees.models import SolicitudVacacion
from apps.integraciones.odoo.tests import _crear_empleado_minimo


class CalcularVacacionesTests(TestCase):

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser('rrhh', 'r@x.co', 'x-9slek31'))

    def calcular(self, **datos):
        return self.client.get(reverse('employees:vacacion_calcular_fechas'), datos)

    def test_seis_dias_desde_el_14_de_diciembre(self):
        self.assertEqual(self.calcular(inicio='2026-12-14', dias=6).json(), {
            'dias': 6, 'fin': '2026-12-19',
            'fin_texto': 'sábado 19 de diciembre de 2026',
            'regreso_texto': 'lunes 21 de diciembre de 2026',
            'regresa_sabado': False,
        })

    def test_avisa_si_regresa_un_sabado(self):
        self.assertTrue(self.calcular(inicio='2026-12-14', dias=5).json()['regresa_sabado'])

    def test_salta_domingos_y_festivos(self):
        # 21-24, 26 (25 festivo), 28: seis hábiles.
        d = self.calcular(inicio='2026-12-21', dias=6).json()
        self.assertEqual(d['fin'], '2026-12-28')
        # 31 de diciembre: regresa el 2 de enero.
        self.assertEqual(self.calcular(inicio='2026-12-31', dias=1).json()['regreso_texto'], 'sábado 2 de enero de 2027')

    def test_desde_la_fecha_final(self):
        self.assertEqual(self.calcular(inicio='2026-12-14', fin='2026-12-19').json()['dias'], 6)

    def test_datos_invalidos(self):
        for datos in ({'inicio': '2026-12-13', 'dias': 6}, {'inicio': '', 'dias': 6},
                      {'inicio': '2026-12-14', 'dias': 0}, {'inicio': '2026-12-14', 'dias': 'x'},
                      {'inicio': '2026-12-14'}, {'inicio': '2026-12-14', 'fin': '2026-12-01'}):
            r = self.calcular(**datos)
            self.assertEqual(r.status_code, 400, datos)
            self.assertTrue(r.json()['error'])

    def test_permite_otra_solicitud_con_una_aprobada(self):
        emp = _crear_empleado_minimo()
        hoy = timezone.localdate()
        SolicitudVacacion.objects.create(
            empleado=emp, tipo='tiempo', estado_local='aprobada_rrhh', creado_por=emp.creado_por,
            fecha_inicio=hoy + timedelta(days=10), fecha_fin=hoy + timedelta(days=15))
        url = reverse('employees:vacacion_nueva', args=[emp.pk])
        datos = {'fecha_inicio': hoy + timedelta(days=40), 'fecha_fin': hoy + timedelta(days=45)}
        envio = 'apps.integraciones.odoo.services.enviar_vacacion_a_odoo'
        with patch(envio, return_value=(True, {'leave_id': 9, 'dias': 5})):
            self.client.post(url, datos)
        self.assertEqual(emp.solicitudes_vacacion.filter(estado_local='enviada_pendiente_rrhh').count(), 1)
        with patch(envio, return_value=(False, {'motivo': 'Se cruza con otra solicitud'})):
            r = self.client.post(url, datos, follow=True)
        self.assertContains(r, 'Se cruza con otra solicitud')

    def test_el_formulario_tiene_el_boton(self):
        r = self.client.get(reverse('employees:vacacion_nueva', args=[_crear_empleado_minimo().pk]))
        self.assertContains(r, 'btn-calcular')
        for campo in ('id_fecha_inicio', 'id_fecha_fin', 'id_observaciones'):
            self.assertContains(r, f'id="{campo}"')
