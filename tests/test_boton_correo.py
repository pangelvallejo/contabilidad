"""Botón para buscar facturas en el correo desde el tablero. Buzón simulado."""
from app import contab, correo


def _activar(s):
    contab.set_config(s, "correo_usuario", "buzon@ejemplo.test")
    contab.set_config(s, "correo_clave", "clave-ficticia")
    s.commit()


def _buscar(cliente_web, volver="/"):
    return cliente_web.post("/adjuntar/correo", data={"volver": volver})


def test_boton_en_tablero_y_adjuntar(cliente_web):
    assert all('action="/adjuntar/correo"' in cliente_web.get(u).text for u in ("/", "/adjuntar"))


def test_sin_configurar_lleva_a_los_datos_del_buzon(cliente_web, monkeypatch):
    monkeypatch.setattr(correo, "revisar", lambda s: 1 / 0)
    assert _buscar(cliente_web).location.endswith("/configuracion/?falta=correo#correo")
    assert "escriba primero los datos de su buzón" in cliente_web.get("/configuracion/?falta=correo").text


def test_vuelve_al_tablero_con_el_resultado(cliente_web, s, monkeypatch):
    _activar(s)
    monkeypatch.setattr(correo, "revisar", lambda s: correo.ResultadoCorreo(revisados=9, importados=2, pendientes=1, quedan=True,
                        mensajes=[("Factura <b>", [f"OK archivo{i}.xml: " + "x" * 900 for i in range(9)])]))
    r = _buscar(cliente_web)
    assert r.location == "/" and len(r.headers["Set-Cookie"]) < 4000  # más grande, el navegador la descarta
    html = cliente_web.get("/").text
    assert "2 documentos registrados y 1 por resolver." in html and 'href="/adjuntar#bandeja"' in html
    assert "Factura &lt;b&gt;" in html and "Y 4 resultados más." in html and "Quedan mensajes por leer" in html
    assert _buscar(cliente_web, "https://ajeno.test").location == "/adjuntar"


def test_sin_novedades_y_error(cliente_web, s, monkeypatch):
    _activar(s)
    monkeypatch.setattr(correo, "revisar", lambda s: correo.ResultadoCorreo(revisados=3))
    _buscar(cliente_web)
    assert "No hay facturas ni soportes nuevos en el correo" in cliente_web.get("/").text
    monkeypatch.setattr(correo, "revisar", lambda s: correo.ResultadoCorreo(error="No se pudo conectar"))
    _buscar(cliente_web)
    assert "No se pudo conectar" in cliente_web.get("/").text
    # Se interrumpió después de registrar: se dicen las dos cosas
    monkeypatch.setattr(correo, "revisar", lambda s: correo.ResultadoCorreo(error="Se interrumpió", importados=3))
    _buscar(cliente_web)
    html = cliente_web.get("/").text
    assert "Se interrumpió" in html and "3 documentos registrados" in html and "/gastos/revisar\">Ver gastos" not in html


def test_no_se_lee_el_buzon_dos_veces_a_la_vez(s, monkeypatch):
    dentro = []

    def leer(session, limite):
        dentro.append(correo.revisar(session).error)
        return correo.ResultadoCorreo()

    monkeypatch.setattr(correo, "_revisar", leer)
    assert correo.revisar(s).error is None and "ya está revisando" in dentro[0] and len(dentro) == 1
    assert correo.revisar(s).error is None  # al terminar queda libre


def test_dice_que_quedan_mensajes(s, monkeypatch):
    _activar(s)

    class Buzon:
        def select(self, *a, **k):
            return "OK", [b"3"]

        def uid(self, orden, *a):
            return ("OK", [b"1 2 3"]) if orden == "search" else ("OK", [(b"1", b"Subject: hola\r\n\r\ntexto")])

        def logout(self):
            pass

    monkeypatch.setattr(correo, "conectar", lambda s: (Buzon(), correo.configuracion(s)))
    monkeypatch.setattr(correo, "_cabeceras", lambda imap, ids: {i: {"Message-ID": i.decode()} for i in ids})
    primera, segunda = correo.revisar(s, limite=2), correo.revisar(s, limite=2)
    assert (primera.revisados, primera.quedan, segunda.revisados, segunda.quedan) == (2, True, 1, False)


def test_mensaje_sin_descargar_no_dice_que_no_hay_nada(s, monkeypatch):
    _activar(s)

    class Buzon:
        def select(self, *a, **k):
            return "OK", [b"2"]

        def uid(self, orden, *a):
            return ("OK", [b"1 2"]) if orden == "search" else ("NO", [])

        def logout(self):
            pass

    monkeypatch.setattr(correo, "conectar", lambda s: (Buzon(), correo.configuracion(s)))
    monkeypatch.setattr(correo, "_cabeceras", lambda imap, ids: {i: {"Message-ID": i.decode()} for i in ids})
    assert correo.revisar(s).pendientes == 1  # un solo aviso en la bandeja para los dos
    from app.models import DocumentoPendiente
    s.query(DocumentoPendiente).one().estado = "descartado"
    s.commit()
    monkeypatch.setattr(correo, "_cabeceras", lambda imap, ids: {i: {"Message-ID": "otro" + i.decode()} for i in ids})
    assert correo.revisar(s).pendientes == 1 and s.query(DocumentoPendiente).one().estado == "pendiente"


def test_revision_automatica_que_coincide_no_es_una_falla(s, monkeypatch):
    from app import tareas
    _activar(s)
    monkeypatch.setitem(tareas.ESTADO, "ultimo_correo", None)
    monkeypatch.setitem(tareas.ESTADO, "errores", [])
    with correo._REVISANDO:
        tareas.ciclo_correo(lambda: s)
    assert tareas.ESTADO["ultimo_correo"] is None and tareas.ESTADO["errores"] == []


def test_se_interrumpe_por_la_red_o_por_el_disco(s, monkeypatch):
    _activar(s)
    for falla, dice in ((TimeoutError("x"), "se perdió la conexión"), (OSError("disco lleno"), "disco lleno")):
        class Buzon:
            def select(self, *a, **k):
                raise falla

            def logout(self):
                pass

        monkeypatch.setattr(correo, "conectar", lambda s: (Buzon(), correo.configuracion(s)))
        assert dice in correo.revisar(s).error
