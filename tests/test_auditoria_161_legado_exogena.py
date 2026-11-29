"""Segunda auditoría de la 1.6.0, grupo legado y exógena: bases que vienen de la 1.6.0 (NC de venta sin reversión
de reteIVA, NC de proveedor a crédito sobre facturas de contado) y saldos del 1009 (cifras ficticias)."""
from datetime import date
from decimal import Decimal

from app import cartera, contab, exogena, impuestos, informes, planeacion
from app.models import Asiento, Banco, CategoriaGasto, DocumentoVenta, Gasto, Movimiento, PagoImpuesto, Tercero
from app.reportes import saldo_cuenta
from tests.test_auditoria_160_ventas import _cliente, _doc, _recaudo, _venta
from tests.test_auditoria_160_ventas_rev import _guardar, _nc_de_version_anterior
from tests.test_contabilidad import CLIENTE, cuadra, importar
from ubl import EMPRESA, documento, factura_venta

D = Decimal
ALERTA_NC = "factura(s) con nota(s) crédito sin reversar la reteIVA"


def _pago_2593(s, anio, bimestre, fecha, simple="100000", iva="0"):
    p = PagoImpuesto(formulario="2593", anio=anio, bimestre=bimestre, fecha=fecha, valor_simple=D(simple),
                     valor_iva=D(iva), banco=s.query(Banco).first())
    s.add(p)
    s.flush()
    contab.contabilizar_pago_impuesto(s, p, forzar=True)
    s.commit()
    return p


def _lineas(s, origen, cuenta):
    return [(l.debito, l.credito) for l in s.query(Movimiento).join(Asiento)
            .filter(Asiento.origen == origen, Movimiento.cuenta == cuenta)]


def _base_migrada_con_nc_en_anio_cerrado(cliente_web, s):
    """FV-4 de junio de 2025 con NC-4 de julio registrada por la 1.6.0 (sin reversión), 2025 cerrado y la
    contabilidad bloqueada hasta el 31/01/2026 por los 2593."""
    c = _cliente(s, rete=True)
    _venta(cliente_web, c, "FV-4", "2025-06-02", 10_000_000, 1_900_000)
    fv = _doc(s, "FV-4")
    assert fv.reteiva_valor == D("285000")
    _venta(cliente_web, c, "NC-4", "2025-07-01", 2_000_000, 380_000, tipo="NC", referencia_id=fv.id)
    _nc_de_version_anterior(s, _doc(s, "NC-4"))
    planeacion.cerrar_anio(s, 2025)
    contab.set_config(s, "periodo_bloqueado_hasta", "2026-01-31")
    s.commit()
    assert cartera.reversion_pendiente(s, _doc(s, "FV-4"))
    return c, fv


# ------------------------------------------------------------------ 7: NC nueva sobre una factura con NC antigua

def test_7_nc_nueva_en_periodo_abierto_sobre_factura_con_nc_antigua_pendiente(cliente_web, s):
    c, fv = _base_migrada_con_nc_en_anio_cerrado(cliente_web, s)
    html = _venta(cliente_web, c, "NC-5", "2026-04-01", 1_000_000, 190_000, tipo="NC", referencia_id=fv.id)
    assert "NC-5 registrada" in html and "No se pudo registrar" not in html
    s.expire_all()
    nc4, nc5 = _doc(s, "NC-4"), _doc(s, "NC-5")
    # La NC antigua del año cerrado no se toca; la nueva reversa, en su fecha, toda la reteIVA que corresponde
    # después de las dos notas: 285.000 − 15 % × (1.900.000 − 570.000) = 85.500
    assert nc4.reteiva_reversada == 0 and nc4.reteiva_reversada_fecha is None
    assert nc5.reteiva_reversada == D("85500") and nc5.reteiva_reversada_fecha == date(2026, 4, 1)
    assert s.query(Asiento).filter_by(origen=f"venta:{nc4.id}", tipo="RI").count() == 0
    ri = s.query(Asiento).filter_by(origen=f"venta:{nc5.id}", tipo="RI").one()
    assert ri.fecha == date(2026, 4, 1)
    fv = _doc(s, "FV-4")
    assert cartera.saldo_documento(s, fv) == D("11900000") - D("285000") - D("2380000") - D("1190000") + D("85500")
    assert cartera.reteiva_neta(s, fv) == D("199500")
    assert impuestos.resumen_iva_bimestre(s, 2026, 2).reteiva == D("-85500")
    assert saldo_cuenta(s, contab.CTA_CLIENTES) == cartera.saldo_documento(s, fv)
    # La reversión quedó completa (en la NC nueva): el inicio ya no la reporta como pendiente
    assert ALERTA_NC not in cliente_web.get("/").get_data(as_text=True)
    cuadra(s)


def test_7_eliminar_la_nc_nueva_deja_la_antigua_como_estaba(cliente_web, s):
    c, fv = _base_migrada_con_nc_en_anio_cerrado(cliente_web, s)
    _venta(cliente_web, c, "NC-5", "2026-04-01", 1_000_000, 190_000, tipo="NC", referencia_id=fv.id)
    nc5 = _doc(s, "NC-5")
    r = cliente_web.post(f"/ventas/{nc5.id}", data={"accion": "eliminar"}, follow_redirects=True)
    assert "Documento eliminado" in r.get_data(as_text=True)
    s.expire_all()
    assert s.query(DocumentoVenta).filter_by(numero="NC-5").count() == 0
    assert _doc(s, "NC-4").reteiva_reversada == 0
    assert ALERTA_NC in cliente_web.get("/").get_data(as_text=True)
    cuadra(s)


def test_7_anular_la_nc_nueva_deja_la_antigua_como_estaba(cliente_web, s):
    c, fv = _base_migrada_con_nc_en_anio_cerrado(cliente_web, s)
    _venta(cliente_web, c, "NC-5", "2026-04-01", 1_000_000, 190_000, tipo="NC", referencia_id=fv.id)
    nc5 = _doc(s, "NC-5")
    assert nc5.reteiva_reversada == D("85500")
    html = _guardar(cliente_web, nc5, anulada="on")
    assert "Cambios guardados" in html and "No se pudo guardar" not in html
    s.expire_all()
    nc4, nc5 = _doc(s, "NC-4"), _doc(s, "NC-5")
    assert nc5.anulada is True
    assert s.query(Asiento).filter_by(origen=f"venta:{nc5.id}").count() == 0
    # La NC antigua del año cerrado sigue como estaba (pendiente) y el inicio lo vuelve a avisar
    assert nc4.reteiva_reversada == 0 and nc4.reteiva_reversada_fecha is None
    fv = _doc(s, "FV-4")
    assert cartera.reteiva_neta(s, fv) == D("285000")
    assert impuestos.resumen_iva_bimestre(s, 2026, 2).reteiva == 0
    assert ALERTA_NC in cliente_web.get("/").get_data(as_text=True)
    cuadra(s)


def test_7_nc_importada_en_periodo_abierto_sobre_factura_con_nc_antigua_pendiente(cliente_web, s):
    s.add(Tercero(nit=CLIENTE[0], dv=CLIENTE[1], nombre=CLIENTE[2], es_cliente=True, aplica_reteiva=True))
    s.commit()
    importar(s, "f.xml", factura_venta("ALC-1", "2025-06-02", CLIENTE, 10_000_000))
    fv = _doc(s, "ALC-1")
    nc = documento(tipo="CreditNote", numero="NC-1", cufe="cufe-nc-1", fecha="2025-07-01", emisor=EMPRESA,
                   receptor=CLIENTE, base=2_000_000, iva=380_000, referencia=("ALC-1", "cufe-alc-1"))
    assert importar(s, "nc1.xml", nc)[0].ok
    _nc_de_version_anterior(s, _doc(s, "NC-1"))
    planeacion.cerrar_anio(s, 2025)
    contab.set_config(s, "periodo_bloqueado_hasta", "2026-01-31")
    s.commit()
    nc = documento(tipo="CreditNote", numero="NC-2", cufe="cufe-nc-2", fecha="2026-04-01", emisor=EMPRESA,
                   receptor=CLIENTE, base=1_000_000, iva=190_000, referencia=("ALC-1", "cufe-alc-1"))
    res = importar(s, "nc2.xml", nc)
    assert res[0].ok, res[0].mensaje
    s.expire_all()
    assert _doc(s, "NC-1").reteiva_reversada == 0
    assert _doc(s, "NC-2").reteiva_reversada == D("85500")
    assert cartera.reteiva_neta(s, fv) == D("199500")
    cuadra(s)


# ------------------------------------------------------------------ 9: reversión en un bimestre ya declarado

def test_9_completar_la_reversion_recontabiliza_el_2593_del_bimestre(cliente_web, s):
    c = _cliente(s, rete=True)
    _venta(cliente_web, c, "FV-1", "2025-02-10", 1_000_000, 190_000)
    fv = _doc(s, "FV-1")
    _venta(cliente_web, c, "NC-1", "2025-03-05", 500_000, 95_000, tipo="NC", referencia_id=fv.id)
    _nc_de_version_anterior(s, _doc(s, "NC-1"))
    p1 = _pago_2593(s, 2025, 1, date(2025, 3, 10))
    p2 = _pago_2593(s, 2025, 2, date(2025, 5, 15))
    assert _lineas(s, f"impuesto:{p1.id}", contab.CTA_RETEIVA) == [(0, D("28500"))]
    assert _lineas(s, f"impuesto:{p2.id}", contab.CTA_RETEIVA) == []  # la 1.6.0 no reversaba
    contab.set_config(s, "periodo_bloqueado_hasta", "2025-05-15")
    s.commit()
    # Lo que sugiere el inicio: desbloquear y guardar de nuevo la factura
    assert ALERTA_NC in cliente_web.get("/").get_data(as_text=True)
    contab.set_config(s, "periodo_bloqueado_hasta", "")
    s.commit()
    assert "Cambios guardados" in _guardar(cliente_web, _doc(s, "FV-1"))
    s.expire_all()
    assert _doc(s, "NC-1").reteiva_reversada == D("14250")
    assert impuestos.resumen_iva_bimestre(s, 2025, 2).reteiva == D("-14250")
    # El 2593 del bimestre de la NC recoge la reversión, como en una base creada con la versión nueva
    assert _lineas(s, f"impuesto:{p2.id}", contab.CTA_RETEIVA) == [(D("14250"), 0)]
    corte = date(2025, 12, 31)
    assert saldo_cuenta(s, contab.CTA_RETEIVA, corte) == 0
    assert saldo_cuenta(s, contab.CTA_IVA_GENERADO, corte) == -(D("190000") - D("95000") - D("14250"))
    assert ALERTA_NC not in cliente_web.get("/").get_data(as_text=True)
    cuadra(s)


def test_9_reparacion_al_arrancar_recontabiliza_el_2593_del_bimestre(cliente_web, s):
    from app import _reparaciones_al_actualizar
    c = _cliente(s, rete=True)
    _venta(cliente_web, c, "FV-1", "2026-03-10", 1_000_000, 190_000)
    _venta(cliente_web, c, "NC-1", "2026-03-20", 500_000, 95_000, tipo="NC", referencia_id=_doc(s, "FV-1").id)
    _nc_de_version_anterior(s, _doc(s, "NC-1"))
    p = _pago_2593(s, 2026, 2, date(2026, 5, 15))
    assert _lineas(s, f"impuesto:{p.id}", contab.CTA_RETEIVA) == [(0, D("28500"))]
    contab.set_config(s, "reparacion_reversion_reteiva", "")
    s.commit()
    _reparaciones_al_actualizar(s)
    s.expire_all()
    assert _doc(s, "NC-1").reteiva_reversada == D("14250")
    assert _lineas(s, f"impuesto:{p.id}", contab.CTA_RETEIVA) == [(0, D("14250"))]
    assert saldo_cuenta(s, contab.CTA_RETEIVA) == 0
    cuadra(s)


def _nc_con_2593_pagado(cliente_web, s):
    """FV-1 de marzo de 2026 con NC-1 que reversa 14.250 y el 2593 del bimestre 2 ya pagado con esa reversión."""
    c = _cliente(s, rete=True)
    _venta(cliente_web, c, "FV-1", "2026-03-10", 1_000_000, 190_000)
    _venta(cliente_web, c, "NC-1", "2026-03-20", 500_000, 95_000, tipo="NC", referencia_id=_doc(s, "FV-1").id)
    nc = _doc(s, "NC-1")
    assert nc.reteiva_reversada == D("14250")
    p = _pago_2593(s, 2026, 2, date(2026, 5, 15))
    assert _lineas(s, f"impuesto:{p.id}", contab.CTA_RETEIVA) == [(0, D("14250"))]
    assert impuestos.resumen_iva_bimestre(s, 2026, 2).reteiva == D("14250")
    assert saldo_cuenta(s, contab.CTA_RETEIVA) == 0
    return nc, p


def _verificar_2593_sin_la_nc(s, p):
    s.expire_all()
    # Sin la NC, el 2593 del bimestre reclasifica toda la reteIVA de la factura
    assert impuestos.resumen_iva_bimestre(s, 2026, 2).reteiva == D("28500")
    assert _lineas(s, f"impuesto:{p.id}", contab.CTA_RETEIVA) == [(0, D("28500"))]
    assert saldo_cuenta(s, contab.CTA_RETEIVA) == 0
    cuadra(s)


def test_9_eliminar_una_nc_con_reversion_recontabiliza_el_2593_del_bimestre(cliente_web, s):
    nc, p = _nc_con_2593_pagado(cliente_web, s)
    r = cliente_web.post(f"/ventas/{nc.id}", data={"accion": "eliminar"}, follow_redirects=True)
    assert "Documento eliminado" in r.get_data(as_text=True)
    _verificar_2593_sin_la_nc(s, p)


def test_9_anular_una_nc_con_reversion_recontabiliza_el_2593_del_bimestre(cliente_web, s):
    nc, p = _nc_con_2593_pagado(cliente_web, s)
    assert "Cambios guardados" in _guardar(cliente_web, nc, anulada="on")
    _verificar_2593_sin_la_nc(s, p)
    # Al quitar la anulación la NC vuelve a reversar y el 2593 la recoge otra vez
    assert "Cambios guardados" in _guardar(cliente_web, _doc(s, "NC-1"))
    s.expire_all()
    assert _doc(s, "NC-1").reteiva_reversada == D("14250")
    assert _lineas(s, f"impuesto:{p.id}", contab.CTA_RETEIVA) == [(0, D("14250"))]
    assert saldo_cuenta(s, contab.CTA_RETEIVA) == 0
    cuadra(s)


# ------------------------------------------------------------------ 10: NC de proveedor de la 1.6.0

def test_10_nc_de_proveedor_a_credito_sobre_factura_de_contado_se_marca_y_se_corrige(cliente_web, s):
    from app import _reparaciones_al_actualizar
    banco = s.query(Banco).first()
    cat = s.query(CategoriaGasto).filter_by(cuenta="519530").one()
    prov = Tercero(nit="800111333", nombre="Proveedor 800111333", es_proveedor=True)
    otro = Tercero(nit="800111444", nombre="Proveedor 800111444", es_proveedor=True)
    s.add_all([prov, otro])
    s.flush()
    contado = Gasto(tipo_soporte="FE", numero="P-9", fecha=date(2026, 5, 1), proveedor=prov, categoria=cat,
                    subtotal=D("500000"), iva=D("95000"), total=D("595000"), forma_pago="contado",
                    cuenta_pago=banco.cuenta)
    credito = Gasto(tipo_soporte="FE", numero="P-10", fecha=date(2026, 5, 2), proveedor=otro, categoria=cat,
                    subtotal=D("1000000"), iva=D("190000"), total=D("1190000"), forma_pago="credito")
    s.add_all([contado, credito])
    s.flush()
    # Así importaba la 1.6.0 cualquier NC de proveedor: a crédito y revisada, aunque la factura fuera de contado
    nc = Gasto(tipo_soporte="NC", numero="PNC-9", fecha=date(2026, 5, 10), proveedor=prov, categoria=cat,
               subtotal=D("100000"), iva=D("19000"), total=D("119000"), forma_pago="credito", referencia=contado,
               origen="xml", revisado=True)
    s.add(nc)
    s.flush()
    for g in (contado, credito, nc):
        contab.contabilizar_gasto(s, g)
    s.commit()
    corte = date(2026, 12, 31)
    assert saldo_cuenta(s, contab.CTA_PROVEEDORES, corte) == D("-1071000")  # no coincide con las cuentas por pagar
    _reparaciones_al_actualizar(s)
    s.expire_all()
    nc = s.query(Gasto).filter_by(numero="PNC-9").one()
    assert nc.revisado is False
    html = cliente_web.get("/").get_data(as_text=True)
    assert "nota(s) crédito de proveedor registrada(s) por pagar sobre facturas de contado" in html
    # Se corrige desde Revisar gastos: la NC pasa a reintegro al banco
    r = cliente_web.post("/gastos/revisar", data={"id": nc.id, f"ok_{nc.id}": "on", f"categoria_{nc.id}": cat.id,
                                                  f"iva_{nc.id}": "on", f"forma_{nc.id}": "contado",
                                                  f"cuenta_{nc.id}": banco.cuenta}, follow_redirects=True)
    assert "1 gasto(s) revisado(s)" in r.get_data(as_text=True)
    s.expire_all()
    nc = s.query(Gasto).filter_by(numero="PNC-9").one()
    assert nc.forma_pago == "contado" and nc.cuenta_pago == banco.cuenta
    total_cxp = sum((saldo for _, saldo in informes.facturas_por_pagar(s, corte)), D(0))
    assert total_cxp == D("1190000")
    assert saldo_cuenta(s, contab.CTA_PROVEEDORES, corte) == -total_cxp
    assert "sobre facturas de contado" not in cliente_web.get("/").get_data(as_text=True)
    # Idempotente: un nuevo arranque no vuelve a marcarla
    _reparaciones_al_actualizar(s)
    s.expire_all()
    assert s.query(Gasto).filter_by(numero="PNC-9").one().revisado is True
    cuadra(s)


# ------------------------------------------------------------------ 4: 1009 con anticipos y reembolsos al socio

def _escenario_1009(cliente_web, s, socio=True):
    c = _cliente(s, nit="800555777")
    _recaudo(cliente_web, s, c, "2026-11-20", 3_000_000)  # anticipo sin aplicar
    papeleria = Tercero(nit="800222333", dv="1", nombre="PAPELERIA FICTICIA S.A.S.", es_proveedor=True)
    s.add(papeleria)
    s.flush()
    t_socio = None
    if socio:
        t_socio = Tercero(nit="79111222", tipo_doc="13", nombre="Socio Ficticio", primer_apellido="Ficticio",
                          primer_nombre="Socio")
        s.add(t_socio)
        s.flush()
        contab.set_config(s, "socio_tercero_id", str(t_socio.id))
    s.commit()
    cat = s.query(CategoriaGasto).filter_by(cuenta="519530").one()
    r = cliente_web.post("/gastos/nuevo", data={"tipo_soporte": "FE", "numero": "P-1", "fecha": "2026-11-15",
                                                "categoria_id": cat.id, "proveedor_id": papeleria.id,
                                                "subtotal": "100000", "iva": "19000", "iva_descontable": "on",
                                                "forma_pago": "contado", "cuenta_pago": contab.CTA_SOCIOS})
    assert r.status_code == 302
    return c, papeleria, t_socio


def test_4_1009_incluye_anticipos_de_clientes_y_reembolsos_al_socio(cliente_web, s):
    c, papeleria, socio = _escenario_1009(cliente_web, s)
    assert saldo_cuenta(s, "2805", date(2026, 12, 31)) == D("-3000000")
    assert saldo_cuenta(s, contab.CTA_SOCIOS, date(2026, 12, 31)) == D("-119000")
    # El pasivo con el socio queda en el auxiliar bajo el socio, no bajo el proveedor
    g = s.query(Gasto).filter_by(numero="P-1").one()
    linea = (s.query(Movimiento).join(Asiento)
             .filter(Asiento.origen == f"gasto:{g.id}", Movimiento.cuenta == contab.CTA_SOCIOS).one())
    assert linea.tercero_id == socio.id
    hojas, incompletos = exogena.generar(s, 2026)
    filas = {(f[0], f[2]): f[-1] for f in hojas["1009 Cuentas por pagar"][1]}
    assert filas == {("2206", c.nit): D("3000000"), ("2202", socio.nit): D("119000")}
    cuadra(s)


def test_4_1009_sin_socio_configurado_avisa(cliente_web, s):
    _escenario_1009(cliente_web, s, socio=False)
    hojas, incompletos = exogena.generar(s, 2026)
    filas = {(f[0], f[2]): f[-1] for f in hojas["1009 Cuentas por pagar"][1]}
    assert ("2206", "800555777") in filas
    assert not any(c == "2202" for c, _ in filas)
    assert any("235505" in t.nombre and "socio" in t.nombre for t, _ in incompletos)


def test_4_socio_se_elige_en_configuracion(cliente_web, s):
    socio = Tercero(nit="79111222", tipo_doc="13", nombre="Socio Ficticio")
    s.add(socio)
    s.commit()
    assert "Socio que paga gastos de su bolsillo" in cliente_web.get("/configuracion/").get_data(as_text=True)
    cliente_web.post("/configuracion/", data={"accion": "empresa", "socio_tercero_id": str(socio.id)})
    s.expire_all()
    assert contab.socio_id(s) == socio.id
    html = cliente_web.post("/configuracion/", data={"accion": "empresa", "socio_tercero_id": "99999"},
                            follow_redirects=True).get_data(as_text=True)
    assert "El socio elegido no existe" in html
    s.expire_all()
    assert contab.socio_id(s) == socio.id


def test_4_gasto_antiguo_del_socio_en_periodo_bloqueado_conserva_su_tercero(cliente_web, s):
    _, papeleria, _ = _escenario_1009(cliente_web, s, socio=False)
    socio = Tercero(nit="79111222", tipo_doc="13", nombre="Socio Ficticio")
    s.add(socio)
    s.flush()
    contab.set_config(s, "socio_tercero_id", str(socio.id))
    contab.set_config(s, "periodo_bloqueado_hasta", "2026-11-30")
    s.commit()
    g = s.query(Gasto).filter_by(numero="P-1").one()
    contab.contabilizar_gasto(s, g)  # no cuenta como modificación del periodo bloqueado
    s.commit()
    linea = (s.query(Movimiento).join(Asiento)
             .filter(Asiento.origen == f"gasto:{g.id}", Movimiento.cuenta == contab.CTA_SOCIOS).one())
    assert linea.tercero_id == papeleria.id
    # El 1009 lo reporta igual a nombre del socio: se toma el saldo completo de la 235505
    filas = {(f[0], f[2]): f[-1] for f in exogena.generar(s, 2026)[0]["1009 Cuentas por pagar"][1]}
    assert filas[("2202", socio.nit)] == D("119000")
    assert ("2201", papeleria.nit) not in filas
