"""Cruces entre nómina, informes e interfaz: lo que una pantalla necesita de otra. Datos ficticios."""
import io
from datetime import date
from decimal import Decimal as D

import pytest

from app import contab, exogena, impuestos, planeacion
from app.models import Bitacora, DescuentoNomina, Empleado, NominaEmpleado, PagoImpuesto, Tercero
from recibo_2593_sintetico import pdf_2593
from test_auditoria_170_informes import UNO, _hoja, _pila, _venta
from test_pila import _saldo


def _descuento(s, concepto, valor):
    n = s.query(NominaEmpleado).one()
    n.descuentos.append(DescuentoNomina(concepto=concepto, valor=D(valor)))
    s.flush()
    contab.contabilizar_nomina(s, n)
    s.commit()
    return n


def test_descuentos_de_nomina_en_historial_exogena_y_flujo(cliente_web, s):
    _pila(cliente_web, s, trabajado="2026-11", cotizantes=UNO)
    _descuento(s, "retencion", 40_000)
    n = _descuento(s, "tercero", 100_000)
    assert {b.descripcion.split(" · ")[1] for b in s.query(Bitacora).filter_by(entidad="Descuento de nómina")} == \
        {"2026-11 EMPLEADO UNO FICTICIO"}
    hojas, avisos = exogena.generar(s, 2026)
    impuesto = [f for f in _hoja(hojas, "1009") if f["Concepto"] == "2204"]
    assert [(f["Número identificación"], f["Saldo cuentas por pagar al 31-12"]) for f in impuesto] == [("800197268", D("40000"))]
    # el beneficiario de la libranza no se conoce: el control del 1009 muestra la diferencia
    assert any("1009 suma" in t.nombre and "100.000" in t.nombre for t, _ in avisos)
    # Los descuentos no bajan lo que sale de caja: lo retenido también hay que girarlo
    filas, _ = planeacion.flujo_de_caja(s, 3, date(2026, 12, 10))
    detalle = dict(filas[0].detalle_personal)
    assert detalle["Salarios y prestaciones por pagar"] == n.neto
    assert detalle["Retenciones por salarios y descuentos para terceros por girar"] == D("140000")
    assert dict(filas[1].detalle_personal)["Sueldos de 01/2027 (estimados)"] == \
        n.salario + n.adicionales - n.salud - n.pension  # con el subsidio de transporte


def test_voluntarios_guardados_sin_volver_a_abrir_el_pdf(cliente_web, s, monkeypatch):
    p = _pila(cliente_web, s, cotizantes=[(*UNO[0][:2], 5_000_000, "230201", {"voluntario": 500_000})])
    assert next(l.voluntario for l in p.lineas if l.subsistema == "pension") == D("500000")
    monkeypatch.setattr("app.pila.leer_pila", lambda _: pytest.fail("no debe leer el PDF"))
    hojas, _ = exogena.generar(s, 2026)
    assert [f["Pago o abono en cuenta deducible"] for f in _hoja(hojas, "1001") if f["Concepto"] == "5012"] == [D("800000")]


def test_exogena_reparte_el_nombre_de_empleados_con_otro_documento(cliente_web, s):
    t = Tercero(nit="1234567", tipo_doc="48", nombre="PEREZ ANA", primer_apellido="PEREZ", primer_nombre="ANA")
    assert exogena._datos_tercero(t)[3:8] == ["PEREZ", "", "ANA", "", ""]
    s.add(t)
    s.commit()
    assert '<option value="48" selected>' in cliente_web.get(f"/terceros/{t.id}").get_data(as_text=True)


def test_excedente_de_pension_igual_en_pila_y_en_el_2593(cliente_web, s):
    """Lo que no se descontó en 2025 se avisa pero no se resta en 2026, y las dos pantallas dan la misma cifra."""
    from app.routes.pila import _bimestres
    _pila(cliente_web, s, trabajado="2025-10", cotizantes=UNO)
    assert impuestos.excedente_pension_anterior(s, 2026) == 0  # sin ningún 2593 no se sabe qué se descontó
    s.add(PagoImpuesto(formulario="2593", anio=2025, bimestre=6, fecha=date(2026, 1, 15), valor_simple=D("500000"),
                       valor_iva=0, aportes_pension=D("100000"), banco_id=1))
    s.commit()
    assert impuestos.excedente_pension_anterior(s, 2026) == D("80000")
    assert _bimestres(s, 2026)[0]["anterior"] == impuestos.recibo_2593(s, 2026, 1).pension_anterior == 0
    assert "De 2025 quedaron $ 80.000" in cliente_web.get("/pila/?anio=2026").get_data(as_text=True)
    _pila(cliente_web, s, numero="55556666", trabajado="2026-01", cotizantes=UNO)  # pagada en febrero: bimestre 1
    b1, b2 = _bimestres(s, 2026)[:2]
    assert b1["saldo"] == b2["anterior"] == impuestos.recibo_2593(s, 2026, 2).pension_anterior == D("180000")


def test_formulario_2593_propone_el_anticipo_neto_y_la_pension(cliente_web, s):
    _venta(s, D("119000000"), D("19000000"), date(2026, 3, 10))
    _pila(cliente_web, s, trabajado="2026-02", cotizantes=UNO)
    r = impuestos.recibo_2593(s, 2026, 2)
    assert r.aportes_pension == D("180000")
    html = cliente_web.get("/impuestos/simple?anio=2026").get_data(as_text=True)
    assert f'data-simple="{r.anticipo_neto}" data-pension="{r.aportes_pension}"' in html


def test_uvt_en_cero_guardada_no_rompe_el_tablero(cliente_web, s):
    contab.set_config(s, f"uvt_{date.today().year}", "0")
    s.commit()
    assert impuestos.uvt(date.today().year, s) > 0 and cliente_web.get("/").status_code == 200


def test_cifra_ambigua_se_rechaza_en_honorarios_y_saldo_del_extracto(cliente_web, s):
    html = cliente_web.post("/terceros/nuevo", data={"nit": "900100201", "nombre": "Cliente", "tipo_doc": "31",
                                                     "retainer_mensual": "1,500"}).get_data(as_text=True)
    assert "se puede leer de dos maneras" in html and s.query(Tercero).filter_by(nit="900100201").count() == 0
    html = cliente_web.get("/informes/conciliacion?saldo_extracto=1,500").get_data(as_text=True)
    assert "se puede leer de dos maneras" in html


def test_un_2593_que_falla_no_impide_leer_los_demas(cliente_web, s, monkeypatch):
    from app import recibos_dian
    original = recibos_dian._interpretar_2593
    veces = []

    def falla_el_primero(paginas):
        veces.append(1)
        if len(veces) == 1:
            raise KeyError("casilla")
        return original(paginas)
    monkeypatch.setattr(recibos_dian, "_interpretar_2593", falla_el_primero)
    pdf = pdf_2593()
    pdf = pdf[0] if isinstance(pdf, tuple) else pdf
    html = cliente_web.post("/impuestos/recibos", data={"pdf": [(io.BytesIO(pdf), "malo.pdf"), (io.BytesIO(pdf), "bueno.pdf")]},
                            content_type="multipart/form-data").get_data(as_text=True)
    assert "malo.pdf" in html and "todavía no sabe leer" in html and 'name="fila" value="0"' in html


def test_resultados_avisa_la_nomina_del_mes_en_curso(cliente_web, s):
    p = _pila(cliente_web, s, trabajado="2026-03", cotizantes=UNO)
    gasto = _saldo(s, "510506") + _saldo(s, "510527") + p.empleador
    html = cliente_web.get("/contabilidad/resultados?desde=2026-01-01&hasta=2026-03-20").get_data(as_text=True)
    assert "No incluye" in html and f"{int(gasto):,}".replace(",", ".") in html
    assert "No incluye" not in cliente_web.get("/contabilidad/resultados?desde=2026-01-01&hasta=2026-03-31").get_data(as_text=True)


def test_historial_enlaza_planillas_y_empleados(cliente_web, s):
    p = _pila(cliente_web, s, cotizantes=UNO)
    html = cliente_web.get("/historial").get_data(as_text=True)
    for enlace in (f"/pila/{p.id}", f"/nomina/empleados/{s.query(Empleado).one().id}"):
        assert f'href="{enlace}"' in html and cliente_web.get(enlace).status_code == 200


def test_certificacion_no_puede_superar_los_ingresos_del_contrato(cliente_web, s):
    from app.models import CertificacionParticipacion, ContratoParticipacion
    k = ContratoParticipacion(nombre="Contrato", gestor=Tercero(nit="900100202", nombre="Gestor", tipo_doc="31"))
    s.add(k)
    s.commit()
    datos = {"contrato_id": k.id, "fecha": "2026-03-31", "periodo_desde": "2026-03-01", "periodo_hasta": "2026-03-31",
             "valor": "5.000.000", "ingresos_contrato": "4.000.000"}
    html = cliente_web.post("/participacion/certificacion/nueva", data=datos, follow_redirects=True).get_data(as_text=True)
    assert "no puede ser mayor que los ingresos del contrato" in html and s.query(CertificacionParticipacion).count() == 0
