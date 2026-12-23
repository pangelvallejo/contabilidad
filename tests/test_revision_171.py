"""Hallazgos de la revisión final de la corrección de la 1.7.0. Cifras, nombres y documentos ficticios."""
import io
import json
import shutil
import subprocess
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest
from openpyxl import load_workbook

from app import contab, informes, planeacion, reportes
from app.models import DescuentoNomina, LineaNomina, NominaEmpleado
from pila_sintetica import pdf_pila
from test_auditoria_170_informes import _fijar_hoy, _ingreso, _linea, _manual
from test_auditoria_170_nomina import (DOS, ENERO, UNO, _banco, _con_novedades, _empleado, _nominas, _pila, _planilla,
                                       _por_tercero)
from test_pila import _leer, _registrar, _saldo

PERMISO = {"mover_bloqueo": "on"}


def _valores(n):
    return n.salario, n.salud, n.pension


# ------------------------------------------------------------------ eliminar una planilla: reparto por EPS y fondo

def test_eliminar_una_de_dos_planillas_con_otra_eps_y_otro_fondo(cliente_web, s):
    _pila(cliente_web, s, cotizantes=[(*UNO, 2_000_000, "230201")])
    segunda = [(*UNO, 500_000, "230301", {"eps": "EPS002"})]
    _pila(cliente_web, s, numero="11113333", cotizantes=segunda)
    assert _por_tercero(s) == {} and _nominas(s)[UNO[0]].salario == D("2500000")
    cliente_web.post(f"/pila/{_planilla(s, '11113333').id}/eliminar")
    assert _valores(_nominas(s)[UNO[0]]) == (D("2000000"), D("80000"), D("80000")) and _por_tercero(s) == {}
    _pila(cliente_web, s, numero="11113333", cotizantes=segunda)
    cliente_web.post(f"/pila/{_planilla(s).id}/eliminar")
    assert _nominas(s)[UNO[0]].salario == D("500000") and _por_tercero(s) == {}


# ------------------------------------------------------------------ año cerrado

NOVIEMBRE = {"numero": "77770000", "periodo_salud": "2025-12", "periodo_pension": "2025-11", "fecha_pago": "10/01/2026"}


def _cerrar(s):
    """Cierra 2025 como lo hace la pantalla; un gasto pequeño asegura que haya algo que cerrar."""
    _manual(s, date(2025, 6, 30), [("530505", D("1000"), 0, None, ""), (_banco(s).cuenta, 0, D("1000"), None, "")])
    planeacion.cerrar_anio(s, 2025)


def _en_2026(s, cuenta):
    return _saldo(s, cuenta) - _saldo(s, cuenta, date(2025, 12, 31))


def test_anio_cerrado_el_empleador_no_consume_lo_descontado_de_otro_mes(cliente_web, s):
    _empleado(cliente_web, s, salario="2.000.000")
    for periodo in ("2025-11", "2025-12"):
        cliente_web.post("/nomina/nuevo", data={"periodo": periodo})
    _cerrar(s)
    uno = [(*UNO, 2_000_000, "230201")]
    _pila(cliente_web, s, **NOVIEMBRE, cotizantes=uno)
    assert _en_2026(s, "510570") == D("240000") and _en_2026(s, "510506") == 0
    _pila(cliente_web, s, **ENERO, cotizantes=uno)
    assert _en_2026(s, "510570") == D("480000") and _en_2026(s, "510506") == 0 and _por_tercero(s) == {}


def test_anio_cerrado_planilla_de_otro_empleado_y_eliminacion(cliente_web, s):
    for doc in (UNO, DOS):
        _empleado(cliente_web, s, doc, "2.000.000")
    cliente_web.post("/nomina/nuevo", data={"periodo": "2025-12"})
    _cerrar(s)
    _pila(cliente_web, s, **ENERO, cotizantes=[(*UNO, 2_000_000, "230201")])
    dos = _nominas(s, "2025-12")[DOS[0]].empleado.tercero_id
    assert _por_tercero(s) == {("237005", dos): D("80000"), ("238030", dos): D("80000")}  # lo de la otra no se toca
    _pila(cliente_web, s, **{**ENERO, "numero": "77779999"}, cotizantes=[(*DOS, 2_000_000, "230301")])
    assert _por_tercero(s) == {} and _en_2026(s, "510506") == 0 and _en_2026(s, "510570") == D("480000")


def test_anio_cerrado_al_eliminar_una_planilla_las_demas_se_vuelven_a_calcular(cliente_web, s):
    """Solo hay nómina de diciembre: la planilla de noviembre toma ese descuento y, al eliminarla, vuelve a la suya."""
    _empleado(cliente_web, s, salario="2.000.000")
    cliente_web.post("/nomina/nuevo", data={"periodo": "2025-12"})
    _cerrar(s)
    uno = [(*UNO, 2_000_000, "230201")]
    _pila(cliente_web, s, **NOVIEMBRE, cotizantes=uno)
    _pila(cliente_web, s, **ENERO, cotizantes=uno)
    assert _en_2026(s, "510506") == D("160000") and _por_tercero(s) == {}
    contab.set_config(s, "periodo_bloqueado_hasta", "2026-01-31")
    s.commit()
    p = _planilla(s, "77770000")
    assert "Permitir eliminarla" in cliente_web.get(f"/pila/{p.id}").get_data(as_text=True)
    cliente_web.post(f"/pila/{p.id}/eliminar", data=PERMISO)
    assert _en_2026(s, "510506") == 0 and _por_tercero(s) == {} and _en_2026(s, "510570") == D("240000")
    assert contab.periodo_bloqueado_hasta(s) == date(2026, 1, 31)


def test_anio_cerrado_los_saldos_iniciales_de_la_administradora_si_se_cancelan(cliente_web, s):
    html, filas, fechas = _leer(cliente_web, [pdf_pila(**ENERO, cotizantes=[(*UNO, 2_000_000, "230201")])[0]])
    _registrar(cliente_web, s, filas, fechas, **PERMISO)
    p = _planilla(s, "77778888")
    fondo = next(l.tercero_id for l in p.lineas if l.subsistema == "pension")
    cliente_web.post(f"/pila/{p.id}/eliminar")
    b = _banco(s)
    _manual(s, date(2025, 12, 31), [(b.cuenta, D("320000"), 0, None, ""), ("238030", 0, D("320000"), fondo, "")])
    _cerrar(s)
    _registrar(cliente_web, s, filas, fechas)
    assert _en_2026(s, "510570") == 0 and _saldo(s, "238030") == 0
    assert _en_2026(s, "510506") == D("80000")  # la salud no estaba en los saldos iniciales


def test_anio_reabierto_pasa_la_planilla_a_su_mes_al_registrar_otra(cliente_web, s):
    _cerrar(s)
    _pila(cliente_web, s, **ENERO, cotizantes=[(*UNO, 2_000_000, "230201"), (*DOS, 1_500_000, "230301")])
    assert _planilla(s, "77778888").causacion == "pago" and _saldo(s, "510506") == D("280000")
    planeacion.reabrir_anio(s, 2025)
    n_ = dict(numero="77779999", periodo_salud="2026-01", periodo_pension="2025-12", fecha_pago="20/02/2026", tipo="N",
              cotizantes=[(*UNO, 2_000_000, "230201", {"marcas": ["A"]}), (*UNO, 2_200_000, "230201", {"marcas": ["C"]})])
    html = _pila(cliente_web, s, registrar=PERMISO, **n_)
    primera, nominas = _planilla(s, "77778888"), _nominas(s, "2025-12")
    assert primera.causacion == "mes" and "77778888" in html
    assert _valores(nominas[UNO[0]]) == (D("2200000"), D("88000"), D("88000"))
    assert nominas[DOS[0]].salario == D("1500000") and _por_tercero(s) == {}
    assert _saldo(s, "510506") == _saldo(s, "510506", date(2025, 12, 31)) == D("3700000")
    assert contab.periodo_bloqueado_hasta(s) == date(2025, 12, 31)
    cliente_web.post(f"/pila/{primera.id}/eliminar", data=PERMISO)
    nominas = _nominas(s, "2025-12")
    assert list(nominas) == [UNO[0]] and _valores(nominas[UNO[0]]) == (D("200000"), D("8000"), D("8000"))
    assert nominas[UNO[0]].planilla_id == _planilla(s, "77779999").id and _por_tercero(s) == {}


# ------------------------------------------------------------------ correcciones que no cambian el salario

@pytest.mark.parametrize("cotizante, salud, pension", [
    ((*UNO, 2_000_000, "230201", {"pension": 0, "salud": 8_000}), "88000", "80000"),    # solo salud
    ((*UNO, 2_000_000, "230201", {"pension": 0, "salud": 0}), "80000", "80000"),        # solo riesgos y caja
    ((*UNO, 2_000_000, "230201", {"pension": 40_000, "salud": 0}), "80000", "90000"),   # tarifa de pensión
])
def test_correccion_sin_cambio_de_ibc_no_cambia_el_salario(cliente_web, s, cotizante, salud, pension):
    _pila(cliente_web, s, cotizantes=[(*UNO, 2_000_000, "230201")])
    _pila(cliente_web, s, numero="11113333", tipo="N", cotizantes=[cotizante], fecha_pago="05/05/2026")
    n = _nominas(s)[UNO[0]]
    assert (*_valores(n), n.dias) == (D("2000000"), D(salud), D(pension), 30) and _por_tercero(s) == {}
    assert _saldo(s, "510506") == D("2000000")


@pytest.mark.parametrize("ibc, salud, esperado", [(2_200_000, 8_000, 2_200_000), (200_000, 8_000, 2_200_000),
                                                  (2_000_000, 8_000, 2_000_000)])
def test_correccion_de_quien_no_cotiza_pension_usa_el_aporte_a_salud(cliente_web, s, ibc, salud, esperado):
    sin_pension = {"pension": 0}
    _pila(cliente_web, s, cotizantes=[(*UNO, 2_000_000, "230201", sin_pension), (*DOS, 1_500_000, "230201")])
    _pila(cliente_web, s, numero="11113333", tipo="N", fecha_pago="05/05/2026",
          cotizantes=[(*UNO, ibc, "230201", {**sin_pension, "salud": salud})])
    assert _nominas(s)[UNO[0]].salario == D(esperado) and _por_tercero(s) == {}


# ------------------------------------------------------------------ nómina en cero

def test_licencia_de_todo_el_mes_no_impide_pagar_a_los_demas(cliente_web, s, monkeypatch):
    _con_novedades(monkeypatch, [["SLN"], []])
    _pila(cliente_web, s, cotizantes=[(*UNO, 2_000_000, "230201", {"marcas": ["X"], "tasa_pension": 0.12, "salud": 0}),
                                      (*DOS, 2_000_000, "230301")])
    n = _nominas(s)
    assert n[UNO[0]].neto == 0 and "1 sin pagar" in cliente_web.get("/nomina/?anio=2026").get_data(as_text=True)
    pago = {"accion": "pagar_todos", "banco_id": _banco(s).id, "fecha": "2026-03-31"}
    html = cliente_web.post("/nomina/2026-03", data=pago, follow_redirects=True).get_data(as_text=True)
    n = _nominas(s)
    assert "Pago registrado a 1 empleado" in html and n[UNO[0]].pago_fecha is None and "Sin neto por pagar" in html
    assert n[DOS[0]].pago_valor == D("1840000") + D("249095") and _saldo(s, "250505") == 0
    lista = cliente_web.get("/nomina/?anio=2026").get_data(as_text=True)
    assert "sin pagar" not in lista and ">Pagada<" in lista
    assert "No queda nada por pagar" in cliente_web.post("/nomina/2026-03", data=pago, follow_redirects=True).get_data(as_text=True)


def test_pagar_a_todos_avisa_el_neto_negativo_y_paga_a_los_demas(cliente_web, s):
    _pila(cliente_web, s)
    n = _nominas(s)[UNO[0]]
    n.descuentos.append(DescuentoNomina(concepto="prestamo", valor=D("5000000")))
    s.commit()
    html = cliente_web.post("/nomina/2026-03", data={"accion": "pagar_todos", "banco_id": _banco(s).id,
                                                     "fecha": "2026-03-31"}, follow_redirects=True).get_data(as_text=True)
    n = _nominas(s)
    assert n[DOS[0]].pago_fecha and n[UNO[0]].pago_fecha is None and "neto negativo" in html and UNO[1] in html
    assert "1 con neto negativo" in cliente_web.get("/nomina/?anio=2026").get_data(as_text=True)


# ------------------------------------------------------------------ tablero, paquete y conciliación

def test_tablero_usa_el_mismo_corte_en_los_indicadores_y_en_el_grafico(cliente_web, s, monkeypatch):
    from app.formato import pesos
    from app.routes import inicio
    _pila(cliente_web, s, numero="22223333", periodo_salud="2026-11", periodo_pension="2026-10", fecha_pago="10/11/2026")
    _empleado(cliente_web, s, salario="3.000.000")
    cliente_web.post("/nomina/nuevo", data={"periodo": "2026-12"})
    _fijar_hoy(monkeypatch, inicio, date(2026, 12, 23))
    html = cliente_web.get("/").get_data(as_text=True)
    serie = reportes.serie_mensual(s, 2026)
    diciembre, anio = serie[11][2], sum(g for _, _, g in serie)
    assert diciembre > 0 and f"Dic · Gastos {pesos(diciembre)}" in html
    assert f'<div class="etq">Gastos del mes</div><div class="val">{pesos(diciembre)}</div>' in html
    assert f"Año {pesos(anio)}" in html and "31/12/2026" in html
    categorias = html[html.index("Gastos del año por categoría"):]
    assert pesos(anio) in categorias  # todo el gasto es de personal


def test_paquete_explica_el_neto_de_cada_nomina(cliente_web, s):
    _pila(cliente_web, s)
    n = _nominas(s)[UNO[0]]
    n.lineas.append(LineaNomina(concepto="prima", valor=D("750000")))
    for concepto, valor in (("retencion", 40_000), ("prestamo", 100_000), ("tercero", 25_000)):
        n.descuentos.append(DescuentoNomina(concepto=concepto, valor=D(valor)))
    s.flush()
    contab.contabilizar_nomina(s, n)
    s.commit()
    r = cliente_web.get("/contabilidad/paquete?desde=2026-01-01&hasta=2026-12-31")
    filas = list(load_workbook(io.BytesIO(r.data))["Nómina"].values)
    i = next(i for i, f in enumerate(filas) if "Neto a pagar" in f)
    a, z = filas[i].index("Total devengado"), filas[i].index("Neto a pagar")
    datos = [f for f in filas[i + 1:] if "2026-03" in f]
    assert len(datos) == 2 and {40_000, 100_000, 25_000} <= set(datos[0][a + 1:z]) | set(datos[1][a + 1:z])
    for f in datos:
        assert f[a] - sum(f[a + 1:z]) == f[z]


def _saldos_iniciales(s, b, valor=D("10000000")):
    return _manual(s, date(2026, 1, 1), [(b.cuenta, valor, 0, None, ""), ("310505", 0, valor, None, "")], "Saldos iniciales")


def test_conciliacion_con_saldos_iniciales_del_mismo_dia_del_primer_extracto(cliente_web, s):
    b = _banco(s)
    _saldos_iniciales(s, b)
    oi = _ingreso(s, b, date(2026, 1, 1), D("1000000"))
    _linea(s, b, date(2026, 1, 1), D("1000000"), "a", ("otroingreso", oi.id))
    inf = informes.informe_conciliacion(s, b, date(2026, 1, 31), D("11000000"))
    assert inf["diferencia"] == 0 and inf["en_libros"] == [] and inf["total_anteriores"] == D("10000000")
    html = cliente_web.get(f"/informes/conciliacion?banco={b.id}&corte=2026-01-31&saldo_extracto=11.000.000").get_data(as_text=True)
    assert "saldos iniciales de ese mismo día" in html


def test_conciliacion_aporte_de_capital_que_si_esta_en_el_extracto(s):
    """Un aporte de los socios del primer día, con su línea todavía sin vincular, no es un saldo inicial."""
    b = _banco(s)
    _saldos_iniciales(s, b)
    _linea(s, b, date(2026, 1, 1), D("10000000"), "a")
    inf = informes.informe_conciliacion(s, b, date(2026, 1, 31), D("10000000"))
    assert inf["diferencia"] == 0 and inf["anteriores"] == []


# ------------------------------------------------------------------ filtro de fechas en el navegador

BASE = (Path(__file__).parent.parent / "app/templates/base.html").read_text(encoding="utf-8")


def _filtro(eventos):
    """Corre el bloque de filtros de base.html con un documento simulado: devuelve si se envió el filtro y la dirección
    del enlace de descarga."""
    bloque = BASE[BASE.index("// Filtros (formularios GET)"):BASE.index("// Una tabla que cabe en su tarjeta")]
    guion = """
    const oyentes = {}; const doc = {activeElement: null, hasFocus: () => true,
      addEventListener: (t, fn) => (oyentes[t] = oyentes[t] || []).push(fn), querySelectorAll: () => [f]};
    const manejadores = {};
    const hasta = {type: 'date', name: 'hasta', value: '2026-10-31', defaultValue: '2026-11-30', validity: {}, matches: () => false};
    const desde = {type: 'date', name: 'desde', value: '2026-01-01', defaultValue: '2026-01-01', validity: {}, matches: () => false};
    let enviado = 0;
    const f = {method: 'get', closest: () => null, querySelectorAll: () => [desde, hasta], contains: x => x === desde || x === hasta,
      addEventListener: (t, fn) => manejadores[t] = fn, requestSubmit: () => enviado++};
    const enlace = {href: 'http://x/contabilidad/diario?desde=2026-01-01&hasta=2026-11-30&xlsx=1',
      closest: q => q.includes('a[href]') ? enlace : null};
    const fondo = {closest: () => null};
    const emitir = (t, e) => (oyentes[t] || []).forEach(fn => fn(e));
    const probar = new Function('document', 'location', BLOQUE);
    probar(doc, new URL('http://x/contabilidad/diario?desde=2026-01-01&hasta=2026-11-30'));
    EVENTOS
    setTimeout(() => console.log(JSON.stringify([enviado, enlace.href])), 30);
    """.replace("BLOQUE", json.dumps(bloque)).replace("EVENTOS", eventos)
    r = subprocess.run(["node", "-e", guion], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.mark.skipif(not shutil.which("node"), reason="node no está instalado")
def test_filtro_no_se_traga_el_clic_en_un_enlace():
    presionar = "emitir('pointerdown', {target: %s}); doc.activeElement = %s; manejadores.focusout({target: hasta});"
    enviado, href = _filtro(presionar % ("enlace", "enlace") + "emitir('pointerup', {}); emitir('click', {target: enlace});")
    assert enviado == 0 and "hasta=2026-10-31" in href and "desde=2026-01-01" in href and "xlsx=1" in href
    assert _filtro(presionar % ("fondo", "null"))[0] == 1  # salir a cualquier otra parte sí aplica el filtro
    assert _filtro(presionar % ("fondo", "desde"))[0] == 0  # pasar a la otra fecha, todavía no
