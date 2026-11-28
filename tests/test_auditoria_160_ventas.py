"""Hallazgos de la auditoría de la 1.6.0, grupo ventas: anticipos, notas crédito, reteIVA e importación de XML."""
import io
import zipfile
from datetime import date
from decimal import Decimal

from app import cartera, contab, impuestos
from app.dian_xml import digito_verificacion, leer_archivo, leer_xml, nit_limpio
from app.models import Asiento, Banco, CruceAnticipo, DocumentoVenta, Recaudo, Tercero
from app.reportes import saldo_cuenta
from tests.test_contabilidad import CLIENTE, GRAN_CONTRIBUYENTE, cuadra, importar
from ubl import EMPRESA, documento, factura_venta

D = Decimal


def _cliente(s, nit="800555111", rete=False):
    t = Tercero(nit=nit, nombre=f"Cliente {nit} S.A.S.", es_cliente=True, aplica_reteiva=rete, plazo_dias=30)
    s.add(t)
    s.commit()
    return t


def _venta(cw, cliente, numero, fecha, base, iva, tipo="FV", **kw):
    datos = {"tipo": tipo, "numero": numero, "fecha": fecha, "cliente_id": cliente.id, "base": str(base),
             "iva": str(iva), **kw}
    return cw.post("/ventas/nueva", data=datos, follow_redirects=True).get_data(as_text=True)


def _recaudo(cw, s, cliente, fecha, valor, **aplicar):
    banco = s.query(Banco).first()
    datos = {"guardar": "1", "cliente_id": cliente.id, "fecha": fecha, "banco_id": banco.id, "valor": str(valor),
             **{f"aplicar_{k}": str(v) for k, v in aplicar.items()}}
    return cw.post("/recaudos/nuevo", data=datos, follow_redirects=True).get_data(as_text=True)


def _doc(s, numero):
    return s.query(DocumentoVenta).filter_by(numero=numero).one()


# ------------------------------------------------------------------ anticipos (hallazgos 1, 26, 27 y 30)

def test_anticipo_se_cruza_con_fecha_propia_sin_reescribir_el_recaudo(cliente_web, s):
    c = _cliente(s)
    _recaudo(cliente_web, s, c, "2026-03-10", 5_000_000)
    rec = s.query(Recaudo).one()
    assert rec.sin_aplicar == D("5000000")
    contab.set_config(s, "periodo_bloqueado_hasta", "2026-04-30")
    s.commit()
    _venta(cliente_web, c, "ALC-1", "2026-06-05", 4_000_000, 760_000)
    fv = _doc(s, "ALC-1")
    # La pantalla del recaudo de marzo no ofrece la factura de junio
    html = cliente_web.get(f"/recaudos/{rec.id}").get_data(as_text=True)
    assert f"aplicar_{fv.id}" not in html
    # Cruce del anticipo desde la factura, con fecha de junio: el periodo bloqueado no se toca
    r = cliente_web.post(f"/ventas/{fv.id}/anticipo", data={"recaudo_id": rec.id, "valor": "4760000",
                                                             "fecha": "2026-06-05"}, follow_redirects=True)
    assert "Anticipo cruzado" in r.get_data(as_text=True)
    s.expire_all()
    cruce = s.query(CruceAnticipo).one()
    assert cruce.fecha == date(2026, 6, 5)
    asiento_rc = s.query(Asiento).filter_by(origen=f"recaudo:{rec.id}").one()
    assert asiento_rc.fecha == date(2026, 3, 10)
    assert [(m.cuenta, m.credito) for m in asiento_rc.lineas if m.credito] == [(contab.CTA_ANTICIPOS_CLIENTES,
                                                                                 D("5000000"))]
    asiento_ca = s.query(Asiento).filter_by(origen=f"cruce:{cruce.id}").one()
    assert asiento_ca.fecha == date(2026, 6, 5) and asiento_ca.tercero_id == c.id
    assert {(m.cuenta, m.debito, m.credito, m.tercero_id) for m in asiento_ca.lineas} == {
        (contab.CTA_ANTICIPOS_CLIENTES, D("4760000"), 0, c.id), (contab.CTA_CLIENTES, 0, D("4760000"), c.id)}
    # Los saldos de marzo no cambian; en junio la factura queda pagada y el anticipo baja a 240.000
    assert saldo_cuenta(s, contab.CTA_CLIENTES, date(2026, 3, 31)) == 0
    assert saldo_cuenta(s, contab.CTA_ANTICIPOS_CLIENTES, date(2026, 3, 31)) == D("-5000000")
    assert saldo_cuenta(s, contab.CTA_CLIENTES, date(2026, 6, 30)) == 0
    assert saldo_cuenta(s, contab.CTA_ANTICIPOS_CLIENTES, date(2026, 6, 30)) == D("-240000")
    assert cartera.saldo_documento(s, _doc(s, "ALC-1")) == 0
    assert cartera.anticipos_cliente(s, c.id) == D("240000")
    assert s.get(Recaudo, rec.id).sin_aplicar == D("240000")
    assert cartera.cartera_por_edades(s, date(2026, 6, 30))[1]["total"] == 0
    cuadra(s)


def test_recaudo_no_se_aplica_a_factura_posterior(cliente_web, s):
    c = _cliente(s)
    _recaudo(cliente_web, s, c, "2026-03-10", 1_190_000)
    rec = s.query(Recaudo).one()
    _venta(cliente_web, c, "ALC-2", "2026-05-05", 1_000_000, 190_000)
    fv = _doc(s, "ALC-2")
    banco = s.query(Banco).first()
    r = cliente_web.post(f"/recaudos/{rec.id}", data={"guardar": "1", "fecha": "2026-03-10", "banco_id": banco.id,
                                                       "valor": "1190000", f"aplicar_{fv.id}": "1190000"},
                         follow_redirects=True).get_data(as_text=True)
    assert "posterior al recaudo" in r
    s.expire_all()
    assert s.get(Recaudo, rec.id).aplicaciones == []
    # El pago rápido tampoco puede quedar con fecha anterior a la factura
    r = cliente_web.post(f"/ventas/{fv.id}/pagar", data={"fecha": "2026-05-01", "banco_id": banco.id},
                         follow_redirects=True).get_data(as_text=True)
    assert "anterior a la factura" in r
    assert s.query(Recaudo).count() == 1


def test_conciliacion_no_aplica_a_facturas_posteriores_al_movimiento(cliente_web, s):
    c = _cliente(s)
    _venta(cliente_web, c, "ALC-30", "2026-09-20", 1_000_000, 190_000)
    sugerencia, restante = cartera.aplicar_automatico(s, c.id, D("1190000"), hasta=date(2026, 8, 25))
    assert sugerencia == [] and restante == D("1190000")
    sugerencia, _ = cartera.aplicar_automatico(s, c.id, D("1190000"), hasta=date(2026, 9, 25))
    assert [d.numero for d, _, _ in sugerencia] == ["ALC-30"]


def test_validaciones_y_eliminacion_del_cruce(cliente_web, s):
    c = _cliente(s)
    otro = _cliente(s, nit="800555222")
    _recaudo(cliente_web, s, c, "2026-05-10", 1_000_000)
    rec = s.query(Recaudo).one()
    _venta(cliente_web, c, "ALC-3", "2026-05-02", 1_000_000, 190_000)
    _venta(cliente_web, otro, "ALC-4", "2026-05-20", 1_000_000, 190_000)
    fv, ajena = _doc(s, "ALC-3").id, _doc(s, "ALC-4").id
    rec_id, c_id = rec.id, c.id

    def cruzar(doc_id, valor, fecha):
        return cliente_web.post(f"/ventas/{doc_id}/anticipo", data={"recaudo_id": rec_id, "valor": str(valor),
                                                                     "fecha": fecha},
                                follow_redirects=True).get_data(as_text=True)
    assert "anterior al recaudo" in cruzar(fv, 500_000, "2026-05-05")
    assert "supera el anticipo disponible" in cruzar(fv, 1_000_001, "2026-05-10")
    assert "mismo cliente" in cruzar(ajena, 100_000, "2026-05-25")
    assert s.query(CruceAnticipo).count() == 0
    assert "Anticipo cruzado" in cruzar(fv, 1_000_000, "2026-05-10")
    cruce_id = s.query(CruceAnticipo).one().id
    assert cartera.saldo_documento(s, _doc(s, "ALC-3")) == D("190000")
    # El recaudo con cruces no se elimina, y al editarlo no puede bajar de lo ya cruzado
    r = cliente_web.post(f"/recaudos/{rec_id}/eliminar", follow_redirects=True).get_data(as_text=True)
    assert "cruces de anticipo" in r and s.query(Recaudo).count() == 1
    banco_id = s.query(Banco).first().id
    r = cliente_web.post(f"/recaudos/{rec_id}", data={"guardar": "1", "fecha": "2026-05-10", "banco_id": banco_id,
                                                       "valor": "900000"}, follow_redirects=True).get_data(as_text=True)
    assert "supera el valor recibido" in r
    r = cliente_web.post(f"/recaudos/{rec_id}", data={"guardar": "1", "fecha": "2026-05-12", "banco_id": banco_id,
                                                       "valor": "1000000"}, follow_redirects=True).get_data(as_text=True)
    assert "posterior a los cruces" in r
    s.expire_all()
    assert s.get(Recaudo, rec_id).valor == D("1000000") and s.get(Recaudo, rec_id).fecha == date(2026, 5, 10)
    # La factura muestra el cruce; eliminarlo deja la factura y el anticipo como estaban
    assert "Anticipo cruzado el" in cliente_web.get(f"/ventas/{fv}").get_data(as_text=True)
    cliente_web.post(f"/cruces/{cruce_id}/eliminar", follow_redirects=True)
    s.expire_all()
    assert s.query(CruceAnticipo).count() == 0
    assert s.query(Asiento).filter_by(origen=f"cruce:{cruce_id}").count() == 0
    assert cartera.saldo_documento(s, _doc(s, "ALC-3")) == D("1190000")
    assert cartera.anticipos_cliente(s, c_id) == D("1000000")
    assert "Cruzar anticipo" in cliente_web.get(f"/ventas/{fv}").get_data(as_text=True)
    cuadra(s)


def test_base_caja_anticipo_cuenta_en_el_bimestre_del_cruce(cliente_web, s):
    contab.set_config(s, "simple_base", "caja")
    c = _cliente(s)
    _recaudo(cliente_web, s, c, "2026-03-15", 1_190_000)
    rec = s.query(Recaudo).one()
    _venta(cliente_web, c, "ALC-5", "2026-05-10", 1_000_000, 190_000)
    fv = _doc(s, "ALC-5")
    cliente_web.post(f"/ventas/{fv.id}/anticipo", data={"recaudo_id": rec.id, "valor": "1190000",
                                                         "fecha": "2026-05-10"})
    s.expire_all()
    assert impuestos.ingresos_brutos(s, date(2026, 3, 1), date(2026, 4, 30)) == 0
    assert impuestos.ingresos_brutos(s, date(2026, 5, 1), date(2026, 6, 30)) == D("1000000")


# ------------------------------------------------------------------ PrepaidAmount (hallazgo 23)

def _con_anticipo_xml(xml, total, prepagado):
    pagar = total - prepagado
    return xml.replace(f'<cbc:PayableAmount currencyID="COP">{total}.00</cbc:PayableAmount>',
                       f'<cbc:PrepaidAmount currencyID="COP">{prepagado}.00</cbc:PrepaidAmount>'
                       f'<cbc:PayableAmount currencyID="COP">{pagar}.00</cbc:PayableAmount>')


def test_factura_con_prepaid_amount_registra_el_total_y_cruza_el_anticipo(cliente_web, s):
    interno = documento(numero="FE100", cufe="cufe-fe100", fecha="2026-11-10", emisor=EMPRESA, receptor=CLIENTE,
                        base=1_000_000, iva=190_000)
    interno = _con_anticipo_xml(interno, 1_190_000, 595_000)
    doc = leer_xml(interno)
    assert doc.total == D("1190000") and doc.anticipo == D("595000")
    c = s.query(Tercero).filter_by(nit=CLIENTE[0]).first() or _cliente(s, nit=CLIENTE[0])
    _recaudo(cliente_web, s, c, "2026-10-20", 595_000)
    res = importar(s, "fe100.xml", interno)
    assert res[0].ok, res[0].mensaje
    v = _doc(s, "FE100")
    assert v.total == D("1190000") and v.ingreso == D("1000000")
    assert impuestos.ingresos_brutos(s, date(2026, 11, 1), date(2026, 12, 31), base="causacion") == D("1000000")
    assert sum(x.valor for x in v.cruces) == D("595000")
    assert cartera.saldo_documento(s, v) == D("595000")
    assert cartera.anticipos_cliente(s, c.id) == 0
    assert "anticipo" in res[0].mensaje
    cuadra(s)


def test_prepaid_sin_anticipo_registrado_se_advierte(s):
    interno = documento(numero="FE101", cufe="cufe-fe101", fecha="2026-11-10", emisor=EMPRESA, receptor=CLIENTE,
                        base=1_000_000, iva=190_000)
    res = importar(s, "fe101.xml", _con_anticipo_xml(interno, 1_190_000, 595_000))
    assert res[0].ok and "registre el recaudo del anticipo" in res[0].mensaje
    assert _doc(s, "FE101").total == D("1190000")


# ------------------------------------------------------------------ notas crédito (hallazgos 24, 25 y 59)

def test_nc_importada_no_supera_el_saldo_de_la_factura(cliente_web, s):
    importar(s, "f.xml", factura_venta("ALC-1", "2026-09-01", CLIENTE, 1_000_000))
    fv = _doc(s, "ALC-1")
    banco = s.query(Banco).first()
    cliente_web.post(f"/ventas/{fv.id}/pagar", data={"fecha": "2026-09-10", "banco_id": banco.id})
    nc = documento(tipo="CreditNote", numero="NC-1", cufe="cufe-nc-1", fecha="2026-09-20", emisor=EMPRESA,
                   receptor=CLIENTE, base=1_000_000, iva=190_000, referencia=("ALC-1", "cufe-alc-1"))
    res = importar(s, "nc.xml", nc)
    assert not res[0].ok and "supera el saldo" in res[0].mensaje
    assert s.query(DocumentoVenta).filter_by(tipo="NC").count() == 0
    assert cartera.saldo_documento(s, fv) == 0
    assert saldo_cuenta(s, contab.CTA_CLIENTES) == 0


def test_nc_importada_por_numero_solo_busca_facturas_del_mismo_cliente(s):
    importar(s, "f.xml", factura_venta("ALC-8", "2026-09-01", GRAN_CONTRIBUYENTE, 1_000_000))
    nc = documento(tipo="CreditNote", numero="NC-8", cufe="cufe-nc-8", fecha="2026-09-20", emisor=EMPRESA,
                   receptor=CLIENTE, base=100_000, iva=19_000, referencia=("ALC-8", ""))
    res = importar(s, "nc.xml", nc)
    assert not res[0].ok and s.query(DocumentoVenta).filter_by(tipo="NC").count() == 0


def test_nc_importada_sobre_factura_anulada_se_rechaza(cliente_web, s):
    importar(s, "f.xml", factura_venta("ALC-6", "2026-09-01", CLIENTE, 1_000_000))
    fv = _doc(s, "ALC-6")
    fv.anulada = True
    contab.contabilizar_venta(s, fv)
    s.commit()
    nc = documento(tipo="CreditNote", numero="NC-6", cufe="cufe-nc-6", fecha="2026-09-20", emisor=EMPRESA,
                   receptor=CLIENTE, base=100_000, iva=19_000, referencia=("ALC-6", "cufe-alc-6"))
    res = importar(s, "nc.xml", nc)
    assert not res[0].ok and "anulada" in res[0].mensaje


def test_nc_total_reversa_la_reteiva_de_la_factura(cliente_web, s):
    c = _cliente(s, rete=True)
    _venta(cliente_web, c, "FE-1", "2026-03-10", 10_000_000, 1_900_000)
    fv = _doc(s, "FE-1")
    assert fv.reteiva_valor == D("285000")
    html = _venta(cliente_web, c, "NC-1", "2026-03-20", 10_000_000, 1_900_000, tipo="NC", referencia_id=fv.id)
    assert "supera el saldo" not in html
    s.expire_all()
    nc = _doc(s, "NC-1")
    assert nc.reteiva_reversada == D("285000")
    fv = _doc(s, "FE-1")
    assert cartera.saldo_documento(s, fv) == 0
    assert saldo_cuenta(s, contab.CTA_CLIENTES) == 0
    assert saldo_cuenta(s, contab.CTA_RETEIVA) == 0
    r = impuestos.resumen_iva_bimestre(s, 2026, 2)
    assert r.iva_generado_neto == 0 and r.reteiva == 0 and r.neto == 0
    # Sin certificado pendiente por una retención que se reversó
    assert "FE-1" not in cliente_web.get("/certificados").get_data(as_text=True)
    assert "certificado(s) de reteIVA" not in cliente_web.get("/").get_data(as_text=True)
    # Una NC adicional ya no cabe: la factura quedó en cero
    html = _venta(cliente_web, c, "NC-2", "2026-03-25", 100_000, 19_000, tipo="NC", referencia_id=fv.id)
    assert "supera el saldo" in html
    cuadra(s)


def test_nc_parcial_reversa_la_reteiva_proporcional_en_su_bimestre(cliente_web, s):
    c = _cliente(s, rete=True)
    _venta(cliente_web, c, "FE-2", "2026-03-10", 1_000_000, 190_000)
    fv = _doc(s, "FE-2")
    _venta(cliente_web, c, "NC-3", "2026-05-04", 500_000, 95_000, tipo="NC", referencia_id=fv.id)
    s.expire_all()
    nc = _doc(s, "NC-3")
    assert nc.reteiva_reversada == D("14250")
    assert cartera.saldo_documento(s, _doc(s, "FE-2")) == D("1161500") - D("580750")
    assert impuestos.resumen_iva_bimestre(s, 2026, 2).reteiva == D("28500")
    assert impuestos.resumen_iva_bimestre(s, 2026, 3).reteiva == D("-14250")
    assert saldo_cuenta(s, contab.CTA_RETEIVA) == D("14250")
    assert saldo_cuenta(s, contab.CTA_CLIENTES) == D("580750")
    html = cliente_web.get("/impuestos/iva/2026/3").get_data(as_text=True)
    assert "Reversión por nota crédito" in html
    assert cliente_web.get("/impuestos/iva/2026/3?xlsx=1").status_code == 200
    assert "ReteIVA reversada por la NC NC-3" in cliente_web.get(f"/ventas/{fv.id}").get_data(as_text=True)
    # El resto de la NC deja la factura en cero y la reteIVA completamente reversada
    _venta(cliente_web, c, "NC-4", "2026-05-10", 500_000, 95_000, tipo="NC", referencia_id=fv.id)
    s.expire_all()
    assert cartera.saldo_documento(s, _doc(s, "FE-2")) == 0
    assert saldo_cuenta(s, contab.CTA_RETEIVA) == 0 and saldo_cuenta(s, contab.CTA_CLIENTES) == 0
    # Eliminar la última NC vuelve a dejar la reversión proporcional
    nc4 = _doc(s, "NC-4")
    cliente_web.post(f"/ventas/{nc4.id}", data={"accion": "eliminar"})
    s.expire_all()
    assert saldo_cuenta(s, contab.CTA_RETEIVA) == D("14250")
    cuadra(s)


def test_nc_importada_total_reversa_la_reteiva(s):
    s.add(Tercero(nit=GRAN_CONTRIBUYENTE[0], dv=GRAN_CONTRIBUYENTE[1], nombre=GRAN_CONTRIBUYENTE[2], es_cliente=True,
                  aplica_reteiva=True))
    s.commit()
    importar(s, "f.xml", factura_venta("ALC-9", "2026-09-01", GRAN_CONTRIBUYENTE, 1_000_000, reteiva=28500))
    nc = documento(tipo="CreditNote", numero="NC-9", cufe="cufe-nc-9", fecha="2026-09-20", emisor=EMPRESA,
                   receptor=GRAN_CONTRIBUYENTE, base=1_000_000, iva=190_000, referencia=("ALC-9", "cufe-alc-9"))
    res = importar(s, "nc.xml", nc)
    assert res[0].ok, res[0].mensaje
    assert cartera.saldo_documento(s, _doc(s, "ALC-9")) == 0
    assert saldo_cuenta(s, contab.CTA_RETEIVA) == 0 and saldo_cuenta(s, contab.CTA_CLIENTES) == 0
    assert impuestos.resumen_iva_bimestre(s, 2026, 5).reteiva == 0


# ------------------------------------------------------------------ importación (hallazgos 28, 29, 32, 33, 52)

def test_factura_digitada_a_mano_con_otra_fecha_no_se_duplica(cliente_web, s):
    c = _cliente(s, nit=CLIENTE[0])
    _venta(cliente_web, c, "ALC-7", "2026-09-02", 1_000_000, 190_000)
    res = importar(s, "7.xml", factura_venta("ALC-7", "2026-09-01", CLIENTE, 1_000_000))
    assert not res[0].ok and "Ya estaba registrado" in res[0].mensaje
    assert s.query(DocumentoVenta).count() == 1
    assert _doc(s, "ALC-7").cufe == "cufe-alc-7"  # se completó el CUFE de la factura digitada
    assert saldo_cuenta(s, contab.CTA_INGRESOS) == D("-1000000")


def test_nit_de_10_digitos_no_pierde_el_ultimo_digito():
    assert digito_verificacion("1012345670") == "0"
    assert nit_limpio("1012345670", "0") == "1012345670"
    assert nit_limpio("901913577-4") == "901913577"
    assert nit_limpio("9019135774", "4") == "901913577"
    assert nit_limpio("9001234568", "8") == "900123456"
    persona = ("1012345670", "0", "PERSONA NATURAL DEMO")
    doc = leer_xml(factura_venta("ALC-11", "2026-09-01", persona, 1_000_000))
    assert doc.receptor.nit == "1012345670"


def test_documento_rechazado_por_la_dian_no_se_importa(s):
    xml = factura_venta("ALC-12", "2026-09-01", CLIENTE, 1_000_000)
    xml = xml.replace("<cbc:ValidationResultCode>02</cbc:ValidationResultCode>",
                      "<cbc:ValidationResultCode>04</cbc:ValidationResultCode>")
    res = importar(s, "12.xml", xml)
    assert not res[0].ok and "rechaz" in res[0].mensaje
    assert s.query(DocumentoVenta).count() == 0


def test_zip_con_la_nota_credito_antes_que_su_factura(s):
    fv = factura_venta("ALC-40", "2026-09-01", CLIENTE, 1_000_000)
    nc = documento(tipo="CreditNote", numero="NC-40", cufe="cufe-nc-40", fecha="2026-09-05", emisor=EMPRESA,
                   receptor=CLIENTE, base=100_000, iva=19_000, referencia=("ALC-40", "cufe-alc-40"))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("a_nc.xml", nc)
        z.writestr("b_fv.xml", fv)
    res = importar(s, "lote.zip", buf.getvalue())
    assert all(r.ok for r in res), [r.mensaje for r in res]
    assert s.query(DocumentoVenta).count() == 2


def test_factura_sin_iva_no_deja_reteiva_pendiente(cliente_web, s):
    c = _cliente(s, rete=True)
    _venta(cliente_web, c, "EX-1", "2026-09-01", 1_000_000, 0)
    assert not _doc(s, "EX-1").reteiva_aplica
    s.add(Tercero(nit=GRAN_CONTRIBUYENTE[0], dv=GRAN_CONTRIBUYENTE[1], nombre=GRAN_CONTRIBUYENTE[2], es_cliente=True,
                  aplica_reteiva=True))
    s.commit()
    xml = documento(numero="EX-2", cufe="cufe-ex-2", fecha="2026-09-01", emisor=EMPRESA, receptor=GRAN_CONTRIBUYENTE,
                    base=1_000_000, iva=0)
    assert importar(s, "ex2.xml", xml)[0].ok
    assert not _doc(s, "EX-2").reteiva_aplica
    assert "EX-" not in cliente_web.get("/certificados").get_data(as_text=True)


def test_zip_con_entrada_descomprimida_demasiado_grande(monkeypatch):
    from app import dian_xml
    monkeypatch.setattr(dian_xml, "TOPE_ENTRADA_ZIP", 50_000)
    monkeypatch.setattr(dian_xml, "TOPE_TOTAL_ZIP", 120_000)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("factura.xml", b"0" * 200_000)
    res = leer_archivo("bomba.zip", buf.getvalue())
    assert len(res) == 1 and res[0].documento is None and "demasiado grande" in res[0].error
    # Un ZIP anidado también cuenta contra el tope total
    interno = io.BytesIO()
    with zipfile.ZipFile(interno, "w", zipfile.ZIP_DEFLATED) as z:
        for i in range(3):
            z.writestr(f"f{i}.xml", b"0" * 45_000)
    externo = io.BytesIO()
    with zipfile.ZipFile(externo, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("a.zip", interno.getvalue())
        z.writestr("b.zip", interno.getvalue())
    res = leer_archivo("anidado.zip", externo.getvalue())
    assert any(r.error and "demasiado grande" in r.error for r in res)
    # Un ZIP normal sigue leyéndose
    normal = io.BytesIO()
    with zipfile.ZipFile(normal, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("fv.xml", factura_venta("ALC-50", "2026-09-01", CLIENTE, 1_000_000))
    res = leer_archivo("normal.zip", normal.getvalue())
    assert res[0].documento is not None and res[0].documento.numero == "ALC-50"


# ------------------------------------------------------------------ estado de cuenta (hallazgo 31)

def test_estado_de_cuenta_sin_abonos_negativos_por_reteiva_posterior_al_corte(cliente_web, s):
    from app.routes.ventas import _estado_cuenta
    c = _cliente(s, rete=True)
    _venta(cliente_web, c, "ALC-2", "2026-09-10", 1_000_000, 190_000)
    fv = _doc(s, "ALC-2")
    fv.reteiva_fecha = date(2026, 10, 15)
    contab.contabilizar_venta(s, fv)
    s.commit()
    filas, total = _estado_cuenta(s, c, date(2026, 9, 30))
    assert filas[0]["reteiva"] == 0 and filas[0]["abonos"] == 0 and total == D("1190000")
    filas, total = _estado_cuenta(s, c, date(2026, 10, 31))
    assert filas[0]["reteiva"] == D("28500") and filas[0]["abonos"] == 0 and total == D("1161500")


def test_reversion_de_reteiva_en_bimestre_posterior_la_reclasifica_el_2593(cliente_web, s):
    from app.models import PagoImpuesto
    c = _cliente(s, rete=True)
    _venta(cliente_web, c, "FE-5", "2026-03-10", 1_000_000, 190_000)
    fv_id = _doc(s, "FE-5").id
    banco = s.query(Banco).first()
    p2 = PagoImpuesto(formulario="2593", anio=2026, bimestre=2, fecha=date(2026, 5, 12), valor_simple=D("0"),
                      valor_iva=D("161500"), banco=banco)
    s.add(p2)
    s.flush()
    contab.contabilizar_pago_impuesto(s, p2)
    s.commit()
    assert saldo_cuenta(s, contab.CTA_RETEIVA) == 0
    _venta(cliente_web, c, "NC-5", "2026-05-20", 1_000_000, 190_000, tipo="NC", referencia_id=fv_id)
    s.expire_all()
    assert saldo_cuenta(s, contab.CTA_RETEIVA) == D("-28500")
    r = impuestos.resumen_iva_bimestre(s, 2026, 3)
    assert r.reteiva == D("-28500") and r.neto == D("-161500")
    p3 = PagoImpuesto(formulario="2593", anio=2026, bimestre=3, fecha=date(2026, 7, 10), valor_simple=D("0"),
                      valor_iva=D("0"), banco=s.query(Banco).first())
    s.add(p3)
    s.flush()
    contab.contabilizar_pago_impuesto(s, p3)
    s.commit()
    assert saldo_cuenta(s, contab.CTA_RETEIVA) == 0
    cuadra(s)
