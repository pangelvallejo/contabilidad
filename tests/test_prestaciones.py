"""Subsidio de transporte automático y prestaciones sociales. Cifras y nombres ficticios."""
import io
from datetime import date
from decimal import Decimal as D

import pytest

from test_auditoria_170_nomina import DOS, UNO, _banco, _con_novedades, _empleado, _nominas, _pila
from test_pila import _saldo as _saldo_a

def _saldo(s, cuenta, corte=date(2027, 12, 31)):
    return _saldo_a(s, cuenta, corte)


MINIMO, AUXILIO = 1_750_905, D("249095")


def _ficha(cliente_web, s, doc=UNO, salario="1.750.905", ingreso="2020-01-15", **kw):
    return _empleado(cliente_web, s, doc, salario, fecha_ingreso=ingreso, **kw)


def _calc(s, e, anio=2026, corte=None):
    from app import prestaciones
    from app.models import Empleado
    s.expire_all()
    renglones, motivo = prestaciones.calcular(s, s.get(Empleado, e.id), anio, corte or date(anio, 12, 31))
    assert motivo is None
    return {(r.concepto, r.semestre) if r.semestre else r.concepto: r for r in renglones}


def _anio(cliente_web, anio=2026, meses=range(1, 13)):
    for m in meses:  # la casilla solo cuenta si el salario mínimo del año no está confirmado
        cliente_web.post("/nomina/nuevo", data={"periodo": f"{anio}-{m:02d}", "usar_provisionales": "on"})


def _salario(s, periodo, valor, doc=UNO, dias=30):
    from app import contab
    n = _nominas(s, periodo)[doc[0]]
    n.salario, n.dias = D(valor), dias
    contab.contabilizar_nomina(s, n)
    s.commit()


def _pagar(cliente_web, s, e, concepto, valor, fecha, anio=2026, **kw):
    return cliente_web.post("/nomina/prestaciones/pago", data={
        "empleado_id": e.id, "concepto": concepto, "anio": anio, "fecha": fecha, "banco_id": _banco(s).id, "valor": valor,
        **kw}, content_type="multipart/form-data", follow_redirects=True).get_data(as_text=True)


def _cerrar(cliente_web, anio=2026, **kw):
    return cliente_web.post("/contabilidad/cierre", data={"anio": anio, "accion": "cerrar", **kw},
                            follow_redirects=True).get_data(as_text=True)


def _causado(s, anio=2026):
    """{cuenta: débito - crédito} del asiento de prestaciones del año."""
    from app.models import Asiento
    s.expire_all()
    a = s.query(Asiento).filter_by(origen=f"prestaciones:{anio}").one_or_none()
    return {l.cuenta: l.debito - l.credito for l in a.lineas} if a else {}


# ------------------------------------------------------------------ subsidio de transporte

def test_subsidio_se_agrega_solo_por_las_tres_vias(cliente_web, s):
    _pila(cliente_web, s, cotizantes=[(*UNO, 1_800_000, "230201"), (*DOS, 9_000_000, "230301")])
    n = _nominas(s)
    assert [(l.concepto, l.valor, l.automatica) for l in n[UNO[0]].lineas] == [("auxilio_transporte", AUXILIO, True)]
    assert n[DOS[0]].lineas == []  # más de dos mínimos
    cliente_web.post("/nomina/nuevo", data={"periodo": "2026-04"})
    assert [l.valor for l in _nominas(s, "2026-04")[UNO[0]].lineas] == [AUXILIO]
    e = n[UNO[0]].empleado_id
    cliente_web.post("/nomina/2026-05", data={"accion": "agregar_empleado", "empleado_id": e})
    assert [l.valor for l in _nominas(s, "2026-05")[UNO[0]].lineas] == [AUXILIO]
    assert _saldo(s, "510527") == 3 * AUXILIO


def test_dos_minimos_exactos_si_y_un_peso_mas_no(cliente_web, s):
    _ficha(cliente_web, s, UNO, "3.501.810")
    _ficha(cliente_web, s, DOS, "3.501.811")
    _anio(cliente_web, meses=[3])
    n = _nominas(s)
    assert len(n[UNO[0]].lineas) == 1 and n[DOS[0]].lineas == []


def test_salario_integral_y_ficha_sin_subsidio(cliente_web, s):
    e = _ficha(cliente_web, s)
    cliente_web.post(f"/nomina/empleados/{e.id}", data={"nombre": e.nombre, "salario": "1.750.905", "activo": "on",
                                                        "fecha_ingreso": "2020-01-15"})  # sin marcar el subsidio
    _anio(cliente_web, meses=[3])
    assert _nominas(s)[UNO[0]].lineas == []
    assert "Falta el subsidio" not in cliente_web.get("/nomina/2026-03").get_data(as_text=True)
    assert _calc(s, e)["cesantias"].causado == MINIMO


def test_el_quitado_no_vuelve_con_otra_pila(cliente_web, s):
    _ficha(cliente_web, s)
    _anio(cliente_web, meses=[3])
    n = _nominas(s)[UNO[0]]
    cliente_web.post("/nomina/2026-03", data={"accion": "quitar_linea", "nomina_id": n.id, "linea_id": n.lineas[0].id})
    _pila(cliente_web, s, cotizantes=[(*UNO, MINIMO, "230201")])
    n = _nominas(s)[UNO[0]]
    assert n.sin_auxilio and n.lineas == [] and n.planilla_id
    assert "Falta el subsidio" not in cliente_web.get("/nomina/2026-03").get_data(as_text=True)


def _version_171(s):
    """Las nóminas como quedaban en la 1.7.1: sin el subsidio automático ni las marcas nuevas."""
    from app import contab
    from app.models import NominaEmpleado
    for n in s.query(NominaEmpleado):
        n.lineas.clear()
        s.flush()
        contab.contabilizar_nomina(s, n)
    s.commit()


def test_nomina_anterior_solo_recibe_el_aviso(cliente_web, s):
    """La nómina que ya existía no cambia al llegar su PILA, ni al cerrar el año, más de lo que ya cambiaba."""
    from app.models import Asiento
    _ficha(cliente_web, s)
    _anio(cliente_web, meses=[3])
    _version_171(s)
    _pila(cliente_web, s, cotizantes=[(*UNO, MINIMO, "230201")])
    n = _nominas(s)[UNO[0]]
    assert n.lineas == [] and _saldo(s, "510527") == 0
    html = cliente_web.get("/nomina/2026-03").get_data(as_text=True)
    assert "Falta el subsidio de transporte" in html
    # Una nómina de antes con prestaciones pagadas en ella: mismos asientos después de recontabilizar y de causar
    for concepto, valor in (("prima", "1.000.000"), ("intereses_cesantias", "240.000")):
        cliente_web.post("/nomina/2026-03", data={"accion": "agregar", "nomina_id": n.id, "concepto": concepto, "valor": valor})

    def lineas():
        s.expire_all()
        return [(l.cuenta, l.debito, l.credito, l.tercero_id) for l in
                s.query(Asiento).filter_by(origen=f"nomina:{n.id}").one().lineas]
    antes = lineas()
    assert ("510536", D("1000000"), D(0), n.empleado.tercero_id) in antes
    _cerrar(cliente_web)
    assert lineas() == antes


def test_columnas_nuevas_en_una_base_anterior(app, cliente_web, s):
    from sqlalchemy import text
    from app import create_app, db
    from app.config import DATOS_DIR
    _ficha(cliente_web, s)
    _anio(cliente_web, meses=[3])
    _version_171(s)
    antes = _saldo(s, "250505")
    s.remove()
    with db.engine.begin() as c:
        for tabla, columnas in (("nominas", ("sin_auxilio", "dias_sin_auxilio", "dias_vacaciones")),
                                ("empleados", ("con_auxilio", "fecha_retiro")), ("lineas_nomina", ("automatica",))):
            for col in columnas:
                c.execute(text(f"ALTER TABLE {tabla} DROP COLUMN {col}"))
        c.execute(text("DROP TABLE pagos_prestacion"))
        c.execute(text("DELETE FROM cuentas WHERE codigo LIKE '251%' OR codigo LIKE '252%'"))
    create_app(DATOS_DIR)
    n = _nominas(s)[UNO[0]]
    assert n.empleado.con_auxilio and not n.sin_auxilio and n.dias_sin_auxilio == 0 and n.lineas == []
    assert _saldo(s, "250505") == antes and "Falta el subsidio" in cliente_web.get("/nomina/2026-03").get_data(as_text=True)


def test_dias_sin_subsidio(cliente_web, s, monkeypatch):
    """El subsidio se paga por los días trabajados; la base de las prestaciones conserva el valor completo."""
    e = _ficha(cliente_web, s)
    _anio(cliente_web, meses=[3])
    n = _nominas(s)[UNO[0]]
    cliente_web.post("/nomina/2026-03", data={"accion": "editar", "nomina_id": n.id, "dias": 30, "salario": "1.750.905",
                                              "salud": "70.100", "pension": "70.100", "dias_sin_auxilio": "10",
                                              "dias_vacaciones": "6"})
    n = _nominas(s)[UNO[0]]
    assert [(l.valor, l.descripcion) for l in n.lineas] == [(D("166063"), "Subsidio de transporte 20 días")]
    r = _calc(s, e)
    assert r["cesantias"].causado == 2_000_000
    assert r["vacaciones"].pagado == 350_181 and "6 día(s)" in r["vacaciones"].notas[0]  # 1.750.905 × 6 / 30
    html = cliente_web.post("/nomina/2026-03", data={
        "accion": "editar", "nomina_id": n.id, "dias": 30, "salario": "1.750.905", "salud": "70.100", "pension": "70.100",
        "dias_sin_auxilio": "31", "dias_vacaciones": "0"}, follow_redirects=True).get_data(as_text=True)
    assert "no pueden ser más que los días del mes" in html
    # La PILA que trae las vacaciones en su propio registro
    _con_novedades(monkeypatch, [["VAC"], []])
    _pila(cliente_web, s, numero="33334444", periodo_salud="2026-05", periodo_pension="2026-04", fecha_pago="20/05/2026",
          cotizantes=[(*UNO, 583_635, "230201", {"dias": 10, "marcas": ["X"]}), (*UNO, 1_167_270, "230201", {"dias": 20})])
    abril = _nominas(s, "2026-04")[UNO[0]]
    assert abril.dias == 30 and abril.dias_sin_auxilio == 10 and abril.lineas[0].valor == D("166063")
    assert "la PILA marca" not in cliente_web.get("/nomina/2026-04").get_data(as_text=True)
    assert "16 día(s)" in _calc(s, e)["vacaciones"].notas[0]


def test_ausencia_marcada_en_todo_el_mes_solo_avisa(cliente_web, s, monkeypatch):
    _con_novedades(monkeypatch, [["IGE"]])
    _pila(cliente_web, s, cotizantes=[(*UNO, MINIMO, "230201", {"marcas": ["X"]})])
    n = _nominas(s)[UNO[0]]
    assert n.dias_sin_auxilio == 0 and n.lineas[0].valor == AUXILIO
    assert "la PILA marca el mes completo" in cliente_web.get("/nomina/2026-03").get_data(as_text=True)


def test_no_se_agrega_con_los_valores_de_otro_anio(cliente_web, s, sin_2027):
    _ficha(cliente_web, s)
    _anio(cliente_web, 2027, [1])
    n = _nominas(s, "2027-01")[UNO[0]]
    assert n.lineas == []
    assert "No se agregó solo porque faltan los valores de 2027" in cliente_web.get("/nomina/2027-01").get_data(as_text=True)


def test_eliminar_la_pila_se_lleva_el_subsidio_automatico(cliente_web, s):
    from app.models import NominaEmpleado, PlanillaPila
    _pila(cliente_web, s, cotizantes=[(*UNO, MINIMO, "230201")])
    cliente_web.post(f"/pila/{s.query(PlanillaPila).one().id}/eliminar")
    assert s.query(NominaEmpleado).count() == 0 and _saldo(s, "510527") == 0


# ------------------------------------------------------------------ cálculo

def test_minimo_de_2026_anio_completo(cliente_web, s):
    r = _calc(s, _ficha(cliente_web, s))
    assert {k: v.causado for k, v in r.items()} == {
        "cesantias": 2_000_000, "intereses_cesantias": 240_000, ("prima", 1): 1_000_000, ("prima", 2): 1_000_000,
        "vacaciones": 875_453}
    assert "se usó el salario de la ficha" in r["cesantias"].notas[0]
    assert (r["cesantias"].limite, r["intereses_cesantias"].limite) == (date(2027, 2, 12), date(2027, 1, 29))
    assert (r["prima", 1].limite, r["prima", 2].limite) == (date(2026, 6, 30), date(2026, 12, 18))


def test_fechas_limite_y_dias_de_360():
    from app.prestaciones import dias_360, fecha_limite
    assert fecha_limite("prima", 2025, 1) == date(2025, 6, 27)  # el 30 de junio de 2025 fue festivo
    assert dias_360(date(2026, 1, 1), date(2026, 12, 31)) == 360 and dias_360(date(2026, 7, 1), date(2026, 12, 31)) == 180
    assert dias_360(date(2026, 2, 1), date(2026, 2, 28)) == 30 and dias_360(date(2026, 1, 31), date(2026, 1, 31)) == 1
    assert dias_360(date(2026, 3, 16), date(2026, 3, 20)) == 5 and dias_360(date(2026, 3, 2), date(2026, 3, 1)) == 0


def test_ingreso_a_mitad_de_anio_y_retiro(cliente_web, s):
    e = _ficha(cliente_web, s, ingreso="2026-07-01")
    r = _calc(s, e)
    assert r["cesantias"].causado == 1_000_000 and r["intereses_cesantias"].causado == 60_000
    assert ("prima", 1) not in r and r["prima", 2].causado == 1_000_000
    cliente_web.post(f"/nomina/empleados/{e.id}", data={"nombre": e.nombre, "salario": "1.750.905", "con_auxilio": "on",
                                                        "fecha_ingreso": "2026-07-01", "fecha_retiro": "2026-09-30"})
    r = _calc(s, e)
    assert r["cesantias"].dias == 90 and r["cesantias"].causado == 500_000 and r["prima", 2].causado == 500_000


def test_salario_que_cambia(cliente_web, s):
    """Cesantías: último salario si no varió en tres meses; si varió, promedio. Prima: promedio del semestre."""
    e = _ficha(cliente_web, s, salario="4.000.000")  # sin subsidio: más de dos mínimos
    _anio(cliente_web)
    for m in range(7, 13):
        _salario(s, f"2026-{m:02d}", 5_000_000)
    r = _calc(s, e)
    assert r["cesantias"].causado == 5_000_000 and r["vacaciones"].causado == 2_500_000  # aumento en julio y estable
    assert r["prima", 1].causado == 2_000_000 and r["prima", 2].causado == 2_500_000
    _salario(s, "2026-11", 6_200_000)  # horas extras en noviembre
    r = _calc(s, e)
    assert r["cesantias"].causado == 4_600_000 and "promedio del año" in r["cesantias"].formula
    assert r["prima", 2].causado == 2_600_000


def test_integral_solo_vacaciones_y_datos_que_faltan(cliente_web, s):
    e = _ficha(cliente_web, s, salario="25.000.000", salario_integral="on")
    r = _calc(s, e)
    assert list(r) == ["vacaciones"] and r["vacaciones"].causado == 12_500_000
    _empleado(cliente_web, s, DOS)
    html = cliente_web.get("/nomina/prestaciones?anio=2026").get_data(as_text=True)
    assert "falta la fecha de ingreso" in html and "÷ 720" in html


def test_anio_en_curso_corta_hoy_y_la_prima_va_completa(cliente_web, s):
    r = _calc(s, _ficha(cliente_web, s), corte=date(2026, 6, 10))
    assert r["cesantias"].dias == 160 and r["prima", 1].causado == 1_000_000 and ("prima", 2) not in r
    assert "semestre completo" in " ".join(r["prima", 1].notas)


# ------------------------------------------------------------------ pagos y cierre

def test_prima_de_junio_y_causacion_del_segundo_semestre(cliente_web, s):
    e = _ficha(cliente_web, s)
    assert "Pago registrado" in _pagar(cliente_web, s, e, "prima", "1.000.000", "2026-06-26", semestre=1)
    assert _saldo(s, "510536") == 1_000_000
    assert "$ 4.115.453" in cliente_web.get("/contabilidad/cierre?anio=2026").get_data(as_text=True)
    _cerrar(cliente_web)
    assert _causado(s) == {"510530": 2_000_000, "251010": -2_000_000, "510533": 240_000, "251505": -240_000,
                           "510536": 1_000_000, "252005": -1_000_000, "510539": 875_453, "252505": -875_453}


def test_cierre_no_duplica_y_no_toca_un_anio_cerrado(cliente_web, s):
    from app import contab, prestaciones
    _pagar(cliente_web, s, _ficha(cliente_web, s), "prima", "1.000.000", "2026-06-26", semestre=1)
    _cerrar(cliente_web)
    antes = _causado(s)
    cliente_web.post("/contabilidad/cierre", data={"anio": 2026, "accion": "reabrir"})
    assert _causado(s) == antes
    _cerrar(cliente_web)
    assert _causado(s) == antes and _saldo(s, "252005") == -1_000_000
    with pytest.raises(contab.ErrorContable):
        prestaciones.causar_anual(s, 2026)
    s.rollback()
    cliente_web.post("/contabilidad/cierre", data={"anio": 2026, "accion": "reabrir"})
    _cerrar(cliente_web, sin_prestaciones="on")
    assert _causado(s) == {}


def test_intereses_pagados_en_enero_no_repiten_el_gasto(cliente_web, s):
    """Pagados antes o después de cerrar el año, y aparte o con la nómina de enero: el gasto queda solo en 2026."""
    from app import contab
    e = _ficha(cliente_web, s)
    _pagar(cliente_web, s, e, "intereses_cesantias", "240.000", "2027-01-28")
    assert _saldo(s, "510533", date(2027, 1, 31)) == 240_000  # mientras no se cierre 2026 va al gasto
    contab.set_config(s, "periodo_bloqueado_hasta", "2027-02-28")
    s.commit()
    _cerrar(cliente_web)
    assert _saldo(s, "251505") == 0 and contab.periodo_bloqueado_hasta(s) == date(2027, 2, 28)
    from app.models import PagoPrestacion
    p = s.query(PagoPrestacion).one()
    cliente_web.post(f"/nomina/prestaciones/{p.id}/eliminar", data={"mover_bloqueo": "1"})
    assert _saldo(s, "251505") == -240_000
    cliente_web.post("/nomina/2027-01", data={"accion": "agregar_empleado", "empleado_id": e.id, "mover_bloqueo": "1",
                                              "usar_provisionales": "on"})
    n = _nominas(s, "2027-01")[UNO[0]]
    cliente_web.post("/nomina/2027-01", data={"accion": "agregar", "nomina_id": n.id, "concepto": "intereses_cesantias",
                                              "valor": "250.000", "mover_bloqueo": "1"})
    from app.models import Asiento
    a = s.query(Asiento).filter_by(origen=f"nomina:{n.id}").one()
    assert {l.cuenta: l.debito for l in a.lineas if l.cuenta in ("251505", "510533")} == {"251505": 240_000, "510533": 10_000}
    assert _calc(s, e)["intereses_cesantias"].pagado == 250_000


def test_agregar_un_pago_anterior_reparte_de_nuevo_los_siguientes(cliente_web, s):
    e = _ficha(cliente_web, s)
    _cerrar(cliente_web)
    _pagar(cliente_web, s, e, "prima", "1.500.000", "2027-03-10", semestre=2)
    _pagar(cliente_web, s, e, "prima", "1.000.000", "2027-01-15", semestre=1)
    from app.models import Asiento
    marzo = s.query(Asiento).filter_by(tipo="CE", fecha=date(2027, 3, 10)).one()
    assert {l.cuenta: l.debito for l in marzo.lineas if l.debito} == {"252005": 1_000_000, "510536": 500_000}
    assert _saldo(s, "252005") == 0


def test_cesantias_al_fondo_o_directas(cliente_web, s):
    from app.models import Asiento, PagoPrestacion
    e = _ficha(cliente_web, s)
    _cerrar(cliente_web)
    assert "Elija el fondo" in _pagar(cliente_web, s, e, "cesantias", "2.000.000", "2027-02-10")
    html = _pagar(cliente_web, s, e, "cesantias", "1.500.000", "2027-02-10", destino="directo", motivo="Vivienda")
    assert "adjunte el soporte" in html and 'value="Vivienda"' in html
    assert s.query(PagoPrestacion).count() == 0
    _pagar(cliente_web, s, e, "cesantias", "1.500.000", "2027-02-10", destino="fondo", fondo_id="nuevo",
           nuevo_nit="800.000.009-1", nuevo_nombre="Fondo de cesantías ficticio")
    p = s.query(PagoPrestacion).one()
    assert p.fondo.nit == "800000009" and p.anio == 2026
    a = s.query(Asiento).filter_by(origen=f"pagoprestacion:{p.id}").one()
    assert [(l.cuenta, l.tercero_id) for l in a.lineas] == [("251010", e.tercero_id), (_banco(s).cuenta, p.fondo_id)]
    _pagar(cliente_web, s, e, "cesantias", "500.000", "2027-02-11", destino="directo", motivo="Vivienda",
           soporte=(io.BytesIO(b"%PDF-1.4"), "soporte.pdf"))
    r = _calc(s, e)["cesantias"]
    assert r.pagado == 2_000_000 and r.pendiente == 0 and _saldo(s, "251010") == 0
    assert "soporte" in cliente_web.get("/nomina/prestaciones?anio=2026").get_data(as_text=True)


def test_vacaciones_acumuladas_rebajan_lo_que_venia_por_pagar(cliente_web, s):
    from app import prestaciones
    e = _ficha(cliente_web, s, salario="4.000.000")
    _cerrar(cliente_web)
    assert _saldo(s, "252505") == -2_000_000
    _anio(cliente_web, 2027, [3])
    n = _nominas(s, "2027-03")[UNO[0]]
    n.dias_vacaciones = 24
    s.commit()
    prestaciones.causar_anual(s, 2027)
    s.commit()
    assert _saldo(s, "252505") == -800_000  # 2.000.000 + 2.000.000 − 3.200.000 disfrutados
    prestaciones.causar_anual(s, 2027)
    assert _saldo(s, "252505") == -800_000 and _calc(s, e, 2027)["vacaciones"].pendiente == 0


def test_pago_se_concilia_y_queda_en_el_historial(cliente_web, s):
    from app import bancos, informes
    from app.models import Bitacora, MovimientoBanco, PagoPrestacion
    e = _ficha(cliente_web, s)
    _pagar(cliente_web, s, e, "prima", "900.000", "2026-06-26", semestre=1)
    p = s.query(PagoPrestacion).one()
    mov = MovimientoBanco(banco_id=_banco(s).id, fecha=date(2026, 6, 27), descripcion="PRIMA", valor=D(-900_000), huella="p1")
    s.add(mov)
    s.commit()
    assert bancos.conciliar_automatico(s, mov.banco_id) == 1 and mov.origen_tipo == "pagoprestacion"
    assert "conciliado" in cliente_web.get("/nomina/prestaciones?anio=2026").get_data(as_text=True)
    html = cliente_web.get(f"/bancos/conciliacion?banco={mov.banco_id}&estado=conciliado").get_data(as_text=True)
    assert "Prima de servicios 2026, semestre 1 de EMPLEADO UNO FICTICIO" in html
    assert s.query(Bitacora).filter_by(entidad="Pago de prestaciones", accion="crear").count() == 1
    f = informes.flujo_de_efectivo(s, date(2026, 1, 1), date(2026, 12, 31))
    assert ("Pagos a empleados, seguridad social y parafiscales", D(-900_000)) in f["secciones"][0]["filas"]
    cliente_web.post(f"/nomina/prestaciones/{p.id}/eliminar")
    s.expire_all()
    assert s.query(PagoPrestacion).count() == 0 and s.get(MovimientoBanco, mov.id).estado == "pendiente"
    assert _saldo(s, "510536") == 0


def test_periodo_bloqueado_y_anio_cerrado(cliente_web, s):
    from app import contab
    from app.models import PagoPrestacion
    e = _ficha(cliente_web, s)
    contab.set_config(s, "periodo_bloqueado_hasta", "2026-06-30")
    s.commit()
    assert "bloqueada hasta" in _pagar(cliente_web, s, e, "prima", "1.000.000", "2026-06-26", semestre=1)
    assert s.query(PagoPrestacion).count() == 0
    _pagar(cliente_web, s, e, "prima", "1.000.000", "2026-06-26", semestre=1, mover_bloqueo="on")
    assert s.query(PagoPrestacion).count() == 1 and contab.periodo_bloqueado_hasta(s) == date(2026, 6, 30)
    _cerrar(cliente_web)
    assert "ya está cerrado" in _pagar(cliente_web, s, e, "prima", "1.000.000", "2026-12-18", semestre=2, mover_bloqueo="on")
    assert s.query(PagoPrestacion).count() == 1
    assert "anterior a 2026" in _pagar(cliente_web, s, e, "prima", "1.000.000", "2025-12-18", semestre=2)


def test_lineas_de_la_nomina_cuentan_como_pagadas(cliente_web, s):
    """Los intereses de enero son del año anterior; la prima de julio, del primer semestre."""
    e = _ficha(cliente_web, s, ingreso="2024-01-01")
    _anio(cliente_web, meses=[1, 7, 12])
    for periodo, concepto, valor in (("2026-01", "intereses_cesantias", "200.000"), ("2026-07", "prima", "1.000.000"),
                                     ("2026-12", "prima", "700.000")):
        n = _nominas(s, periodo)[UNO[0]]
        cliente_web.post(f"/nomina/{periodo}", data={"accion": "agregar", "nomina_id": n.id, "concepto": concepto, "valor": valor})
    r = _calc(s, e)
    assert r["intereses_cesantias"].pagado == 0 and r["prima", 1].pagado == 1_000_000 and r["prima", 2].pendiente == 300_000
    assert _calc(s, e, 2025)["intereses_cesantias"].pagado == 200_000


def test_por_pagar_y_pantallas(cliente_web, s):
    from app import prestaciones
    e = _ficha(cliente_web, s)
    assert [(r.concepto, r.semestre) for r in prestaciones.por_pagar(s, date(2026, 6, 10))] == [("prima", 1)]
    enero = prestaciones.por_pagar(s, date(2027, 1, 10))
    assert {"cesantias", "intereses_cesantias"} <= {r.concepto for r in enero if r.anio == 2026}
    assert all(r.anio == 2027 for r in prestaciones.por_pagar(s, date(2027, 6, 1)))  # 2026 no se causó en el programa
    for ruta in ("/nomina/", "/nomina/prestaciones", "/nomina/prestaciones?anio=2026", f"/nomina/empleados/{e.id}",
                 *(f"/nomina/prestaciones/pago?empleado_id={e.id}&concepto={c}&anio=2026" for c in ("cesantias", "vacaciones")),
                 f"/nomina/prestaciones/pago?empleado_id={e.id}&concepto=prima&anio=2026&semestre=1"):
        assert cliente_web.get(ruta).status_code == 200, ruta
    for mala in ("empleado_id=99&concepto=prima&anio=2026&semestre=1", f"empleado_id={e.id}&concepto=otro&anio=2026",
                 f"empleado_id={e.id}&concepto=prima&anio=2026"):
        assert cliente_web.get(f"/nomina/prestaciones/pago?{mala}").status_code == 404


def test_desprendible_en_pdf(cliente_web, s):
    from pypdf import PdfReader
    _ficha(cliente_web, s, cargo="Asistente")
    _anio(cliente_web, meses=[3])
    n = _nominas(s)[UNO[0]]
    r = cliente_web.get(f"/nomina/2026-03/desprendible/{n.id}")
    assert r.mimetype == "application/pdf" and f"Desprendible_2026-03_{UNO[0]}.pdf" in r.headers["Content-Disposition"]
    texto = PdfReader(io.BytesIO(r.data)).pages[0].extract_text()
    for x in ("Marzo 2026", UNO[1], "Asistente", "Subsidio de transporte 30 días", "$ 2.000.000", "Neto a pagar"):
        assert x in texto
    assert cliente_web.get(f"/nomina/2026-04/desprendible/{n.id}").status_code == 404
