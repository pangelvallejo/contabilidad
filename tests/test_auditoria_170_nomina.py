"""Hallazgos de la auditoría de la 1.7.0 en PILA y nómina. Cifras, nombres y documentos ficticios."""
import json
import time
from datetime import date, timedelta
from decimal import Decimal as D

import pytest
from pila_sintetica import pdf_pila
from test_pila import _leer, _registrar, _saldo

UNO, DOS = ("10000001", "EMPLEADO UNO FICTICIO"), ("10000002", "EMPLEADA DOS FICTICIA")
MAYO = {"numero": "55556666", "periodo_salud": "2026-05", "periodo_pension": "2026-04", "fecha_pago": "20/05/2026"}
PASIVOS = ("237005", "237006", "237010", "238030")


def _pila(cliente_web, s, registrar=None, **kw):
    html, filas, fechas = _leer(cliente_web, [pdf_pila(**kw)[0]])
    return _registrar(cliente_web, s, filas, fechas, **(registrar or {}))


def _nominas(s, periodo="2026-03"):
    from app.models import NominaEmpleado
    s.expire_all()
    return {n.empleado.documento: n for n in s.query(NominaEmpleado).filter_by(periodo=periodo)}


def _por_tercero(s, cuentas=PASIVOS):
    """Saldos por cuenta y tercero distintos de cero."""
    from sqlalchemy import func
    from app.models import Movimiento
    return {(c, t): v for c, t, v in s.query(Movimiento.cuenta, Movimiento.tercero_id,
                                             func.sum(Movimiento.credito - Movimiento.debito))
            .filter(Movimiento.cuenta.in_(cuentas)).group_by(Movimiento.cuenta, Movimiento.tercero_id) if v}


def _ficha(s, doc=UNO):
    from app.models import Empleado, Tercero
    s.expire_all()
    return s.query(Empleado).join(Empleado.tercero).filter(Tercero.nit == doc[0]).one()


def _planilla(s, numero="11112222"):
    from app.models import PlanillaPila
    return s.query(PlanillaPila).filter_by(numero=numero).one()


def _banco(s):
    from app.models import Banco
    return s.query(Banco).order_by(Banco.id).first()


def _empleado(cliente_web, s, doc=UNO, salario="3.000.000", **kw):
    cliente_web.post("/nomina/empleados", data={"documento": doc[0], "nombre": doc[1], "salario": salario, **kw})
    return _ficha(s, doc)


# ------------------------------------------------------------------ causación (contrato)

def test_aportes_del_empleador_se_causan_en_el_mes_trabajado(cliente_web, s):
    from app.models import Asiento
    _pila(cliente_web, s, numero="77778888", periodo_salud="2026-01", periodo_pension="2025-12",
          fecha_pago="15/01/2026", parafiscales=True, exonerado=False, mora=True)
    p, cierre = _planilla(s, "77778888"), date(2025, 12, 31)
    causa = s.query(Asiento).filter_by(origen=f"pilacausa:{p.id}").one()
    assert causa.fecha == cierre and causa.tipo == "SS" and sum(l.debito for l in causa.lineas) == p.empleador
    assert _saldo(s, "510570", cierre) == D("360000") and _saldo(s, "510569", cierre) == D("255000")
    assert _saldo(s, "510578", cierre) == D("60000") and _saldo(s, "510575", cierre) == D("90000")
    assert sum(_saldo(s, c, cierre) for c in PASIVOS) == -(p.empleador + p.trabajador)  # pasivo al cierre del año
    assert _saldo(s, "237010", cierre) == -D("270000") and _saldo(s, "237006", cierre) == -D("15800")
    assert _por_tercero(s) == {}  # tras el pago quedan en cero, también por tercero
    assert _saldo(s, "530520", cierre) == 0 and _saldo(s, "530520") == p.mora
    assert _saldo(s, _banco(s).cuenta) == -p.total
    sena, icbf = (next(l.tercero for l in p.lineas if l.subsistema == x) for x in ("sena", "icbf"))
    assert (sena.nit, sena.dv, icbf.nit, icbf.dv) == ("899999034", "1", "899999239", "2")


def test_nomina_a_mano_pasa_de_empleado_a_eps_al_llegar_la_pila(cliente_web, s):
    _pila(cliente_web, s)
    cliente_web.post("/nomina/nuevo", data={"periodo": "2026-04"})
    n = _nominas(s, "2026-04")[UNO[0]]
    assert {t for _, t in _por_tercero(s)} == {x.empleado.tercero_id for x in _nominas(s, "2026-04").values()}
    assert n.origen == "manual"
    _pila(cliente_web, s, **MAYO)
    assert _por_tercero(s) == {}


def _cerrar_2025(s):
    from app import contab
    contab.guardar_asiento(s, origen="cierre:2025", tipo="CI", fecha=date(2025, 12, 31), descripcion="Cierre",
                           tercero_id=None, lineas=[("360505", 1, 0, None, None), ("370505", 0, 1, None, None)],
                           incluso_anio_cerrado=True)
    contab.set_config(s, "periodo_bloqueado_hasta", "2025-12-31")
    s.commit()


ENERO = {"numero": "77778888", "periodo_salud": "2026-01", "periodo_pension": "2025-12", "fecha_pago": "15/01/2026"}


def test_anio_cerrado_registra_el_pago_sin_tocar_ese_anio(cliente_web, s):
    from app.models import Asiento
    _cerrar_2025(s)
    antes = s.query(Asiento).filter(Asiento.fecha <= date(2025, 12, 31)).count()
    html, filas, fechas = _leer(cliente_web, [pdf_pila(**ENERO)[0]])
    assert "2025 ya está cerrado" in html and "Permitir registrar en meses bloqueados" not in html
    html = _registrar(cliente_web, s, filas, fechas)
    p = _planilla(s, "77778888")
    assert p.causacion == "pago" and "2025 ya está cerrado" in html and not _nominas(s, "2025-12")
    assert s.query(Asiento).filter(Asiento.fecha <= date(2025, 12, 31)).count() == antes
    assert _saldo(s, "510570") == p.pension_empleador and _por_tercero(s) == {}
    assert _saldo(s, "510506") == p.trabajador  # lo del trabajador que ese año no dejó por pagar
    cliente_web.post(f"/pila/{p.id}/eliminar")
    assert _saldo(s, _banco(s).cuenta) == 0


def test_anio_cerrado_cancela_lo_que_la_nomina_habia_descontado(cliente_web, s):
    for doc in (UNO, DOS):
        _empleado(cliente_web, s, doc, "1.500.000")
    cliente_web.post("/nomina/nuevo", data={"periodo": "2025-12"})
    _cerrar_2025(s)
    _pila(cliente_web, s, **ENERO)
    assert _por_tercero(s) == {}  # cancela el pasivo con los empleados, que es donde quedó
    assert _saldo(s, "510506", date(2026, 12, 31)) == D("3000000")  # solo el salario de 2025: nada de más en 2026


def test_mes_bloqueado_se_restituye_y_causa_en_su_mes(cliente_web, s):
    from app import contab
    contab.set_config(s, "periodo_bloqueado_hasta", "2026-03-31")
    s.commit()
    assert "No se registró nada" in _pila(cliente_web, s)
    _pila(cliente_web, s, registrar={"mover_bloqueo": "on"})
    assert contab.periodo_bloqueado_hasta(s) == date(2026, 3, 31)
    p = _planilla(s)
    assert _saldo(s, "510570", date(2026, 3, 31)) == D("360000")
    assert "Permitir eliminarla" in cliente_web.get(f"/pila/{p.id}").get_data(as_text=True)
    cliente_web.post(f"/pila/{p.id}/eliminar")
    assert _planilla(s).id == p.id  # sin el permiso no se elimina
    cliente_web.post(f"/pila/{p.id}/eliminar", data={"mover_bloqueo": "on"})
    assert not _nominas(s) and contab.periodo_bloqueado_hasta(s) == date(2026, 3, 31)


# ------------------------------------------------------------------ varios registros, FSP, salud por trabajador

def test_varios_registros_del_mismo_empleado_se_suman(cliente_web, s):
    html = _pila(cliente_web, s, cotizantes=[(*UNO, 1_600_000, "230201", {"dias": 24}),
                                             (*UNO, 400_000, "230201", {"dias": 6}), (*DOS, 3_000_000, "230301")])
    n = _nominas(s)[UNO[0]]
    assert (n.salario, n.dias, n.salud, n.pension) == (D("2000000"), 30, D("80000"), D("80000"))
    assert n.empleado.salario == D("2000000") and "2 nómina(s)" in html
    assert _saldo(s, "510506") == D("5000000") and _por_tercero(s) == {}


def test_solidaridad_y_voluntario_solo_a_quien_los_aporta(cliente_web, s):
    _pila(cliente_web, s, cotizantes=[(*UNO, 2_000_000, "230201"),
                                      (*DOS, 9_000_000, "230201", {"fsp": 90_000, "voluntario": 50_000})])
    n = _nominas(s)
    assert n[UNO[0]].pension == D("80000") and n[DOS[0]].pension == D("500000") and _por_tercero(s) == {}


@pytest.mark.parametrize("altos, bajos", [(1, 2), (1, 8)])
def test_salud_segun_la_tasa_de_cada_trabajador(cliente_web, s, altos, bajos):
    """Con la tasa media, (1, 2) quedaba «no exonerada» y (1, 8) «exonerada» para todos."""
    cot = [(f"2000000{i}", f"EMPLEADO BAJO {i}", 9_000_000 if bajos > 2 else 2_000_000, "230201") for i in range(bajos)]
    cot.append(("30000001", "GERENTE FICTICIA", 18_000_000, "230201", {"tasa_salud": 0.125, "exonerado": "N"}))
    _pila(cliente_web, s, cotizantes=cot)
    n = _nominas(s)
    assert n["20000000"].salud == n["20000000"].salario * D("0.04") and n["30000001"].salud == D("720000")
    assert _saldo(s, "510569") == D("1530000") and not _planilla(s).exonerado and _por_tercero(s) == {}


def test_dos_eps_quedan_en_cero_por_tercero(cliente_web, s):
    _pila(cliente_web, s, cotizantes=[(*UNO, 2_000_000, "230201"), (*DOS, 3_000_000, "230301", {"eps": "EPS002"})])
    p = _planilla(s)
    assert len({l.tercero_id for l in p.lineas if l.subsistema == "salud"}) == 2 and _por_tercero(s) == {}


# posiciones de los rótulos y de las marcas del detalle, como en el reporte del operador
COLUMNAS = {"No.": 7.2, "Extranjero": 136.5, "Colom. exterior": 142.1, "Exonerado": 147.8, "ING": 153.4, "RET": 159.0,
            "TDE": 164.7, "TAE": 170.4, "TDP": 176.0, "TAP": 181.7, "VSP": 187.3, "VST": 192.9, "SLN": 198.6,
            "IGE": 204.2, "LMA": 209.8, "VAC": 215.5, "AVP": 221.1, "VCT": 226.7, "IRL": 233.9, "CORRECCIÓN": 240.9}


def _con_novedades(monkeypatch, marcas):
    """`marcas`: una lista de novedades por fila del detalle; se agregan sus posiciones a la lectura del PDF."""
    from app import recibos_dian
    original = recibos_dian.leer_pdf
    celdas = [(x, 382.8, k) for k, x in COLUMNAS.items()]
    for i, nov in enumerate(marcas):
        y = 359.8 - 13 * i
        celdas += [(9.3, y, str(i + 1)), (145.4, y, "S")] + [(COLUMNAS[k] - 2.4, y, "X") for k in nov]

    def leer(contenido):
        return [(t, celdas if "DETALLE POR COTIZANTE" in t else c) for t, c in original(contenido)]
    monkeypatch.setattr(recibos_dian, "leer_pdf", leer)


def test_licencia_no_remunerada_no_es_salario(cliente_web, s, monkeypatch):
    _con_novedades(monkeypatch, [["VAC"], ["SLN"], ["ING", "VSP"]])
    html = _pila(cliente_web, s, cotizantes=[
        (*UNO, 1_600_000, "230201", {"dias": 24, "marcas": ["X"]}),
        (*UNO, 400_000, "230201", {"dias": 6, "marcas": ["X"], "tasa_pension": 0.12, "salud": 0}),
        (*DOS, 3_000_000, "230301", {"marcas": ["X", "X"]})])
    n = _nominas(s)[UNO[0]]
    assert [c["novedades"] for c in _planilla(s).cotizantes] == [["VAC"], ["SLN"], ["ING", "VSP"]]
    assert (n.salario, n.dias, n.salud, n.pension) == (D("1600000"), 24, D("64000"), D("64000"))
    assert "SLN" in html and "no es salario" in html and _por_tercero(s) == {}
    assert _saldo(s, "510570") == D("192000") + D("48000") + D("360000")


# ------------------------------------------------------------------ segunda planilla y eliminación

def test_planilla_adicional_suma_y_al_borrarla_queda_la_original(cliente_web, s):
    from app.models import Asiento
    _pila(cliente_web, s, cotizantes=[(*UNO, 1_500_000, "230201"), (*DOS, 1_500_000, "230301")])
    html = _pila(cliente_web, s, numero="11113333", cotizantes=[(*UNO, 300_000, "230201")], fecha_pago="05/05/2026")
    n = _nominas(s)[UNO[0]]
    assert (n.salario, n.dias, n.salud, n.pension) == (D("1800000"), 30, D("72000"), D("72000"))
    assert n.empleado.salario == D("1500000") and "ya estaba en otra planilla" in html
    assert _saldo(s, "510506") == D("3300000") and _por_tercero(s) == {}
    assert cliente_web.get("/nomina/2026-03").get_data(as_text=True).count("PILA 11113333") == 1
    cliente_web.post(f"/pila/{_planilla(s).id}/eliminar")  # se elimina la primera: queda lo de la segunda
    n = _nominas(s)
    assert list(n) == [UNO[0]] and n[UNO[0]].salario == D("300000") and n[UNO[0]].planilla_id == _planilla(s, "11113333").id
    assert _por_tercero(s) == {}
    cliente_web.post(f"/pila/{_planilla(s, '11113333').id}/eliminar")
    assert not _nominas(s) and s.query(Asiento).count() == 0


@pytest.mark.parametrize("cotizantes", [
    # el registro anterior (A) y el corregido (C)
    [(*UNO, 2_000_000, "230201", {"marcas": ["A"]}), (*UNO, 2_200_000, "230201", {"marcas": ["C"]})],
    # solo la diferencia
    [(*UNO, 200_000, "230201")],
    # el IBC corregido completo y como aporte solo la diferencia
    [(*UNO, 2_200_000, "230201", {"pension": 32_000, "salud": 8_000})]])
def test_correccion_tipo_n_aplica_la_diferencia(cliente_web, s, cotizantes):
    _pila(cliente_web, s, cotizantes=[(*UNO, 2_000_000, "230201")])
    html = _pila(cliente_web, s, numero="11113333", tipo="N", cotizantes=cotizantes, fecha_pago="05/05/2026")
    n = _nominas(s)[UNO[0]]
    assert (n.salario, n.dias, n.salud, n.pension) == (D("2200000"), 30, D("88000"), D("88000")), html
    assert _planilla(s, "11113333").tipo == "N" and _por_tercero(s) == {}
    cliente_web.post(f"/pila/{_planilla(s, '11113333').id}/eliminar")
    n = _nominas(s)[UNO[0]]
    assert (n.salario, n.salud, n.pension) == (D("2000000"), D("80000"), D("80000")) and _por_tercero(s) == {}


def test_el_ajuste_a_mano_sobrevive_a_otra_planilla(cliente_web, s):
    _pila(cliente_web, s, cotizantes=[(*UNO, 2_000_000, "230201")])
    n = _nominas(s)[UNO[0]]
    cliente_web.post("/nomina/2026-03", data={"accion": "editar", "nomina_id": n.id, "dias": 30, "salario": "2.500.000",
                                              "salud": "80.000", "pension": "80.000"})
    _pila(cliente_web, s, numero="11113333", cotizantes=[(*UNO, 200_000, "230201")])
    assert _nominas(s)[UNO[0]].salario == D("2700000")
    cliente_web.post("/nomina/2026-03", data={"accion": "recalcular", "nomina_id": n.id})
    assert _nominas(s)[UNO[0]].salario == D("2200000")


def test_nomina_a_mano_sobrevive_a_la_planilla(cliente_web, s):
    _empleado(cliente_web, s, salario="2.000.000")
    cliente_web.post("/nomina/nuevo", data={"periodo": "2026-03"})
    _pila(cliente_web, s, cotizantes=[(*UNO, 1_900_000, "230201"), (*DOS, 1_500_000, "230301")])
    assert _nominas(s)[UNO[0]].salario == D("1900000")
    html = cliente_web.post(f"/pila/{_planilla(s).id}/eliminar", follow_redirects=True).get_data(as_text=True)
    n = _nominas(s)
    assert list(n) == [UNO[0]] and n[UNO[0]].planilla_id is None
    assert (n[UNO[0]].salario, n[UNO[0]].salud) == (D("2000000"), D("80000"))  # recupera sus valores
    assert "quitaron 1 nómina" in html and "conservaron 1 nómina" in html
    assert _saldo(s, "510506") == D("2000000") and _saldo(s, "237005") == -D("80000")


# ------------------------------------------------------------------ salario frente al IBC

def test_salario_integral_y_tope_del_ibc(cliente_web, s):
    e = _empleado(cliente_web, s, salario="25.000.000", salario_integral="on")
    alto = _empleado(cliente_web, s, DOS, "60.000.000")
    cliente_web.post("/nomina/nuevo", data={"periodo": "2026-03"})
    n = _nominas(s)[UNO[0]]
    assert (n.salario, n.salud) == (D("25000000"), D("700000"))  # 4 % del 70 %
    assert n.pension == D("700000") + D("175000")  # 4 % más 1 % de solidaridad (IBC de 9,9 mínimos)
    html = _pila(cliente_web, s, exonerado=False, cotizantes=[(*UNO, 17_500_000, "230201", {"exonerado": "N"}),
                                                              (*DOS, 43_772_625, "230201", {"exonerado": "N"})])
    n = _nominas(s)
    assert n[UNO[0]].salario == D("25000000") == e.salario and "EMPLEADO UNO FICTICIO: " not in html
    assert n[DOS[0]].salario == D("60000000") == alto.salario and "tope de 25" in html
    assert _por_tercero(s) == {}


def test_ibc_del_70_por_ciento_sin_marca_conserva_y_avisa(cliente_web, s):
    e = _empleado(cliente_web, s, salario="25.000.000")
    html = _pila(cliente_web, s, exonerado=False, cotizantes=[(*UNO, 17_500_000, "230201", {"exonerado": "N"})])
    assert _nominas(s)[UNO[0]].salario == D("25000000") == e.salario and "salario integral" in html


def test_ibc_distinto_del_salario_avisa_y_no_cambia_la_ficha(cliente_web, s):
    e = _empleado(cliente_web, s, salario="2.000.000")
    html = _pila(cliente_web, s, cotizantes=[(*UNO, 2_600_000, "230201")])
    e = _ficha(s)
    n = _nominas(s)[UNO[0]]
    assert n.salario == D("2600000") and e.salario == D("2000000") and "la ficha no se cambió" in html
    html = cliente_web.get("/nomina/2026-03").get_data(as_text=True)
    assert "la ficha no se cambió" in html and "Cambiar el salario de la ficha a $ 2.600.000" in html
    cliente_web.post("/nomina/2026-03", data={"accion": "salario_base", "nomina_id": n.id})
    e = _ficha(s)
    assert e.salario == D("2600000")
    assert "la ficha no se cambió" not in cliente_web.get("/nomina/2026-03").get_data(as_text=True)


def test_planilla_antigua_no_cambia_salario_ni_reactiva(cliente_web, s):
    _pila(cliente_web, s, cotizantes=[(*UNO, 3_000_000, "230201")], **MAYO)
    e = _nominas(s, "2026-04")[UNO[0]].empleado
    cliente_web.post(f"/nomina/empleados/{e.id}", data={"nombre": UNO[1], "salario": "3.000.000"})  # retirado
    html = _pila(cliente_web, s, cotizantes=[(*UNO, 2_000_000, "230201")])
    e = _ficha(s)
    assert not e.activo and e.salario == D("3000000") and "retirado" not in html
    html = _pila(cliente_web, s, numero="55557777", periodo_salud="2026-06", periodo_pension="2026-05",
                 fecha_pago="10/06/2026", cotizantes=[(*UNO, 3_000_000, "230201")])
    e = _ficha(s)
    assert not e.activo and "marcado como retirado" in html


def test_carga_historica_deja_el_salario_mas_reciente(cliente_web, s):
    pdfs = [pdf_pila(cotizantes=[(*UNO, 2_300_000, "230201")], **MAYO)[0],
            pdf_pila(cotizantes=[(*UNO, 2_000_000, "230201")])[0]]
    html, filas, fechas = _leer(cliente_web, pdfs)
    _registrar(cliente_web, s, filas, fechas)
    assert _nominas(s, "2026-04")[UNO[0]].empleado.salario == D("2300000")


# ------------------------------------------------------------------ lectura del PDF

def test_aportante_distinto_o_independiente_no_queda_marcado(cliente_web, s):
    from app import contab, pila
    contab.set_config(s, "empresa_nit", "900000000")
    s.commit()
    assert pila.leer_pila(pdf_pila()[0]).nit_aportante == "900000000-1"
    html = _leer(cliente_web, [pdf_pila()[0]])[0]
    assert "no es la empresa" not in html and 'name="registrar_0" checked' in html
    for kw in ({"aportante": ("NI", "901111111-1")}, {"aportante": ("CC", "10000001"), "tipo": "I"}):
        html = _leer(cliente_web, [pdf_pila(**kw)[0]])[0]
        assert "no es la empresa" in html and 'name="registrar_0" checked' not in html, kw
    assert "tipo I" in html


def test_formato_no_previsto_no_tumba_el_lote(cliente_web, s):
    def cambiar(viejo, nuevo):
        return lambda t: [nuevo if x == viejo else x for x in t]
    malos = [pdf_pila(numero="22223333", cambiar=cambiar("PERIODO PENSIÓN", "PERIODO COTIZACIÓN"))[0],
             pdf_pila(numero="22223334", cambiar=cambiar("22223334", "s/n"))[0],
             pdf_pila(numero="22223335", cambiar=lambda t: [x.replace("$", "COP ") for x in t])[0],
             pdf_pila(numero="22223336", cambiar=lambda t: ["$ N/D" if x.startswith("$") else x for x in t])[0],
             b"%PDF-1.4 roto"]
    html, filas, _ = _leer(cliente_web, [pdf_pila()[0], *malos])
    assert len(filas) == 1 and html.count('class="mensaje error"') == 5 and "p3.pdf: No se pudo leer" in html


def test_periodo_con_tilde_y_detalle_ilegible(cliente_web, s):
    from app import pila
    p = pila.leer_pila(pdf_pila(cambiar=lambda t: [x.replace("PERIODO", "PERÍODO") for x in t])[0])
    assert p.periodo_pension == "2026-03"
    html = _pila(cliente_web, s, cotizantes=[(*UNO, 2_000_000, "230201", {"eps": "EPS001", "pension": 300_000}),
                                             (*DOS, 2_000_000, "230201")],
                 cambiar=lambda t: t)
    assert _nominas(s)[UNO[0]].pension == D("75000"), html


def test_detalle_en_varias_paginas(cliente_web, s):
    cot = [(f"2000000{i}", f"EMPLEADO {i} FICTICIO", 2_000_000, "230201") for i in range(5)]
    _pila(cliente_web, s, cotizantes=cot, por_pagina=3)
    n = _nominas(s)
    assert len(n) == 5 and all((x.salud, x.pension) == (D("80000"), D("80000")) for x in n.values())


def test_detalle_incompleto_no_arma_la_nomina(cliente_web, s):
    """El resumen paga por más de lo que suman los cotizantes leídos."""
    from app import pila
    original = pila._cotizantes
    pila_leida = pila.leer_pila(pdf_pila()[0])
    assert pila_leida.detalle_cuadra
    try:
        pila._cotizantes = lambda *a, **k: original(*a, **k)[:1]
        html = _pila(cliente_web, s)
    finally:
        pila._cotizantes = original
    assert not _nominas(s) and "a mano" in html
    assert _planilla(s).detalle_cuadra is False and _planilla(s).trabajador == D("240000")
    assert "no se pudo usar" in cliente_web.get("/nomina/2026-03").get_data(as_text=True)


def _pdf_que_cuelga():
    img = b"q BI /W 1 /H 1 /BPC 8 /CS /RGB /F /DCT ID \xff\xd8\xff\xe0abc"
    return (b"%%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
            b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 9 9]/Contents 4 0 R/Resources<<>>>>endobj\n"
            b"4 0 obj<</Length %d>>stream\n%s\nendstream endobj\ntrailer<</Root 1 0 R>>\n%%%%EOF" % (len(img), img))


def test_pdf_que_no_termina_de_leerse(cliente_web, s, monkeypatch):
    """El límite de tiempo corta la lectura (también si la librería ya rechaza ese PDF) y la base sigue libre."""
    import threading
    from app import recibos_dian
    monkeypatch.setattr(recibos_dian, "LIMITE_LECTURA", 1.5)
    inicio = time.monotonic()
    html, filas, _ = _leer(cliente_web, [_pdf_que_cuelga(), pdf_pila()[0]])
    assert time.monotonic() - inicio < 15 and len(filas) == 1 and "p0.pdf:" in html
    with pytest.raises(ValueError, match="demasiado"):
        recibos_dian.con_limite(lambda: [time.sleep(0.01) for _ in range(10_000)], 0.2)
    time.sleep(0.5)
    assert not [h for h in threading.enumerate() if h.name == "lectura-pdf"]  # el hilo se detuvo


def test_la_lectura_no_retiene_la_base(cliente_web, s, monkeypatch):
    import sqlite3
    from app import config, pila
    original, libres = pila.leer_pila, []

    def leer(contenido):
        c = sqlite3.connect(config.DB_PATH, timeout=0.2)
        c.execute("BEGIN IMMEDIATE")
        c.rollback()
        c.close()
        libres.append(True)
        return original(contenido)
    monkeypatch.setattr(pila, "leer_pila", leer)
    s.remove()
    html, filas, fechas = _leer(cliente_web, [pdf_pila()[0]])
    banco = _banco(s).id
    s.remove()
    cliente_web.post("/pila/", data={"accion": "registrar", "banco_id": banco, "fila": "0", "registrar_0": "on",
                                     "archivo_0": filas[0][1], "fecha_0": fechas["0"]})
    assert len(libres) == 2 and _planilla(s)


def test_sin_fecha_queda_vacia_y_sin_marcar(cliente_web, s):
    html, _, fechas = _leer(cliente_web, [pdf_pila(fecha_pago=None)[0]])
    assert fechas == {"0": ""} and 'name="registrar_0" checked' not in html and "aún no esté pagada" in html


def test_una_planilla_con_problema_no_impide_registrar_las_demas(cliente_web, s):
    from app.models import PlanillaPila
    html, filas, fechas = _leer(cliente_web, [pdf_pila()[0], pdf_pila(**MAYO)[0]])
    html = _registrar(cliente_web, s, filas, {**fechas, "1": ""})
    assert [p.numero for p in s.query(PlanillaPila)] == ["11112222"] and "Planilla 55556666: indique la fecha" in html


def test_tipo_de_documento_del_empleado(cliente_web, s):
    _pila(cliente_web, s, cotizantes=[("1000003", "EMPLEADO PPT", 2_000_000, "230201", {"tipo_doc": "PT"}),
                                      ("400004", "EMPLEADA CE", 2_000_000, "230201", {"tipo_doc": "CE"}),
                                      (*UNO, 2_000_000, "230201")])
    assert {d: n.empleado.tercero.tipo_doc for d, n in _nominas(s).items()} == {
        "1000003": "48", "400004": "22", UNO[0]: "13"}


# ------------------------------------------------------------------ nómina a mano

def test_descuentos_estimados_como_los_liquida_la_pila(cliente_web, s):
    _empleado(cliente_web, s, salario="1.750.905")
    _empleado(cliente_web, s, DOS, "9.000.000")
    cliente_web.post("/nomina/nuevo", data={"periodo": "2026-03"})
    n = _nominas(s)
    assert (n[UNO[0]].salud, n[UNO[0]].pension) == (D("70100"), D("70050"))
    assert n[DOS[0]].pension == D("360000") + D("90000")
    cliente_web.post("/nomina/2026-03", data={"accion": "pagar_todos", "fecha": "2026-03-31", "banco_id": _banco(s).id})
    _pila(cliente_web, s, cotizantes=[(*UNO, 1_750_905, "230201"), (*DOS, 9_000_000, "230201", {"fsp": 90_000})])
    assert _saldo(s, "250505") == 0  # la PILA confirma lo estimado y pagado


def test_fecha_de_ingreso_y_salario_requerido(cliente_web, s):
    _empleado(cliente_web, s, salario="3.000.000", fecha_ingreso="2026-06-15")
    html = cliente_web.post("/nomina/nuevo", data={"periodo": "2026-05"}, follow_redirects=True).get_data(as_text=True)
    assert not _nominas(s, "2026-05") and "Aún no habían ingresado" in html
    cliente_web.post("/nomina/nuevo", data={"periodo": "2026-06"})
    n = _nominas(s, "2026-06")[UNO[0]]
    assert (n.dias, n.salario, n.salud) == (16, D("1600000"), D("64000"))


def test_empleado_negativo_o_repetido(cliente_web, s):
    from app.models import Empleado
    r = cliente_web.post("/nomina/empleados", data={"documento": "10000009", "nombre": "X FICTICIO", "salario": "-1"},
                         follow_redirects=True).get_data(as_text=True)
    assert "mayor que cero" in r and s.query(Empleado).count() == 0
    e = _empleado(cliente_web, s, cargo="Asistente", fecha_ingreso="2026-01-10")
    r = cliente_web.post("/nomina/empleados", data={"documento": UNO[0], "nombre": "OTRO", "salario": "1"})
    e = _ficha(s)
    assert r.headers["Location"].endswith(f"/nomina/empleados/{e.id}")
    assert (e.salario, e.cargo, e.fecha_ingreso, e.nombre) == (D("3000000"), "Asistente", date(2026, 1, 10), UNO[1])
    cliente_web.post(f"/nomina/empleados/{e.id}", data={"nombre": UNO[1], "salario": "-5", "activo": "on"})
    e = _ficha(s)
    assert e.salario == D("3000000")


def test_subsidio_se_ajusta_con_los_dias(cliente_web, s):
    _empleado(cliente_web, s, salario="2.000.000")
    cliente_web.post("/nomina/nuevo", data={"periodo": "2026-03"})
    n = _nominas(s)[UNO[0]]  # la nómina nueva ya trae el subsidio
    assert [(l.valor, l.descripcion) for l in n.lineas] == [(D("249095"), "Subsidio de transporte 30 días")]
    cliente_web.post("/nomina/2026-03", data={"accion": "editar", "nomina_id": n.id, "dias": 20, "salario": "1.333.333",
                                              "salud": "53.400", "pension": "53.400"})
    assert [(l.valor, l.descripcion) for l in _nominas(s)[UNO[0]].lineas] == [(D("166063"), "Subsidio de transporte 20 días")]
    _pila(cliente_web, s, cotizantes=[(*UNO, 1_000_000, "230201", {"dias": 15})])
    assert _nominas(s)[UNO[0]].lineas[0].valor == D("124548") and _saldo(s, "510527") == D("124548")


def test_otros_descuentos(cliente_web, s):
    from app.models import DescuentoNomina
    _pila(cliente_web, s, cotizantes=[(*UNO, 9_000_000, "230201", {"fsp": 90_000})])
    n = _nominas(s)[UNO[0]]
    assert "puede requerir retención" in cliente_web.get("/nomina/2026-03").get_data(as_text=True)
    neto = n.neto
    for concepto, valor in (("retencion", "300.000"), ("prestamo", "200.000"), ("tercero", "100.000"), ("otro", "50.000")):
        cliente_web.post("/nomina/2026-03", data={"accion": "descontar", "nomina_id": n.id, "concepto": concepto,
                                                  "valor": valor})
    n = _nominas(s)[UNO[0]]
    assert n.neto == neto - D("650000") and n.deducciones == n.salud + n.pension + D("650000")
    assert _saldo(s, "236505") == -D("300000") and _saldo(s, "138095") == -D("200000")
    assert _saldo(s, "238095") == -D("150000") and _saldo(s, "250505") == -n.neto
    html = cliente_web.get("/nomina/2026-03").get_data(as_text=True)
    assert "puede requerir retención" not in html and "Retención en la fuente por salarios" in html
    html = cliente_web.post("/nomina/2026-03", data={"accion": "descontar", "nomina_id": n.id, "concepto": "otro",
                                                     "valor": "90.000.000"}, follow_redirects=True).get_data(as_text=True)
    assert "mayor que el neto" in html
    x = s.query(DescuentoNomina).filter_by(concepto="retencion").one()
    cliente_web.post("/nomina/2026-03", data={"accion": "quitar_descuento", "nomina_id": n.id, "descuento_id": x.id})
    assert _saldo(s, "236505") == 0


def test_pago_conciliado_no_se_cambia(cliente_web, s):
    from app.models import MovimientoBanco
    _pila(cliente_web, s, cotizantes=[(*UNO, 1_500_000, "230201")])
    n, banco = _nominas(s)[UNO[0]], _banco(s)
    pagar = {"accion": "pagar", "nomina_id": n.id, "banco_id": banco.id, "fecha": "2026-03-31", "valor": "1.380.000"}
    cliente_web.post("/nomina/2026-03", data=pagar)
    s.add(MovimientoBanco(banco_id=banco.id, fecha=date(2026, 3, 31), descripcion="NOMINA", valor=D("-1380000"),
                          huella="n1", estado="conciliado", origen_tipo="pagonomina", origen_id=n.id))
    s.commit()
    for cambio in ({"valor": "500.000"}, {"fecha": "2026-08-15"}):
        html = cliente_web.post("/nomina/2026-03", data={**pagar, **cambio}, follow_redirects=True).get_data(as_text=True)
        assert "conciliado con la línea del extracto" in html
        n = _nominas(s)[UNO[0]]
        assert (n.pago_valor, n.pago_fecha) == (D("1380000"), date(2026, 3, 31))
    cliente_web.post("/nomina/2026-03", data={**pagar, "fecha": "2026-04-01"})  # cerca de la del extracto: se admite
    assert _nominas(s)[UNO[0]].pago_fecha == date(2026, 4, 1)


def test_neto_que_cambia_despues_del_pago(cliente_web, s):
    _pila(cliente_web, s, cotizantes=[(*UNO, 1_800_000, "230201")])
    n = _nominas(s)[UNO[0]]
    todos = {"accion": "pagar_todos", "fecha": "2026-03-31", "banco_id": _banco(s).id}
    cliente_web.post("/nomina/2026-03", data=todos)
    assert ">Pagada<" in cliente_web.get("/nomina/?anio=2026").get_data(as_text=True)
    cliente_web.post("/nomina/2026-03", data={"accion": "agregar", "nomina_id": n.id, "concepto": "bonificacion",
                                              "valor": "249.095"})
    html = cliente_web.get("/nomina/?anio=2026").get_data(as_text=True)
    assert ">Pagada<" not in html and "Saldo por pagar $ 249.095" in html
    html = cliente_web.post("/nomina/2026-03", data=todos, follow_redirects=True).get_data(as_text=True)
    assert "es distinto del neto" in html and "quedan $ 249.095 por pagar" in html


def test_agregar_empleado_en_mes_bloqueado_y_vacio(cliente_web, s):
    from app import contab
    e = _empleado(cliente_web, s)
    contab.set_config(s, "periodo_bloqueado_hasta", "2026-04-30")
    s.commit()
    html = cliente_web.get("/nomina/2026-03").get_data(as_text=True)
    assert "periodo declarado y bloqueado" in html and html.count('name="mover_bloqueo" value="1"') >= 1
    cliente_web.post("/nomina/2026-03", data={"accion": "agregar_empleado", "empleado_id": e.id, "mover_bloqueo": "1"})
    assert len(_nominas(s)) == 1
    cliente_web.post("/nomina/nuevo", data={"periodo": "2026-05"})
    assert "Permitir una fecha de pago bloqueada" in cliente_web.get("/nomina/2026-05").get_data(as_text=True)


def test_valores_provisionales_de_un_anio_sin_registrar(cliente_web, s):
    from app import nomina
    assert nomina.valores_provisionales(s, 2027) is None and nomina.valores_provisionales(s, 2028) == 2027
    assert nomina.smmlv(s, 2023) == nomina.smmlv(s, 2024)  # antes del primero conocido, el más cercano
    assert "Valores provisionales: son los de 2027" in cliente_web.get("/nomina/?anio=2028").get_data(as_text=True)
    cliente_web.post("/nomina/valores", data={"anio": "2028", "smmlv": "2.100.000", "auxilio_transporte": "320.000"})
    assert nomina.valores_provisionales(s, 2028) is None and nomina.smmlv(s, 2029) == D("2100000")


def test_vacaciones_se_explican_y_formularios_con_estilo(cliente_web, s):
    _pila(cliente_web, s)
    html = cliente_web.get("/nomina/2026-03").get_data(as_text=True)
    assert "Vacaciones compensadas en dinero" in html and "ya están dentro del salario" in html
    for ruta in ("/pila/", "/nomina/", "/nomina/2026-03"):  # el estilo existe para form.filtros, no para div
        assert '<div class="filtros"' not in cliente_web.get(ruta).get_data(as_text=True), ruta


# ------------------------------------------------------------------ comparación con el 2593

def test_excedente_de_pension_pasa_al_recibo_siguiente(cliente_web, s):
    from app.models import PagoImpuesto
    from app.routes.pila import _bimestres
    banco = _banco(s).id

    def recibo(anio, bim, simple, ica, pension):
        s.add(PagoImpuesto(formulario="2593", anio=anio, bimestre=bim, fecha=date(anio, 2 * bim, 28), valor_iva=0,
                           valor_simple=D(simple), componente_ica=D(ica), aportes_pension=D(pension), banco_id=banco))
        s.commit()
    _pila(cliente_web, s, numero="77778888", periodo_salud="2025-12", periodo_pension="2025-11", fecha_pago="10/12/2025")
    recibo(2025, 6, 50000, 50000, 260000)  # el componente nacional solo alcanzó para 260.000 de 360.000
    assert _bimestres(s, 2025)[5]["saldo"] == D("100000") and _bimestres(s, 2025)[5]["sin_tomar"] == 0
    _pila(cliente_web, s)  # abril: bimestre 2
    recibo(2026, 1, 500000, 100000, 0)
    b1, b2 = _bimestres(s, 2026)[:2]
    assert (b1["anterior"], b1["saldo"], b1["sin_tomar"]) == (0, 0, 0)  # lo de 2025 solo se avisa
    assert (b2["anterior"], b2["pagado"], b2["saldo"]) == (0, D("360000"), D("360000"))
    html = cliente_web.get("/pila/?anio=2026").get_data(as_text=True)
    assert "360.000 sin descontar" in html and "De 2025 quedaron $ 100.000 de pensión sin descontar" in html
    recibo(2026, 3, 20000, 20000, 360000)  # el excedente del bimestre 2 se toma en el 3
    assert _bimestres(s, 2026)[2]["saldo"] == 0
    assert "sin descontar</span>" not in cliente_web.get("/pila/?anio=2026").get_data(as_text=True)


# ------------------------------------------------------------------ bases de la 1.7.0

def _como_170(s, con_pdf=True):
    """Deja las planillas y nóminas como las registraba la 1.7.0: gasto en la fecha de pago, descuentos a nombre del
    empleado, detalle sin administradoras y columnas nuevas vacías."""
    from app import contab
    from app.models import Asiento, NominaEmpleado, PlanillaPila
    for p in s.query(PlanillaPila):
        contab.borrar_asientos(s, f"pilacausa:{p.id}")
        lineas = [(p.banco.cuenta, 0, p.total, None, None)]
        for l in p.lineas:
            if l.subsistema in ("sena", "icbf"):
                l.tercero_id = None
            lineas += [(contab.CUENTAS_PILA[l.subsistema], l.empleador, 0, l.tercero_id, None),
                       (contab.CUENTA_TRABAJADOR.get(l.subsistema, "510506"), l.trabajador, 0, l.tercero_id, None),
                       ("530520", l.mora, 0, l.tercero_id, None)]
        contab.guardar_asiento(s, origen=f"pila:{p.id}", tipo="SS", fecha=p.fecha, descripcion="PILA", tercero_id=None,
                               lineas=lineas)
        claves = ("documento", "nombre", "ibc", "dias", "pension", "salud", "arl", "ccf")
        p.detalle = json.dumps([{k: c[k] for k in claves} for c in p.cotizantes])
        p.tipo = p.detalle_cuadra = p.causacion = None
        p.archivo = p.archivo if con_pdf else None
    for n in s.query(NominaEmpleado):
        n.origen = n.previo = None
        for a in s.query(Asiento).filter_by(origen=f"nomina:{n.id}"):
            for l in a.lineas:
                l.tercero_id = n.empleado.tercero_id
    s.commit()


@pytest.mark.parametrize("con_pdf", [True, False])
def test_reparacion_de_una_base_170(app, cliente_web, s, con_pdf):
    from app import _reparaciones_al_actualizar, contab
    from app.models import Asiento, Bitacora
    _pila(cliente_web, s, parafiscales=True, exonerado=False, mora=True)
    _pila(cliente_web, s, **MAYO)
    esperado = {a.origen: (a.fecha, sorted((l.cuenta, l.debito, l.credito, l.tercero_id or 0) for l in a.lineas))
                for a in s.query(Asiento)}
    n = _nominas(s, "2026-04")[DOS[0]]
    n.creado = _planilla(s, "55556666").creado - timedelta(days=3)  # se había creado a mano antes de la planilla
    contab.set_config(s, "periodo_bloqueado_hasta", "2026-06-30")
    contab.set_config(s, "periodo_bloqueado_hasta", "")
    _como_170(s, con_pdf)
    contab.set_config(s, "periodo_bloqueado_hasta", "2026-06-30")
    s.commit()
    assert _por_tercero(s) and _saldo(s, "510570", date(2026, 3, 31)) == 0
    historial = s.query(Bitacora).count()
    for _ in range(2):  # la segunda vez no cambia nada
        _reparaciones_al_actualizar(s)
        assert contab.periodo_bloqueado_hasta(s) == date(2026, 6, 30)
        assert all(_saldo(s, c) == 0 for c in PASIVOS)
        if con_pdf:
            assert {a.origen: (a.fecha, sorted((l.cuenta, l.debito, l.credito, l.tercero_id or 0) for l in a.lineas))
                    for a in s.query(Asiento)} == esperado and _por_tercero(s) == {}
        else:  # sin el PDF no se sabe de cuál de los dos fondos es cada empleado; la EPS es una sola
            assert not [c for c, _ in _por_tercero(s) if c != "238030"]
            assert _saldo(s, "510570", date(2026, 3, 31)) == D("360000")
    assert s.query(Bitacora).count() == historial
    assert _planilla(s).causacion == "mes" and next(l for l in _planilla(s).lineas if l.subsistema == "sena").tercero_id
    assert _nominas(s, "2026-04")[DOS[0]].origen == "manual" and _nominas(s, "2026-04")[UNO[0]].origen == "pila"


def test_reparacion_no_toca_anios_cerrados_ni_ajustes(app, cliente_web, s):
    from app import _reparaciones_al_actualizar, nomina
    from app.models import Asiento
    _pila(cliente_web, s, **ENERO)
    _pila(cliente_web, s)
    n = _nominas(s)[UNO[0]]
    cliente_web.post("/nomina/2026-03", data={"accion": "editar", "nomina_id": n.id, "dias": 30, "salario": "1.900.000",
                                              "salud": "60.000", "pension": "60.000"})
    _como_170(s)
    n = _nominas(s)[UNO[0]]
    n.ajustada = False
    _cerrar_2025(s)
    p = _planilla(s, "77778888")
    antes = [(a.id, a.fecha, [(l.cuenta, l.debito, l.credito, l.tercero_id) for l in a.lineas]) for a in
             s.query(Asiento).order_by(Asiento.id).filter(Asiento.origen.in_(
                 [f"pila:{p.id}"] + [f"nomina:{x.id}" for x in _nominas(s, "2025-12").values()]))]
    assert nomina.reparar_planillas_170(s) == ["11112222"]
    assert antes == [(a.id, a.fecha, [(l.cuenta, l.debito, l.credito, l.tercero_id) for l in a.lineas]) for a in
                     s.query(Asiento).order_by(Asiento.id).filter(Asiento.id.in_([x[0] for x in antes]))]
    n = _nominas(s)[UNO[0]]
    assert n.salario == D("1900000") and n.ajustada and _planilla(s, "77778888").causacion is None
    _reparaciones_al_actualizar(s)
    for ruta in ("/pila/?anio=2026", f"/pila/{p.id}", "/nomina/2025-12", "/nomina/2026-03"):
        assert cliente_web.get(ruta).status_code == 200, ruta


def test_reparacion_corrige_lo_que_la_170_dejo_mal(app, cliente_web, s):
    """La 1.7.0 dejaba solo el último registro del empleado y repartía la solidaridad entre todos."""
    from app import contab, nomina
    _pila(cliente_web, s, cotizantes=[(*UNO, 1_600_000, "230201", {"dias": 24}), (*UNO, 400_000, "230201", {"dias": 6}),
                                      (*DOS, 9_000_000, "230201", {"fsp": 90_000})])
    _como_170(s)
    p = _planilla(s)
    filas = p.cotizantes
    salud = nomina._repartir(p.suma("trabajador", "salud"), [D(c["salud"]) for c in filas])
    pension = nomina._repartir(p.suma("trabajador", "pension"), [D(c["pension"]) for c in filas])
    n = _nominas(s)
    for c, s_, p_ in zip(filas, salud, pension):
        x = n[c["documento"]]
        x.salario, x.dias, x.salud, x.pension = D(c["ibc"]), c["dias"], s_, p_
        s.flush()
        contab.contabilizar_nomina(s, x)
    s.commit()
    nomina.reparar_planillas_170(s)
    n = _nominas(s)
    assert (n[UNO[0]].salario, n[UNO[0]].dias, n[UNO[0]].pension) == (D("2000000"), 30, D("80000"))
    assert n[DOS[0]].pension == D("450000") and _por_tercero(s) == {}


def test_plan_de_cuentas_renombra_solo_lo_que_no_cambio_el_usuario(app, s):
    from app.models import Cuenta
    from app.seed import sembrar
    s.get(Cuenta, "237005").nombre = "Aportes a EPS (descontados al trabajador)"
    s.get(Cuenta, "238030").nombre = "Mi fondo"
    s.commit()
    sembrar(s())
    assert s.get(Cuenta, "237005").nombre == "Aportes a EPS por pagar" and s.get(Cuenta, "238030").nombre == "Mi fondo"
    assert all(s.get(Cuenta, c).movimiento for c in ("236505", "237006", "237010"))


def test_la_pila_de_2027_avisa_aunque_la_nomina_este_pagada(cliente_web, s):
    from app.models import Banco, Empleado, Tercero
    e = Empleado(tercero=Tercero(nit=DOS[0], nombre=DOS[1], es_empleado=True), salario=D(8_000_000))
    s.add(e)
    s.commit()
    cliente_web.post("/nomina/nuevo", data={"periodo": "2027-01"})
    cliente_web.post("/nomina/2027-01", data={"accion": "pagar_todos", "fecha": "2027-01-30",
                                              "banco_id": s.query(Banco).first().id})
    assert _nominas(s, "2027-01")[DOS[0]].pago_fecha
    aviso = "la salud de la PILA suma lo del trabajador y lo del empleador"
    html = _pila(cliente_web, s, periodo_salud="2027-02", periodo_pension="2027-01", fecha_pago="12/02/2027",
                 cotizantes=[(*DOS, 8_000_000, "230201", {"salud": 772_600})])
    assert aviso[3:] in html
    assert aviso[3:] in cliente_web.get("/nomina/2027-01").data.decode()


def test_la_pila_de_2027_avisa_a_quien_devenga_mas_de_tres_minimos(cliente_web, s):
    html = _pila(cliente_web, s, periodo_pension="2027-01", cotizantes=[(*UNO, 1_927_746, "230201"), (*DOS, 7_000_000, "230201")])
    assert html.count("devenga más de tres salarios mínimos") == 1
