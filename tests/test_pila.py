"""PILA: lectura del PDF de la planilla y registro contable de los aportes. Cifras y nombres ficticios."""
import io
import re
from datetime import date
from decimal import Decimal as D

import pytest

from pila_sintetica import pdf_pila


def _saldo(s, cuenta, corte=date(2026, 12, 31)):
    from app import reportes
    return reportes.saldo_cuenta(s, cuenta, corte)


def _leer(cliente_web, pdfs):
    datos = {"accion": "leer", "pdf": [(io.BytesIO(p), f"p{i}.pdf") for i, p in enumerate(pdfs)]}
    html = cliente_web.post("/pila/", data=datos, content_type="multipart/form-data").get_data(as_text=True)
    filas = re.findall(r'name="fila" value="(\d+)"><input type="hidden" name="archivo_\d+" value="([^"]+)"', html)
    fechas = dict(re.findall(r'name="fecha_(\d+)" value="([^"]*)"', html))
    return html, filas, fechas


def _registrar(cliente_web, s, filas, fechas, **extra):
    from app.models import Banco
    form = {"accion": "registrar", "banco_id": str(s.query(Banco).order_by(Banco.id).first().id),
            "fila": [i for i, _ in filas]}
    for i, a in filas:
        form.update({f"archivo_{i}": a, f"fecha_{i}": fechas.get(i, ""), f"registrar_{i}": "on"})
    form.update(extra)
    return cliente_web.post("/pila/", data=form, follow_redirects=True).get_data(as_text=True)


def test_lee_la_planilla_y_reparte_empleador_y_trabajador():
    from app import pila
    b, total = pdf_pila(mora=True)
    p = pila.leer_pila(b)
    assert (p.numero, p.periodo_salud, p.periodo_pension, p.fecha_pago) == ("11112222", "2026-04", "2026-03",
                                                                          date(2026, 4, 21))
    assert p.total == total and p.exonerado and p.empleados == 2 and p.total_nomina == D("3000000")
    assert p.empleador + p.trabajador + p.mora == p.total
    sub = p.por_subsistema()
    # pensión 16 %: 12 % empleador, 4 % trabajador; salud exonerada: todo del trabajador; ARL y caja: empleador
    assert sub["pension"]["empleador"] == D("360000") and sub["pension"]["trabajador"] == D("120000")
    assert sub["salud"]["empleador"] == 0 and sub["salud"]["trabajador"] == D("120000")
    assert sub["arl"]["trabajador"] == 0 and sub["ccf"]["trabajador"] == 0
    assert p.mora == D("500") and p.pension_empleador == D("360000")
    assert len(p.cotizantes) == 2 and p.cotizantes[0].ibc == D("1500000")


def test_salud_sin_exoneracion():
    from app import pila
    p = pila.leer_pila(pdf_pila(exonerado=False)[0])
    sub = p.por_subsistema()
    assert not p.exonerado
    assert sub["salud"]["trabajador"] == D("120000") and sub["salud"]["empleador"] == D("255000")  # 8,5 % y 4 %


def test_rechaza_lo_que_no_cuadra_o_no_es_pila():
    from fpdf import FPDF
    from app import pila
    with pytest.raises(ValueError, match="no cuadran"):
        pila.leer_pila(pdf_pila(total_cuadra=False)[0])
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("helvetica", size=10)
    pdf.cell(0, 5, "Factura electronica de venta")
    with pytest.raises(ValueError):
        pila.leer_pila(bytes(pdf.output()))


def test_registra_el_gasto_y_el_pago_y_no_duplica(cliente_web, s):
    from app import exogena
    from app.models import Asiento, PlanillaPila
    b1, t1 = pdf_pila(mora=True)
    b2, t2 = pdf_pila(numero="33334444", periodo_salud="2026-05", periodo_pension="2026-04", fecha_pago="20/05/2026")
    html, filas, fechas = _leer(cliente_web, [b1, b2])
    assert len(filas) == 2 and fechas == {"0": "2026-04-21", "1": "2026-05-20"}
    _registrar(cliente_web, s, filas, fechas)
    assert s.query(PlanillaPila).count() == 2
    a = s.query(Asiento).filter_by(origen=f"pila:{s.query(PlanillaPila).filter_by(numero='11112222').one().id}").one()
    assert sum(l.debito for l in a.lineas) == sum(l.credito for l in a.lineas) == t1
    assert _saldo(s, "510570") == D("720000")        # pensión del empleador de las dos planillas
    assert _saldo(s, "510506") == D("6000000")       # salarios de los dos meses trabajados (IBC), por la nómina
    assert _saldo(s, "237005") == 0 and _saldo(s, "238030") == 0  # la PILA cancela lo descontado en la nómina
    assert _saldo(s, "510527") == 4 * D("249095")    # subsidio de transporte de cada empleado y mes
    assert _saldo(s, "250505") == D("-5520000") - 4 * D("249095")  # neto por pagar (6.000.000 − 480.000 + subsidio)
    assert _saldo(s, "510572") == D("240000") and _saldo(s, "510569") == 0
    assert _saldo(s, "530520") == D("500")
    assert _saldo(s, "11200501") == -(t1 + t2)
    hojas, _ = exogena.generar(s, 2026)
    filas_1001 = {(f[0], f[2]) for f in hojas["1001 Pagos"][1]}
    assert ("5012", "800000001") in filas_1001 and ("5011", "800000003") in filas_1001 and ("5010", "800000005") in filas_1001
    for ruta in ("/pila/", "/pila/?anio=2026", "/pila/1", "/informes/flujo-efectivo?desde=2026-01-01&hasta=2026-12-31"):
        assert cliente_web.get(ruta).status_code == 200, ruta
    html, filas, fechas = _leer(cliente_web, [b1])
    assert "ya registrada" in html
    _registrar(cliente_web, s, filas, fechas)
    assert s.query(PlanillaPila).count() == 2


def test_sin_fecha_de_pago_pide_la_fecha(cliente_web, s):
    from app.models import PlanillaPila
    html, filas, fechas = _leer(cliente_web, [pdf_pila(fecha_pago=None)[0]])
    assert "no trae la fecha de pago" in html
    html = _registrar(cliente_web, s, filas, {"0": ""})
    assert "No se registró nada" in html and s.query(PlanillaPila).count() == 0
    _registrar(cliente_web, s, filas, {"0": "2026-04-25"})
    assert s.query(PlanillaPila).one().fecha == date(2026, 4, 25)


def test_respeta_el_periodo_bloqueado(cliente_web, s):
    from app import contab
    from app.models import PlanillaPila
    contab.set_config(s, "periodo_bloqueado_hasta", "2026-04-30")
    s.commit()
    html, filas, fechas = _leer(cliente_web, [pdf_pila()[0]])
    html = _registrar(cliente_web, s, filas, fechas)
    assert "No se registró nada" in html and s.query(PlanillaPila).count() == 0


def test_conciliacion_y_eliminacion(cliente_web, s):
    from app import bancos
    from app.models import Banco, MovimientoBanco, PlanillaPila
    b, total = pdf_pila()
    html, filas, fechas = _leer(cliente_web, [b])
    _registrar(cliente_web, s, filas, fechas)
    p = s.query(PlanillaPila).one()
    banco = s.query(Banco).order_by(Banco.id).first()
    mov = MovimientoBanco(banco_id=banco.id, fecha=date(2026, 4, 21), descripcion="PAGO PILA", valor=-total, huella="x1")
    s.add(mov)
    s.commit()
    assert ("pila", p.id) in {(c[0], c[1]) for c in bancos.candidatos(s, mov)}
    cliente_web.post(f"/bancos/movimiento/{mov.id}", data={"accion": "vincular", "origen": f"pila:{p.id}"})
    assert s.get(MovimientoBanco, mov.id).estado == "conciliado"
    cliente_web.post(f"/pila/{p.id}/eliminar")
    assert s.query(PlanillaPila).count() == 0
    assert s.get(MovimientoBanco, mov.id).estado == "pendiente"
    assert _saldo(s, "510570") == 0 and _saldo(s, banco.cuenta) == 0


def test_pension_del_empleador_frente_al_descuento_del_2593(cliente_web, s):
    from app.models import Banco, PagoImpuesto
    from app.routes.pila import _bimestres
    html, filas, fechas = _leer(cliente_web, [pdf_pila()[0]])  # pagada el 21/04: bimestre 2
    _registrar(cliente_web, s, filas, fechas)
    s.add(PagoImpuesto(formulario="2593", anio=2026, bimestre=2, fecha=date(2026, 6, 15), valor_simple=D("1000"),
                       valor_iva=0, banco_id=s.query(Banco).first().id, aportes_pension=D("300000")))
    s.commit()
    b2 = _bimestres(s, 2026)[1]
    assert (b2["pagado"], b2["tomado"], b2["diferencia"]) == (D("360000"), D("300000"), D("60000"))
    assert "sin descontar" in cliente_web.get("/pila/?anio=2026").get_data(as_text=True)
