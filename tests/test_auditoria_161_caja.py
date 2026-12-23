"""Regresiones de la segunda auditoría (grupo caja): SIMPLE en base caja con el 2593 importado, reteIVA reversada
por notas crédito, anticipos de clientes y cuentas en participación. Cifras ficticias."""
from datetime import date
from decimal import Decimal as D

from recibo_2593_sintetico import pdf_2593
from test_auditoria_160_impuestos import _banco, _cliente, _recaudo, _venta
from test_participacion import _leer, _registrar

from app import cartera, contab, impuestos
from app.models import CertificacionParticipacion, ContratoParticipacion, PagoParticipacion, Recaudo, Tercero


# ------------------------------------------------------------------ hallazgo 1: ingreso del 2593 en base caja

def _importar_2593_caja(cliente_web, s):
    """FV-1 de 10.000.000 recaudada en el bimestre 1 y un 2593 que declara 12.000.000: se reconocen 2.000.000."""
    contab.set_config(s, "simple_base", "caja")
    fv = _venta(s, _cliente(s), "FV-1", D("10000000"), date(2026, 1, 15), iva=False)
    _recaudo(s, fv, D("10000000"), date(2026, 2, 10))
    s.commit()
    html, filas, fechas, ingresos = _leer(cliente_web, [pdf_2593(ingresos=12_000_000, ica=0, pension=0)])
    assert 'name="reconocer_0" checked' in html
    assert ingresos["0"].replace(".", "").split(",")[0] in ("2000000", "200000000")
    _registrar(cliente_web, s, filas, fechas, {"0": "2.000.000"})
    s.expire_all()
    c = s.query(CertificacionParticipacion).one()
    assert c.valor == D("2000000") and c.fecha == date(2026, 2, 28) and c.declarada_2593
    return c


def test_caja_ingreso_del_2593_cuenta_en_el_bimestre_declarado(cliente_web, s):
    _importar_2593_caja(cliente_web, s)
    r = impuestos.recibo_2593(s, 2026, 1)
    assert r.ingresos == D("12000000")
    assert r.anticipo_simple == D("708000") and r.total == r.pagado == D("708000")
    # una segunda lectura del mismo formulario no propone de nuevo el ingreso
    html, _, _, ingresos = _leer(cliente_web, [pdf_2593(numero="25930000000099", ingresos=12_000_000, ica=0, pension=0)])
    assert ingresos["0"].replace(".", "").split(",")[0] in ("0", "000")


def test_caja_pago_posterior_del_gestor_no_suma_otra_vez(cliente_web, s):
    c = _importar_2593_caja(cliente_web, s)
    r = cliente_web.post(f"/participacion/certificacion/{c.id}", data={
        "accion": "pago", "banco_id": str(_banco(s).id), "pago_valor": "2.000.000", "pago_fecha": "2026-11-25"})
    assert r.status_code in (200, 302)
    s.expire_all()
    assert s.query(PagoParticipacion).count() == 1
    assert impuestos.recibo_2593(s, 2026, 6).ingresos == 0
    assert impuestos.recibo_2593(s, 2026, 1).ingresos == D("12000000")
    assert impuestos.declaracion_simple(s, 2026).ingresos == D("12000000")


def test_caja_pago_del_gestor_al_año_siguiente_no_mueve_el_ingreso(cliente_web, s):
    c = _importar_2593_caja(cliente_web, s)
    r = cliente_web.post(f"/participacion/certificacion/{c.id}", data={
        "accion": "pago", "banco_id": str(_banco(s).id), "pago_valor": "2.000.000", "pago_fecha": "2027-01-20"})
    assert r.status_code in (200, 302)
    s.expire_all()
    assert impuestos.declaracion_simple(s, 2026).ingresos == D("12000000")
    assert impuestos.declaracion_simple(s, 2027).ingresos == 0


def test_caja_certificacion_manual_sigue_contando_con_el_pago(s):
    """Las certificaciones registradas a mano (no desde un 2593) cuentan en caja cuando el gestor paga."""
    contab.set_config(s, "simple_base", "caja")
    g = Tercero(nit="900777888", nombre="GESTOR FICTICIO S.A.S.", tipo_doc="31")
    k = ContratoParticipacion(nombre="Contrato ficticio", gestor=g)
    c = CertificacionParticipacion(contrato=k, fecha=date(2026, 3, 31), valor=D("3000000"))
    s.add(c)
    s.flush()
    contab.contabilizar_certificacion_participacion(s, c)
    p = PagoParticipacion(fecha=date(2026, 5, 10), banco_id=_banco(s).id, valor=D("3000000"))
    c.pagos.append(p)
    s.flush()
    contab.contabilizar_pago_participacion(s, p)
    s.commit()
    assert impuestos.recibo_2593(s, 2026, 2).ingresos == 0
    assert impuestos.recibo_2593(s, 2026, 3).ingresos == D("3000000")


# ------------------------------------------------------------------ hallazgos 3 y 11: reteIVA reversada por NC

def test_caja_abono_usa_el_saldo_con_la_reteiva_reversada(s):
    contab.set_config(s, "simple_base", "caja")
    c = _cliente(s)
    fv = _venta(s, c, "FV-1", D("10000000"), date(2026, 1, 10), reteiva=D("285000"))
    _venta(s, c, "NC-1", D("5000000"), date(2026, 2, 10), tipo="NC", referencia=fv)
    cartera.repartir_reversion_reteiva(s, fv)
    s.commit()
    assert cartera.saldo_documento(s, fv) == D("5807500")
    _recaudo(s, fv, D("2903750"), date(2026, 3, 15))
    _recaudo(s, fv, D("2903750"), date(2026, 5, 15))
    s.commit()
    assert impuestos.ingresos_brutos(s, date(2026, 3, 1), date(2026, 4, 30)) == D("2500000")
    assert impuestos.ingresos_brutos(s, date(2026, 5, 1), date(2026, 6, 30)) == D("2500000")
    assert impuestos.ingresos_brutos(s, date(2026, 1, 1), date(2026, 12, 31)) == D("5000000")


def test_caja_abono_parcial_tras_nc_con_reversion(s):
    contab.set_config(s, "simple_base", "caja")
    c = _cliente(s)
    fv = _venta(s, c, "FV-1", D("8000000"), date(2026, 3, 5), reteiva=D("228000"))
    _venta(s, c, "NC-1", D("2000000"), date(2026, 4, 10), tipo="NC", referencia=fv)
    cartera.repartir_reversion_reteiva(s, fv)
    s.commit()
    assert cartera.saldo_documento(s, fv) == D("6969000")
    _recaudo(s, fv, D("5000000"), date(2026, 5, 5))
    s.commit()
    esperado = contab.redondear(D("5000000") * D("6000000") / D("6969000"))
    assert impuestos.ingresos_brutos(s, date(2026, 5, 1), date(2026, 6, 30)) == esperado
    _recaudo(s, fv, D("1969000"), date(2026, 7, 5))
    s.commit()
    assert impuestos.ingresos_brutos(s, date(2026, 1, 1), date(2026, 12, 31)) == D("6000000")


# ------------------------------------------------------------------ hallazgo 5: anticipos de clientes en caja

def test_caja_anticipo_cuenta_cuando_se_cruza_y_la_pantalla_lo_explica(cliente_web, s):
    """Regla documentada: el anticipo recibido cuenta cuando se cruza con la factura (art. 27 E.T.: lo recibido
    por anticipado se grava en el periodo en que se causa), una sola vez."""
    contab.set_config(s, "simple_base", "caja")
    c = _cliente(s)
    rec = Recaudo(fecha=date(2025, 12, 20), cliente_id=c.id, banco_id=_banco(s).id, valor=D("5950000"))
    s.add(rec)
    s.flush()
    contab.contabilizar_recaudo(s, rec)
    fv = _venta(s, c, "FV-1", D("5000000"), date(2026, 1, 15))
    cartera.cruzar_anticipo(s, rec, fv, D("5950000"), date(2026, 1, 15))
    s.commit()
    assert impuestos.declaracion_simple(s, 2025).ingresos == 0
    assert impuestos.recibo_2593(s, 2026, 1).ingresos == D("5000000")
    assert impuestos.declaracion_simple(s, 2026).ingresos == D("5000000")
    html = cliente_web.get("/impuestos/simple?anio=2026").get_data(as_text=True)
    assert "anticipos de clientes" in html


# ------------------------------------------------------------------ hallazgo 6: /participacion al 31/12

def test_participacion_tabla_al_cierre_del_anio(cliente_web, s):
    g = Tercero(nit="900777999", nombre="GESTOR FICTICIO DOS S.A.S.", tipo_doc="31")
    k = ContratoParticipacion(nombre="Contrato ficticio dos", gestor=g)
    c = CertificacionParticipacion(contrato=k, fecha=date(2025, 12, 31), valor=D("3000000"))
    s.add(c)
    s.flush()
    contab.contabilizar_certificacion_participacion(s, c)
    p = PagoParticipacion(fecha=date(2026, 1, 20), banco_id=_banco(s).id, valor=D("3000000"))
    c.pagos.append(p)
    s.flush()
    contab.contabilizar_pago_participacion(s, p)
    s.commit()
    html = cliente_web.get("/participacion/?anio=2025").get_data(as_text=True)
    tabla = html.split("<h2>Ingresos reconocidos</h2>", 1)[1]
    assert 'etiqueta ok">cobrada' not in tabla and "hoy cobrada" in tabla
    total = tabla.split('class="total"', 1)[1].split("</tr>", 1)[0]
    assert total.count("3.000.000") == 2  # ingreso reconocido y por cobrar al 31/12, igual que el KPI
    html = cliente_web.get("/participacion/?anio=2026").get_data(as_text=True)
    assert "No hay ingresos registrados en 2026" in html
