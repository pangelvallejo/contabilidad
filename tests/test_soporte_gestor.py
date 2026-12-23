"""Quien lleva la contabilidad del gestor registra el ingreso sin documento y descarga el soporte para firma. Cifras y
nombres ficticios."""
import io
from decimal import Decimal as D

from test_participacion import _contrato

BASE = {"periodo_desde": "2026-09-01", "periodo_hasta": "2026-10-31", "ingresos_contrato": "10.000.000", "porcentaje": "40",
        "valor": "4.000.000"}


def _registrar(cliente_web, s, **kw):
    from app.models import CertificacionParticipacion
    k = _contrato(s)
    cliente_web.post("/participacion/certificacion/nueva", data={"contrato_id": k.id, **BASE, **kw})
    s.expire_all()
    return s.query(CertificacionParticipacion).order_by(CertificacionParticipacion.id).all()


def _texto(r):
    from pypdf import PdfReader
    assert r.status_code == 200 and r.mimetype == "application/pdf"
    paginas = PdfReader(io.BytesIO(r.data)).pages
    assert len(paginas) == 1
    return " ".join(paginas[0].extract_text().split())


def test_ingreso_sin_documento_y_soporte_con_costos_y_gastos(cliente_web, s):
    from app import impuestos
    c, = _registrar(cliente_web, s, costos_contrato="2.000.000", gastos_contrato="500.000")
    assert (c.costos_contrato, c.gastos_contrato, c.soporte_archivo) == (D("2000000"), D("500000"), None)
    # Los costos y gastos no cambian el ingreso que declara el SIMPLE
    assert impuestos.ingresos_brutos(s, c.periodo_desde, c.periodo_hasta) == D("4000000")
    t = _texto(cliente_web.get(f"/participacion/certificacion/{c.id}/soporte"))
    for dato in ("GESTOR DE PRUEBA", "01/09/2026", "31/10/2026", "10.000.000", "2.000.000", "500.000", "40 %", "4.000.000",
                 "Representante legal", "Contador público o revisor fiscal", "Sin las firmas no es una certificación"):
        assert dato in t, dato
    assert "Retención" not in t
    assert f"/participacion/certificacion/{c.id}/soporte" in cliente_web.get(f"/participacion/certificacion/{c.id}").text


def test_lo_que_no_se_escribio_queda_en_blanco(cliente_web, s):
    c, = _registrar(cliente_web, s, ingresos_contrato="", porcentaje="")
    t = _texto(cliente_web.get(f"/participacion/certificacion/{c.id}/soporte"))
    assert t.count("_" * 24 + " ") >= 4 and "None" not in t and "$ 0" not in t
    assert cliente_web.get("/participacion/certificacion/999/soporte").status_code == 404


def test_costos_por_bimestre_y_negativos(cliente_web, s):
    partes = _registrar(cliente_web, s, periodo_desde="2026-07-01", costos_contrato="2.000.000", accion="por_bimestre",
                        parte_valor=["1.000.000", "3.000.000"])
    assert [c.costos_contrato for c in partes] == [D("500000"), D("1500000")]
    from app.models import CertificacionParticipacion
    cliente_web.post("/participacion/certificacion/nueva", data={"contrato_id": partes[0].contrato_id, **BASE, "gastos_contrato": "-5"})
    assert s.query(CertificacionParticipacion).count() == 2


def test_exogena_trae_los_pasos_para_presentarla(cliente_web):
    html = cliente_web.get("/impuestos/exogena?anio=2026").text
    assert "Cómo presentarla, paso a paso" in html and "prevalidador del año gravable 2026" in html


def test_el_recibo_490_dice_que_hay_que_adjuntar_el_2593():
    from fpdf import FPDF

    from app import clasificador
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("helvetica", "", 10)
    pdf.multi_cell(0, 5, "Firma deudor solidario o subsidiario 41. Concepto 2. Periodo 3")
    leido = clasificador.clasificar("recibo.pdf", bytes(pdf.output()))
    assert leido.tipo == "otro" and "Formulario 2593" in leido.error
