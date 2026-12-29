"""Estados financieros para firma: la pregunta al descargar, los datos guardados y los espacios en el PDF. Datos ficticios."""
import io
from decimal import Decimal as D

import pytest
from pypdf import PdfReader

from app import exportar, informes

PANTALLAS = ["/contabilidad/resultados", "/contabilidad/balance", "/contabilidad/balance-prueba", "/informes/flujo-efectivo",
             "/informes/patrimonio", "/informes/comparativo", "/informes/comparativo-balance"]
DATOS = {"eeff_representante": "Ana Ficticia Peña", "eeff_representante_doc": "C.C. 10.000.001",
         "eeff_contador": "Luis Inventado Ríos", "eeff_contador_tp": "00001-T"}


def _hojas(contenido):
    return [p.extract_text() for p in PdfReader(io.BytesIO(contenido)).pages]


@pytest.mark.parametrize("ruta", PANTALLAS)
def test_cada_estado_pregunta_y_sale_con_los_firmantes(cliente_web, s, ruta):
    html = cliente_web.get(ruta).get_data(as_text=True)
    assert "¿Lo necesita para firma?" in html and "Ana Ficticia" not in html
    r = cliente_web.post("/informes/firmas", data={**DATOS, "volver": f"{ruta}?desde=2026-01-01&hasta=2026-06-30&pdf=1"})
    assert r.status_code == 302 and r.location.startswith(ruta) and r.location.endswith("&pdf=1&firmas=1")
    pdf = cliente_web.get(r.location)
    texto = _hojas(pdf.data)[-1]
    assert pdf.mimetype == "application/pdf"
    for dato in ("Representante legal", "Nombre: Ana Ficticia Peña", "Documento: C.C. 10.000.001", "Contador público",
                 "Nombre: Luis Inventado Ríos", "Tarjeta profesional: 00001-T"):
        assert dato in texto
    # Quedan guardados para los demás estados, y se puede seguir descargando sin firmas
    for otra in PANTALLAS:
        assert all(v in cliente_web.get(otra).get_data(as_text=True) for v in DATOS.values())
    assert "Representante legal" not in _hojas(cliente_web.get(f"{ruta}?pdf=1").data)[-1]


def test_los_datos_se_pueden_cambiar(cliente_web, s):
    ir = {"volver": "/contabilidad/balance?pdf=1"}
    cliente_web.post("/informes/firmas", data={**DATOS, **ir})
    cliente_web.post("/informes/firmas", data={**DATOS, **ir, "eeff_contador": "  Eva   Nueva ", "eeff_contador_tp": ""})
    assert informes.datos_firma(s) == {**DATOS, "eeff_contador": "Eva Nueva", "eeff_contador_tp": ""}
    texto = _hojas(cliente_web.get("/contabilidad/balance?pdf=1&firmas=1").data)[-1]
    assert "Eva Nueva" in texto and "Tarjeta profesional:" in texto and "00001-T" not in texto and "None" not in texto
    assert "Contador que firma los estados financieros" in cliente_web.get("/historial").get_data(as_text=True)


@pytest.mark.parametrize("falta", ["eeff_representante", "eeff_contador"])
def test_sin_los_nombres_no_guarda_y_lo_explica(cliente_web, s, falta):
    r = cliente_web.post("/informes/firmas", data={**DATOS, falta: "  ", "volver": "/contabilidad/balance?corte=2026-06-30&pdf=1"},
                         follow_redirects=True)
    assert "Escriba el nombre del representante legal y el del contador" in r.get_data(as_text=True)
    assert not any(informes.datos_firma(s).values())


def test_no_redirige_fuera_del_programa(cliente_web):
    r = cliente_web.post("/informes/firmas", data={**DATOS, "volver": "//malo.example/?pdf=1"})
    assert r.location.startswith("/informes/")


def test_nombres_largos_o_con_letras_que_el_pdf_no_trae(cliente_web, s):
    ir = {"volver": "/contabilidad/balance?pdf=1"}
    cliente_web.post("/informes/firmas", data={**DATOS, **ir, "eeff_representante": "MARÍA " * 30, "eeff_contador": "Zoé D’Ángelo Nowakiń"})
    assert informes.datos_firma(s)["eeff_representante"] == ("MARÍA " * 30)[:60]
    assert "Nombre: Zoé D'Ángelo Nowakin" in _hojas(cliente_web.get("/contabilidad/balance?pdf=1&firmas=1").data)[-1]
    pdf = exportar._Informe({}, "")
    pdf.add_page()
    pdf.set_font("helvetica", "", 5)
    assert pdf.get_string_width("Nombre: " + "MARÍA " * 10) < 100  # no llega al espacio del otro firmante


@pytest.mark.parametrize("ruta", PANTALLAS + ["/informes/cuentas-por-pagar"])
def test_las_columnas_caben_en_la_hoja(cliente_web, monkeypatch, ruta):
    anchos, original = [], exportar.informe_pdf

    def espia(empresa, titulo, subtitulo, columnas, filas, orientacion="P", *a, **k):
        anchos.append((sum(c[1] for c in columnas), 195.9 if orientacion == "P" else 259.4))
        return original(empresa, titulo, subtitulo, columnas, filas, orientacion, *a, **k)

    monkeypatch.setattr(exportar, "informe_pdf", espia)
    assert cliente_web.get(f"{ruta}?pdf=1").mimetype == "application/pdf"
    assert anchos and all(ancho <= hoja for ancho, hoja in anchos)


@pytest.mark.parametrize("orientacion", ["P", "L"])
def test_las_firmas_nunca_quedan_solas_ni_partidas(orientacion):
    columnas = [("Concepto", 140, "L"), ("Valor", 45, "R")]
    for n in range(1, 95):
        filas = [[f"Cuenta {i}", D(i)] for i in range(n)]
        hojas = _hojas(exportar.informe_pdf({"nombre": "Firma", "nit": "1"}, "Balance", "", columnas, filas, orientacion, firmas=DATOS))
        assert f"Cuenta {n - 1} $" in hojas[-1] and all(v in hojas[-1] for v in DATOS.values()), n
        assert sum("Representante legal" in h for h in hojas) == 1
        assert sum(h.count("Cuenta ") for h in hojas) == n
