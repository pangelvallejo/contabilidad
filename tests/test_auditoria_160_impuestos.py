"""Regresiones de la auditoría de la versión 1.6.0: impuestos (2593, F260, F300). Cifras ficticias."""
from datetime import date
from decimal import Decimal as D

from recibo_2593_sintetico import pdf_2593
from test_participacion import _contrato, _leer, _registrar

from app import contab, impuestos, planeacion, reportes
from app.models import (AplicacionRecaudo, Banco, CategoriaGasto, DocumentoVenta, Gasto, LineaVenta, PagoImpuesto,
                        Recaudo, Tercero)


def _cliente(s, nit="900555666"):
    t = Tercero(nit=nit, nombre="CLIENTE FICTICIO " + nit, es_cliente=True)
    s.add(t)
    s.flush()
    return t


def _venta(s, cliente, numero, base, fecha, iva=True, tipo="FV", referencia=None, reteiva=D(0)):
    valor_iva = (base * D("0.19")).quantize(D("1")) if iva else D(0)
    doc = DocumentoVenta(tipo=tipo, numero=numero, fecha=fecha, vencimiento=fecha, cliente=cliente, subtotal=base,
                         base_gravada=base, iva=valor_iva, total=base + valor_iva, referencia=referencia,
                         reteiva_aplica=bool(reteiva), reteiva_valor=reteiva)
    doc.lineas.append(LineaVenta(descripcion="Honorarios", base=base, iva_pct=19 if iva else 0, iva=valor_iva))
    s.add(doc)
    s.flush()
    contab.contabilizar_venta(s, doc)
    return doc


def _recaudo(s, doc, valor, fecha, electronico=False):
    rec = Recaudo(fecha=fecha, cliente_id=doc.cliente_id, banco_id=_banco(s).id, valor=valor,
                  medio_electronico=electronico)
    rec.aplicaciones.append(AplicacionRecaudo(documento=doc, valor=valor))
    s.add(rec)
    s.flush()
    contab.contabilizar_recaudo(s, rec)
    return rec


def _gasto(s, subtotal, iva, fecha):
    cat = s.query(CategoriaGasto).filter(CategoriaGasto.cuenta.like("51%")).first()
    g = Gasto(tipo_soporte="FE", numero=f"P-{subtotal}-{iva}", fecha=fecha, vencimiento=fecha, categoria=cat,
              subtotal=subtotal, iva=iva, iva_descontable=True, total=subtotal + iva, forma_pago="contado",
              cuenta_pago=_banco(s).cuenta)
    s.add(g)
    s.flush()
    contab.contabilizar_gasto(s, g)
    return g


def _banco(s):
    return s.query(Banco).order_by(Banco.id).first()


def _pago(s, anio, bim, fecha, simple, iva=D(0), pension=None):
    p = PagoImpuesto(formulario="2593", anio=anio, bimestre=bim, fecha=fecha, valor_simple=simple, valor_iva=iva,
                     banco_id=_banco(s).id, aportes_pension=pension)
    s.add(p)
    s.flush()
    s.refresh(p)
    contab.contabilizar_pago_impuesto(s, p)
    return p


def _saldo(s, cuenta, corte=None):
    return reportes.saldo_cuenta(s, cuenta, corte) if corte else reportes.saldo_cuenta(s, cuenta)


# ------------------------------------------------------------------ hallazgo 7: pago manual con aportes a pensión

def test_pago_manual_2593_con_aportes_a_pension(cliente_web, s):
    c = _cliente(s)
    _venta(s, c, "FV-1", D("30000000"), date(2026, 1, 20))
    s.commit()
    html = cliente_web.get("/impuestos/simple?anio=2026").get_data(as_text=True)
    assert 'name="aportes_pension"' in html
    r = cliente_web.post("/impuestos/pago", data={
        "formulario": "2593", "anio": "2026", "bimestre": "1", "fecha": "2026-03-18", "valor_simple": "1.670.000",
        "valor_iva": "5.700.000", "aportes_pension": "100.000", "componente_ica": "300.000",
        "ingresos_declarados": "30.000.000", "banco_id": str(_banco(s).id), "numero_formulario": "2593000001"})
    assert r.status_code == 302
    s.expire_all()
    p = s.query(PagoImpuesto).one()
    assert p.aportes_pension == D("100000") and p.componente_ica == D("300000")
    assert p.ingresos_declarados == D("30000000")
    dec = impuestos.declaracion_simple(s, 2026)
    assert dec.impuesto == D("1770000") and dec.descuento_pension == D("100000") and dec.saldo == 0
    impuestos.causar_simple_anual(s, 2026)
    s.commit()
    assert _saldo(s, "540505") == D("1670000") and _saldo(s, "240405") == 0
    # valores negativos se rechazan
    cliente_web.post("/impuestos/pago", data={
        "formulario": "2593", "anio": "2026", "bimestre": "2", "fecha": "2026-05-18", "valor_simple": "10.000",
        "valor_iva": "0", "aportes_pension": "-5", "banco_id": str(_banco(s).id)})
    s.expire_all()
    assert s.query(PagoImpuesto).count() == 1


# ------------------------------------------------------------------ hallazgo 8: saldo a favor al año siguiente

def _anio_con_saldo_a_favor(s):
    """60 millones en el bimestre 1 (tarifa bimestral 7,3 %) y 5 millones en cada uno de los demás: la tarifa anual
    (5,9 %) deja los anticipos por encima del impuesto. El bimestre 6 se paga en enero del año siguiente."""
    c = _cliente(s)
    _venta(s, c, "FV-1", D("60000000"), date(2026, 1, 15), iva=False)
    for b in range(2, 7):
        _venta(s, c, f"FV-{b}", D("5000000"), date(2026, 2 * b - 1, 15), iva=False)
    for b in range(1, 7):
        fecha = date(2027, 1, 21) if b == 6 else date(2026, 2 * b + 1, 18)
        _pago(s, 2026, b, fecha, impuestos.recibo_2593(s, 2026, b).anticipo_simple)
    s.commit()
    return c


def test_saldo_a_favor_simple_queda_en_135595_y_se_imputa_el_anio_siguiente(cliente_web, s):
    c = _anio_con_saldo_a_favor(s)
    dec = impuestos.declaracion_simple(s, 2026)
    assert dec.impuesto == D("5015000") and dec.anticipos == D("5855000") and dec.saldo == D("-840000")
    impuestos.causar_simple_anual(s, 2026)
    assert _saldo(s, "540505", date(2026, 12, 31)) == D("5015000")  # el gasto del año es el impuesto anual
    planeacion.cerrar_anio(s, 2026)
    # el saldo a favor completo queda en el activo; la 240405 (pasivo) no queda con saldo débito
    assert _saldo(s, "135595", date(2027, 1, 31)) == D("840000")
    assert _saldo(s, "240405", date(2027, 1, 31)) == 0
    # F260 del año siguiente: el saldo a favor se imputa
    _venta(s, c, "FV-7", D("5000000"), date(2027, 1, 20), iva=False)
    s.commit()
    dec27 = impuestos.declaracion_simple(s, 2027)
    assert dec27.saldo_favor_anterior == D("840000")
    assert dec27.impuesto_neto == D("295000") and dec27.saldo == D("-545000")
    html = cliente_web.get("/impuestos/f260?anio=2027").get_data(as_text=True)
    assert "Saldo a favor del año anterior" in html
    # al causar 2027 lo imputado sale de la 135595 y no queda nada por pagar
    impuestos.causar_simple_anual(s, 2027)
    s.commit()
    assert _saldo(s, "135595", date(2027, 12, 31)) == D("545000")
    assert _saldo(s, "240405", date(2027, 12, 31)) == 0
    assert _saldo(s, "540505", date(2027, 12, 31)) - _saldo(s, "540505", date(2026, 12, 31)) == D("295000")


def test_bimestre_6_registrado_despues_de_causar_reparte_pasivo_y_saldo_a_favor(s):
    c = _cliente(s)
    _venta(s, c, "FV-1", D("60000000"), date(2026, 1, 15), iva=False)
    for b in range(2, 7):
        _venta(s, c, f"FV-{b}", D("5000000"), date(2026, 2 * b - 1, 15), iva=False)
    for b in range(1, 6):
        _pago(s, 2026, b, date(2026, 2 * b + 1, 18), impuestos.recibo_2593(s, 2026, b).anticipo_simple)
    impuestos.causar_simple_anual(s, 2026)  # sin el bimestre 6: 545.000 a favor
    s.commit()
    assert _saldo(s, "135595", date(2026, 12, 31)) == D("545000")
    _pago(s, 2026, 6, date(2027, 1, 21), D("295000"))
    s.commit()
    assert _saldo(s, "135595") == D("840000") and _saldo(s, "240405") == 0


def test_saldo_a_favor_iva_se_imputa_en_el_f300_siguiente(cliente_web, s):
    c = _cliente(s)
    _venta(s, c, "FV-1", D("10000000"), date(2026, 3, 10))
    _gasto(s, D("20000000"), D("3800000"), date(2026, 3, 20))
    s.commit()
    assert impuestos.declaracion_iva(s, 2026).saldo == D("-1900000")
    _venta(s, c, "FV-2", D("10000000"), date(2027, 1, 15))
    s.commit()
    # sin arrastre entre bimestres: el 2593 de enero-febrero paga el IVA y el F300 imputa el saldo del año anterior
    assert impuestos.recibo_2593(s, 2027, 1).iva_a_pagar == D("1900000")
    _pago(s, 2027, 1, date(2027, 3, 18), D("0"), iva=D("1900000"))
    s.commit()
    dec = impuestos.declaracion_iva(s, 2027)
    assert dec.saldo_favor_anterior == D("1900000") and dec.saldo == D("-1900000")
    html = cliente_web.get("/impuestos/f300?anio=2027").get_data(as_text=True)
    assert "Saldo a favor del periodo anterior" in html


def test_saldo_a_favor_iva_con_arrastre_no_se_cobra_dos_veces(s):
    contab.set_config(s, "iva_arrastre_saldo_favor", "si")
    c = _cliente(s)
    _venta(s, c, "FV-1", D("10000000"), date(2026, 3, 10))
    _gasto(s, D("20000000"), D("3800000"), date(2026, 3, 20))
    _venta(s, c, "FV-2", D("10000000"), date(2027, 1, 15))
    s.commit()
    assert impuestos.recibo_2593(s, 2027, 1).iva_a_pagar == 0  # el 2593 ya compensó el saldo a favor
    dec = impuestos.declaracion_iva(s, 2027)
    assert dec.saldo == 0  # el F300 no muestra por pagar lo que se compensó


# ------------------------------------------------------------------ hallazgos 9 y 45: 2593 por caja

def test_caja_2593_no_propone_ingreso_de_cartera_ya_recaudada(cliente_web, s):
    from app.models import CertificacionParticipacion
    k = _contrato(s)
    contab.set_config(s, "simple_base", "caja")
    c = _cliente(s)
    doc = _venta(s, c, "FV-1", D("10000000"), date(2025, 12, 20))
    _recaudo(s, doc, D("11900000"), date(2026, 1, 15))
    s.commit()
    pdf = pdf_2593(ingresos=10_000_000, ica=0, pension=0)
    html, filas, fechas, ingresos = _leer(cliente_web, [pdf])
    assert 'name="reconocer_0" checked' not in html
    assert ingresos["0"].replace(".", "").split(",")[0] in ("0", "000")
    assert "base caja" in html
    html = _registrar(cliente_web, s, filas, fechas, {"0": "10.000.000"}, contrato_id=str(k.id))
    assert "No se registró nada" in html
    s.expire_all()
    assert s.query(CertificacionParticipacion).count() == 0


def test_caja_2593_propone_solo_lo_que_excede_los_libros(cliente_web, s):
    _contrato(s)
    contab.set_config(s, "simple_base", "caja")
    c = _cliente(s)
    doc = _venta(s, c, "FV-1", D("10000000"), date(2025, 12, 20))
    _recaudo(s, doc, D("11900000"), date(2026, 1, 15))
    s.commit()
    html, _, _, ingresos = _leer(cliente_web, [pdf_2593(ingresos=25_000_000, ica=0, pension=0)])
    assert 'name="reconocer_0" checked' in html
    assert ingresos["0"].replace(".", "").split(",")[0] in ("15000000", "1500000000")


# ------------------------------------------------------------------ hallazgo 10: caja con reteIVA y NC parcial

def test_caja_factura_con_reteiva_y_nota_credito_parcial(s):
    contab.set_config(s, "simple_base", "caja")
    c = _cliente(s)
    fv = _venta(s, c, "FV-1", D("10000000"), date(2026, 3, 5), reteiva=D("285000"))
    _venta(s, c, "NC-1", D("4000000"), date(2026, 3, 10), tipo="NC", referencia=fv)
    _recaudo(s, fv, D("6855000"), date(2026, 3, 25), electronico=True)
    s.commit()
    assert impuestos.ingresos_brutos(s, date(2026, 3, 1), date(2026, 4, 30)) == D("6000000")
    assert impuestos.declaracion_simple(s, 2026).ingresos_medios_electronicos == D("6000000")


# ------------------------------------------------------------------ hallazgo 61: F300 e IVA sin ingresos sin IVA

def test_f300_separa_ingresos_y_compras_sin_iva(cliente_web, s):
    c = _cliente(s)
    _venta(s, c, "FV-1", D("10000000"), date(2026, 1, 10))
    _venta(s, c, "FV-2", D("2000000"), date(2026, 1, 12), iva=False)
    _gasto(s, D("1000000"), D("190000"), date(2026, 1, 15))
    _gasto(s, D("500000"), D("0"), date(2026, 1, 16))
    s.commit()
    r = impuestos.resumen_iva_bimestre(s, 2026, 1)
    assert r.ingresos_gravados == D("10000000") and r.ingresos_no_gravados == D("2000000")
    assert r.ingresos == D("12000000")
    assert r.compras_base == D("1000000") and r.compras_no_gravadas == D("500000")
    html = cliente_web.get("/impuestos/f300?anio=2026").get_data(as_text=True)
    assert "no gravados" in html
    html = cliente_web.get("/impuestos/iva/2026/1").get_data(as_text=True)
    assert "Ingresos sin IVA" in html
    assert cliente_web.get("/").status_code == 200


# ------------------------------------------------------------------ hallazgo 65: pantalla SIMPLE con pensión

def test_pantalla_simple_descuenta_aportes_a_pension_del_recibo(cliente_web, s):
    c = _cliente(s)
    _venta(s, c, "FV-1", D("30000000"), date(2026, 1, 20), iva=False)
    _pago(s, 2026, 1, date(2026, 3, 18), D("1670000"), pension=D("100000"))
    s.commit()
    r = impuestos.recibo_2593(s, 2026, 1)
    assert r.anticipo_simple == D("1770000") and r.aportes_pension == D("100000")
    assert r.total == r.pagado == D("1670000")
    html = cliente_web.get("/impuestos/simple?anio=2026").get_data(as_text=True)
    assert "aportes a pensión" in html


# ------------------------------------------------------------------ hallazgo 6: bimestre 6 pagado en enero

def test_bimestre_6_pagado_en_enero_antes_de_causar_no_deja_pasivo_negativo(cliente_web, s):
    c = _cliente(s)
    _venta(s, c, "FV-1", D("20000000"), date(2026, 11, 10), iva=False)
    s.commit()
    r = cliente_web.post("/impuestos/pago", data={
        "formulario": "2593", "anio": "2026", "bimestre": "6", "fecha": "2027-01-20", "valor_simple": "1.180.000",
        "valor_iva": "0", "banco_id": str(_banco(s).id)})
    assert r.status_code == 302
    s.expire_all()
    # antes de causar el año queda como anticipo (activo), no como pasivo negativo
    assert _saldo(s, "240405", date(2027, 1, 31)) == 0
    assert _saldo(s, "135595", date(2027, 1, 31)) == D("1180000")
    impuestos.causar_simple_anual(s, 2026)
    s.commit()
    assert _saldo(s, "540505", date(2026, 12, 31)) == D("1180000")
    assert _saldo(s, "240405", date(2026, 12, 31)) == D("-1180000")  # pasivo al 31 de diciembre
    assert _saldo(s, "240405", date(2027, 1, 31)) == 0 and _saldo(s, "135595", date(2027, 1, 31)) == 0


# ------------------------------------------------------------------ revisión: primer año de uso / base migrada

def _apertura_con_simple_por_pagar(s):
    """Saldos iniciales al 31-12-2025: SIMPLE e IVA del bimestre 6 de 2025 por pagar (pagados en enero de 2026)."""
    contab.guardar_asiento(s, origen="apertura", tipo="AJ", fecha=date(2025, 12, 31), descripcion="Saldos iniciales",
                           tercero_id=None, lineas=[(_banco(s).cuenta, D("5000000"), 0, None, None),
                                                    ("240405", 0, D("1180000"), None, None),
                                                    ("240805", 0, D("950000"), None, None),
                                                    ("310505", 0, D("2870000"), None, None)])


def test_primer_anio_el_2593_b6_del_anio_anterior_cancela_el_pasivo_de_apertura(cliente_web, s):
    _apertura_con_simple_por_pagar(s)
    _venta(s, _cliente(s), "FV-1", D("5000000"), date(2026, 1, 20))
    s.commit()
    r = cliente_web.post("/impuestos/pago", data={
        "formulario": "2593", "anio": "2025", "bimestre": "6", "fecha": "2026-01-20", "valor_simple": "1.180.000",
        "valor_iva": "950.000", "banco_id": str(_banco(s).id)})
    assert r.status_code == 302
    s.expire_all()
    # el pago cancela el pasivo de los saldos iniciales: no queda anticipo ficticio
    assert _saldo(s, "240405") == 0 and _saldo(s, "135595") == 0
    # 2025 no se liquidó en el programa: no hay saldo a favor del año anterior que imputar
    dec = impuestos.declaracion_simple(s, 2026)
    assert dec.saldo_favor_anterior == 0 and dec.saldo == D("295000")
    iva = impuestos.declaracion_iva(s, 2026)
    assert iva.saldo_favor_anterior == 0 and iva.saldo == D("950000")
    html = cliente_web.get("/impuestos/f260?anio=2026").get_data(as_text=True)
    assert "Saldo a favor del año anterior" not in html
    impuestos.causar_simple_anual(s, 2026)
    s.commit()
    assert _saldo(s, "135595") == 0 and _saldo(s, "240405") == D("-295000")
    # recontabilizar el pago no cambia su reparto
    p = s.query(PagoImpuesto).filter_by(anio=2025).one()
    contab.contabilizar_pago_impuesto(s, p, forzar=True)
    assert _saldo(s, "240405", date(2026, 1, 31)) == 0 and _saldo(s, "135595", date(2026, 1, 31)) == 0


def test_primer_anio_sin_apertura_no_imputa_saldo_a_favor_ficticio(s):
    _venta(s, _cliente(s), "FV-1", D("5000000"), date(2026, 1, 20))
    _pago(s, 2025, 6, date(2026, 1, 20), D("1180000"), iva=D("950000"))
    s.commit()
    dec = impuestos.declaracion_simple(s, 2026)
    assert dec.saldo_favor_anterior == 0 and dec.saldo == D("295000")
    iva = impuestos.declaracion_iva(s, 2026)
    assert iva.saldo_favor_anterior == 0 and iva.saldo == D("950000")


# ------------------------------------------------------------------ revisión: caja con NC posterior al cobro

def test_caja_nota_credito_posterior_al_cobro_no_cambia_bimestres_declarados(s):
    contab.set_config(s, "simple_base", "caja")
    c = _cliente(s)
    fv = _venta(s, c, "FV-1", D("10000000"), date(2026, 3, 5), reteiva=D("285000"))
    _recaudo(s, fv, D("11615000"), date(2026, 3, 25))
    s.commit()
    assert impuestos.ingresos_brutos(s, date(2026, 3, 1), date(2026, 4, 30)) == D("10000000")
    _venta(s, c, "NC-1", D("4000000"), date(2026, 7, 10), tipo="NC", referencia=fv)
    s.commit()
    assert impuestos.ingresos_brutos(s, date(2026, 3, 1), date(2026, 4, 30)) == D("10000000")
    assert impuestos.ingresos_brutos(s, date(2026, 1, 1), date(2026, 12, 31)) == D("10000000")


def test_caja_cobro_parcial_nota_credito_y_saldo(s):
    contab.set_config(s, "simple_base", "caja")
    c = _cliente(s)
    fv = _venta(s, c, "FV-1", D("10000000"), date(2026, 3, 5), reteiva=D("285000"))
    _recaudo(s, fv, D("5807500"), date(2026, 3, 25))  # la mitad de lo cobrable
    _venta(s, c, "NC-1", D("4000000"), date(2026, 5, 10), tipo="NC", referencia=fv)
    _recaudo(s, fv, D("1047500"), date(2026, 5, 20))  # el saldo después de la nota
    s.commit()
    assert impuestos.ingresos_brutos(s, date(2026, 3, 1), date(2026, 4, 30)) == D("5000000")
    assert impuestos.ingresos_brutos(s, date(2026, 5, 1), date(2026, 6, 30)) == D("1000000")
    assert impuestos.ingresos_brutos(s, date(2026, 1, 1), date(2026, 12, 31)) == D("6000000")


# ------------------------------------------------------------------ revisión: eliminar un 2593 pagado en enero

def test_eliminar_2593_de_enero_tras_causar_reparte_de_nuevo_los_demas(cliente_web, s):
    _venta(s, _cliente(s), "FV-1", D("20000000"), date(2026, 11, 10), iva=False)
    s.commit()
    impuestos.causar_simple_anual(s, 2026)
    s.commit()
    p1 = _pago(s, 2026, 6, date(2027, 1, 15), D("800000"))
    _pago(s, 2026, 6, date(2027, 1, 20), D("800000"))
    s.commit()
    assert _saldo(s, "240405") == 0 and _saldo(s, "135595") == D("420000")
    r = cliente_web.post(f"/impuestos/pago/{p1.id}/eliminar", data={})
    assert r.status_code == 302
    s.expire_all()
    assert s.query(PagoImpuesto).count() == 1
    assert _saldo(s, "240405") == D("-380000") and _saldo(s, "135595") == 0
