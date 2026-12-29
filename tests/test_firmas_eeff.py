"""Estados financieros para firma: la pregunta al descargar, los datos guardados y los espacios en el PDF. Datos ficticios."""
import io
from datetime import date, timedelta
from decimal import Decimal as D

import pytest
from fpdf import FPDF
from pypdf import PdfReader

from app import contab, exportar, informes, planeacion, reportes
from app.formato import fecha_larga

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
    assert informes.datos_firma(s) == {**DATOS, "eeff_contador": "Eva Nueva", "eeff_contador_tp": "", "eeff_certificar": ""}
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


def _posiciones(contenido):
    """Los renglones de la primera hoja: (texto, centro y ancho en mm), y el ancho de la hoja."""
    pagina, renglones = PdfReader(io.BytesIO(contenido)).pages[0], []

    def ver(texto, cm, tm, fuente, tam):
        if texto.strip():
            regla = FPDF()
            regla.set_font("helvetica", "B" if "Bold" in fuente["/BaseFont"] else "", tam)
            ancho = regla.get_string_width(texto.strip())
            renglones.append((texto.strip(), tm[4] * 25.4 / 72 + ancho / 2, ancho))
    pagina.extract_text(visitor_text=ver)
    return renglones, float(pagina.mediabox.width) * 25.4 / 72


@pytest.mark.parametrize("ruta", PANTALLAS + ["/informes/cuentas-por-pagar"])
def test_encabezado_centrado_y_sin_la_ciudad(cliente_web, s, ruta):
    contab.set_config(s, "empresa_ciudad", "Ciudad Inventada")
    s.commit()
    renglones, hoja = _posiciones(cliente_web.get(f"{ruta}?pdf=1").data)
    nombre, nit = contab.config(s, "empresa_nombre", ""), contab.config(s, "empresa_nit", "")
    assert renglones[0][0] == nombre and renglones[1][0].startswith(f"NIT {nit}-") and len(renglones) > 4
    for texto, centro, _ in renglones[:4]:
        assert abs(centro - hoja / 2) < 1, texto
    assert not any("Ciudad Inventada" in r[0] for r in renglones)


@pytest.mark.parametrize("orientacion", ["P", "L"])
def test_un_encabezado_largo_se_encoge_y_no_se_sale(orientacion):
    largo = "Comercializadora Inventada de Servicios Jurídicos y Contables " * 2
    pdf = exportar.informe_pdf({"nombre": largo, "nit": "1"}, "Estado de cuenta: " + largo, "Al 31/12/2025",
                               [("Concepto", 140, "L"), ("Valor", 45, "R")], [["x", D(1)]], orientacion)
    renglones, hoja = _posiciones(pdf)
    assert all(centro - ancho / 2 > 5 and centro + ancho / 2 < hoja - 5 for _, centro, ancho in renglones[:4])


def test_las_notas_y_los_nombres_largos_quedan_dentro_de_la_tabla():
    columnas, largo = [("Concepto", 140, "L"), ("Valor", 45, "R")], ("MARÍA " * 10)
    pdf = exportar.informe_pdf({"nombre": "Firma", "nit": "1"}, "Informe", "", columnas, [["x", D(1)]],
                               notas=["Primera nota.", "Segunda nota."], firmas={**DATOS, "eeff_contador": largo})
    renglones, hoja = _posiciones(pdf)
    borde = (hoja - 185) / 2
    assert {"Primera nota.", "Segunda nota.", f"Nombre: {largo}".strip()} <= {r[0] for r in renglones}
    for texto, centro, ancho in renglones:
        assert centro - ancho / 2 > borde - 0.5 and centro + ancho / 2 < hoja - borde + 0.5, texto


CERTIFICABLES = [p for p in PANTALLAS if p != "/contabilidad/balance-prueba"]
CERTIFICAR = {**DATOS, "ofrece_certificacion": "1", "certificar": "1"}
PERIODO = "desde=2025-01-01&hasta=2025-12-31&corte=2025-12-31&anio=2025&pdf=1"


@pytest.mark.parametrize("ruta", CERTIFICABLES)
def test_certificacion_del_articulo_37(cliente_web, s, ruta):
    html = cliente_web.get(ruta).get_data(as_text=True)
    assert 'name="certificar" value="1" >' in html  # sin marcar mientras no se pida
    r = cliente_web.post("/informes/firmas", data={**CERTIFICAR, "volver": f"{ruta}?{PERIODO}"})
    texto = " ".join(_hojas(cliente_web.get(r.location).data)[-1].split())
    for parte in ("Certificación (artículo 37 de la Ley 222 de 1995)", "verificado previamente las afirmaciones contenidas en él",
                  "conforme al reglamento", "se han tomado fielmente de los libros", "bajo cuya responsabilidad se preparó este estado financiero, certificamos que hemos",
                  f"Fecha de la certificación: {fecha_larga(date.today())}",
                  "existencia, integridad, derechos y obligaciones, valuación, y presentación y revelación"):
        assert parte in texto, parte
    assert texto.index("fielmente de los libros") < texto.index("Nombre: Ana Ficticia Peña")
    # La elección se repite en los demás estados, y se puede quitar
    assert all('name="certificar" value="1" checked>' in cliente_web.get(p).get_data(as_text=True) for p in CERTIFICABLES)
    r = cliente_web.post("/informes/firmas", data={**CERTIFICAR, "certificar": "", "volver": f"{ruta}?{PERIODO}"})
    assert "artículo 37" not in _hojas(cliente_web.get(r.location).data)[-1]
    assert informes.datos_firma(s)["eeff_certificar"] == ""


def test_el_balance_de_prueba_no_se_certifica(cliente_web, s):
    ruta = "/contabilidad/balance-prueba"
    cliente_web.post("/informes/firmas", data={**CERTIFICAR, "volver": "/contabilidad/balance?pdf=1"})
    assert "artículo 37" not in cliente_web.get(ruta).get_data(as_text=True)
    cliente_web.post("/informes/firmas", data={**DATOS, "volver": f"{ruta}?pdf=1"})
    assert informes.datos_firma(s)["eeff_certificar"] == "si"  # no borra lo elegido para los estados financieros
    assert "artículo 37" not in _hojas(cliente_web.get(f"{ruta}?pdf=1&firmas=1&certificar=1").data)[-1]


@pytest.mark.parametrize("ruta", CERTIFICABLES)
def test_no_se_certifica_lo_que_no_ha_terminado(cliente_web, ruta):
    futuro = date.today() + timedelta(days=400)
    consulta = f"hasta={futuro}&corte={futuro}&anio={futuro.year}&pdf=1&firmas=1"
    r = cliente_web.get(f"{ruta}?{consulta}&certificar=1")
    assert r.status_code == 302 and r.location.startswith(ruta) and "pdf" not in r.location and str(futuro) in r.location
    assert "No se puede certificar: el informe llega hasta" in cliente_web.get(r.location).get_data(as_text=True)
    assert cliente_web.get(f"{ruta}?{consulta}").mimetype == "application/pdf"  # sin certificarlo, sí


def _certificar(cliente_web, ruta, consulta=PERIODO):
    """El PDF certificado, o el texto de la pantalla a la que vuelve con la explicación."""
    r = cliente_web.get(f"{ruta}?{consulta}&firmas=1&certificar=1", follow_redirects=True)
    if r.mimetype == "application/pdf":
        assert "Certificación (artículo 37" in _hojas(r.data)[-1]
        return "certificado"
    return r.get_data(as_text=True)


def _asiento(s, fecha, *lineas, origen="prueba:1"):
    contab.guardar_asiento(s, origen=origen, tipo="AJ", fecha=fecha, descripcion="Prueba", tercero_id=None,
                           lineas=[(cuenta, dbt, cr, None, None) for cuenta, dbt, cr in lineas])
    s.commit()


@pytest.mark.parametrize("ruta", ["/contabilidad/balance", "/informes/comparativo-balance", "/informes/patrimonio",
                                  "/informes/flujo-efectivo"])
def test_no_se_certifica_un_estado_que_no_cuadra(cliente_web, monkeypatch, ruta):
    balance, flujo = reportes.balance_general, informes.flujo_de_efectivo
    monkeypatch.setattr(reportes, "balance_general", lambda *a: {**balance(*a), "cuadre": D(1)})
    monkeypatch.setattr(informes, "flujo_de_efectivo", lambda *a: {**flujo(*a), "cuadre": D(1)})
    assert "No se puede certificar: el informe no cuadra" in _certificar(cliente_web, ruta)


@pytest.mark.parametrize("ruta", CERTIFICABLES)
def test_un_anio_con_resultados_se_certifica_despues_del_cierre(cliente_web, s, ruta):
    _asiento(s, date(2025, 3, 10), ("112005", 1000000, 0), ("415595", 0, 1000000))
    texto = _certificar(cliente_web, ruta)
    if ruta == "/informes/flujo-efectivo":  # el cierre no mueve efectivo
        assert texto == "certificado"
    else:
        assert "el año 2025 no se ha cerrado" in texto and 'href="/contabilidad/cierre?anio=2025"' in texto
    planeacion.cerrar_anio(s, 2025)
    assert _certificar(cliente_web, ruta) == "certificado"


def test_un_periodo_intermedio_no_pide_el_cierre(cliente_web, s):
    _asiento(s, date(2025, 3, 10), ("112005", 1000000, 0), ("415595", 0, 1000000))
    for ruta in CERTIFICABLES:
        if ruta != "/informes/patrimonio":
            assert _certificar(cliente_web, ruta, "desde=2025-01-01&hasta=2025-06-30&corte=2025-06-30&pdf=1") == "certificado"


def test_los_saldos_iniciales_no_piden_el_cierre_de_su_anio(cliente_web, s):
    _asiento(s, date(2025, 12, 31), ("112005", 1000000, 0), ("310505", 0, 1000000), origen="apertura")
    assert all(_certificar(cliente_web, ruta) == "certificado" for ruta in CERTIFICABLES)


def test_no_se_certifica_sin_la_nomina_del_mes(cliente_web, s):
    _asiento(s, date(2025, 3, 31), ("510506", 2000000, 0), ("250505", 0, 2000000), origen="nomina:999")
    for ruta in ("/contabilidad/resultados", "/contabilidad/balance", "/informes/comparativo", "/informes/comparativo-balance"):
        texto = _certificar(cliente_web, ruta, "desde=2025-01-01&hasta=2025-03-30&corte=2025-03-30&pdf=1")
        assert "al 30/03/2025 faltan $ 2.000.000 de nómina y aportes" in texto and "con fecha 31/03/2025" in texto
        assert _certificar(cliente_web, ruta, "desde=2025-01-01&hasta=2025-03-31&corte=2025-03-31&pdf=1") == "certificado"


def test_no_se_certifica_con_fechas_invertidas_ni_sin_los_datos_de_la_empresa(cliente_web, s):
    for ruta in ("/contabilidad/resultados", "/informes/comparativo", "/informes/flujo-efectivo"):
        assert "es posterior a «Hasta»" in _certificar(cliente_web, ruta, "desde=2025-12-31&hasta=2025-01-01&pdf=1")
    contab.set_config(s, "empresa_nit", "")
    s.commit()
    assert "faltan el nombre o el NIT de la empresa" in _certificar(cliente_web, "/contabilidad/balance")


@pytest.mark.parametrize("certificar", [False, True])
@pytest.mark.parametrize("orientacion", ["P", "L"])
def test_las_firmas_nunca_quedan_solas_ni_partidas(orientacion, certificar):
    columnas = [("Concepto", 140, "L"), ("Valor", 45, "R")]
    for n in range(1, 95):
        filas = [[f"Cuenta {i}", D(i)] for i in range(n)]
        hojas = _hojas(exportar.informe_pdf({"nombre": "Firma", "nit": "1"}, "Balance", "", columnas, filas, orientacion,
                                           firmas={**DATOS, "certificar": certificar}))
        assert f"Cuenta {n - 1} $" in hojas[-1] and all(v in hojas[-1] for v in DATOS.values()), n
        assert sum("Representante legal" in h for h in hojas) == 1
        assert ["Certificación (" in h for h in hojas] == [False] * (len(hojas) - 1) + [certificar]
        assert sum(h.count("Cuenta ") for h in hojas) == n
