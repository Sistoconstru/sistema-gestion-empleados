"""Retiros desde Odoo: causa real (opcional) y auditoría de la llamada.

`motivo` solo dice cómo terminó el contrato; en producción 31 de 49 retiros
llegaron como "terminación de contrato a término indefinido", que puede ser
una renuncia o un despido. `causa` es la razón real.
"""
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.core.models import LogActividad
from apps.employees.models import Empleado, EstadoEmpleado

from .tests import _crear_empleado_minimo

URL = '/api/v1/odoo/empleados/inactivar/'


@override_settings(SIGHU_ODOO_TOKEN='test-token-secreto', SIGHU_ODOO_WEBHOOK_URL='', SIGHU_ODOO_WEBHOOK_TOKEN='')
class RetiroCausaTests(TestCase):

    def setUp(self):
        EstadoEmpleado.objects.get_or_create(codigo='RETIRADO', defaults={'nombre': 'Retirado'})
        self.emp = _crear_empleado_minimo()
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION='Token test-token-secreto')

    def retirar(self, **extra):
        cuerpo = {
            'sighu_uuid': str(self.emp.pk), 'numero_documento': self.emp.numero_documento,
            'fecha_retiro': '2026-11-20', 'motivo': 'terminacion_contrato',
            'observacion': 'Terminación de contrato a término indefinido.', 'origen': 'odoo', **extra,
        }
        return self.client.post(URL, cuerpo, format='json')

    def test_guarda_la_causa_real(self):
        r = self.retirar(causa='renuncia_voluntaria', causa_detalle='Renuncia voluntaria')
        self.assertEqual(r.status_code, 200)
        self.emp.refresh_from_db()
        self.assertEqual(self.emp.causa_retiro, 'renuncia_voluntaria')
        self.assertEqual(self.emp.causa_retiro_detalle, 'Renuncia voluntaria')
        self.assertEqual(self.emp.grupo_causa_retiro, 'Voluntario')

    def test_sin_causa_funciona_como_antes(self):
        r = self.retirar()
        self.assertEqual(r.status_code, 200)
        self.emp.refresh_from_db()
        self.assertEqual(self.emp.estado.codigo, 'RETIRADO')
        self.assertEqual(self.emp.causa_retiro, '')

    def test_causa_invalida_se_rechaza_con_la_lista(self):
        r = self.retirar(causa='se_aburrio')
        self.assertEqual(r.status_code, 400)
        self.assertIn('renuncia_voluntaria', r.json()['error'])
        self.emp.refresh_from_db()
        self.assertNotEqual(self.emp.estado.codigo, 'RETIRADO')

    def test_corregir_la_causa_sobrescribe(self):
        self.retirar(causa='renuncia_voluntaria')
        r = self.retirar(causa='mutuo_acuerdo')
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('ya_inactivo', r.json())
        self.emp.refresh_from_db()
        self.assertEqual(self.emp.causa_retiro, 'mutuo_acuerdo')

    def test_misma_llamada_dos_veces_es_idempotente(self):
        self.retirar(causa='renuncia_voluntaria')
        r = self.retirar(causa='renuncia_voluntaria')
        self.assertTrue(r.json().get('ya_inactivo'))

    # --- Auditoría -----------------------------------------------------------

    def test_la_auditoria_guarda_lo_que_envio_odoo(self):
        """Antes el registro quedaba vacío: DRF consumía el cuerpo primero."""
        self.retirar(causa='renuncia_voluntaria')
        log = LogActividad.objects.filter(url_accedida=URL).latest('fecha_accion')
        self.assertEqual(log.cambios_realizados['causa'], 'renuncia_voluntaria')
        self.assertEqual(log.accion, 'inactivar')
        self.assertIn('retiró desde Odoo a Juan Carlos Perez Gomez', log.descripcion)
        self.assertIn('Renuncia voluntaria', log.descripcion)

    def test_la_auditoria_registra_los_rechazos(self):
        self.retirar(causa='se_aburrio')
        log = LogActividad.objects.filter(url_accedida=URL).latest('fecha_accion')
        self.assertEqual(log.accion, 'rechazo_odoo')
        self.assertIn('RECHAZADO por SIGHU (HTTP 400)', log.descripcion)
        self.assertIn('causa invalida', log.descripcion)

    def test_la_ficha_muestra_la_causa(self):
        from django.contrib.auth import get_user_model
        self.retirar(causa='renuncia_voluntaria')
        staff = get_user_model().objects.create_superuser('rrhh', 'r@x.co', 'x-9slek31')
        from django.test import Client
        c = Client()
        c.force_login(staff)
        from django.urls import reverse
        r = c.get(reverse('employees:empleado_detail', args=[self.emp.pk]))
        self.assertContains(r, 'Renuncia voluntaria · Voluntario')
        self.assertContains(r, 'Retiro 20/11/2026')
