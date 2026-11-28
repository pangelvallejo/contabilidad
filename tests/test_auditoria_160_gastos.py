"""Hallazgos de la auditoría de la 1.6.0: compras, notas crédito de proveedor y cuentas por pagar (cifras ficticias)."""
from datetime import date
from decimal import Decimal

from app import contab, informes, planeacion
from app.models import Asunto, Banco, CategoriaGasto, Gasto, PagoGasto, Tercero
from app.reportes import saldo_cuenta
from tests.test_contabilidad import cuadra, importar
from tests.test_informes import _cliente, _gasto
from ubl import factura_compra

D = Decimal
PROVEEDOR = ("800555111", "3", "SUMINISTROS FICTICIOS S.A.S.")
HOTEL = ("800555222", "1", "HOTEL FICTICIO S.A.S.")


def _prov(s, nit="800111222", es_proveedor=True):
    p = Tercero(nit=nit, nombre="Proveedor " + nit, es_proveedor=es_proveedor)
    s.add(p)
    s.flush()
    return p


def _cat(s):
    return s.query(CategoriaGasto).filter_by(cuenta="519530").one()  # Papelería y útiles


def _datos(g, **cambios):
    """Lo que envía el formulario de edición del gasto, con los cambios indicados."""
    datos = {"accion": "guardar", "tipo_soporte": g.tipo_soporte, "numero": g.numero or "", "fecha": g.fecha.isoformat(),
             "proveedor_id": g.proveedor_id or "", "categoria_id": g.categoria_id, "subtotal": str(g.subtotal),
             "iva": str(g.iva), "otros_impuestos": str(g.otros_impuestos), "forma_pago": g.forma_pago,
             "cuenta_pago": g.cuenta_pago or "", "referencia_id": g.referencia_id or ""}
    if g.iva_descontable:
        datos["iva_descontable"] = "on"
    datos.update(cambios)
    return datos


def _nc_manual(cliente_web, prov, cat, ref, valor, forma="credito", cuenta="", fecha="2026-03-20"):
    return cliente_web.post("/gastos/nuevo", data={"tipo_soporte": "NC", "numero": "NC-1", "fecha": fecha,
                                                   "categoria_id": cat.id, "proveedor_id": prov.id, "subtotal": valor,
                                                   "iva": "0", "forma_pago": forma, "cuenta_pago": cuenta,
                                                   "referencia_id": ref.id}, follow_redirects=True)


def _cxp(s):
    return informes.cuentas_por_pagar_edades(s, date(2026, 12, 31))[1]["total"]


# ------------------------------------------------------------------ 34: NC de contado sobre factura a crédito

def test_34_nc_de_contado_no_rebaja_la_cuenta_por_pagar(cliente_web, s):
    prov, cat, banco = _prov(s), _cat(s), s.query(Banco).first()
    f = _gasto(s, cat, D("1000000"), date(2026, 3, 1), forma="credito", proveedor=prov)
    s.commit()
    r = cliente_web.post(f"/gastos/{f.id}", data={"accion": "pago", "pago_fecha": "2026-03-05",
                                                  "pago_cuenta": banco.cuenta, "pago_valor": "900000"})
    assert r.status_code == 302
    # Lo pendiente es 100.000: la NC de 200.000 solo cabe de contado (reintegro al banco)
    r = _nc_manual(cliente_web, prov, cat, f, "200.000", forma="contado", cuenta=banco.cuenta)
    assert "Gasto registrado" in r.get_data(as_text=True)
    s.expire_all()
    f = s.get(Gasto, f.id)
    nc = s.query(Gasto).filter_by(tipo_soporte="NC").one()
    assert nc.forma_pago == "contado"
    # El auxiliar de la factura cuadra con 2205 y con la CxP por edades
    assert f.saldo == f.saldo_al(date(2026, 12, 31)) == D("100000") == -saldo_cuenta(s, "2205") == _cxp(s)
    # Y el saldo restante se puede pagar, dejando 2205 en cero
    r = cliente_web.post(f"/gastos/{f.id}", data={"accion": "pago", "pago_fecha": "2026-03-25",
                                                  "pago_cuenta": banco.cuenta, "pago_valor": "100000"})
    assert r.status_code == 302 and s.query(PagoGasto).count() == 2
    s.expire_all()
    assert s.get(Gasto, f.id).saldo == 0 and saldo_cuenta(s, "2205") == 0
    cuadra(s)


def test_34_revisar_no_deja_pasar_a_contado_una_nc_que_rebaja_la_cxp(cliente_web, s):
    importar(s, "f.xml", factura_compra("SF-1", "2026-03-01", PROVEEDOR, 1_000_000, 0, vence="2026-04-01"))
    importar(s, "nc.xml", factura_compra("NSF-1", "2026-03-10", PROVEEDOR, 200_000, 0, tipo="CreditNote",
                                         referencia=("SF-1", "cufe-sf-1")))
    f = s.query(Gasto).filter_by(numero="SF-1").one()
    nc = s.query(Gasto).filter_by(numero="NSF-1").one()
    assert nc.referencia_id == f.id and not nc.revisado
    banco = s.query(Banco).first()
    r = cliente_web.post("/gastos/revisar", data={"id": [nc.id], f"ok_{nc.id}": "on", f"categoria_{nc.id}": nc.categoria_id,
                                                  f"forma_{nc.id}": "contado", f"cuenta_{nc.id}": banco.cuenta})
    assert r.status_code == 302
    s.expire_all()
    nc = s.get(Gasto, nc.id)
    assert nc.revisado and nc.forma_pago == "credito" and nc.cuenta_pago is None
    assert saldo_cuenta(s, banco.cuenta) == 0  # no hay un reintegro que no existió
    assert s.get(Gasto, f.id).saldo == D("800000") == -saldo_cuenta(s, "2205") == _cxp(s)
    cuadra(s)


# ------------------------------------------------------------------ 35: pagado por el socio

def test_35_gasto_y_pago_hechos_por_el_socio(cliente_web, s):
    cat = _cat(s)
    s.commit()
    r = cliente_web.post("/gastos/nuevo", data={"tipo_soporte": "RE", "fecha": "2026-03-01", "categoria_id": cat.id,
                                                "subtotal": "50.000", "iva": "0", "forma_pago": "contado",
                                                "cuenta_pago": contab.CTA_SOCIOS}, follow_redirects=True)
    assert "Gasto registrado" in r.get_data(as_text=True)
    g = s.query(Gasto).one()
    assert g.cuenta_pago == contab.CTA_SOCIOS and saldo_cuenta(s, contab.CTA_SOCIOS) == D("-50000")
    # Pago de una factura a crédito hecho por el socio
    prov = _prov(s)
    f = _gasto(s, cat, D("300000"), date(2026, 3, 2), forma="credito", proveedor=prov)
    s.commit()
    r = cliente_web.post(f"/gastos/{f.id}", data={"accion": "pago", "pago_fecha": "2026-03-10",
                                                  "pago_cuenta": contab.CTA_SOCIOS, "pago_valor": "300000"})
    assert r.status_code == 302 and s.query(PagoGasto).count() == 1
    assert saldo_cuenta(s, contab.CTA_SOCIOS) == D("-350000") and saldo_cuenta(s, "2205") == 0
    # Una cuenta cualquiera sigue sin aceptarse como cuenta de pago
    r = cliente_web.post("/gastos/nuevo", data={"tipo_soporte": "RE", "fecha": "2026-03-01", "categoria_id": cat.id,
                                                "subtotal": "1.000", "iva": "0", "forma_pago": "contado",
                                                "cuenta_pago": "519530"}, follow_redirects=True)
    assert "Elija la cuenta con la que se pagó" in r.get_data(as_text=True)
    cuadra(s)


# ------------------------------------------------------------------ 36 y 62: NC importada sobre factura de contado

def _proveedor_conocido(s):
    importar(s, "p0.xml", factura_compra("SC-0", "2026-02-01", PROVEEDOR, 10_000, 0, forma_pago="1"))
    s.query(Gasto).filter_by(numero="SC-0").one().revisado = True
    s.commit()


def test_36_62_nc_importada_sobre_factura_de_contado_queda_de_contado_por_revisar(s):
    _proveedor_conocido(s)
    importar(s, "f.xml", factura_compra("SC-1", "2026-03-01", PROVEEDOR, 1_000_000, 190_000, forma_pago="1"))
    f = s.query(Gasto).filter_by(numero="SC-1").one()
    assert f.forma_pago == "contado"
    res = importar(s, "nc.xml", factura_compra("NSC-1", "2026-03-10", PROVEEDOR, 100_000, 19_000, tipo="CreditNote",
                                               forma_pago="1", referencia=("SC-1", "cufe-sc-1")))
    assert res[0].ok, res[0].mensaje
    nc = s.query(Gasto).filter_by(numero="NSC-1").one()
    assert nc.referencia_id == f.id
    assert nc.forma_pago == "contado" and nc.cuenta_pago and not nc.revisado  # reintegro: el usuario indica el banco
    assert "revis" in res[0].mensaje
    assert saldo_cuenta(s, "2205") == 0 and f.saldo == 0
    cuadra(s)


def test_36_nc_importada_que_supera_la_factura_se_rechaza(s):
    _proveedor_conocido(s)
    importar(s, "f.xml", factura_compra("SC-1", "2026-03-01", PROVEEDOR, 1_000_000, 0, forma_pago="1"))
    res = importar(s, "nc.xml", factura_compra("NSC-2", "2026-03-10", PROVEEDOR, 1_500_000, 0, tipo="CreditNote",
                                               referencia=("SC-1", "cufe-sc-1")))
    assert not res[0].ok and "supera" in res[0].mensaje
    assert s.query(Gasto).filter_by(tipo_soporte="NC").count() == 0 and saldo_cuenta(s, "2205") == 0


def test_36_nc_importada_que_cabe_en_lo_pendiente_rebaja_la_cxp(s):
    importar(s, "f.xml", factura_compra("SF-1", "2026-03-01", PROVEEDOR, 1_000_000, 0, vence="2026-04-01"))
    importar(s, "nc.xml", factura_compra("NSF-1", "2026-03-10", PROVEEDOR, 200_000, 0, tipo="CreditNote",
                                         forma_pago="1", referencia=("SF-1", "cufe-sf-1")))
    nc = s.query(Gasto).filter_by(numero="NSF-1").one()
    assert nc.forma_pago == "credito" and nc.cuenta_pago is None
    assert s.query(Gasto).filter_by(numero="SF-1").one().saldo == D("800000") == -saldo_cuenta(s, "2205")


# ------------------------------------------------------------------ 37: IVA descontable de la NC importada

def test_37_nc_importada_toma_el_iva_descontable_de_la_factura(cliente_web, s):
    importar(s, "f.xml", factura_compra("H-1", "2026-03-02", HOTEL, 1_000_000, 190_000, vence="2026-04-02",
                                        descripcion="HOTEL ALOJAMIENTO"))
    f = s.query(Gasto).filter_by(numero="H-1").one()
    assert f.categoria.cuenta == "515505" and f.iva_descontable
    # En la revisión se desmarca el IVA descontable (mayor valor del gasto)
    r = cliente_web.post("/gastos/revisar", data={"id": [f.id], f"ok_{f.id}": "on", f"categoria_{f.id}": f.categoria_id,
                                                  f"forma_{f.id}": "credito"})
    assert r.status_code == 302
    s.expire_all()
    assert not s.get(Gasto, f.id).iva_descontable
    importar(s, "nc.xml", factura_compra("NH-1", "2026-03-15", HOTEL, 500_000, 95_000, tipo="CreditNote",
                                         descripcion="HOTEL ALOJAMIENTO", referencia=("H-1", "cufe-h-1")))
    nc = s.query(Gasto).filter_by(numero="NH-1").one()
    assert nc.referencia_id == f.id and not nc.iva_descontable and nc.categoria_id == f.categoria_id
    assert saldo_cuenta(s, contab.CTA_IVA_DESCONTABLE) == 0
    assert saldo_cuenta(s, "515505") == D("595000")
    cuadra(s)


# ------------------------------------------------------------------ 38: cambiar el tipo de una NC asociada

def test_38_nc_cambiada_a_factura_suelta_la_asociacion(cliente_web, s):
    prov, cat = _prov(s), _cat(s)
    f = _gasto(s, cat, D("1000000"), date(2026, 3, 1), forma="credito", proveedor=prov)
    s.commit()
    _nc_manual(cliente_web, prov, cat, f, "300.000")
    nc = s.query(Gasto).filter_by(tipo_soporte="NC").one()
    assert nc.referencia_id == f.id and s.get(Gasto, f.id).saldo == D("700000")
    r = cliente_web.post(f"/gastos/{nc.id}", data=_datos(nc, tipo_soporte="FE", numero="F-2"))
    assert r.status_code == 302
    s.expire_all()
    nc = s.get(Gasto, nc.id)
    assert nc.tipo_soporte == "FE" and nc.referencia_id is None
    assert s.get(Gasto, f.id).saldo == D("1000000")
    assert _cxp(s) == D("1300000") == -saldo_cuenta(s, "2205")
    cuadra(s)


# ------------------------------------------------------------------ 39: la edición conserva los valores actuales

def test_39_edicion_ofrece_los_valores_actuales_aunque_no_pasen_el_filtro(cliente_web, s):
    prov = _prov(s, es_proveedor=False)  # p. ej. un tercero que se desmarcó como proveedor
    cat = _cat(s)
    c = _cliente(s)
    asunto = Asunto(cliente=c, nombre="Proceso cerrado", estado="cerrado")
    s.add(asunto)
    vieja = Gasto(tipo_soporte="FE", numero="VIEJA", fecha=date(2025, 1, 2), categoria=cat, proveedor=prov,
                  subtotal=D("1000000"), iva=0, total=D("1000000"), forma_pago="credito")
    s.add(vieja)
    otro = _prov(s, nit="800999888")
    for i in range(300):  # facturas más recientes: la vieja queda fuera de las 300 que lista el formulario
        s.add(Gasto(tipo_soporte="FE", numero=f"R-{i}", fecha=date(2026, 1, 5), categoria=cat, proveedor=otro,
                    subtotal=D("1"), iva=0, total=D("1"), forma_pago="contado", cuenta_pago=contab.CTA_CAJA))
    s.flush()
    g = Gasto(tipo_soporte="NC", numero="NC-V", fecha=date(2026, 2, 1), categoria=cat, proveedor=prov,
              subtotal=D("300000"), iva=0, total=D("300000"), forma_pago="credito", referencia=vieja,
              asunto=asunto, reembolsable=True)
    s.add(g)
    cat.activa = False
    s.commit()
    html = cliente_web.get(f"/gastos/{g.id}").get_data(as_text=True)
    assert f'<option value="{cat.id}" data-desc="1" selected>' in html or f'value="{cat.id}" data-desc="0" selected' in html
    assert f'<option value="{prov.id}" selected>' in html
    assert f'<option value="{asunto.id}" selected>' in html
    assert f'<option value="{vieja.id}" selected>' in html
    # Al guardar con esos mismos valores no se pierde nada
    r = cliente_web.post(f"/gastos/{g.id}", data=_datos(g, asunto_id=asunto.id, reembolsable="on", notas="nota"))
    assert r.status_code == 302
    s.expire_all()
    g = s.get(Gasto, g.id)
    assert (g.categoria_id, g.proveedor_id, g.asunto_id, g.reembolsable, g.referencia_id) == \
        (cat.id, prov.id, asunto.id, True, vieja.id)


def test_39_revisar_ofrece_la_categoria_actual_aunque_este_inactiva(cliente_web, s):
    importar(s, "f.xml", factura_compra("SF-1", "2026-03-01", PROVEEDOR, 100_000, 0, descripcion="PAPELERIA"))
    g = s.query(Gasto).filter_by(numero="SF-1").one()
    assert not g.revisado
    g.categoria.activa = False
    s.commit()
    html = cliente_web.get("/gastos/revisar").get_data(as_text=True)
    assert f'<option value="{g.categoria_id}" selected>' in html


# ------------------------------------------------------------------ 40: cambiar la cuenta de una categoría usada

def test_40_no_cambia_la_cuenta_de_una_categoria_con_gastos(cliente_web, s):
    cat, banco = _cat(s), s.query(Banco).first()
    _gasto(s, cat, D("1200000"), date(2026, 1, 15), banco=banco)
    s.commit()
    datos = {"accion": "categoria", "id": cat.id, "nombre": cat.nombre, "cuenta": "152805",
             "concepto_exogena": cat.concepto_exogena, "activa": "on"}
    r = cliente_web.post("/configuracion/", data=datos, follow_redirects=True)
    assert "ya tiene gastos" in r.get_data(as_text=True)
    s.expire_all()
    assert s.get(CategoriaGasto, cat.id).cuenta == "519530"
    planeacion.causar_depreciaciones(s, date(2026, 12, 31))
    assert saldo_cuenta(s, "516020") == 0 and saldo_cuenta(s, "1592") == 0
    # Una categoría sin gastos sí puede cambiar de cuenta
    libre = s.query(CategoriaGasto).filter_by(cuenta="519525").one()
    datos.update(id=libre.id, nombre=libre.nombre, cuenta="519595")
    cliente_web.post("/configuracion/", data=datos)
    s.expire_all()
    assert s.get(CategoriaGasto, libre.id).cuenta == "519595"


# ------------------------------------------------------------------ 43: edición que deja la CxP descuadrada

def test_43_editar_factura_con_nc_no_descuadra_2205(cliente_web, s):
    prov, cat, banco = _prov(s), _cat(s), s.query(Banco).first()
    f = _gasto(s, cat, D("1000000"), date(2026, 3, 1), forma="credito", proveedor=prov)
    s.commit()
    _nc_manual(cliente_web, prov, cat, f, "300.000")
    cliente_web.post(f"/gastos/{f.id}", data={"accion": "pago", "pago_fecha": "2026-03-25", "pago_cuenta": banco.cuenta,
                                              "pago_valor": "700000"})
    s.expire_all()
    f = s.get(Gasto, f.id)
    assert f.saldo == 0
    # Total menor que pagos + NC
    r = cliente_web.post(f"/gastos/{f.id}", data=_datos(f, subtotal="800000"), follow_redirects=True)
    assert "notas crédito" in r.get_data(as_text=True)
    s.expire_all()
    assert s.get(Gasto, f.id).total == D("1000000") and saldo_cuenta(s, "2205") == 0
    # Factura a crédito con NC a crédito que se pasa a contado (sin pagos)
    g = _gasto(s, cat, D("500000"), date(2026, 4, 1), forma="credito", proveedor=prov)
    s.commit()
    _nc_manual(cliente_web, prov, cat, g, "100.000", fecha="2026-04-05")
    s.expire_all()
    g = s.get(Gasto, g.id)
    r = cliente_web.post(f"/gastos/{g.id}", data=_datos(g, forma_pago="contado", cuenta_pago=banco.cuenta),
                         follow_redirects=True)
    assert "notas crédito" in r.get_data(as_text=True)
    s.expire_all()
    assert s.get(Gasto, g.id).forma_pago == "credito"
    assert -saldo_cuenta(s, "2205") == _cxp(s) == D("400000")
    cuadra(s)


# ------------------------------------------------------------------ 39 y 43: revisión de la rama

def _banco_desactivable(s):
    """Un segundo banco (cuenta 11100599) para desactivarlo después."""
    from app.models import Cuenta
    if s.get(Cuenta, "11100599") is None:
        s.add(Cuenta(codigo="11100599", nombre="Banco Dos", naturaleza="D", movimiento=True))
        s.flush()
    b = Banco(cuenta="11100599", nombre="Banco Dos", activo=True)
    s.add(b)
    s.flush()
    return b


def test_39_edicion_conserva_la_cuenta_de_pago_de_un_banco_desactivado(cliente_web, s):
    cat, b1 = _cat(s), s.query(Banco).first()
    b2 = _banco_desactivable(s)
    g = _gasto(s, cat, D("50000"), date(2026, 3, 1), banco=b2)
    s.commit()
    b2.activo = False
    s.commit()
    html = cliente_web.get(f"/gastos/{g.id}").get_data(as_text=True)
    assert '<option value="11100599" selected>Banco Dos</option>' in html
    r = cliente_web.post(f"/gastos/{g.id}", data=_datos(g, notas="nota"))
    assert r.status_code == 302
    s.expire_all()
    assert s.get(Gasto, g.id).cuenta_pago == "11100599"
    assert saldo_cuenta(s, "11100599") == D("-50000") and saldo_cuenta(s, b1.cuenta) == 0
    cuadra(s)


def test_39_revisar_ofrece_la_cuenta_de_pago_de_un_banco_desactivado(cliente_web, s):
    importar(s, "f.xml", factura_compra("SF-1", "2026-03-01", PROVEEDOR, 100_000, 0, descripcion="PAPELERIA"))
    g = s.query(Gasto).filter_by(numero="SF-1").one()
    b2 = _banco_desactivable(s)
    g.forma_pago, g.cuenta_pago = "contado", b2.cuenta
    b2.activo = False
    s.commit()
    html = cliente_web.get("/gastos/revisar").get_data(as_text=True)
    assert '<option value="11100599" selected>Banco Dos</option>' in html


def test_43_no_cambia_a_nc_una_factura_con_nc_asociadas(cliente_web, s):
    prov, cat = _prov(s), _cat(s)
    a = _gasto(s, cat, D("1000000"), date(2026, 3, 1), forma="credito", proveedor=prov)
    b = _gasto(s, cat, D("2000000"), date(2026, 3, 2), forma="credito", proveedor=prov)
    b.numero = "B"
    s.commit()
    _nc_manual(cliente_web, prov, cat, a, "300.000")
    r = cliente_web.post(f"/gastos/{a.id}", data=_datos(a, tipo_soporte="NC", referencia_id=b.id),
                         follow_redirects=True)
    assert "elimínelos antes de cambiarla a nota crédito" in r.get_data(as_text=True)
    s.expire_all()
    assert s.get(Gasto, a.id).tipo_soporte == "FE"
    assert -saldo_cuenta(s, "2205") == _cxp(s) == D("2700000")
    cuadra(s)


def test_43_no_cambia_a_nc_una_factura_con_pagos(cliente_web, s):
    prov, cat, banco = _prov(s), _cat(s), s.query(Banco).first()
    a = _gasto(s, cat, D("1000000"), date(2026, 3, 1), forma="credito", proveedor=prov)
    b = _gasto(s, cat, D("2000000"), date(2026, 3, 2), forma="credito", proveedor=prov)
    b.numero = "B"
    c = _gasto(s, cat, D("100000"), date(2026, 3, 3), forma="credito", proveedor=prov)
    s.commit()
    cliente_web.post(f"/gastos/{a.id}", data={"accion": "pago", "pago_fecha": "2026-03-05",
                                              "pago_cuenta": banco.cuenta, "pago_valor": "400000"})
    r = cliente_web.post(f"/gastos/{a.id}", data=_datos(a, tipo_soporte="NC", referencia_id=b.id, subtotal="500000"),
                         follow_redirects=True)
    assert "elimínelos antes de cambiarla a nota crédito" in r.get_data(as_text=True)
    s.expire_all()
    a = s.get(Gasto, a.id)
    assert (a.tipo_soporte, a.total) == ("FE", D("1000000"))
    assert -saldo_cuenta(s, "2205") == _cxp(s) == D("2700000")
    # Sin pagos ni NC asociadas, la factura sí puede pasar a nota crédito
    c = s.get(Gasto, c.id)
    r = cliente_web.post(f"/gastos/{c.id}", data=_datos(c, tipo_soporte="NC", referencia_id=b.id))
    assert r.status_code == 302
    s.expire_all()
    assert s.get(Gasto, c.id).tipo_soporte == "NC"
    cuadra(s)
