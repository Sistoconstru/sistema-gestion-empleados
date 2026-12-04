"""Vacaciones en dinero: el jefe las pide, Odoo las aprueba o rechaza."""
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

import requests
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.employees.models import Empleado, SolicitudVacacion
from apps.employees.vacaciones_carta import fecha_aprobacion
from apps.integraciones.odoo.tests import _crear_empleado_minimo
from apps.notifications.models import Notificacion

POST = 'apps.integraciones.odoo.services.requests.post'


@override_settings(SIGHU_ODOO_WEBHOOK_VACACIONES_URL='https://odoo.test/vacaciones',
                   SIGHU_ODOO_WEBHOOK_TOKEN='t0k', SIGHU_ODOO_TOKEN='t0k')
class VacacionesDineroTests(TestCase):

    def setUp(self):
        self.rrhh = get_user_model().objects.create_superuser('rrhh', 'r@x.co', 'x-9slek31')
        self.emp = _crear_empleado_minimo()
        Empleado.objects.filter(pk=self.emp.pk).update(
            usuario=get_user_model().objects.create_user('emp', password='x-9slek31'),
            saldo_vacaciones_dias=Decimal('14.63'), saldo_vacaciones_fecha_corte=timezone.localdate(),
            saldo_vacaciones_actualizado=timezone.now())
        self.client.force_login(self.rrhh)
        self.url = reverse('employees:vacacion_dinero_nueva', args=[self.emp.pk])

    def pedir(self, dias, respuesta=None, **kwargs):
        with patch(POST, **kwargs) as post:
            if not kwargs:
                post.return_value.status_code = 200
                post.return_value.headers = {'content-type': 'application/json'}
                post.return_value.json.return_value = respuesta or {'status': 'recibido'}
            self.respuesta = self.client.post(self.url, {'dias': dias, 'observaciones': 'Viaje'}, follow=True)
        self.post = post
        return SolicitudVacacion.objects.order_by('-fecha_creacion').first()

    def importar(self, **datos):
        with patch('apps.surveys.avisos.en_segundo_plano'):
            return self.client.post('/api/v1/odoo/vacaciones/importar/', {'tipo': 'dinero', **datos},
                                    content_type='application/json', HTTP_AUTHORIZATION='Token t0k')

    def test_envia_a_odoo(self):
        s = self.pedir(7)
        self.assertEqual((s.tipo, s.estado_local, s.dias_compensados), ('pago_dinero', 'enviada_pendiente_rrhh', 7))
        self.assertEqual(self.post.call_args.kwargs['json'], {
            'tipo': 'dinero', 'solicitud_sighu_id': str(s.pk), 'sighu_uuid': str(self.emp.pk),
            'dias': 7, 'aprobado_por': '', 'observaciones': 'Viaje'})
        with patch('apps.employees.views._equipo_del_jefe', return_value=Empleado.objects.all()):
            for vista in ('vacaciones_equipo', 'vacaciones_admin_panel'):
                r = self.client.get(reverse(f'employees:{vista}'))
                self.assertContains(r, 'Pendiente RRHH')
                self.assertNotContains(r, f'data-pk="{s.pk}"')  # no tiene fechas que editar

    def test_maximo_la_mitad(self):
        self.assertIsNone(self.pedir(8))
        self.assertContains(self.respuesta, 'máximo 7 día')
        self.assertIsNotNone(self.pedir(7))

    def test_una_cada_seis_meses(self):
        self.pedir(2)
        self.pedir(2)
        self.assertContains(self.respuesta, 'Podrá pedir otra desde el')
        self.assertEqual(SolicitudVacacion.objects.count(), 1)
        # Una rechazada no hace esperar.
        SolicitudVacacion.objects.update(estado_local='rechazada_rrhh')
        self.pedir(2)
        self.assertEqual(SolicitudVacacion.objects.count(), 2)
        # Pasados seis meses puede pedir otra.
        SolicitudVacacion.objects.update(
            estado_local='aprobada_rrhh', fecha_creacion=timezone.now() - timedelta(days=185))
        self.pedir(2)
        self.assertEqual(SolicitudVacacion.objects.count(), 3)

    def test_pago_antiguo_importado_hace_poco_no_hace_esperar(self):
        SolicitudVacacion.objects.create(
            empleado=self.emp, tipo='pago_dinero', estado_local='aprobada_rrhh', creado_por=self.rrhh,
            fecha_lote_nomina=timezone.localdate() - timedelta(days=200))
        self.pedir(2)
        self.assertEqual(SolicitudVacacion.objects.count(), 2)

    def test_sin_saldo_no_se_puede(self):
        Empleado.objects.update(saldo_vacaciones_dias=None)
        self.assertIsNone(self.pedir(1))
        self.assertContains(self.respuesta, 'no ha entregado el saldo')

    def test_rechazo_de_odoo_muestra_el_motivo(self):
        s = self.pedir(7, {'status': 'rechazado', 'motivo': 'Contrato en prueba'})
        self.assertEqual(s.estado_local, 'rechazada_odoo')
        self.assertContains(self.respuesta, 'Contrato en prueba')

    def test_si_falla_el_envio_se_reenvia_el_mismo_id(self):
        s = self.pedir(7, side_effect=requests.Timeout('lento'))
        self.assertEqual(s.estado_local, 'error_envio')
        reenviar = reverse('employees:vacacion_dinero_reenviar', args=[s.pk])
        self.assertContains(self.client.get(reverse('employees:vacaciones_admin_panel')), reenviar)
        with patch(POST) as post:
            post.return_value.status_code = 200
            post.return_value.headers = {'content-type': 'application/json'}
            post.return_value.json.return_value = {'status': 'recibido'}
            self.client.post(reenviar)
            self.client.post(reenviar)
        post.assert_called_once()
        self.assertEqual(post.call_args.kwargs['json']['solicitud_sighu_id'], str(s.pk))
        s.refresh_from_db()
        self.assertEqual((s.estado_local, s.motivo_rechazo), ('enviada_pendiente_rrhh', ''))

    def test_odoo_aprueba(self):
        s = self.pedir(7)
        datos = dict(solicitud_sighu_id=str(s.pk), compensacion_id=1635, estado='aprobada',
                     dias=6.0, valor=408544, fecha='2026-12-15')
        SolicitudVacacion.objects.update(fecha_creacion=timezone.now() - timedelta(days=9))
        self.assertEqual(self.importar(**datos).json()['status'], 'actualizado')
        self.assertEqual(self.importar(**datos).json()['status'], 'ya_procesado')
        s = SolicitudVacacion.objects.get()
        self.assertEqual(
            (s.estado_local, s.compensacion_id_odoo, s.valor_compensacion, s.dias_compensados, s.fecha_lote_nomina),
            ('aprobada_rrhh', 1635, 408544, 6, date(2026, 12, 15)))
        self.assertEqual(fecha_aprobacion(s), timezone.localdate())  # no la de creación

    def test_odoo_rechaza_sin_compensacion(self):
        s = self.pedir(7)
        r = self.importar(solicitud_sighu_id=str(s.pk), compensacion_id=None, estado='rechazada', motivo='Sin cupo')
        self.assertEqual(r.status_code, 200)
        s.refresh_from_db()
        self.assertEqual((s.estado_local, s.motivo_rechazo, s.dias_compensados), ('rechazada_rrhh', 'Sin cupo', 7))
        self.assertIn('Sin cupo', Notificacion.objects.get(usuario__username='emp').mensaje)

    def test_id_desconocido_no_crea_otra(self):
        for malo in ('no-es-uuid', str(self.emp.pk)):
            r = self.importar(solicitud_sighu_id=malo, compensacion_id=5, estado='aprobada', sighu_uuid=str(self.emp.pk))
            self.assertEqual(r.status_code, 404)
        self.assertFalse(SolicitudVacacion.objects.exists())
