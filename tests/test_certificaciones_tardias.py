"""El ingreso de cuentas en participación se reconoce en el bimestre certificado, aunque la certificación llegue
después. Cifras y nombres ficticios."""
from datetime import date
from decimal import Decimal as D

import pytest

from test_participacion import _banco, _contrato
from test_tablero_180 import _bancos, _certificar

SEP_OCT = (date(2026, 9, 1), date(2026, 10, 31))
NOV_DIC = (date(2026, 11, 1), date(2026, 12, 31))


def _certs(s):
    from app.models import CertificacionParticipacion
    s.expire_all()
    return s.query(CertificacionParticipacion).order_by(CertificacionParticipacion.id).all()


def _ingresos(s, rango):
    from app import impuestos, reportes
    s.expire_all()
    simple = impuestos.ingresos_brutos(s, *rango)
    assert reportes.estado_resultados(s, *rango)["ingresos_op"] == simple
    return simple


def _anticipo(s, bimestre):
    from app import impuestos
    s.expire_all()
    return impuestos.recibo_2593(s, 2026, bimestre).anticipo_simple


def _tardia(s, k, valor="10000000", **kw):
    """Una certificación registrada con la versión anterior: el ingreso quedó en la fecha del documento."""
    from app import contab
    from app.models import CertificacionParticipacion
    datos = dict(fecha=date(2026, 12, 10), periodo_desde=SEP_OCT[0], periodo_hasta=SEP_OCT[1])
    c = CertificacionParticipacion(contrato=k, valor=D(valor), **{**datos, **kw})
    s.add(c)
    s.flush()
    contab.contabilizar_certificacion_participacion(s, c)
    s.commit()
    return c.id


def _pagar_2593(s, bimestre=5, bloquear=True):
    from app import contab
    from app.models import PagoImpuesto
    p = PagoImpuesto(formulario="2593", anio=2026, bimestre=bimestre, fecha=date(2026, 11, 20), valor_simple=D("1000"),
                     valor_iva=0, banco_id=_banco(s).id)
    s.add(p)
    s.flush()
    contab.contabilizar_pago_impuesto(s, p)
    if bloquear:
        contab.set_config(s, "periodo_bloqueado_hasta", "2026-10-31")
    s.commit()


def _tope(s):
    from app import contab
    s.expire_all()
    return contab.periodo_bloqueado_hasta(s)


def test_emitida_en_diciembre_cuenta_en_septiembre_octubre(cliente_web, s):
    k = _contrato(s)
    # Sin fecha escrita: el último día del periodo certificado
    html = cliente_web.post("/participacion/certificacion/nueva", follow_redirects=True, data={
        "contrato_id": k.id, "periodo_desde": "2026-09-01", "periodo_hasta": "2026-10-31", "fecha_emision": "2026-12-10",
        "valor": "10.000.000"}).get_data(as_text=True)
    c, = _certs(s)
    assert (c.fecha, c.fecha_emision) == (date(2026, 10, 31), date(2026, 12, 10))
    assert "en sep-oct 2026" in html
    assert _ingresos(s, SEP_OCT) == D("10000000") and _ingresos(s, NOV_DIC) == 0
    assert _anticipo(s, 5) > 0 and _anticipo(s, 6) == 0


def test_el_periodo_es_obligatorio_y_la_fecha_por_fuera_pide_la_casilla(cliente_web, s):
    k = _contrato(s)
    assert "Indique el periodo certificado" in _certificar(cliente_web, k, "", "", fecha="2026-12-10")
    assert "por fuera del periodo certificado" in _certificar(cliente_web, k, "2026-09-01", "2026-10-31", fecha="2026-12-10")
    assert _certs(s) == []
    _certificar(cliente_web, k, "2026-09-01", "2026-10-31", fecha="2026-12-10", reconocer_en_fecha="on")
    assert _ingresos(s, NOV_DIC) == D("1000000")
    # Corregir la referencia no vuelve a pedir la casilla
    c, = _certs(s)
    datos = {"contrato_id": k.id, "fecha": "2026-12-10", "periodo_desde": "2026-09-01", "periodo_hasta": "2026-10-31",
             "valor": "1.000.000", "referencia": "C-9"}
    cliente_web.post(f"/participacion/certificacion/{c.id}", data=datos)
    assert _certs(s)[0].referencia == "C-9"


def test_varios_bimestres_se_reparten_solo_si_se_pide(cliente_web, s):
    k = _contrato(s)
    datos = {"ingresos_contrato": "20.000.000", "retencion": "1.000.000", "referencia": "C-1"}
    html = _certificar(cliente_web, k, "2026-07-01", "2026-10-31", valor="10.000.000", **datos)
    assert "abarca 2 bimestres" in html and html.count('name="parte_valor"') == 2 and html.count('value="5.000.000"') == 2
    assert _certs(s) == []
    html = _certificar(cliente_web, k, "2026-07-01", "2026-10-31", valor="10.000.000", accion="por_bimestre",
                       parte_valor=["4.000.000", "5.000.000"], **datos)
    assert "no suman" in html and 'value="4.000.000"' in html and _certs(s) == []
    _certificar(cliente_web, k, "2026-07-01", "2026-10-31", valor="10.000.000", accion="por_bimestre",
                parte_valor=["4.000.000", "6.000.000"], **datos)
    assert [(c.fecha, c.valor, c.ingresos_contrato, c.retencion) for c in _certs(s)] == [
        (date(2026, 8, 31), D("4000000"), D("8000000"), D("400000")), (date(2026, 10, 31), D("6000000"), D("12000000"), D("600000"))]
    assert _ingresos(s, SEP_OCT) == D("6000000")
    # Con la casilla queda en una sola
    _certificar(cliente_web, k, "2026-01-01", "2026-04-30", reconocer_en_fecha="on")
    assert _certs(s)[2].fecha == date(2026, 4, 30)


@pytest.mark.parametrize("bloquear", [True, False])
def test_bimestre_pagado_exige_permiso_y_dice_cuanto_cambia(cliente_web, s, bloquear):
    from app.formato import pesos
    from app.models import Asiento, PagoImpuesto
    from app import impuestos
    k = _contrato(s)
    _pagar_2593(s, bloquear=bloquear)
    antes, tope = s.query(Asiento).count(), _tope(s)
    html = _certificar(cliente_web, k, "2026-09-01", "2026-10-31", valor="30.000.000")
    t = impuestos.recibo_2593(s, 2026, 5)
    assert t.anticipo_simple == 0 and _certs(s) == [] and s.query(Asiento).count() == antes and _tope(s) == tope
    assert "El recibo 2593 de sep-oct 2026 ya se pagó: con este ingreso el anticipo cambia en $ " in html
    html = _certificar(cliente_web, k, "2026-09-01", "2026-10-31", valor="30.000.000", mover_bloqueo="on")
    assert f"el anticipo cambia en {pesos(_anticipo(s, 5))}" in html and "Revise con el contador" in html
    assert _ingresos(s, SEP_OCT) == D("30000000") and _tope(s) == tope
    assert [p.total for p in s.query(PagoImpuesto)] == [D("1000")]
    # Los textos se corrigen sin permiso; el valor, no
    c, = _certs(s)
    datos = {"contrato_id": k.id, "fecha": "2026-10-31", "periodo_desde": "2026-09-01", "periodo_hasta": "2026-10-31"}
    cliente_web.post(f"/participacion/certificacion/{c.id}", data={**datos, "valor": "30.000.000", "referencia": "C-2"})
    cliente_web.post(f"/participacion/certificacion/{c.id}", data={**datos, "valor": "31.000.000"})
    c, = _certs(s)
    assert (c.referencia, c.valor) == ("C-2", D("30000000"))
    cliente_web.post(f"/participacion/certificacion/{c.id}", data={"accion": "borrar"})
    assert len(_certs(s)) == 1
    cliente_web.post(f"/participacion/certificacion/{c.id}", data={"accion": "borrar", "mover_bloqueo": "on"})
    assert _certs(s) == [] and _ingresos(s, SEP_OCT) == 0 and _tope(s) == tope


def test_anio_cerrado_no_recibe_la_certificacion(cliente_web, s):
    from app import planeacion
    k = _contrato(s)
    _bancos(s)
    _tardia(s, k, fecha=date(2026, 2, 28), periodo_desde=date(2026, 1, 1), periodo_hasta=date(2026, 2, 28))
    _tardia(s, k, fecha=date(2027, 1, 20))
    planeacion.cerrar_anio(s, 2026)
    s.commit()
    html = _certificar(cliente_web, k, "2026-11-01", "2026-12-31", mover_bloqueo="on")
    assert "El año 2026 ya está cerrado" in html and len(_certs(s)) == 2
    c = _certs(s)[1]
    assert "el año está cerrado" in cliente_web.get("/participacion/?anio=2027").get_data(as_text=True)
    cliente_web.post(f"/participacion/certificacion/{c.id}/pasar", data={"mover_bloqueo": "on"})
    assert _certs(s)[1].fecha == date(2027, 1, 20)


def test_pasar_una_existente_cuadra_y_se_puede_repetir(cliente_web, s):
    from app import reportes
    from app.models import Asiento
    k = _contrato(s)
    id_ = _tardia(s, k)
    html = cliente_web.get("/participacion/?anio=2026").get_data(as_text=True)  # abrir la pantalla no mueve nada
    assert "Pasar a sep-oct 2026" in html and "está en nov-dic 2026" in html and _ingresos(s, NOV_DIC) == D("10000000")
    _pagar_2593(s)
    cliente_web.post(f"/participacion/certificacion/{id_}/pasar")
    assert _ingresos(s, SEP_OCT) == 0 and _tope(s) == date(2026, 10, 31)

    def libro():
        s.expire_all()
        return [(a.id, a.tipo, a.numero, a.fecha, [(l.cuenta, l.debito, l.credito) for l in a.lineas]) for a in s.query(Asiento).order_by(Asiento.id)]
    html = cliente_web.post(f"/participacion/certificacion/{id_}/pasar", data={"mover_bloqueo": "on"},
                            follow_redirects=True).get_data(as_text=True)
    assert "con este ingreso el anticipo cambia en" in html and "Pasar a" not in html
    c, = _certs(s)
    assert (c.fecha, c.fecha_emision) == (date(2026, 10, 31), date(2026, 12, 10))
    assert _ingresos(s, SEP_OCT) == D("10000000") and _ingresos(s, NOV_DIC) == 0 and _tope(s) == date(2026, 10, 31)
    assert reportes.saldo_cuenta(s, "138010", date(2026, 12, 31)) == D("10000000")
    antes = libro()
    assert sum(d - h for *_, ls in antes for _, d, h in ls) == 0
    html = cliente_web.post(f"/participacion/certificacion/{id_}/pasar", follow_redirects=True).get_data(as_text=True)
    assert "no se cambió nada" in html and libro() == antes


def test_en_caja_no_cambia_el_recibo(cliente_web, s):
    from app import contab
    k = _contrato(s)
    _pagar_2593(s)
    contab.set_config(s, "simple_base", "caja")
    s.commit()
    assert "por caja" in cliente_web.get("/participacion/certificacion/nueva").get_data(as_text=True)
    html = _certificar(cliente_web, k, "2026-09-01", "2026-10-31", valor="30.000.000", mover_bloqueo="on")
    assert "el anticipo no cambia" in html and len(_certs(s)) == 1
    assert _anticipo(s, 5) == 0


def test_la_reconocida_con_un_2593_no_se_mueve_y_recibe_el_documento(cliente_web, s):
    from app.models import DocumentoPendiente
    k = _contrato(s)
    id_ = _tardia(s, k, fecha=date(2026, 10, 31), referencia="Formulario 2593 123", declarada_2593=True)
    assert "Pasar a" not in cliente_web.get("/participacion/?anio=2026").get_data(as_text=True)
    assert f'"id": {id_}' in cliente_web.get("/participacion/certificacion/nueva").get_data(as_text=True)
    p = DocumentoPendiente(archivo="participacion/x.pdf", nombre="cert.pdf", tipo="certificacion", huella="x", motivo="Prueba", estado="pendiente")
    s.add(p)
    s.commit()
    p_id = p.id
    assert "cert.pdf" in cliente_web.get(f"/participacion/certificacion/{id_}?doc={p_id}").get_data(as_text=True)
    cliente_web.post(f"/participacion/certificacion/{id_}", data={
        "contrato_id": k.id, "fecha": "2026-10-31", "periodo_desde": "2026-09-01", "periodo_hasta": "2026-10-31",
        "valor": "10.000.000", "referencia": "Formulario 2593 123", "doc": p_id})
    c, = _certs(s)
    assert c.soporte_archivo == "participacion/x.pdf" and s.get(DocumentoPendiente, p_id).estado == "resuelto"
