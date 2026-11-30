"""Reporte de novedades: filtro por tipo, contadores y "Mis novedades"."""
from datetime import date, time
from decimal import Decimal
from io import BytesIO

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from apps.employees.models import (
    Empleado, EstadoEmpleado, HistorialCargo, NovedadNomina, TipoDocumento,
)
from apps.organizational.models import AreaEmpresa, Cargo, Sede

User = get_user_model()


class ReporteNovedadesTests(TestCase):

    def crear_empleado(self, username, documento, staff=False):
        user = User.objects.create_user(username=username, password='x-9slek31', is_staff=staff)
        emp = Empleado.objects.create(
            usuario=user, tipo_documento=self.tipo_doc,
            nombres=username.split('.')[0].capitalize(), apellidos='Prueba',
            numero_documento=documento, telefono_contacto='3101234567',
            fecha_ingreso=date.today(), sede=self.sede, estado=self.estado,
            contacto_emergencia_telefono='3109876543', direccion='Calle 1',
            creado_por=user,
        )
        return user, emp

    def novedad(self, empleado, tipo, horas, estado='pendiente'):
        return NovedadNomina.objects.create(
            empleado=empleado, fecha=self.hoy, tipo=tipo, total_horas=Decimal(horas),
            hora_inicio=time(18, 0), hora_fin=time(20, 0), motivo='Turno',
            registrado_por=self.jefe, estado_aprobacion=estado, creado_por=self.u_jefe,
        )

    def setUp(self):
        self.hoy = date.today()
        self.estado = EstadoEmpleado.objects.create(codigo='999', nombre='Activo')
        self.tipo_doc = TipoDocumento.objects.create(codigo='CC', nombre='Cédula')
        self.sede = Sede.objects.create(codigo='S1', nombre='Sede')
        self.area_prod = AreaEmpresa.objects.create(codigo='PROD', nombre='Producción')
        self.area_log = AreaEmpresa.objects.create(codigo='LOG', nombre='Logística')

        self.u_rrhh, _ = self.crear_empleado('rrhh.prueba', '1', staff=True)
        self.u_jefe, self.jefe = self.crear_empleado('jefe.prueba', '2')
        self.u_ana, self.ana = self.crear_empleado('ana.prueba', '3')
        self.u_beto, self.beto = self.crear_empleado('beto.prueba', '4')
        for emp, area, user in ((self.ana, self.area_prod, self.u_ana), (self.beto, self.area_log, self.u_beto)):
            HistorialCargo.objects.create(
                empleado=emp, cargo=Cargo.objects.create(codigo=f'C{emp.numero_documento}', nombre='Operario', area=area),
                fecha_inicio=self.hoy, activo=True, jefe_directo=self.jefe, creado_por=user,
            )

        self.he_ana = self.novedad(self.ana, 'hora_extra_nocturna', '2.00')
        self.rec_ana = self.novedad(self.ana, 'recargo_nocturno', '3.00', estado='aprobada')
        self.he_beto = self.novedad(self.beto, 'hora_extra_diurna', '5.00')

    def ver(self, usuario, **params):
        self.client.force_login(usuario)
        return self.client.get(reverse('reports:novedades_report'), {'estado': 'todas', **params})

    # --- RRHH ------------------------------------------------------------

    def test_filtro_por_familia(self):
        r = self.ver(self.u_rrhh, tipo='familia:horas_extras')
        self.assertEqual(set(r.context['novedades']), {self.he_ana, self.he_beto})

    def test_filtro_por_tipo_exacto(self):
        r = self.ver(self.u_rrhh, tipo='recargo_nocturno')
        self.assertEqual(list(r.context['novedades']), [self.rec_ana])

    def test_los_contadores_respetan_el_area(self):
        """Antes contaban todo el período aunque se filtrara un área."""
        r = self.ver(self.u_rrhh, area=self.area_prod.pk)
        self.assertEqual(r.context['kpis']['total'], 2)
        self.assertEqual(r.context['horas']['total'], Decimal('5.00'))
        self.assertEqual(r.context['kpis']['aprobada'], 1)

    def test_los_contadores_respetan_el_tipo_pero_muestran_todos_los_estados(self):
        r = self.ver(self.u_rrhh, tipo='familia:horas_extras', estado='pendiente')
        self.assertEqual(r.context['kpis'], {'pendiente': 2, 'aprobada': 0, 'rechazada': 0, 'total': 2})

    def test_excel_rrhh_respeta_el_tipo_y_lo_dice_en_el_encabezado(self):
        self.client.force_login(self.u_rrhh)
        r = self.client.get(reverse('reports:novedades_export_excel'), {
            'desde': self.hoy.isoformat(), 'hasta': self.hoy.isoformat(), 'tipo': 'familia:recargos',
        })
        ws = load_workbook(BytesIO(r.content)).active
        texto = ' '.join(str(c.value) for fila in ws.iter_rows() for c in fila if c.value)
        self.assertIn('Tipo: Recargos (todas)', texto)
        self.assertIn('Recargo nocturno', texto)
        self.assertNotIn('Hora extra', texto)

    # --- Mis novedades (empleado) ------------------------------------------

    def test_el_empleado_ve_solo_las_suyas(self):
        self.client.force_login(self.u_ana)
        r = self.client.get(reverse('employees:mis_novedades'))
        self.assertEqual(set(r.context['novedades']), {self.he_ana, self.rec_ana})
        self.assertEqual(r.context['horas']['total'], Decimal('5.00'))
        self.assertContains(r, 'Jefe Prueba')  # quién se la registró

    def test_el_empleado_filtra_por_tipo(self):
        self.client.force_login(self.u_ana)
        r = self.client.get(reverse('employees:mis_novedades'), {'tipo': 'familia:recargos'})
        self.assertEqual(list(r.context['novedades']), [self.rec_ana])

    def test_el_excel_del_empleado_solo_trae_lo_suyo(self):
        self.client.force_login(self.u_beto)
        r = self.client.get(reverse('employees:mis_novedades_excel'))
        ws = load_workbook(BytesIO(r.content)).active
        texto = ' '.join(str(c.value) for fila in ws.iter_rows() for c in fila if c.value)
        self.assertIn('Beto Prueba', texto)
        self.assertNotIn('Ana Prueba', texto)

    def test_un_empleado_no_entra_al_reporte_de_rrhh(self):
        self.client.force_login(self.u_ana)
        self.assertEqual(self.client.get(reverse('reports:novedades_report')).status_code, 403)

    def test_el_ranking_suma_solo_horas_extras(self):
        """Ana tiene 2h de hora extra y 3h de recargo: el ranking muestra 2h."""
        r = self.ver(self.u_rrhh)
        horas = {f['empleado__numero_documento']: f['total_horas'] for f in r.context['por_empleado']}
        self.assertEqual(horas, {'3': Decimal('2.00'), '4': Decimal('5.00')})
        self.assertContains(r, 'más horas extras en el período')

    def test_ranking_vacio_si_se_filtra_un_recargo(self):
        r = self.ver(self.u_rrhh, tipo='familia:recargos')
        self.assertEqual(list(r.context['por_empleado']), [])
