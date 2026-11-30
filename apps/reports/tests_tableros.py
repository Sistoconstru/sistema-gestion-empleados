"""Tableros interactivos de reportes: acceso, datos y períodos."""
import json
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase
from django.urls import reverse

from apps.documents.models import DocumentoEmpleado, TipoDocumentoEmpleado
from apps.employees.models import (
    Empleado, EstadoEmpleado, HistorialCargo, NovedadNomina, SolicitudVacacion, TipoDocumento,
)
from apps.organizational.models import AreaEmpresa, Cargo, Sede
from apps.reports import tableros

User = get_user_model()

RUTAS = ['index', 'planta_report', 'rotacion_report', 'documentos_report',
         'vacaciones_report', 'capacitaciones_report', 'clima_report']


class TablerosTests(TestCase):

    def crear(self, username, documento, estado, area, ingreso, staff=False, **extra):
        user = User.objects.create_user(username=username, password='x-9slek31', is_staff=staff)
        emp = Empleado.objects.create(
            usuario=user, tipo_documento=self.tipo_doc,
            nombres=username.split('.')[0].capitalize(), apellidos='Prueba',
            numero_documento=documento, telefono_contacto='3101234567',
            fecha_ingreso=ingreso, sede=self.sede, estado=estado,
            contacto_emergencia_telefono='3109876543', direccion='Calle 1',
            fecha_nacimiento=date(1990, 1, 1), creado_por=user, **extra,
        )
        HistorialCargo.objects.create(
            empleado=emp, cargo=Cargo.objects.create(codigo=f'C{documento}', nombre=f'Operario {documento}', area=area),
            fecha_inicio=ingreso, activo=True, creado_por=user,
        )
        return user, emp

    def setUp(self):
        self.hoy = date.today()
        self.activo, _ = EstadoEmpleado.objects.get_or_create(codigo='999', defaults={'nombre': 'Activo'})
        self.retirado, _ = EstadoEmpleado.objects.get_or_create(codigo='RETIRADO', defaults={'nombre': 'Retirado'})
        self.tipo_doc = TipoDocumento.objects.create(codigo='CC', nombre='Cédula')
        self.sede = Sede.objects.create(codigo='S1', nombre='Sede Principal')
        self.prod = AreaEmpresa.objects.create(codigo='PROD', nombre='Producción')
        self.adm = AreaEmpresa.objects.create(codigo='ADM', nombre='Administración')

        self.u_rrhh, _ = self.crear('rrhh.prueba', '1', self.activo, self.adm, date(2020, 1, 1), staff=True)
        self.u_ana, self.ana = self.crear('ana.prueba', '2', self.activo, self.prod, self.hoy.replace(day=1))
        _, self.beto = self.crear('beto.prueba', '3', self.retirado, self.prod, date(2024, 1, 10),
                                  fecha_retiro=self.hoy.replace(day=1), motivo_retiro='terminacion_contrato')
        _, self.sin_fecha = self.crear('carlos.prueba', '4', self.retirado, self.prod, date(2023, 1, 1))

    def json_de(self, respuesta, nombre='datos-tablero'):
        html = respuesta.content.decode()
        inicio = html.index(f'id="{nombre}"')
        inicio = html.index('>', inicio) + 1
        return json.loads(html[inicio:html.index('</script>', inicio)])

    # --- Acceso ------------------------------------------------------------

    def test_rrhh_abre_todos_los_tableros(self):
        self.client.force_login(self.u_rrhh)
        for ruta in RUTAS:
            with self.subTest(ruta=ruta):
                self.assertEqual(self.client.get(reverse(f'reports:{ruta}')).status_code, 200)

    def test_un_empleado_no_entra(self):
        self.client.force_login(self.u_ana)
        for ruta in RUTAS:
            with self.subTest(ruta=ruta):
                self.assertEqual(self.client.get(reverse(f'reports:{ruta}')).status_code, 403)

    def test_el_resumen_ya_no_trae_datos_de_maqueta(self):
        self.client.force_login(self.u_rrhh)
        html = self.client.get(reverse('reports:index')).content.decode()
        for falso in ('Planta 2', '57 empleados', '4.3/5', 'generateEmployeeReport', 'applyFilters'):
            self.assertNotIn(falso, html)

    # --- Datos ---------------------------------------------------------------

    def test_planta_cuenta_solo_vigentes(self):
        filas = tableros.planta_filas()
        self.assertEqual({f['empleado'] for f in filas}, {'Rrhh Prueba', 'Ana Prueba'})
        self.assertEqual({f['area'] for f in filas}, {'Producción', 'Administración'})

    def test_rotacion_ingresos_retiros_y_sin_fecha(self):
        datos = tableros.rotacion_datos(self.hoy.replace(day=1), self.hoy)
        tipos = {(f['empleado'], f['tipo']) for f in datos['filas']}
        self.assertEqual(tipos, {('Ana Prueba', 'Ingreso'), ('Beto Prueba', 'Retiro')})
        retiro = next(f for f in datos['filas'] if f['tipo'] == 'Retiro')
        motivos = dict(Empleado._meta.get_field('motivo_retiro').choices)
        self.assertEqual(retiro['motivo'], motivos['terminacion_contrato'])
        self.assertEqual(retiro['area'], 'Producción')  # cargo más reciente aunque esté retirado
        self.assertEqual(datos['sin_fecha'], 1)

    def test_documentos_completitud(self):
        cedula = TipoDocumentoEmpleado.objects.create(codigo='CED', nombre='Cédula', obligatorio=True)
        TipoDocumentoEmpleado.objects.create(codigo='DCLAB', nombre='Contrato', obligatorio=True)
        DocumentoEmpleado.objects.create(
            empleado=self.ana, tipo_documento=cedula, nombre_archivo='c.pdf', archivo='x.pdf',
            estado_aprobacion='aprobado', cargado_por=self.u_rrhh,
        )
        datos = tableros.documentos_datos()
        ana = next(f for f in datos['empleados'] if f['empleado'] == 'Ana Prueba')
        self.assertEqual((ana['requeridos'], ana['aprobados'], ana['completitud']), (2, 1, 50))
        self.assertEqual(ana['faltan'], 'Contrato')
        self.assertIn({'tipo': 'Contrato', 'empleado': 'Ana Prueba'},
                      [{'tipo': f['tipo'], 'empleado': f['empleado']} for f in datos['faltantes']])

    def test_vacaciones_dias_y_cruce_de_periodo(self):
        SolicitudVacacion.objects.create(
            empleado=self.ana, fecha_inicio=self.hoy, fecha_fin=self.hoy + timedelta(days=4),
            estado_local='aprobada_rrhh', tipo='tiempo', creado_por=self.u_rrhh,
        )
        filas = tableros.vacaciones_filas(self.hoy - timedelta(days=30), self.hoy)
        self.assertEqual(len(filas), 1)
        self.assertEqual(filas[0]['dias'], 5)

    def test_resumen_horas_extras_sin_recargos(self):
        for tipo, horas in (('hora_extra_diurna', '2.00'), ('recargo_nocturno', '9.00')):
            NovedadNomina.objects.create(
                empleado=self.ana, fecha=self.hoy, tipo=tipo, total_horas=Decimal(horas),
                motivo='x', creado_por=self.u_rrhh,
            )
        r = tableros.resumen_datos()
        self.assertEqual(r['kpis']['horas_extras_mes'], 2.0)
        self.assertEqual(r['horas_extras'][-1]['horas'], 2.0)

    def test_el_json_del_tablero_llega_a_la_pagina(self):
        self.client.force_login(self.u_rrhh)
        datos = self.json_de(self.client.get(reverse('reports:planta_report')))
        self.assertEqual(len(datos['filas']), 2)

    # --- Períodos ----------------------------------------------------------

    def test_periodos(self):
        rf = RequestFactory()
        trimestre = tableros.periodo_de(rf.get('/', {'periodo': 'trimestre'}))
        self.assertEqual((trimestre['desde'].month - 1) % 3, 0)
        self.assertEqual(trimestre['hasta'].month, trimestre['desde'].month + 2)
        self.assertEqual(trimestre['desde'].day, 1)
        personalizado = tableros.periodo_de(rf.get('/', {'periodo': 'personalizado', 'desde': '2026-05-01', 'hasta': '2026-02-01'}))
        self.assertEqual((personalizado['desde'], personalizado['hasta']), (date(2026, 2, 1), date(2026, 5, 1)))
        self.assertEqual(tableros.periodo_de(rf.get('/', {'periodo': 'nada'}), 'mes')['clave'], 'mes')
