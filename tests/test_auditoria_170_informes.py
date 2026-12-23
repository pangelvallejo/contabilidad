"""Auditoría de la 1.7.0, informes: tablero, flujo de caja, exógena, presupuesto, conciliación, 2593 estimado, búsqueda,
historial y paquete para el contador, con nómina y PILA. Cifras, nombres y documentos ficticios.

Las pruebas leen saldos contables y totales del año, sin fijar en qué fecha se causa el aporte del empleador."""
import io
from datetime import date
from decimal import Decimal as D

import pytest
from openpyxl import load_workbook

from app import contab, exogena, impuestos, informes, pila, planeacion, reportes
from app.models import (Banco, Bitacora, CategoriaGasto, CertificacionParticipacion, ContratoParticipacion, Cuenta,
                        DocumentoVenta, Empleado, Gasto, LineaPila, MovimientoBanco, NominaEmpleado, OtroIngreso,
                        PagoImpuesto, PagoParticipacion, PlanillaPila, Presupuesto, Tercero)
from pila_sintetica import pdf_pila
from test_pila import _leer, _registrar, _saldo

INICIO, FIN = date(2026, 1, 1), date(2026, 12, 31)
UNO = [("10000001", "EMPLEADO UNO FICTICIO", 1_500_000, "230201")]


def _pila(cliente_web, s, trabajado="2026-03", numero="11112222", pago=None, **kw):
    anio, mes = int(trabajado[:4]), int(trabajado[5:])
    sig = f"{anio + mes // 12}-{mes % 12 + 1:02d}"
    html, filas, fechas = _leer(cliente_web, [pdf_pila(numero=numero, periodo_salud=sig, periodo_pension=trabajado,
                                                       fecha_pago=pago or f"15/{sig[5:]}/{sig[:4]}", **kw)[0]])
    res = _registrar(cliente_web, s, filas, fechas)
    p = s.query(PlanillaPila).filter_by(numero=numero).one_or_none()
    assert p is not None, res
    return p


def _pagar(cliente_web, s, periodo, fecha):
    cliente_web.post(f"/nomina/{periodo}", data={"accion": "pagar_todos", "fecha": fecha,
                                                 "banco_id": s.query(Banco).order_by(Banco.id).first().id})
    assert all(n.pago_fecha for n in s.query(NominaEmpleado).filter_by(periodo=periodo))


def _gasto(s, cuenta, total, fecha, forma="contado", proveedor=None):
    cat = s.query(CategoriaGasto).filter_by(cuenta=cuenta).first()
    g = Gasto(tipo_soporte="FE", numero=f"G-{fecha}", fecha=fecha, categoria=cat, subtotal=total, iva=0, total=total,
              iva_descontable=False, forma_pago=forma, proveedor=proveedor,
              cuenta_pago=s.query(Banco).first().cuenta if forma == "contado" else None)
    s.add(g)
    s.flush()
    contab.contabilizar_gasto(s, g)
    s.commit()
    return g


def _venta(s, total, iva, fecha, numero="FV-1"):
    c = s.query(Tercero).filter_by(nit="900100200").first() or Tercero(nit="900100200", dv="1", tipo_doc="31",
                                                                       nombre="Cliente Ficticio", es_cliente=True)
    s.add(c)
    s.flush()
    d = DocumentoVenta(tipo="FV", numero=numero, fecha=fecha, cliente_id=c.id, subtotal=total - iva, iva=iva, total=total)
    s.add(d)
    s.flush()
    s.refresh(d)
    contab.contabilizar_venta(s, d)
    s.commit()
    return d


def _manual(s, fecha, lineas, desc="Asiento de prueba"):
    a = contab.guardar_asiento(s, origen=None, tipo="AJ", fecha=fecha, descripcion=desc, tercero_id=None, lineas=lineas)
    s.commit()
    return a


def _gastos_er(s, desde, hasta):
    er = reportes.estado_resultados(s, desde, hasta)
    return er["gastos_admin"] + er["gastos_ventas"] + er["gastos_no_op"]


def _fijar_hoy(monkeypatch, modulo, hoy):
    class Fecha(date):
        @classmethod
        def today(cls):
            return cls(hoy.year, hoy.month, hoy.day)
    monkeypatch.setattr(modulo, "date", Fecha)


# ------------------------------------------------------------------ 50, 67, 80: tablero y gastos por categoría

def test_gastos_por_categoria_incluyen_personal_y_cuadran_con_el_er(cliente_web, s):
    _pila(cliente_web, s, mora=True)
    _gasto(s, "513505", D("300000"), date(2026, 5, 12))
    _manual(s, date(2026, 5, 31), [("516015", D("40000"), 0, None, ""), ("159215", 0, D("40000"), None, "")])
    filas = dict(reportes.gastos_por_categoria(s, INICIO, FIN))
    assert filas["Aseo y vigilancia"] == D("300000")
    assert filas["Personal y seguridad social"] == _saldo(s, "5105")
    assert filas["Otros gastos contables"] == D("40500")  # depreciación e intereses de mora de la PILA
    assert sum(filas.values()) == _gastos_er(s, INICIO, FIN)
    for mes in range(1, 13):
        fin = planeacion._fin_mes(date(2026, mes, 1))
        assert sum((v for _, v in reportes.gastos_por_categoria(s, date(2026, mes, 1), fin)), D(0)) == \
            _gastos_er(s, date(2026, mes, 1), fin)


def test_gasto_con_categoria_de_personal_no_se_cuenta_dos_veces(s):
    s.add(CategoriaGasto(nombre="Dotación", cuenta="510595", concepto_exogena="5016"))
    s.commit()
    _gasto(s, "510595", D("200000"), date(2026, 5, 12))
    assert reportes.gastos_por_categoria(s, INICIO, FIN) == [("Dotación", D("200000"))]


def test_tablero_muestra_los_gastos_del_estado_de_resultados(cliente_web, s, monkeypatch):
    from app.formato import pesos
    from app.routes import inicio
    _pila(cliente_web, s, "2026-10", pago="13/11/2026")
    for i, cuenta in enumerate(("513505", "513530", "513525", "513535", "513520", "511030", "511025", "511095", "519530")):
        _gasto(s, cuenta, D(1000 * (i + 1)), date(2026, 11, 2 + i))
    _fijar_hoy(monkeypatch, inicio, date(2026, 11, 30))
    html = cliente_web.get("/").get_data(as_text=True)
    mes, anio = _gastos_er(s, date(2026, 11, 1), date(2026, 11, 30)), _gastos_er(s, INICIO, date(2026, 11, 30))
    assert mes > 0 and anio > D("3000000")
    assert f'<div class="etq">Gastos del mes</div><div class="val">{pesos(mes)}</div>' in html.replace("\n", "")
    assert f"Año {pesos(anio)}" in html
    assert "Personal y seguridad social" in html and "Otras categorías" in html


def test_gastos_por_categoria_mes_a_mes_incluye_personal(cliente_web, s):
    _pila(cliente_web, s, mora=True)
    _gasto(s, "513505", D("300000"), date(2026, 5, 12))
    filas, totales, total = informes.gastos_por_categoria_mensual(s, 2026)
    assert total == _gastos_er(s, INICIO, FIN)
    assert totales == [g for _, _, g in reportes.serie_mensual(s, 2026)]
    assert "Personal y seguridad social" in [f[0] for f in filas]
    assert "Personal y seguridad social" in cliente_web.get("/informes/gastos-categoria?anio=2026").get_data(as_text=True)


# ------------------------------------------------------------------ 49: miles redondeados hacia arriba en el medio

def test_miles_redondea_los_medios_hacia_arriba(app):
    m = app.jinja_env.get_template("informes/_miles.html").module.miles
    assert [m(D(v)).split(">")[1].split("<")[0] for v in (500, 1500, 2500, 3500, -2500)] == ["1", "2", "3", "4", "(3)"]


# ------------------------------------------------------------------ 59: recaudo del resumen mensual

def test_resumen_mensual_suma_los_pagos_del_socio_gestor(s):
    g = Tercero(nit="900300400", nombre="Gestor Ficticio", tipo_doc="31")
    s.add(g)
    s.flush()
    c = ContratoParticipacion(nombre="Contrato X", gestor_id=g.id)
    cert = CertificacionParticipacion(contrato=c, fecha=date(2026, 6, 30), valor=D("6000000"))
    cert.pagos.append(PagoParticipacion(fecha=date(2026, 7, 15), valor=D("6000000"), banco_id=s.query(Banco).first().id))
    s.add_all([c, cert])
    s.commit()
    assert informes.resumen_mensual(s, 2026, 7).recaudado == D("6000000")


# ------------------------------------------------------------------ 51, 68, 79: flujo de caja proyectado

def _tres_pilas(cliente_web, s):
    for i, (mes, pago) in enumerate((("2026-09", "15/10/2026"), ("2026-10", "13/11/2026"), ("2026-11", "15/12/2026"))):
        _pila(cliente_web, s, mes, numero=f"3333000{i}", pago=pago)
    for mes, fecha in (("2026-09", "2026-09-30"), ("2026-10", "2026-10-30")):
        _pagar(cliente_web, s, mes, fecha)


def test_flujo_de_caja_incluye_salarios_pendientes_y_nomina_y_pila_del_mes(cliente_web, s):
    _tres_pilas(cliente_web, s)
    neto = sum(n.neto for n in s.query(NominaEmpleado).filter_by(periodo="2026-11"))
    pila_mes = s.query(PlanillaPila).filter_by(periodo_pension="2026-11").one().total
    hoy = date(2026, 12, 23)
    assert -_saldo(s, "250505", hoy) == neto
    filas, _ = planeacion.flujo_de_caja(s, 6, hoy=hoy)
    # diciembre: lo que se debe de noviembre más los sueldos de diciembre (la PILA de noviembre ya se pagó)
    assert filas[0].personal == 2 * neto
    assert all(f.personal == neto + pila_mes for f in filas[1:])
    assert filas[1].salidas >= filas[1].personal
    html = cliente_web.get("/flujo-caja").get_data(as_text=True)
    assert "Nómina y PILA" in html


def test_flujo_de_caja_no_cuenta_dos_veces_el_mes_en_curso(cliente_web, s):
    _tres_pilas(cliente_web, s)
    _pagar(cliente_web, s, "2026-11", "2026-11-30")
    cliente_web.post("/nomina/nuevo", data={"periodo": "2026-12"})
    dic = s.query(NominaEmpleado).filter_by(periodo="2026-12").all()
    neto = sum(n.neto for n in dic)
    hoy = date(2026, 12, 23)
    assert planeacion.flujo_de_caja(s, 3, hoy=hoy)[0][0].personal == neto  # causada, sin pagar
    _pagar(cliente_web, s, "2026-12", "2026-12-23")
    filas, _ = planeacion.flujo_de_caja(s, 3, hoy=hoy)
    assert filas[0].personal == 0
    assert filas[1].personal > neto  # enero: su nómina y la PILA de diciembre


def test_flujo_de_caja_pila_por_pagar_y_prima_que_no_se_repite(cliente_web, s):
    p = _pila(cliente_web, s, "2026-10", numero="44440001", pago="13/11/2026")
    pila_mes = p.total
    n = s.query(NominaEmpleado).filter_by(periodo="2026-10").first()
    neto = sum(x.neto for x in s.query(NominaEmpleado).filter_by(periodo="2026-10"))
    cliente_web.post("/nomina/2026-10", data={"accion": "agregar", "nomina_id": n.id, "concepto": "prima",
                                              "valor": "1.500.000"})
    _pagar(cliente_web, s, "2026-10", "2026-10-30")
    # 5 de diciembre: la nómina de noviembre está causada y pagada, y su PILA todavía no se paga
    cliente_web.post("/nomina/nuevo", data={"periodo": "2026-11"})
    _pagar(cliente_web, s, "2026-11", "2026-11-30")
    filas, _ = planeacion.flujo_de_caja(s, 3, hoy=date(2026, 12, 5))
    assert filas[0].personal == neto + pila_mes  # PILA de noviembre y sueldos de diciembre
    assert filas[1].personal == neto + pila_mes  # sin la prima, que no es de todos los meses


def test_flujo_de_caja_descuidos_de_pila_atrasada_y_sin_empleados(cliente_web, s):
    assert [f.personal for f in planeacion.flujo_de_caja(s, 3, hoy=date(2026, 12, 5))[0]] == [0, 0, 0]
    _pila(cliente_web, s, "2026-08", numero="44440002")
    _pagar(cliente_web, s, "2026-08", "2026-08-31")
    antes = planeacion.flujo_de_caja(s, 3, hoy=date(2026, 12, 5))[0][0].personal
    # descuentos de septiembre que nadie ha girado: el pasivo que muestra el balance sale en el primer mes
    cliente_web.post("/nomina/nuevo", data={"periodo": "2026-09"})
    _pagar(cliente_web, s, "2026-09", "2026-09-30")
    debe = -(_saldo(s, "2370", date(2026, 12, 5)) + _saldo(s, "2380", date(2026, 12, 5)))
    assert debe > 0
    assert planeacion.flujo_de_caja(s, 3, hoy=date(2026, 12, 5))[0][0].personal == antes + debe
    for e in s.query(Empleado):
        e.activo = False
    s.commit()
    filas = planeacion.flujo_de_caja(s, 3, hoy=date(2026, 12, 5))[0]
    assert [f.personal for f in filas] == [debe, 0, 0]


# ------------------------------------------------------------------ 77: pagos laborales con asiento manual

def test_flujo_de_efectivo_clasifica_los_pagos_laborales_manuales(s):
    banco = s.query(Banco).first().cuenta
    for cuenta in ("250505", "237005", "238030", "510506"):
        _manual(s, date(2026, 4, 15), [(cuenta, D("700000"), 0, None, ""), (banco, 0, D("700000"), None, "")])
    fe = informes.flujo_de_efectivo(s, INICIO, FIN)
    filas = dict(f for sec in fe["secciones"] for f in sec["filas"])
    assert filas == {"Pagos a empleados, seguridad social y parafiscales": D("-2800000")}


# ------------------------------------------------------------------ 8, 69: SENA e ICBF en el 1001

def _hoja(hojas, prefijo):
    enc, filas = next(v for k, v in hojas.items() if k.startswith(prefijo))
    return [dict(zip(enc, f)) for f in filas]


def _con_parafiscales(s, p, sin_tercero=True):
    """Agrega a una planilla ya registrada las líneas de SENA e ICBF como las guardaba la 1.7.0 (sin tercero)."""
    for sub, valor in (("sena", D("400000")), ("icbf", D("600000"))):
        p.lineas.append(LineaPila(subsistema=sub, codigo=sub.upper(), nombre=sub.upper(), cotizacion=valor,
                                  empleador=valor, total=valor, afiliados=1))
        p.total += valor
    s.flush()
    contab.contabilizar_pila(s, p)
    s.commit()


def test_1001_incluye_sena_e_icbf_aunque_la_planilla_no_traiga_su_nit(cliente_web, s):
    p = _pila(cliente_web, s)
    _con_parafiscales(s, p)
    hojas, _ = exogena.generar(s, 2026)
    pagos = {f["Número identificación"]: f for f in _hoja(hojas, "1001") if f["Concepto"] == "5010"}
    assert pagos["899999034"]["Pago o abono en cuenta deducible"] == D("400000")
    assert pagos["899999239"]["Pago o abono en cuenta deducible"] == D("600000")
    assert (pagos["899999034"]["DV"], pagos["899999239"]["DV"]) == ("1", "2")
    assert len(pagos) == 3  # y la caja
    assert cliente_web.get("/impuestos/exogena?anio=2026").status_code == 200
    # generar el informe no crea terceros
    antes = s.query(Tercero).count()
    exogena.generar(s, 2026)
    s.commit()
    assert s.query(Tercero).count() == antes


def test_1001_avisa_de_las_lineas_de_pila_sin_tercero(cliente_web, s):
    p = _pila(cliente_web, s)
    p.lineas.append(LineaPila(subsistema="salud", codigo="EPS099", nombre="EPS sin NIT", empleador=D("80000"),
                              total=D("80000")))
    p.lineas.append(LineaPila(subsistema="esap", codigo="ESAP", nombre="ESAP", empleador=D("15000"), total=D("15000")))
    s.commit()
    _, avisos = exogena.generar(s, 2026)
    texto = next(t.nombre for t, _ in avisos if "PILA" in t.nombre and "sin" in t.nombre)
    assert "95.000" in texto and "1001" in texto


# ------------------------------------------------------------------ 13: aportes voluntarios fuera del 5012

def test_5012_no_incluye_los_aportes_voluntarios(cliente_web, s, monkeypatch):
    original = pila.tokens_pdf

    def con_voluntario(contenido):  # el afiliado aportó 500.000 voluntarios: columna 2 de la fila de la AFP
        pags = original(contenido)
        t = pags[0]
        i = t.index("230201")
        assert t[i + 4] == "0"
        t[i + 4], t[i + 11] = "500.000", pila_num(t[i + 11], 500_000)
        for q in pags:
            k = next((k for k, x in enumerate(q) if x == "E" and q[k + 1].startswith("$")), None)
            if k is not None:
                q[k + 1] = "$" + pila_num(q[k + 1][1:], 500_000)
        return pags

    def pila_num(v, mas):
        return f"{int(v.replace('.', '')) + mas:,}".replace(",", ".")
    monkeypatch.setattr(pila, "tokens_pdf", con_voluntario)
    _pila(cliente_web, s, cotizantes=[("10000001", "EMPLEADO UNO FICTICIO", 5_000_000, "230201")])
    hojas, avisos = exogena.generar(s, 2026)
    assert [f["Pago o abono en cuenta deducible"] for f in _hoja(hojas, "1001") if f["Concepto"] == "5012"] == [D("800000")]
    assert any("voluntarios" in t.nombre and "500.000" in t.nombre for t, _ in avisos)


def test_1001_toma_el_aporte_en_el_anio_en_que_se_causo(cliente_web, s):
    """Con la causación en el mes trabajado, la PILA de diciembre pagada en enero es abono en cuenta de diciembre:
    va en el mismo 1001 que su gasto y su pasivo (1009)."""
    p = _pila(cliente_web, s, "2026-12", pago="15/01/2027")
    causado = s.query(contab.Asiento).filter_by(origen=f"pilacausa:{p.id}").first()
    if causado is None:
        contab.guardar_asiento(s, origen=f"pilacausa:{p.id}", tipo="SS", fecha=date(2026, 12, 31), descripcion="Causación",
                               tercero_id=None, lineas=[("510570", D("360000"), 0, None, ""),
                                                        ("238030", 0, D("360000"), None, "")])
        s.commit()
    conceptos = {f["Concepto"] for f in _hoja(exogena.generar(s, 2026)[0], "1001")}
    assert {"5010", "5011", "5012"} <= conceptos
    assert not _hoja(exogena.generar(s, 2027)[0], "1001")


# ------------------------------------------------------------------ 26, 53, 70: pasivos laborales e impuestos en el 1009

def test_1009_trae_los_pasivos_laborales_a_nombre_de_quien_corresponde(cliente_web, s):
    p = _pila(cliente_web, s, "2026-12", pago="15/01/2027")
    filas = _hoja(exogena.generar(s, 2026)[0], "1009")
    saldo = "Saldo cuentas por pagar al 31-12"
    laboral = {f["Número identificación"]: f[saldo] for f in filas if f["Concepto"] == "2215"}
    assert laboral == {n.empleado.documento: n.neto for n in s.query(NominaEmpleado)}
    aportes = [f for f in filas if f["Concepto"] == "2214"]
    assert sum(f[saldo] for f in aportes) == -(_saldo(s, "2370") + _saldo(s, "2380"))
    nits = {f["Número identificación"] for f in aportes}
    assert {"800000001", "800000002", "800000003"} <= nits and not nits & {"10000001", "10000002"}
    afp = {f["Número identificación"]: f[saldo] for f in aportes}
    assert afp["800000003"] >= p.suma("trabajador", "salud") and afp["800000001"] == afp["800000002"]
    assert sum(f[saldo] for f in filas) == reportes.balance_general(s, FIN)["pasivo"]
    # pagada la PILA y los sueldos, al cierre siguiente no queda nada
    _pagar(cliente_web, s, "2026-12", "2026-12-30")
    assert not [f for f in _hoja(exogena.generar(s, 2027)[0], "1009")]


def test_1009_aportes_de_varios_meses_y_nomina_sin_pila(cliente_web, s):
    for i, mes in enumerate(("2026-08", "2026-09", "2026-10")):
        _pila(cliente_web, s, mes, numero=f"5555000{i}", cotizantes=UNO if i == 0 else None)
        _pagar(cliente_web, s, mes, f"{mes}-28")
    assert not _hoja(exogena.generar(s, 2026)[0], "1009")
    # noviembre sin PILA todavía: se reparte entre las administradoras de la última planilla
    cliente_web.post("/nomina/nuevo", data={"periodo": "2026-11"})
    _pagar(cliente_web, s, "2026-11", "2026-11-30")
    filas = _hoja(exogena.generar(s, 2026)[0], "1009")
    assert {f["Concepto"] for f in filas} == {"2214"}
    assert {f["Número identificación"] for f in filas} == {"800000001", "800000002", "800000003"}
    assert sum(f["Saldo cuentas por pagar al 31-12"] for f in filas) == -(_saldo(s, "2370") + _saldo(s, "2380"))


def test_1009_impuestos_por_pagar_a_nombre_de_la_dian_y_control_con_el_balance(cliente_web, s):
    _venta(s, D("59500000"), D("9500000"), date(2026, 12, 10))
    hojas, avisos = exogena.generar(s, 2026)
    f, = _hoja(hojas, "1009")
    assert (f["Concepto"], f["Número identificación"], f["DV"]) == ("2204", "800197268", "4")
    assert f["Saldo cuentas por pagar al 31-12"] == D("9500000")
    assert not any("pasivo del balance" in t.nombre for t, _ in avisos)
    _manual(s, date(2026, 12, 20), [("110505", D("250000"), 0, None, ""), ("238095", 0, D("250000"), None, "")])
    _, avisos = exogena.generar(s, 2026)
    texto = next(t.nombre for t, _ in avisos if "pasivo del balance" in t.nombre)
    assert "250.000" in texto
    assert cliente_web.get("/impuestos/exogena?anio=2026&xlsx=1").status_code == 200


def test_1009_no_reporta_el_iva_a_favor(s):
    _manual(s, date(2026, 12, 20), [("240810", D("250000"), 0, None, ""), ("110505", 0, D("250000"), None, "")])
    assert not _hoja(exogena.generar(s, 2026)[0], "1009")


# ------------------------------------------------------------------ 54, 72, 81: presupuesto de personal

def test_presupuesto_tiene_renglon_de_personal(cliente_web, s):
    _pila(cliente_web, s)
    html = cliente_web.get("/informes/presupuesto?anio=2026&editar=1").get_data(as_text=True)
    assert 'name="personal"' in html
    cliente_web.post("/informes/presupuesto", data={"anio": "2026", "ingresos": "100.000.000", "personal": "40.000.000"})
    assert s.query(Presupuesto).filter_by(anio=2026, clave="personal").one().valor == D("40000000")
    pr = informes.presupuesto_vs_real(s, 2026, FIN)
    f = next(f for f in pr["filas"] if f["clave"] == "personal")
    assert f["concepto"] == "Personal y seguridad social" and f["anual"] == D("40000000")
    assert f["real"] == _saldo(s, "5105")
    assert not [x for x in pr["filas"] if x["clave"] == "otros_contables"]
    assert pr["total_gastos_anual"] == D("40000000") and pr["utilidad_presupuestada"] == D("60000000")
    assert pr["total_gastos_real"] == _gastos_er(s, INICIO, FIN)
    assert cliente_web.get("/informes/presupuesto?anio=2026&xlsx=1").status_code == 200


# ------------------------------------------------------------------ 52: conciliación con saldos iniciales

def _linea(s, banco, fecha, valor, huella, origen=None, estado="conciliado"):
    s.add(MovimientoBanco(banco_id=banco.id, fecha=fecha, descripcion="LINEA", valor=valor, huella=huella,
                          estado=estado if origen else "pendiente", origen_tipo=origen and origen[0],
                          origen_id=origen and origen[1]))
    s.commit()


def _ingreso(s, banco, fecha, valor):
    oi = OtroIngreso(fecha=fecha, banco_id=banco.id, cuenta="421005", concepto="Rendimientos", valor=valor)
    s.add(oi)
    s.flush()
    contab.contabilizar_otro_ingreso(s, oi)
    s.commit()
    return oi


def test_conciliacion_cuadra_con_saldos_iniciales(cliente_web, s):
    b = s.query(Banco).first()
    _manual(s, date(2025, 12, 31), [(b.cuenta, D("10000000"), 0, None, ""), ("310505", 0, D("10000000"), None, "")],
            "Saldos iniciales")
    oi = _ingreso(s, b, date(2026, 1, 15), D("1000000"))
    _linea(s, b, date(2026, 1, 15), D("1000000"), "a", ("otroingreso", oi.id))
    inf = informes.informe_conciliacion(s, b, date(2026, 1, 31), D("11000000"))
    assert inf["extracto_esperado"] == D("11000000") and inf["diferencia"] == 0 and inf["en_libros"] == []
    assert inf["total_anteriores"] == D("10000000") and len(inf["anteriores"]) == 1
    url = f"/informes/conciliacion?banco={b.id}&corte=2026-01-31&saldo_extracto=11.000.000"
    html = cliente_web.get(url).get_data(as_text=True)
    assert "Conciliado" in html and "anterior al primer extracto" in html
    assert cliente_web.get(url + "&pdf=1").status_code == 200


def test_conciliacion_partida_en_transito_al_primer_extracto(s):
    """Un pago del 30/12 que el banco cobró el 3/01 sigue pendiente en un corte anterior a esa línea."""
    b = s.query(Banco).first()
    _manual(s, date(2025, 12, 20), [(b.cuenta, D("5000000"), 0, None, ""), ("310505", 0, D("5000000"), None, "")])
    a = _manual(s, date(2025, 12, 30), [("236540", D("200000"), 0, None, ""), (b.cuenta, 0, D("200000"), None, "")]) \
        if s.get(Cuenta, "236540") else \
        _manual(s, date(2025, 12, 30), [("220505", D("200000"), 0, None, ""), (b.cuenta, 0, D("200000"), None, "")])
    oi = _ingreso(s, b, date(2026, 1, 2), D("1000"))
    _linea(s, b, date(2026, 1, 2), D("1000"), "a", ("otroingreso", oi.id))
    _linea(s, b, date(2026, 1, 3), D("-200000"), "b", ("asiento", a.id))
    inf = informes.informe_conciliacion(s, b, date(2026, 1, 2), D("5001000"))
    assert inf["total_en_libros"] == D("-200000") and inf["diferencia"] == 0
    assert informes.informe_conciliacion(s, b, date(2026, 1, 31), D("4801000"))["diferencia"] == 0


# ------------------------------------------------------------------ 73: descuento de pensión en el 2593 estimado

def test_2593_estimado_descuenta_la_pension_del_empleador(cliente_web, s, monkeypatch):
    from app.routes import inicio
    _pila(cliente_web, s, "2026-10", pago="13/11/2026")
    _venta(s, D("30000000"), D(0), date(2026, 11, 10))
    r = impuestos.recibo_2593(s, 2026, 6)
    assert r.pension_pila == D("360000") and r.pension_anterior == 0
    assert r.aportes_pension == D("360000") and r.anticipo_neto == r.anticipo_simple - D("360000")
    assert r.total == r.anticipo_simple - D("360000") + r.iva_a_pagar
    _fijar_hoy(monkeypatch, inicio, date(2026, 12, 23))
    html = cliente_web.get("/").get_data(as_text=True)
    assert "Aportes a pensión del empleador" in html and "360.000" in html
    # pagado: vale lo que descontó el recibo, no el estimado
    s.add(PagoImpuesto(formulario="2593", anio=2026, bimestre=6, fecha=date(2027, 1, 15), valor_simple=D("1470000"),
                       valor_iva=0, banco_id=s.query(Banco).first().id, aportes_pension=D("300000")))
    s.commit()
    assert impuestos.recibo_2593(s, 2026, 6).aportes_pension == D("300000")


def test_2593_el_descuento_no_cubre_el_ica_y_el_exceso_pasa_al_siguiente(cliente_web, s):
    _pila(cliente_web, s, "2026-01", numero="66660001", cotizantes=[("10000001", "EMPLEADO UNO FICTICIO", 20_000_000, "230201")])
    _venta(s, D("20000000"), D(0), date(2026, 1, 10), "FV-1")
    _venta(s, D("30000000"), D(0), date(2026, 3, 10), "FV-2")
    r1, r2 = impuestos.recibo_2593(s, 2026, 1), impuestos.recibo_2593(s, 2026, 2)
    assert r1.pension_pila == D("2400000")
    ica = impuestos.redondeo_dian(D("20000000") * D("9.66") / 1000)
    assert r1.componente_nacional == r1.anticipo_simple - ica
    assert r1.aportes_pension == r1.componente_nacional and r1.total == ica
    assert r2.pension_pila == 0 and r2.pension_anterior == D("2400000") - r1.aportes_pension
    assert r2.aportes_pension == min(r2.pension_anterior, r2.componente_nacional) > 0
    assert cliente_web.get("/impuestos/simple?anio=2026").status_code == 200


def test_regimenes_y_proyeccion_restan_el_descuento_de_pension(cliente_web, s):
    _venta(s, D("300000000"), D(0), date(2026, 11, 10))
    sin = informes.comparar_regimenes(s, 2026, FIN)
    assert sin["descuento_pension"] == 0 and sin["simple"] == sin["simple_bruto"]
    _pila(cliente_web, s, "2026-10", pago="13/11/2026")
    c = informes.comparar_regimenes(s, 2026, FIN)
    assert c["descuento_pension"] == D("360000") and c["simple"] == c["simple_bruto"] - D("360000")
    html = cliente_web.get("/informes/regimenes?anio=2026&corte=2026-12-31").get_data(as_text=True)
    assert "Aportes a pensión del empleador" in html
    p = impuestos.proyeccion_anual(s, 2026, FIN)
    assert p.descuento_pension == D("360000") and p.simple_pendiente == p.simple_proyectado - D("360000")


# ------------------------------------------------------------------ 57, 63: PUC

@pytest.mark.parametrize("cuenta", ["510568", "510569", "510570", "510572", "510575", "510578", "510595", "510527",
                                    "510530", "510533", "510536", "510539", "510548", "237005", "238030", "250505",
                                    "510506", "530520"])
def test_puc_no_subdivide_las_cuentas_de_nomina_y_pila(cliente_web, s, cuenta):
    r = cliente_web.post("/contabilidad/puc", data={"codigo": cuenta + "01", "nombre": "Subcuenta"}, follow_redirects=True)
    assert "asientos automáticos" in r.get_data(as_text=True)
    assert s.get(Cuenta, cuenta + "01") is None and s.get(Cuenta, cuenta).movimiento


# ------------------------------------------------------------------ 58, 89: historial

def test_historial_de_nomina_con_nombres_y_pesos(cliente_web, s):
    _pila(cliente_web, s)
    _pagar(cliente_web, s, "2026-03", "2026-03-31")
    n = s.query(NominaEmpleado).order_by(NominaEmpleado.id).first()
    cliente_web.post("/nomina/2026-03", data={"accion": "auxilio", "nomina_id": n.id})
    filas = s.query(Bitacora).all()
    nominas = [b for b in filas if b.entidad == "Nómina"]
    assert any("EMPLEADO UNO FICTICIO" in b.descripcion and "$ 1.500.000" in b.descripcion for b in nominas)
    assert any("EMPLEADO UNO FICTICIO" in b.descripcion for b in filas if b.entidad == "Empleado")
    assert any("EMPLEADO UNO FICTICIO" in b.descripcion for b in filas if b.entidad == "Pago adicional de nómina")
    texto = " ".join(b.descripcion + (b.detalle or "") for b in filas)
    assert "None" not in texto and "object at" not in texto
    pago = next(b for b in nominas if "banco_de_pago" in (b.detalle or ""))
    assert s.query(Banco).order_by(Banco.id).first().nombre in pago.detalle
    html = cliente_web.get("/historial").get_data(as_text=True)
    assert "Banco de pago: " in html and "Pago banco id" not in html


def test_historial_nombra_el_registro_relacionado(s):
    g = _gasto(s, "513505", D("1000"), date(2026, 5, 2))
    otra = s.query(CategoriaGasto).filter_by(cuenta="513530").first()
    for cambio in (lambda: setattr(g, "categoria", otra),
                   lambda: setattr(g, "categoria_id", s.query(CategoriaGasto).filter_by(cuenta="513505").first().id)):
        s.query(Bitacora).delete()
        cambio()
        s.commit()
        detalle = s.query(Bitacora).filter_by(entidad="Gasto").one().detalle
        assert "Aseo y vigilancia" in detalle and otra.nombre in detalle and "object at" not in detalle


# ------------------------------------------------------------------ 78: búsqueda

def test_busqueda_encuentra_planillas_empleados_y_nomina(cliente_web, s):
    p = _pila(cliente_web, s)
    e = s.query(Empleado).order_by(Empleado.id).first()
    n = s.query(NominaEmpleado).filter_by(empleado_id=e.id).one()

    def html(q):
        return cliente_web.get("/buscar", query_string={"q": q}).get_data(as_text=True)
    for q in (p.numero, f"{p.total:.0f}", "EPS Ficticia", "2026-03"):
        assert f'href="/pila/{p.id}"' in html(q), q
    for q in ("uno ficticio", "10000001"):
        t = html(q)
        assert f'href="/nomina/empleados/{e.id}"' in t and 'href="/nomina/2026-03"' in t and "Empleado" in t, q
    assert 'href="/nomina/2026-03"' in html(f"{n.neto:.0f}")
    assert 'href="/nomina/2026-03"' in html(f"{n.salario:,.0f}".replace(",", "."))
    assert "Nada coincide" in html("zzz-no-existe")


# ------------------------------------------------------------------ 75: paquete para el contador

def test_paquete_trae_hojas_de_nomina_y_pila(cliente_web, s):
    p = _pila(cliente_web, s)
    _pagar(cliente_web, s, "2026-03", "2026-03-31")
    r = cliente_web.get("/contabilidad/paquete?desde=2026-01-01&hasta=2026-12-31")
    wb = load_workbook(io.BytesIO(r.data))
    nomina = list(wb["Nómina"].values)
    assert len([f for f in nomina if "2026-03" in f]) == 2
    assert any("EMPLEADO UNO FICTICIO" in f for f in nomina)
    pil = list(wb["Seguridad social (PILA)"].values)
    i = pil[0].index("Total") if "Total" in pil[0] else next(f for f in pil if "Total" in f).index("Total")
    assert sum(D(str(f[i])) for f in pil if p.numero in f) == p.total
