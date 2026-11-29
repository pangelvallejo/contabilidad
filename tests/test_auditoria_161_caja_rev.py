"""Regresiones de la revisión del grupo caja: certificaciones manuales sin pagar contadas al registrar un 2593,
F260 de años cerrados y certificaciones importadas antes de la marca declarada_2593. Cifras ficticias."""
import dataclasses
from datetime import date
from decimal import Decimal as D

from recibo_2593_sintetico import pdf_2593
from sqlalchemy import text
from test_auditoria_160_impuestos import _banco, _cliente, _pago, _recaudo, _venta
from test_participacion import _leer

from app import cartera, contab, impuestos, planeacion
from app.models import CertificacionParticipacion, ContratoParticipacion, Tercero


def _certificacion(s, fecha, valor, referencia=None):
    g = s.query(Tercero).filter_by(nit="900777888").one_or_none() or Tercero(
        nit="900777888", nombre="GESTOR FICTICIO S.A.S.", tipo_doc="31")
    k = ContratoParticipacion(nombre=f"Contrato ficticio {fecha}", gestor=g)
    c = CertificacionParticipacion(contrato=k, fecha=fecha, valor=valor, referencia=referencia)
    s.add(c)
    s.flush()
    contab.contabilizar_certificacion_participacion(s, c)
    return c


def _pagar_gestor(cliente_web, s, c, valor, fecha):
    r = cliente_web.post(f"/participacion/certificacion/{c.id}", data={
        "accion": "pago", "banco_id": str(_banco(s).id), "pago_valor": valor, "pago_fecha": fecha})
    assert r.status_code in (200, 302)
    s.expire_all()


def _solo_pagar(cliente_web, s, filas, fechas):
    """Registra los 2593 leídos sin reconocer ingresos de cuentas en participación."""
    form = {"accion": "registrar", "banco_id": str(_banco(s).id), "fila": [i for i, _ in filas]}
    for i, a in filas:
        form.update({f"archivo_{i}": a, f"fecha_{i}": fechas.get(i, ""), f"pagar_{i}": "on"})
    return cliente_web.post("/impuestos/recibos", data=form, follow_redirects=True).get_data(as_text=True)


# ------------------------------------------------------------------ problema 0: certificación manual sin pagar

def _bimestre_con_certificacion_manual(s):
    contab.set_config(s, "simple_base", "caja")
    fv = _venta(s, _cliente(s), "FV-1", D("10000000"), date(2026, 1, 15), iva=False)
    _recaudo(s, fv, D("10000000"), date(2026, 2, 10))
    c = _certificacion(s, date(2026, 2, 28), D("2000000"))
    s.commit()
    return c


def test_caja_2593_que_incluye_certificacion_manual_sin_pagar(cliente_web, s):
    c = _bimestre_con_certificacion_manual(s)
    html, filas, fechas, ingresos = _leer(cliente_web, [pdf_2593(ingresos=12_000_000, ica=0, pension=0)])
    assert 'name="reconocer_0" checked' not in html
    assert "certificaciones de cuentas en participación" in html  # aviso de que quedan como declaradas
    _solo_pagar(cliente_web, s, filas, fechas)
    s.expire_all()
    assert s.get(CertificacionParticipacion, c.id).declarada_2593
    _pagar_gestor(cliente_web, s, c, "2.000.000", "2026-11-25")
    assert impuestos.recibo_2593(s, 2026, 1).ingresos == D("12000000")
    assert impuestos.recibo_2593(s, 2026, 6).ingresos == 0
    assert impuestos.declaracion_simple(s, 2026).ingresos == D("12000000")


def test_caja_pago_del_gestor_al_anio_siguiente_tras_2593_con_certificacion_manual(cliente_web, s):
    c = _bimestre_con_certificacion_manual(s)
    _, filas, fechas, _ = _leer(cliente_web, [pdf_2593(ingresos=12_000_000, ica=0, pension=0)])
    _solo_pagar(cliente_web, s, filas, fechas)
    _pagar_gestor(cliente_web, s, s.get(CertificacionParticipacion, c.id), "2.000.000", "2027-01-20")
    assert impuestos.declaracion_simple(s, 2026).ingresos == D("12000000")
    assert impuestos.declaracion_simple(s, 2027).ingresos == 0


def test_caja_2593_que_no_incluye_la_certificacion_no_la_marca(cliente_web, s):
    """Si el 2593 declaró solo lo recaudado, la certificación sin pagar sigue contando cuando paga el gestor."""
    c = _bimestre_con_certificacion_manual(s)
    _, filas, fechas, _ = _leer(cliente_web, [pdf_2593(ingresos=10_000_000, ica=0, pension=0)])
    _solo_pagar(cliente_web, s, filas, fechas)
    s.expire_all()
    assert not s.get(CertificacionParticipacion, c.id).declarada_2593
    _pagar_gestor(cliente_web, s, s.get(CertificacionParticipacion, c.id), "2.000.000", "2026-11-25")
    assert impuestos.recibo_2593(s, 2026, 1).ingresos == D("10000000")
    assert impuestos.recibo_2593(s, 2026, 6).ingresos == D("2000000")


def test_caja_certificacion_parcialmente_pagada_en_el_bimestre(cliente_web, s):
    c = _bimestre_con_certificacion_manual(s)
    _pagar_gestor(cliente_web, s, c, "500.000", "2026-02-28")
    _, filas, fechas, _ = _leer(cliente_web, [pdf_2593(ingresos=12_000_000, ica=0, pension=0)])
    _solo_pagar(cliente_web, s, filas, fechas)
    s.expire_all()
    c = s.get(CertificacionParticipacion, c.id)
    assert c.declarada_2593
    _pagar_gestor(cliente_web, s, c, "1.500.000", "2026-07-10")
    assert impuestos.recibo_2593(s, 2026, 1).ingresos == D("12000000")
    assert impuestos.recibo_2593(s, 2026, 4).ingresos == 0


# ------------------------------------------------------------------ problema 1: F260 de un año cerrado

def _anio_2025_causado_y_cerrado(s, monkeypatch, guardar_cifras=True):
    """Factura con reteIVA y NC que la reversa; el F260 2025 se causó y cerró con las cifras de la versión anterior
    (ingresos 5.000.000, impuesto 295.000), que no tenía en cuenta la reteIVA reversada en el saldo por cobrar."""
    contab.set_config(s, "simple_base", "caja")
    c = _cliente(s)
    fv = _venta(s, c, "FV-1", D("10000000"), date(2025, 10, 10), reteiva=D("285000"))
    _venta(s, c, "NC-1", D("5000000"), date(2025, 11, 10), tipo="NC", referencia=fv)
    cartera.repartir_reversion_reteiva(s, fv)
    _recaudo(s, fv, D("5665000"), date(2025, 12, 15))
    _recaudo(s, fv, D("142500"), date(2026, 1, 15))
    _pago(s, 2025, 6, date(2026, 1, 20), D("295000"))
    s.commit()
    original = impuestos.declaracion_simple

    def anterior(session, anio):
        dec = original(session, anio)
        if anio == 2025:
            return dataclasses.replace(dec, ingresos=D("5000000"), impuesto=D("295000"))
        return dec

    monkeypatch.setattr(impuestos, "declaracion_simple", anterior)
    impuestos.causar_simple_anual(s, 2025)
    monkeypatch.undo()
    if not guardar_cifras:
        contab.set_config(s, "simple_f260_2025", None)
    s.commit()
    planeacion.cerrar_anio(s, 2025)


def test_f260_de_anio_cerrado_conserva_lo_causado(s, monkeypatch, cliente_web):
    _anio_2025_causado_y_cerrado(s, monkeypatch)
    dec = impuestos.declaracion_simple(s, 2025)
    assert (dec.ingresos, dec.impuesto, dec.saldo) == (D("5000000"), D("295000"), 0)
    assert impuestos.declaracion_simple(s, 2026).saldo_favor_anterior == 0
    html = cliente_web.get("/impuestos/f260?anio=2025").get_data(as_text=True)
    assert "5.000.000" in html and "año está cerrado" in html


def test_f260_reabierto_se_recalcula(s, monkeypatch):
    _anio_2025_causado_y_cerrado(s, monkeypatch)
    planeacion.reabrir_anio(s, 2025)
    assert impuestos.declaracion_simple(s, 2025).ingresos != D("5000000")


def test_f260_cerrado_sin_cifras_guardadas_usa_el_impuesto_causado(s, monkeypatch, cliente_web):
    """Años cerrados con una versión anterior: el saldo a favor del año siguiente sale del impuesto causado en la
    contabilidad, y la pantalla avisa que el recálculo difiere."""
    _anio_2025_causado_y_cerrado(s, monkeypatch, guardar_cifras=False)
    assert impuestos.declaracion_simple(s, 2025).impuesto_neto != D("295000")
    assert impuestos.declaracion_simple(s, 2026).saldo_favor_anterior == 0
    html = cliente_web.get("/impuestos/f260?anio=2025").get_data(as_text=True)
    assert "difiere del causado" in html and "295.000" in html


# ------------------------------------------------------------------ problema 2: certificaciones importadas antes

def test_migracion_marca_certificaciones_importadas_de_anios_abiertos(app, s, cliente_web):
    from app import db
    c26 = _certificacion(s, date(2026, 2, 28), D("2000000"), referencia="Formulario 2593 25930000000017")
    c25 = _certificacion(s, date(2025, 12, 31), D("1000000"), referencia="Formulario 2593 25930000000062")
    manual = _certificacion(s, date(2026, 4, 30), D("3000000"), referencia="Certificación del gestor")
    fv = _venta(s, _cliente(s), "FV-1", D("1000000"), date(2025, 6, 1), iva=False)
    _recaudo(s, fv, D("1000000"), date(2025, 6, 1))
    s.commit()
    planeacion.cerrar_anio(s, 2025)
    ids = (c26.id, c25.id, manual.id)
    s.remove()
    # base de la 1.6.0: la tabla no tenía la columna
    with db.engine.begin() as conn:
        conn.execute(text('ALTER TABLE certificaciones_participacion DROP COLUMN declarada_2593'))
    db.sincronizar_esquema()
    db.sincronizar_esquema()  # idempotente
    marcas = {c.id: c.declarada_2593 for c in s.query(CertificacionParticipacion)}
    assert [marcas[i] for i in ids] == [True, False, False]
    contab.set_config(s, "simple_base", "caja")
    s.commit()
    _pagar_gestor(cliente_web, s, s.get(CertificacionParticipacion, ids[0]), "2.000.000", "2026-11-25")
    assert impuestos.recibo_2593(s, 2026, 1).ingresos == D("2000000")
    assert impuestos.recibo_2593(s, 2026, 6).ingresos == 0
