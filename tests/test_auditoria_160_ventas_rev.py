"""Revisión de las correcciones de ventas de la 1.6.0: reversión de reteIVA por notas crédito, bases anteriores,
anticipos en compras importadas, estado de cuenta y mensaje de rechazo de la NC."""
from datetime import date
from decimal import Decimal

from app import cartera, contab, impuestos
from app.models import Asiento, Banco, DocumentoVenta, Gasto, Tercero
from app.reportes import saldo_cuenta
from tests.test_auditoria_160_ventas import _cliente, _con_anticipo_xml, _doc, _recaudo, _venta
from tests.test_contabilidad import ARRENDADOR, CLIENTE, cuadra, importar
from ubl import EMPRESA, documento, factura_venta

D = Decimal


def _guardar(cw, doc, **campos):
    """Guarda la factura desde su pantalla con la reteIVA actual (y los cambios indicados)."""
    datos = {"accion": "guardar", "vencimiento": doc.vencimiento.isoformat(), "notas": doc.notas or ""}
    if doc.reteiva_aplica:
        datos.update({"reteiva_aplica": "on", "reteiva_valor": str(doc.reteiva_valor),
                      "reteiva_fecha": (doc.reteiva_fecha or doc.fecha).isoformat()})
    if doc.cert_recibido:
        datos["cert_recibido"] = "on"
    datos.update(campos)
    return cw.post(f"/ventas/{doc.id}", data=datos, follow_redirects=True).get_data(as_text=True)


# ------------------------------------------------------------------ 1. reversión según el IVA vigente y la fecha

def test_reteiva_practicada_despues_de_una_nc_parcial_no_se_reversa(cliente_web, s):
    c = _cliente(s, rete=True)
    _venta(cliente_web, c, "FE-1", "2026-03-10", 10_000_000, 1_900_000)
    fv = _doc(s, "FE-1")
    _venta(cliente_web, c, "NC-1", "2026-03-20", 5_000_000, 950_000, tipo="NC", referencia_id=fv.id)
    # El cliente paga en abril y retiene el 15 % del IVA vigente después de la NC (certificado: 142.500)
    html = _guardar(cliente_web, fv, reteiva_valor="142500", reteiva_fecha="2026-04-05")
    assert "Cambios guardados" in html
    _recaudo(cliente_web, s, c, "2026-04-05", 5_807_500, **{str(fv.id): 5_807_500})
    s.expire_all()
    assert _doc(s, "NC-1").reteiva_reversada == 0
    assert cartera.saldo_documento(s, _doc(s, "FE-1")) == 0
    assert saldo_cuenta(s, contab.CTA_CLIENTES) == 0
    assert saldo_cuenta(s, contab.CTA_RETEIVA) == D("142500")
    assert impuestos.resumen_iva_bimestre(s, 2026, 2).reteiva == D("142500")
    cuadra(s)


def test_reteiva_posterior_a_la_nc_total_se_reversa_en_su_fecha(cliente_web, s):
    c = _cliente(s, rete=True)
    _venta(cliente_web, c, "FE-1", "2026-12-01", 1_000_000, 190_000)
    fv = _doc(s, "FE-1")
    _guardar(cliente_web, fv, reteiva_fecha="2027-01-15")
    _venta(cliente_web, c, "NC-1", "2026-12-20", 1_000_000, 190_000, tipo="NC", referencia_id=fv.id)
    s.expire_all()
    nc = _doc(s, "NC-1")
    assert nc.reteiva_reversada == D("28500") and nc.reteiva_reversada_fecha == date(2027, 1, 15)
    ri = s.query(Asiento).filter_by(origen=f"venta:{nc.id}", tipo="RI").one()
    assert ri.fecha == date(2027, 1, 15)  # la reversión no puede preceder a la retención
    corte = date(2026, 12, 31)
    fv = _doc(s, "FE-1")
    assert cartera.saldo_documento(s, fv, al=corte) == 0
    assert cartera.documentos_abiertos(s, c.id, al=corte) == []
    assert saldo_cuenta(s, contab.CTA_CLIENTES, corte) == 0
    assert saldo_cuenta(s, contab.CTA_RETEIVA, corte) == 0
    assert impuestos.resumen_iva_bimestre(s, 2026, 6).reteiva == 0
    assert impuestos.resumen_iva_bimestre(s, 2027, 1).reteiva == 0
    assert cartera.saldo_documento(s, fv) == 0
    assert saldo_cuenta(s, contab.CTA_CLIENTES) == 0 and saldo_cuenta(s, contab.CTA_RETEIVA) == 0
    assert "FE-1" not in cliente_web.get("/certificados").get_data(as_text=True)
    cuadra(s)


# ------------------------------------------------------------------ 2. bases anteriores y periodos bloqueados

def _nc_de_version_anterior(s, nc):
    """Deja la NC como la registraba la versión anterior: sin reversión de reteIVA."""
    nc.reteiva_reversada = D(0)
    nc.reteiva_reversada_fecha = None
    contab.contabilizar_venta(s, nc)
    s.commit()


def test_guardar_factura_con_nc_antigua_en_periodo_bloqueado(cliente_web, s):
    c = _cliente(s, rete=True)
    _venta(cliente_web, c, "FE-1", "2026-03-10", 1_000_000, 190_000)
    fv = _doc(s, "FE-1")
    _venta(cliente_web, c, "NC-1", "2026-03-20", 1_000_000, 190_000, tipo="NC", referencia_id=fv.id)
    _nc_de_version_anterior(s, _doc(s, "NC-1"))
    contab.set_config(s, "periodo_bloqueado_hasta", "2026-04-30")
    s.commit()
    html = _guardar(cliente_web, _doc(s, "FE-1"), cert_recibido="on")
    assert "Cambios guardados" in html and "No se pudo guardar" not in html
    s.expire_all()
    assert _doc(s, "FE-1").cert_recibido is True
    assert _doc(s, "NC-1").reteiva_reversada == 0  # el periodo bloqueado no se tocó
    # La NC sin reversar en el periodo bloqueado se avisa en el inicio
    assert "factura(s) con nota(s) crédito sin reversar la reteIVA" in cliente_web.get("/").get_data(as_text=True)
    # Al desbloquear, guardar la factura completa la reversión
    contab.set_config(s, "periodo_bloqueado_hasta", "")
    s.commit()
    _guardar(cliente_web, _doc(s, "FE-1"))
    s.expire_all()
    assert _doc(s, "NC-1").reteiva_reversada == D("28500")
    assert cartera.saldo_documento(s, _doc(s, "FE-1")) == 0
    assert "factura(s) con nota(s) crédito sin reversar la reteIVA" not in cliente_web.get("/").get_data(as_text=True)
    cuadra(s)


def test_reparacion_al_arrancar_de_nc_sin_reversion(cliente_web, s):
    from app import _reparaciones_al_actualizar
    c = _cliente(s, rete=True)
    _venta(cliente_web, c, "FE-1", "2026-01-10", 1_000_000, 190_000)
    _venta(cliente_web, c, "NC-1", "2026-01-20", 1_000_000, 190_000, tipo="NC", referencia_id=_doc(s, "FE-1").id)
    _venta(cliente_web, c, "FE-2", "2026-03-10", 1_000_000, 190_000)
    _venta(cliente_web, c, "NC-2", "2026-03-20", 500_000, 95_000, tipo="NC", referencia_id=_doc(s, "FE-2").id)
    _nc_de_version_anterior(s, _doc(s, "NC-1"))
    _nc_de_version_anterior(s, _doc(s, "NC-2"))
    contab.set_config(s, "periodo_bloqueado_hasta", "2026-02-28")
    contab.set_config(s, "reparacion_reversion_reteiva", "")
    s.commit()
    _reparaciones_al_actualizar(s)
    s.expire_all()
    assert contab.config(s, "reparacion_reversion_reteiva") == "si"
    assert _doc(s, "NC-2").reteiva_reversada == D("14250")  # fuera del periodo bloqueado: se repara
    assert _doc(s, "NC-1").reteiva_reversada == 0  # en el periodo bloqueado: se deja y se avisa
    html = cliente_web.get("/").get_data(as_text=True)
    assert "1 factura(s) con nota(s) crédito sin reversar la reteIVA" in html
    cuadra(s)


# ------------------------------------------------------------------ 3. anticipo en una compra importada

def test_compra_importada_con_anticipo_queda_a_credito_y_se_advierte(s):
    xml = documento(numero="FP-9", cufe="cufe-fp-9", fecha="2026-09-10", emisor=ARRENDADOR, receptor=EMPRESA,
                    base=1_000_000, iva=190_000, forma_pago="1")
    res = importar(s, "fp9.xml", _con_anticipo_xml(xml, 1_190_000, 595_000))
    assert res[0].ok, res[0].mensaje
    assert "anticipo de $ 595.000" in res[0].mensaje and "pago del gasto" in res[0].mensaje
    g = s.query(Gasto).filter_by(numero="FP-9").one()
    assert g.total == D("1190000") and g.forma_pago == "credito"
    # El banco no se acredita por el total: el anticipo y el resto se registran como pagos del gasto
    banco = s.query(Banco).first()
    assert saldo_cuenta(s, banco.cuenta) == 0
    cuadra(s)


# ------------------------------------------------------------------ 4. estado de cuenta: NC y abonos por separado

def test_estado_de_cuenta_separa_notas_credito_y_abonos(cliente_web, s):
    from app.routes.ventas import _estado_cuenta
    c = _cliente(s)
    _venta(cliente_web, c, "FE-1", "2026-09-10", 10_000_000, 1_900_000)
    fv = _doc(s, "FE-1")
    _venta(cliente_web, c, "NC-1", "2026-09-15", 5_000_000, 950_000, tipo="NC", referencia_id=fv.id)
    filas, total = _estado_cuenta(s, c, date(2026, 9, 30))
    assert filas[0]["notas"] == D("5950000") and filas[0]["abonos"] == 0 and total == D("5950000")
    _recaudo(cliente_web, s, c, "2026-10-05", 1_000_000, **{str(fv.id): 1_000_000})
    filas, total = _estado_cuenta(s, c, date(2026, 10, 31))
    assert filas[0]["notas"] == D("5950000") and filas[0]["abonos"] == D("1000000") and total == D("4950000")
    f = filas[0]
    assert f["total"] - f["reteiva"] - f["notas"] - f["abonos"] == f["saldo"]
    html = cliente_web.get(f"/cartera/{c.id}?corte=2026-10-31").get_data(as_text=True)
    assert "Notas crédito" in html and "Abonos" in html
    r = cliente_web.get(f"/cartera/{c.id}?corte=2026-10-31&pdf=1")
    assert r.status_code == 200 and r.data[:4] == b"%PDF"


def test_estado_de_cuenta_con_nc_que_reversa_reteiva(cliente_web, s):
    from app.routes.ventas import _estado_cuenta
    c = _cliente(s, rete=True)
    _venta(cliente_web, c, "FE-2", "2026-09-10", 1_000_000, 190_000)
    fv = _doc(s, "FE-2")
    _venta(cliente_web, c, "NC-2", "2026-09-15", 500_000, 95_000, tipo="NC", referencia_id=fv.id)
    filas, total = _estado_cuenta(s, c, date(2026, 9, 30))
    f = filas[0]
    assert f["reteiva"] == D("14250") and f["notas"] == D("595000") and f["abonos"] == 0
    assert f["total"] - f["reteiva"] - f["notas"] - f["abonos"] == f["saldo"] == D("580750")


# ------------------------------------------------------------------ 5. mensaje de rechazo de la NC

def test_mensaje_de_nc_rechazada_informa_el_saldo_real(cliente_web, s):
    c = _cliente(s, rete=True)
    _venta(cliente_web, c, "FE-1", "2026-09-01", 1_000_000, 190_000)
    fv = _doc(s, "FE-1")
    banco = s.query(Banco).first()
    cliente_web.post(f"/ventas/{fv.id}/pagar", data={"fecha": "2026-09-10", "banco_id": banco.id})
    assert cartera.saldo_documento(s, _doc(s, "FE-1")) == 0
    html = _venta(cliente_web, c, "NC-1", "2026-09-20", 1_000_000, 190_000, tipo="NC", referencia_id=fv.id)
    assert "supera el saldo pendiente de la factura FE-1 ($ 0)" in html
    assert s.query(DocumentoVenta).filter_by(tipo="NC").count() == 0


def test_mensaje_de_nc_importada_rechazada_informa_el_saldo_real(cliente_web, s):
    s.add(Tercero(nit=CLIENTE[0], dv=CLIENTE[1], nombre=CLIENTE[2], es_cliente=True, aplica_reteiva=True))
    s.commit()
    importar(s, "f.xml", factura_venta("ALC-1", "2026-09-01", CLIENTE, 1_000_000))
    fv = _doc(s, "ALC-1")
    assert fv.reteiva_valor == D("28500")
    banco = s.query(Banco).first()
    cliente_web.post(f"/ventas/{fv.id}/pagar", data={"fecha": "2026-09-10", "banco_id": banco.id})
    nc = documento(tipo="CreditNote", numero="NC-1", cufe="cufe-nc-1", fecha="2026-09-20", emisor=EMPRESA,
                   receptor=CLIENTE, base=1_000_000, iva=190_000, referencia=("ALC-1", "cufe-alc-1"))
    res = importar(s, "nc.xml", nc)
    assert not res[0].ok and "supera el saldo pendiente de la factura ALC-1 ($ 0)" in res[0].mensaje
