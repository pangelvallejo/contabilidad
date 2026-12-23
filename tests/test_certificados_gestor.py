"""Certificación del gestor para periodos pasados, con lo ya registrado. Cifras y nombres ficticios."""
import io
import re
from datetime import date
from decimal import Decimal as D

from test_participacion import _contrato

from app import certificaciones
from app.models import CertificacionParticipacion, ContratoParticipacion, Tercero

RUTA = "/participacion/certificaciones"


def _cert(s, k, desde, hasta, valor, **kw):
    c = CertificacionParticipacion(contrato_id=k.id, fecha=hasta, periodo_desde=desde, periodo_hasta=hasta, valor=D(valor), **kw)
    s.add(c)
    s.commit()
    return c


def _otro(s):
    t = Tercero(tipo_doc="31", nit="900777666", nombre="SEGUNDO GESTOR SAS", es_cliente=True)
    s.add(t)
    s.flush()
    k = ContratoParticipacion(nombre="Contrato dos", gestor_id=t.id, activo=True)
    s.add(k)
    s.commit()
    return k


def _paginas(r):
    from pypdf import PdfReader
    assert r.status_code == 200 and r.mimetype == "application/pdf"
    return [" ".join(p.extract_text().split()) for p in PdfReader(io.BytesIO(r.data)).pages]


def _bajar(cliente_web, donde, que, **datos):
    """Como en la pantalla: guarda, vuelve a cargar y descarga desde el enlace que queda en ella."""
    r = cliente_web.post(f"{RUTA}?{donde}", data={"accion": que, **datos})
    assert r.status_code == 302, r.text[:300]
    enlace = re.search(r'href="([^"]+)" id="descarga"', cliente_web.get(r.location).text)[1].replace("&amp;", "&")
    return cliente_web.get(enlace)


def _dos_bimestres(s, k):
    return (_cert(s, k, date(2025, 1, 1), date(2025, 2, 28), "4000000", ingresos_contrato=D("10000000"), porcentaje=D("40"),
                  costos_contrato=D("1000000"), gastos_contrato=D("300000"), retencion=D("100000")),
            _cert(s, k, date(2025, 3, 1), date(2025, 4, 30), "8000000", ingresos_contrato=D("20000000"), porcentaje=D("40")))


def test_un_anio_pasado_en_un_solo_documento(cliente_web, s):
    k = _contrato(s)
    _dos_bimestres(s, k)
    html = cliente_web.get(f"{RUTA}?anio=2025").text
    assert "GESTOR DE PRUEBA" in html and "Sin información completa" in html
    t, = _paginas(_bajar(cliente_web, "anio=2025", f"pdf-{k.id}"))
    for dato in ("01/01/2025 a 28/02/2025", "01/03/2025 a 30/04/2025", "30.000.000", "12.000.000",
                 "Sin las firmas no es una certificación", "Fecha de expedición: ____"):
        assert dato in t, dato
    # Faltan costos de un bimestre: el total queda en blanco, no con la suma de los otros
    assert t.count("1.000.000") == 1 and "Total $ 30.000.000 ____" in t
    # Lo certificado va hasta abril: mayo a diciembre no es un hueco del documento
    assert "No incluye información completa" not in t


def test_hueco_en_la_mitad_y_bimestre_sin_ingresos(cliente_web, s):
    k = _contrato(s)
    _dos_bimestres(s, k)
    _cert(s, k, date(2025, 9, 1), date(2025, 10, 31), "1000000")
    t, = _paginas(_bajar(cliente_web, "anio=2025", f"pdf-{k.id}"))
    assert "No incluye información completa de" in t
    # Se marcan desde la misma pantalla, que guarda además lo escrito
    for b in (3, 4):
        assert cliente_web.post(f"{RUTA}?anio=2025", data={"accion": f"sin-{k.id}-{b}"}).status_code == 302
    assert "ya no está pendiente" in cliente_web.post(f"{RUTA}?anio=2025", data={"accion": f"sin-{k.id}-1"}).text
    t, = _paginas(_bajar(cliente_web, "anio=2025", f"pdf-{k.id}"))
    assert "No incluye información completa de" not in t and t.count("Sin ingresos") == 2
    # La marca dice que no hubo ingresos; de costos y gastos no se sabe
    assert "30/06/2025 $ 0 ______________ ______________ Sin ingresos $ 0" in t
    cliente_web.post(f"{RUTA}?anio=2025", data={"accion": f"con-{k.id}-3"})
    assert "may-jun 2025" in _paginas(_bajar(cliente_web, "anio=2025", f"pdf-{k.id}"))[0]


def test_todos_los_gestores_y_una_por_periodo(cliente_web, s):
    k, k2 = _contrato(s), _otro(s)
    _dos_bimestres(s, k)
    _cert(s, k2, date(2025, 1, 1), date(2025, 2, 28), "777000")
    todas = _paginas(_bajar(cliente_web, "anio=2025", "pdf"))
    assert len(todas) == 2 and {("777.000" in t, "12.000.000" in t) for t in todas} == {(True, False), (False, True)}
    periodos = _paginas(_bajar(cliente_web, "anio=2025", f"periodos-{k.id}"))
    assert len(periodos) == 2 and "4.000.000" in periodos[0] and "8.000.000" in periodos[1]
    solo, = _paginas(_bajar(cliente_web, "anio=2025&bimestre=2", f"pdf-{k.id}"))
    assert "8.000.000" in solo and "4.000.000" not in solo


def test_completar_datos_no_cambia_ingreso_ni_contabilidad(cliente_web, s):
    from app import contab
    from app.models import Asiento
    k = _contrato(s)
    c = _cert(s, k, date(2025, 1, 1), date(2025, 2, 28), "4000000")
    contab.contabilizar_certificacion_participacion(s, c)
    contab.set_config(s, "periodo_bloqueado_hasta", "2025-12-31")
    s.commit()
    foto = lambda: [(a.id, a.fecha, a.descripcion, [(p.cuenta, p.debito, p.credito) for p in a.lineas]) for a in s.query(Asiento)]
    antes = foto()
    cliente_web.post(f"{RUTA}?anio=2025", data={"accion": "guardar", f"ingresos_contrato_{c.id}": "10.000.000",
                                               f"costos_contrato_{c.id}": "0", f"gastos_contrato_{c.id}": "", f"pct_{c.id}": "40"})
    s.expire_all()
    assert (c.ingresos_contrato, c.costos_contrato, c.gastos_contrato, c.porcentaje) == (D("10000000"), D("0"), None, D("40"))
    assert c.valor == D("4000000") and foto() == antes
    # Un dato imposible no guarda nada y no pierde lo escrito
    html = cliente_web.post(f"{RUTA}?anio=2025", data={"accion": f"pdf-{k.id}", f"ingresos_contrato_{c.id}": "3.000.000",
                                                      f"costos_contrato_{c.id}": "55"}).text
    s.expire_all()
    assert "no pueden ser menores" in html and 'value="3.000.000"' in html and c.costos_contrato == D("0")


def test_periodo_que_se_sale_y_sin_datos(cliente_web, s):
    assert "No hay ingresos registrados" in cliente_web.get(f"{RUTA}?anio=2025").text
    k = _contrato(s)
    _cert(s, k, date(2024, 12, 1), date(2025, 1, 31), "4000000")
    html = cliente_web.get(f"{RUTA}?anio=2025").text
    assert "su periodo se sale del elegido" in html and "Descargar certificación" not in html
    r = cliente_web.post(f"{RUTA}?anio=2025", data={"accion": f"pdf-{k.id}"})
    assert r.status_code == 200 and "No hay ingresos registrados para certificar" in r.text
    assert cliente_web.get(f"{RUTA}/pdf?anio=2025&que=pdf-{k.id}").status_code == 302


def test_porcentaje_pactado_solo_si_no_contradice(s):
    k = _contrato(s)
    k.porcentaje = D("40")
    sirve = _cert(s, k, date(2025, 1, 1), date(2025, 2, 28), "4000000", ingresos_contrato=D("10000000"))
    no = _cert(s, k, date(2025, 3, 1), date(2025, 4, 30), "5000000", ingresos_contrato=D("10000000"))
    assert certificaciones.certificado_de(sirve).filas[0].porcentaje == D("40")
    assert certificaciones.certificado_de(no).filas[0].porcentaje is None
    sin_base = _cert(s, k, date(2025, 5, 1), date(2025, 6, 30), "5000000")  # el pactado de hoy pudo ser otro entonces
    assert certificaciones.certificado_de(sin_base).filas[0].porcentaje is None


def test_quien_firma_sale_en_el_documento(cliente_web, s):
    k = _contrato(s)
    c = _cert(s, k, date(2025, 1, 1), date(2025, 2, 28), "4000000")
    cliente_web.post(f"/participacion/contrato/{k.id}", data={"nombre": k.nombre, "gestor_id": k.gestor_id, "activo": "on",
                                                              "firma_representante": "Persona Ficticia", "firma_contador_tp": "0000-T"})
    t, = _paginas(cliente_web.get(f"/participacion/certificacion/{c.id}/soporte"))
    assert "Nombre: Persona Ficticia" in t and "Tarjeta profesional: 0000-T" in t


def test_muchos_periodos_pasan_de_pagina_sin_perder_firmas(s):
    from app import exportar
    k = _contrato(s)
    filas = [certificaciones.Fila(date(2025, 1, 1), date(2025, 1, 31), _cert(s, k, date(2025, 1, 1), date(2025, 1, 31), "1000000"))
             for _ in range(40)]
    pdf = exportar.certificaciones_gestor_pdf({"nombre": "PARTÍCIPE", "nit": "1"}, [certificaciones.Certificado(k, filas, [], [])])
    from pypdf import PdfReader
    paginas = [p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages]
    assert len(paginas) == 2 and "40.000.000" in "".join(paginas)
    assert "Fecha de expedición" in paginas[-1] and "Representante legal" in paginas[-1] and "Sin las firmas" in paginas[-1]


def _uno(s, **kw):
    x, = certificaciones.certificados(s, date(2025, 1, 1), date(2025, 12, 31), date(2026, 12, 1), **kw)
    return x


def test_huecos_anteriores_al_inicio_escrito_o_al_programa(s):
    from app.models import Asiento
    k = _contrato(s)
    k.fecha_inicio = date(2025, 9, 1)
    s.add(Asiento(tipo="CG", numero=1, fecha=date(2026, 1, 5), descripcion="Primero", origen="manual"))
    _cert(s, k, date(2025, 1, 1), date(2025, 2, 28), "1000000")
    _cert(s, k, date(2025, 5, 1), date(2025, 6, 30), "1000000")
    assert _uno(s).huecos == ["mar-abr 2025"]


def test_un_solo_mes_no_dice_que_falta_el_bimestre(s):
    k = _contrato(s)
    _cert(s, k, date(2025, 1, 1), date(2025, 1, 31), "1000000")
    x = _uno(s)
    assert x.huecos == [] and x.faltan[0].nombre == "ene-feb 2025" and not x.faltan[0].marcable
    _cert(s, k, date(2025, 3, 1), date(2025, 4, 30), "1000000")
    s.expire_all()
    assert _uno(s).huecos == ["ene-feb 2025"]


def test_retencion_que_falta_en_un_periodo_deja_el_total_en_blanco(cliente_web, s):
    k = _contrato(s)
    b = _dos_bimestres(s, k)[1].id
    t, = _paginas(_bajar(cliente_web, "anio=2025", f"pdf-{k.id}"))
    assert "trasladada al partícipe ____" in t and "el total sale en blanco" in cliente_web.get(f"{RUTA}?anio=2025").text
    s.get(CertificacionParticipacion, b).retencion = D("0")
    s.commit()
    assert "trasladada al partícipe $ 100.000" in _paginas(_bajar(cliente_web, "anio=2025", f"pdf-{k.id}"))[0]


def test_avisa_ingresos_repetidos_y_porcentaje_que_no_cuadra(cliente_web, s):
    k = _contrato(s)
    a = _cert(s, k, date(2025, 1, 1), date(2025, 2, 28), "4000000")
    c = CertificacionParticipacion(contrato_id=k.id, fecha=date(2025, 2, 28), valor=D("4000000"), declarada_2593=True)
    s.add(c)  # reconocido con el 2593, sin periodo escrito
    s.commit()
    assert cliente_web.get(f"{RUTA}?anio=2025").text.count("verifique que no sea el mismo") == 2
    r = cliente_web.post(f"{RUTA}?anio=2025", data={"accion": f"pdf-{k.id}", f"ingresos_contrato_{a.id}": "10.000.000",
                                                   f"pct_{a.id}": "30"})
    html = cliente_web.get(r.location).text
    assert "Revíselos antes de pasar" in html and "Ingresos × % no da su parte" in html


def test_pantalla_vieja_no_borra_lo_guardado_en_otra(cliente_web, s):
    k = _contrato(s)
    c = _cert(s, k, date(2025, 1, 1), date(2025, 2, 28), "4000000", costos_contrato=D("7777777"))
    _bajar(cliente_web, "anio=2025", f"pdf-{k.id}", **{f"costos_contrato_{c.id}": "", f"antes_costos_contrato_{c.id}": "",
                                                       f"gastos_contrato_{c.id}": "5", f"antes_gastos_contrato_{c.id}": ""})
    s.expire_all()
    assert (c.costos_contrato, c.gastos_contrato) == (D("7777777"), D("5"))
    # Tampoco si en el camino hubo un error: el formulario vuelve con el mismo punto de partida
    html = cliente_web.post(f"{RUTA}?anio=2025", data={"accion": "guardar", f"costos_contrato_{c.id}": "", f"antes_costos_contrato_{c.id}": "",
                                                      f"ingresos_contrato_{c.id}": "1", f"antes_ingresos_contrato_{c.id}": ""}).text
    assert f'name="antes_costos_contrato_{c.id}" value=""' in html and "let cambiado = true" in html


def test_firmas_guarda_lo_escrito_y_vuelve(cliente_web, s):
    k = _contrato(s)
    c = _cert(s, k, date(2025, 1, 1), date(2025, 2, 28), "4000000")
    r = cliente_web.post(f"{RUTA}?anio=2025", data={"accion": f"firmas-{k.id}", f"gastos_contrato_{c.id}": "9"})
    s.expire_all()
    assert c.gastos_contrato == D("9") and f"/participacion/contrato/{k.id}?volver=" in r.location
    volver = re.search(r'name="volver" value="([^"]+)"', cliente_web.get(r.location).text)[1]
    r = cliente_web.post(f"/participacion/contrato/{k.id}", data={"nombre": k.nombre, "gestor_id": k.gestor_id, "activo": "on", "volver": volver})
    assert r.location == f"{RUTA}?anio=2025"


def test_fecha_de_expedicion_siempre_en_blanco(cliente_web, s):
    k = _contrato(s)
    _cert(s, k, date(2025, 1, 1), date(2025, 2, 28), "4000000", fecha_emision=date(2025, 3, 20))
    t, = _paginas(_bajar(cliente_web, "anio=2025&bimestre=1", f"pdf-{k.id}"))
    assert "20/03/2025" not in t and "Fecha de expedición: ____" in t


def test_contrato_inactivo_abre_el_suyo_y_nombres_distintos(cliente_web, s):
    k, k2 = _contrato(s), _otro(s)
    k2.gestor_id, k2.activo = k.gestor_id, False
    _cert(s, k, date(2025, 1, 1), date(2025, 2, 28), "1000000")
    _cert(s, k2, date(2025, 1, 1), date(2025, 2, 28), "1000000")
    html = cliente_web.get(f"/participacion/certificacion/nueva?contrato={k2.id}&periodo=2025-2").text
    assert re.search(rf'<option value="{k2.id}"[^>]*selected', html) and "2025-03-01" in html
    nombres = {_bajar(cliente_web, "anio=2025", q).headers["Content-Disposition"]
               for q in (f"pdf-{k.id}", f"periodos-{k.id}", f"pdf-{k2.id}", "pdf")}
    assert len(nombres) == 4
