"""Aportes de quien devenga más de tres salarios mínimos desde 2027 (Ley 2646 de 2026, arts. 23 y 25)."""
from decimal import ROUND_CEILING
from decimal import Decimal as D

import pytest
from pila_sintetica import pdf_pila
from test_auditoria_170_nomina import DOS, PASIVOS, UNO, _con_novedades, _nominas, _pila, _por_tercero

from app import pila
from app.models import Banco, Empleado, PlanillaPila, Tercero

MINIMO = 1_927_746


def _ley(ibc, dias=30, minimo=MINIMO, parte=None):
    """(trabajador, total) que da la ley, calculado aparte del programa."""
    parte = D(dias) / 30 if parte is None else D(parte)
    veces = D(ibc) / parte / minimo
    tarifa = next(t for hasta, t in ((3, "4"), (4, "4.5"), (10, "5.5"), (20, "6"), (25.001, "6.5")) if veces <= D(hasta))
    techo = lambda v: int((D(v) / 100).to_integral_value(ROUND_CEILING)) * 100  # noqa: E731
    trabajador = techo(D(ibc) * D(tarifa) / 100)
    return trabajador, trabajador + techo(max(D(ibc) - 3 * minimo * parte, 0) * 15 / 100)


def _leida(*cotizantes, pension="2027-01", salud="2027-02", **kw):
    return pila.leer_pila(pdf_pila(periodo_pension=pension, periodo_salud=salud, fecha_pago="12/02/2027",
                                   cotizantes=list(cotizantes), **kw)[0])


def _de_salud(p):
    """Los avisos, sin los de SENA e ICBF, que tienen su propia prueba."""
    return [a for a in p.avisos_salud if not a.startswith(("SENA", "ICBF"))]


@pytest.mark.parametrize("ibc,trabajador", [
    (MINIMO, 77_200), (3 * MINIMO, 231_400), (6_168_787, 277_600), (4 * MINIMO, 347_000), (7_710_990, 347_000), (8_000_000, 440_000),
    (10_843_600, 596_400), (19_300_000, 1_158_000), (40_000_000, 2_600_000), (25 * MINIMO, 3_132_600)])
def test_reparte_la_salud_segun_la_ley(ibc, trabajador):
    total = _ley(ibc)[1] if ibc != 7_710_990 else 347_000 + 289_200  # seis pesos por encima de cuatro mínimos: el redondeo
    p = _leida((*UNO, ibc, "230201", {"salud": total}))
    assert p.cotizantes[0].salud_trabajador == trabajador and not _de_salud(p) and p.detalle_cuadra
    sub = p.por_subsistema()["salud"]
    assert (sub["trabajador"], sub["empleador"]) == (trabajador, total - trabajador)
    assert p.con_tarifas_2027 == (ibc > 3 * MINIMO) and p.exonerado == (ibc <= 3 * MINIMO)


def test_empleador_sin_exoneracion_desde_2027():
    p = _leida((*UNO, 8_000_000, "230201", {"salud": 1_120_000, "exonerado": "N"}))  # 5,5 % y 8,5 %
    assert p.cotizantes[0].salud_trabajador == 440_000 and not _de_salud(p)


def test_mes_incompleto_por_dias_o_por_el_mes():
    trabajador, total = _ley(4_000_000, 15)
    p = _leida((*UNO, 4_000_000, "230201", {"salud": total, "dias": 15}))
    assert p.cotizantes[0].salud_trabajador == trabajador == 220_000 and not _de_salud(p)
    # El operador puede mirar los tres mínimos contra lo devengado en el mes: 4.000.000 no los pasan
    p = _leida((*UNO, 4_000_000, "230201", {"salud": 160_000, "dias": 15}))
    assert p.cotizantes[0].salud_trabajador == 160_000 and not _de_salud(p)


def test_varios_registros_del_mismo_trabajador():
    """Quince días de vacaciones en registro aparte: la tarifa sale del IBC de todo el mes."""
    total = _ley(8_000_000)[1]
    p = _leida((*UNO, 3_000_000, "230201", {"salud": 300_000, "dias": 15}),
               (*UNO, 5_000_000, "230201", {"salud": total - 300_000, "dias": 15}))
    assert [c.salud_trabajador for c in p.cotizantes] == [165_000, 275_000] and not _de_salud(p)


def test_lo_que_no_coincide_con_la_ley_se_avisa():
    p = _leida((*UNO, 8_000_000, "230201", {"salud": 320_000}))  # el operador siguió con el 4 %
    assert p.cotizantes[0].salud_trabajador == 320_000
    assert len(p.avisos_salud) == 1 and "liquidó $ 320.000 de salud" in p.avisos_salud[0] and "$ 772.600" in p.avisos_salud[0]
    p = _leida((*UNO, 8_000_000, "230201", {"salud": 1_000_000}))  # el 12,5 % de antes
    assert p.cotizantes[0].salud_trabajador == 440_000 and len(p.avisos_salud) == 1


def test_la_planilla_de_diciembre_sigue_lo_que_se_pago():
    """Pensión de diciembre de 2026 y salud de enero de 2027: la ley no dice cuál manda, así que se mira lo liquidado."""
    dic = dict(pension="2026-12", salud="2027-01")
    p = _leida((*UNO, 8_000_000, "230201", {"salud": 320_000}), **dic)
    assert p.cotizantes[0].salud_trabajador == 320_000 and not _de_salud(p) and p.exonerado
    for minimo in (1_750_905, MINIMO):
        trabajador, total = _ley(8_000_000, minimo=minimo)
        p = _leida((*UNO, 8_000_000, "230201", {"salud": total}), **dic)
        assert p.cotizantes[0].salud_trabajador == trabajador == 440_000 and not _de_salud(p)
    # Noviembre de 2026 no cambia, aunque la cifra se parezca a la de la regla nueva
    p = _leida((*UNO, 8_000_000, "230201", {"salud": 772_600}), pension="2026-11", salud="2026-12")
    assert not p.con_tarifas_2027 and not _de_salud(p)


def test_licencia_no_remunerada_de_2027(monkeypatch):
    _con_novedades(monkeypatch, [["SLN"], []])
    trabajador, total = _ley(4_000_000, 15)
    p = _leida((*UNO, 4_000_000, "230201", {"salud": 166_300, "dias": 15, "pension": 480_000}),
               (*UNO, 4_000_000, "230201", {"salud": total, "dias": 15}))
    assert p.cotizantes[0].novedades == ["SLN"]
    assert [c.salud_trabajador for c in p.cotizantes] == [0, trabajador] and not _de_salud(p)


def test_correcciones_de_2027():
    antes, despues = _ley(6_000_000), _ley(8_000_000)
    p = _leida((*UNO, 6_000_000, "230201", {"salud": antes[1], "marcas": ("A",)}),
               (*UNO, 8_000_000, "230201", {"salud": despues[1], "marcas": ("C",)}), tipo="N")
    assert [c.salud_trabajador for c in p.cotizantes] == [antes[0], despues[0]] == [270_000, 440_000] and not _de_salud(p)
    assert p.por_subsistema()["salud"]["trabajador"] == 170_000
    # Sin el registro anterior: solo la diferencia, un millón que ya pasaba de tres mínimos (5,5 % y 15 %)
    p = _leida((*UNO, 9_000_000, "230201", {"salud": 205_000, "pension": 160_000}), tipo="N")
    assert p.cotizantes[0].salud_trabajador == 55_000 and not _de_salud(p)
    # Y una diferencia que cruza los tres mínimos no se puede separar con certeza
    p = _leida((*UNO, 8_000_000, "230201", {"salud": 600_000, "pension": 480_000}), tipo="N")
    assert p.cotizantes[0].salud_trabajador == 165_000 and "no se pudo separar" in p.avisos_salud[0]


def test_nomina_pagada_antes_de_la_pila_no_cambia(cliente_web, s):
    """El descuento estimado es el mismo que reparte la PILA: al registrarla no queda nada por pagar ni en las cuentas."""
    for (doc, nombre), salario in ((UNO, MINIMO), (DOS, 8_000_000)):
        s.add(Empleado(tercero=Tercero(nit=doc, nombre=nombre, es_empleado=True), salario=D(salario)))
    s.commit()
    cliente_web.post("/nomina/nuevo", data={"periodo": "2027-01"})
    cliente_web.post("/nomina/2027-01", data={"accion": "pagar_todos", "fecha": "2027-01-30",
                                              "banco_id": s.query(Banco).first().id})
    antes = {k: (n.salud, n.pension, n.neto, n.pago_valor) for k, n in _nominas(s, "2027-01").items()}
    assert antes[DOS[0]][0] == 440_000 and antes[DOS[0]][2] == antes[DOS[0]][3]
    exceso = 8_000_000 - 3 * MINIMO
    html = _pila(cliente_web, s, periodo_salud="2027-02", periodo_pension="2027-01", fecha_pago="12/02/2027", parafiscales=True,
                 cotizantes=[(*UNO, MINIMO, "230201", {"sena": 0, "icbf": 0}),
                             (*DOS, 8_000_000, "230201", {"salud": 772_600, "fsp": 80_000, "sena": -(-exceso * 3 // 10000) * 100,
                                                          "icbf": -(-exceso * 5 // 10000) * 100})])
    assert "1 planilla(s) registrada(s)" in html and "revise la planilla" not in html
    assert {k: (n.salud, n.pension, n.neto, n.pago_valor) for k, n in _nominas(s, "2027-01").items()} == antes
    gastos = {l.subsistema: l.empleador for l in s.query(PlanillaPila).one().lineas}
    assert gastos["salud"] == 332_600 and gastos["sena"] == 66_600 and gastos["icbf"] == 110_900
    assert not _por_tercero(s, PASIVOS)
    assert "por pagar</div>" not in cliente_web.get("/nomina/2027-01").data.decode()


def test_se_usa_el_salario_minimo_guardado(cliente_web, s):
    """Si el usuario guardó otro salario mínimo, el reparto sale con ese y no con el que trae el programa."""
    from app import contab
    contab.set_config(s, "smmlv_2027", "2000000")
    s.commit()
    trabajador, total = _ley(7_900_000, minimo=2_000_000)
    assert trabajador == 355_500  # 3,95 mínimos: 4,5 %, y con el del programa serían 4,1 y 5,5 %
    html = _pila(cliente_web, s, periodo_salud="2027-02", periodo_pension="2027-01", fecha_pago="12/02/2027",
                 cotizantes=[(*DOS, 7_900_000, "230201", {"salud": total})])
    assert _nominas(s, "2027-01")[DOS[0]].salud == trabajador and "revise la planilla" not in html


def test_la_pantalla_dice_como_se_repartio(cliente_web, s):
    from test_auditoria_170_nomina import _leer
    def leer(numero, salud):
        return _leer(cliente_web, [pdf_pila(numero=numero, periodo_salud="2027-02", periodo_pension="2027-01",
                                            cotizantes=[(*DOS, 8_000_000, "230201", {"salud": salud})])[0]])[0]
    assert "1 de más de tres salarios mínimos, con las tarifas que rigen desde 2027" in leer("22223333", 772_600)
    assert "revise la planilla con el operador" in leer("22223334", 320_000)


def test_junto_a_la_frontera_manda_la_ley(s):
    """Salarios redondeados al centenar que pasan de 3, 4 y 10 mínimos por unos pesos: la ley no da margen."""
    from app import nomina
    for salario, salud in ((5_783_300, 260_300), (7_711_000, 424_200), (19_277_500, 1_156_700)):
        assert nomina.descuentos_estimados(s, Empleado(salario=D(salario)), D(salario), "2027-01", 30)[0] == salud
        total = _ley(salario)[1]
        p = _leida((*UNO, salario, "230201", {"salud": total}))
        assert p.cotizantes[0].salud_trabajador == salud and not _de_salud(p), salario


def test_sena_e_icbf_se_comparan_con_la_ley():
    salud = {"salud": 772_600}
    assert len(_leida((*UNO, 8_000_000, "230201", salud)).avisos_salud) == 2  # no los trae
    exceso = 8_000_000 - 3 * MINIMO
    bien = {"sena": -(-exceso * 3 // 10000) * 100, "icbf": -(-exceso * 5 // 10000) * 100}
    assert not _leida((*UNO, 8_000_000, "230201", {**salud, **bien}), parafiscales=True).avisos_salud
    avisos = _leida((*UNO, 8_000_000, "230201", {**salud, "sena": 160_000, "icbf": 240_000}), parafiscales=True).avisos_salud
    assert "SENA: la planilla liquidó $ 160.000" in avisos[0] and "$ 66.600" in avisos[0] and "$ 110.900" in avisos[1]


def test_exonerado_liquidado_con_la_tarifa_plena():
    p = _leida((*UNO, 20_000_000, "230201", {"salud": 2_900_000}))  # 6 % y 8,5 %, marcado como exonerado
    assert p.cotizantes[0].salud_trabajador == 1_200_000 and "8,5 %" in p.avisos_salud[0]


def test_diciembre_junto_a_la_coincidencia_con_el_doce_y_medio():
    """5,625 mínimos: 5,5 % más 15 % del exceso da 12,5 %. Un exonerado nunca pagó ese total con la regla anterior."""
    ibc = 9_848_840
    trabajador, total = _ley(ibc, minimo=1_750_905)
    p = _leida((*UNO, ibc, "230201", {"salud": total}), pension="2026-12", salud="2027-01")
    assert abs(total - ibc * 0.125) < 200 and p.cotizantes[0].salud_trabajador == trabajador


def test_licencia_de_diciembre_sigue_la_regla_del_resto(monkeypatch):
    _con_novedades(monkeypatch, [["SLN"], []])
    trabajador, total = _ley(4_000_000, 15)
    p = _leida((*UNO, 4_000_000, "230201", {"salud": 166_300, "dias": 15, "pension": 480_000}),
               (*UNO, 4_000_000, "230201", {"salud": total, "dias": 15}), pension="2026-12", salud="2027-01")
    assert [c.salud_trabajador for c in p.cotizantes] == [0, trabajador]


def test_el_registro_que_se_corrige_no_se_avisa():
    p = _leida((*UNO, 8_000_000, "230201", {"salud": 320_000, "marcas": ("A",)}),
               (*UNO, 8_000_000, "230201", {"salud": 772_600, "marcas": ("C",)}), tipo="N")
    assert p.por_subsistema()["salud"] == {**p.por_subsistema()["salud"], "trabajador": 120_000, "empleador": 332_600}
    assert not p.avisos_salud


def test_detalle_que_no_cuadra_no_carga_todo_al_trabajador():
    """Nueve de dos millones y uno de ocho: la tasa media baja del 6 %, y aun así el empleador paga 15 % del exceso."""
    cotizantes = [(str(10_000_010 + i), f"EMPLEADO {i} FICTICIO", 2_000_000, "230201", {"salud": 80_000}) for i in range(9)]
    p = _leida(*cotizantes, (*UNO, 8_000_000, "230201", {"salud": 772_600}))
    p.cotizantes[0].salud += 100
    pila.repartir(p)
    sub = p.por_subsistema()["salud"]
    assert not p.detalle_cuadra and not p.exonerado
    assert abs(sub["trabajador"] - 1_160_000) < 200 and sub["trabajador"] + sub["empleador"] == 1_492_600


ENERO = dict(periodo_salud="2027-02", periodo_pension="2027-01", fecha_pago="12/02/2027")


@pytest.mark.parametrize("tipo", ["E", "N"])
def test_los_tramos_son_del_mes_y_no_de_la_planilla(cliente_web, s, tipo):
    """Una segunda planilla o una corrección con solo la diferencia: 5 y 3 millones pagan lo de 8."""
    _pila(cliente_web, s, cotizantes=[(*DOS, 5_000_000, "230201", {"salud": 200_000, "dias": 15 if tipo == "E" else 30})], **ENERO)
    html = _pila(cliente_web, s, numero="22223335", tipo=tipo, **ENERO,
                 cotizantes=[(*DOS, 3_000_000, "230201", {"salud": 572_600, "pension": 480_000, "dias": 15 if tipo == "E" else 30})])
    n = _nominas(s, "2027-01")[DOS[0]]
    assert (n.salud, n.salario) == (440_000, 8_000_000) and "de salud" not in html


def test_correccion_de_una_planilla_liquidada_al_cuatro(cliente_web, s):
    html = _pila(cliente_web, s, cotizantes=[(*DOS, 6_000_000, "230201", {"salud": 240_000})], **ENERO)
    assert "la planilla liquidó $ 240.000 de salud" in html
    total = _ley(6_000_000)[1]
    _pila(cliente_web, s, numero="22223335", tipo="N", **ENERO,
          cotizantes=[(*DOS, 6_000_000, "230201", {"salud": total - 240_000, "pension": 0})])
    n = _nominas(s, "2027-01")[DOS[0]]
    assert (n.salud, n.salario) == (270_000, 6_000_000)


@pytest.mark.parametrize("ibc", [9_000_000, 1_000_000])
def test_correccion_de_un_pensionado(cliente_web, s, ibc):
    """No cotiza a pensión: la corrección puede traer el IBC completo o solo la diferencia."""
    _pila(cliente_web, s, cotizantes=[(*DOS, 8_000_000, "230201", {"salud": 772_600, "pension": 0})], **ENERO)
    _pila(cliente_web, s, numero="22223335", tipo="N", **ENERO, cotizantes=[(*DOS, ibc, "230201", {"salud": 205_000, "pension": 0})])
    n = _nominas(s, "2027-01")[DOS[0]]
    assert (n.salud, n.salario) == (495_000, 9_000_000)


def test_sin_el_salario_minimo_del_anio_no_se_registra(cliente_web, s):
    enero = dict(periodo_salud="2028-02", periodo_pension="2028-01", fecha_pago="11/02/2028")
    html = _pila(cliente_web, s, cotizantes=[(*DOS, 8_000_000, "230201", {"salud": 637_500})], **enero)
    assert "Falta el salario mínimo de 2028" in html and not s.query(PlanillaPila).count()
    from app import contab
    contab.set_config(s, "smmlv_2028", "2050000")
    s.commit()
    _pila(cliente_web, s, cotizantes=[(*DOS, 8_000_000, "230201", {"salud": 637_500})], **enero)
    assert _nominas(s, "2028-01")[DOS[0]].salud == 360_000


@pytest.mark.parametrize("pension,salud", [("2026-12", "2027-01"), ("2027-01", "2027-02")])
def test_correccion_que_no_cambia_la_salud(cliente_web, s, pension, salud):
    """Una corrección de riesgos o de caja repite el IBC: el salario del mes no se suma otra vez."""
    mes = dict(periodo_salud=salud, periodo_pension=pension, fecha_pago="12/02/2027")
    for doc, ibc in ((UNO, 4_000_000), (DOS, 8_000_000)):
        _pila(cliente_web, s, numero=f"3333{doc[0][-4:]}", **mes,
              cotizantes=[(*doc, ibc, "230201", {"salud": 160_000 if ibc == 4_000_000 else 772_600})])
        html = _pila(cliente_web, s, numero=f"4444{doc[0][-4:]}", tipo="N", **mes,
                     cotizantes=[(*doc, ibc, "230201", {"salud": 0, "pension": 0})])
        assert _nominas(s, pension)[doc[0]].salario == ibc and "de salud" not in html


@pytest.mark.parametrize("exonerado,antes,extra", [("S", 160_000, 40_000), ("N", 500_000, 125_000)])
def test_correccion_de_un_pensionado_de_menos_de_tres_minimos(cliente_web, s, exonerado, antes, extra):
    fila = {"pension": 0, "exonerado": exonerado}
    _pila(cliente_web, s, cotizantes=[(*DOS, 4_000_000, "230201", {**fila, "salud": antes})], **ENERO)
    html = _pila(cliente_web, s, numero="22223335", tipo="N", **ENERO,
                 cotizantes=[(*DOS, 5_000_000, "230201", {**fila, "salud": extra})])
    n = _nominas(s, "2027-01")[DOS[0]]
    assert (n.salario, n.salud) == (5_000_000, 200_000) and "devenga más de tres" not in html


def _juntas(*pdfs):
    return [pdf_pila(**{**ENERO, **kw})[0] for kw in pdfs]


def test_juntas_se_registran_en_el_orden_que_muestra_la_pantalla(cliente_web, s):
    """El número de la corrección va antes como texto: igual se registra después de la ordinaria."""
    from test_auditoria_170_nomina import _leer, _registrar
    html, *leidas = _leer(cliente_web, _juntas(
        dict(numero="100001111", tipo="N", cotizantes=[(*DOS, 8_000_000, "230201", {"salud": 572_600, "pension": 480_000})]),
        dict(numero="99990000", cotizantes=[(*DOS, 5_000_000, "230201", {"salud": 200_000})])))
    assert html.index("99990000") < html.index("100001111") and "no se pudo separar" not in html
    html = _registrar(cliente_web, s, *leidas)
    assert _nominas(s, "2027-01")[DOS[0]].salud == 440_000 and "no se pudo separar" not in html


def test_la_ya_registrada_no_cuenta_dos_veces_en_la_pantalla(cliente_web, s):
    from test_auditoria_170_nomina import _leer
    ordinaria = dict(numero="11112222", cotizantes=[(*DOS, 5_000_000, "230201", {"salud": 200_000})])
    _pila(cliente_web, s, **ENERO, **ordinaria)
    html = _leer(cliente_web, _juntas(ordinaria, dict(
        numero="11112229", tipo="N", cotizantes=[(*DOS, 3_000_000, "230201", {"salud": 572_600, "pension": 480_000})])))[0]
    assert "revise la planilla con el operador" not in html


def test_segunda_planilla_registrada_primero_avisa_y_se_arregla(cliente_web, s):
    una = dict(numero="11112221", cotizantes=[(*DOS, 5_000_000, "230201", {"salud": 200_000, "dias": 15})])
    otra = dict(numero="11112222", cotizantes=[(*DOS, 3_000_000, "230201", {"salud": 572_600, "dias": 15})])
    _pila(cliente_web, s, **ENERO, **otra)
    html = _pila(cliente_web, s, **ENERO, **una)
    assert "le corresponden $ 440.000" in html
    pid = s.query(PlanillaPila).filter_by(numero="11112222").one().id
    cliente_web.post(f"/pila/{pid}/eliminar", follow_redirects=True)
    s.expire_all()
    html = _pila(cliente_web, s, **ENERO, **otra)
    assert _nominas(s, "2027-01")[DOS[0]].salud == 440_000 and "le corresponden" not in html


def test_la_de_diciembre_pide_el_minimo_del_mes_de_salud(cliente_web, s):
    from app import contab
    dic = dict(periodo_salud="2028-01", periodo_pension="2027-12", fecha_pago="12/01/2028")
    fila = [(*DOS, 8_000_000, "230201", {"salud": 637_500})]  # liquidada con el mínimo de 2028
    html = _pila(cliente_web, s, cotizantes=fila, **dic)
    assert "Falta el salario mínimo de 2028" in html and not s.query(PlanillaPila).count()
    contab.set_config(s, "smmlv_2028", "2050000")
    s.commit()
    _pila(cliente_web, s, cotizantes=fila, **dic)
    assert _nominas(s, "2027-12")[DOS[0]].salud == 360_000


def test_correccion_de_unos_pesos_registrada_antes_que_la_ordinaria(cliente_web, s):
    """Quien gana el mínimo no pasa a la regla de más de tres porque la diferencia sea muy pequeña."""
    p = _leida((*DOS, MINIMO, "230201", {"salud": 100, "pension": 200}), tipo="N")
    assert p.cotizantes[0].salud_trabajador == 100 and not p.con_tarifas_2027 and not p.avisos_salud


def test_dos_ordinarias_con_distinta_cantidad_de_digitos(cliente_web, s):
    from test_auditoria_170_nomina import _leer, _registrar
    html, *leidas = _leer(cliente_web, _juntas(
        dict(numero="100001111", cotizantes=[(*DOS, 3_000_000, "230201", {"salud": 572_600, "dias": 15})]),
        dict(numero="99990000", cotizantes=[(*DOS, 5_000_000, "230201", {"salud": 200_000, "dias": 15})])))
    assert html.index("99990000") < html.index("100001111")
    assert "por el orden" not in _registrar(cliente_web, s, *leidas) and _nominas(s, "2027-01")[DOS[0]].salud == 440_000
