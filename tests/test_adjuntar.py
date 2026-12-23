"""Pantalla Adjuntar: reconocer cada archivo y no perder ninguno (bandeja, correo y carpeta vigilada)."""
import io
import re
import zipfile
from datetime import date
from email.message import EmailMessage

import pytest
from fpdf import FPDF
from pila_sintetica import pdf_pila
from recibo_2593_sintetico import pdf_2593
from ubl import factura_compra

PROV = ("800111222", "3", "PROVEEDOR FICTICIO SAS")
EXTRACTO = "Fecha,Descripción,Valor\n05/03/2026,PAGO PSE ENERGIA,-119000\n09/03/2026,INTERESES,1500\n".encode()


def pdf_texto(*lineas):
    pdf = FPDF()
    pdf.set_font("helvetica", size=10)
    pdf.add_page()
    for linea in lineas:
        pdf.cell(0, 6, linea, new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def zip_de(**archivos):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for nombre, contenido in archivos.items():
            z.writestr(nombre.replace("_", "."), contenido)
    return buf.getvalue()


def adjuntar(web, *archivos):
    r = web.post("/adjuntar", data={"archivos": [(io.BytesIO(c), n) for n, c in archivos]},
                 content_type="multipart/form-data")
    assert r.status_code == 200
    return re.sub(r"\s+", " ", r.get_data(as_text=True))


def resolver(web, id, **datos):
    r = web.post(f"/adjuntar/{id}", data=datos, follow_redirects=True)
    assert r.status_code == 200
    return r.get_data(as_text=True)


class Vivo:
    """Fila que se vuelve a leer en cada consulta: las rutas cierran la sesión que comparten con la prueba."""

    def __init__(self, s, fila):
        self.__dict__.update(s=s, modelo=type(fila), id=fila.id)

    def __getattr__(self, campo):
        self.s.expire_all()
        return getattr(self.s.get(self.modelo, self.id), campo)


def documento(s, **filtro):
    from app.models import DocumentoPendiente
    return Vivo(s, s.query(DocumentoPendiente).filter_by(**filtro).one())


def bloquear(s, hasta):
    from app import contab
    contab.set_config(s, "periodo_bloqueado_hasta", hasta)
    s.commit()


def buzon(monkeypatch, *mensajes):
    """Buzón simulado: cada mensaje es una lista de (nombre, contenido)."""
    from app import correo
    crudos = {}
    for i, adjuntos in enumerate(mensajes, 1):
        msg = EmailMessage()
        msg["Subject"], msg["Message-ID"] = f"Mensaje {i}", f"<m{i}@prueba>"
        msg.set_content("Adjunto")
        for nombre, contenido in adjuntos:
            msg.add_attachment(contenido, maintype="application", subtype="octet-stream", filename=nombre)
        crudos[str(i).encode()] = msg.as_bytes()

    class Imap:
        def select(self, *a, **k): return "OK", [b"1"]
        def logout(self): pass

        def uid(self, cmd, *args):
            if cmd == "search":
                return "OK", [b" ".join(crudos)]
            if "HEADER" in args[1]:
                return "OK", [(b"%s (UID %s" % (u, u), crudos[u].split(b"\n\n")[0] + b"\n\n") for u in crudos]
            return "OK", [(b"1", crudos[args[0]])]

    monkeypatch.setattr(correo, "conectar", lambda session: (Imap(), {"correo_carpeta": "INBOX", "correo_dias": "30",
                                                                      "correo_filtro": ""}))


def test_reconoce_cada_tipo():
    from app.clasificador import clasificar
    certificacion = pdf_texto("CERTIFICACION", "Contrato de cuentas en participacion", "El gestor certifica el resultado")
    casos = [("a.xml", b"<x/>", "xml"), ("a.zip", b"", "xml"), ("p.pdf", pdf_pila()[0], "pila"),
             ("i.pdf", pdf_2593(), "2593"), ("c.pdf", certificacion, "certificacion"), ("e.csv", EXTRACTO, "extracto"),
             ("o.csv", b"hola,mundo\n1,2\n", "otro"), ("o.pdf", pdf_texto("Carta cualquiera"), "otro"),
             ("roto.pdf", b"%PDF-1.4 roto", "otro"), ("foto.png", b"\x89PNG", "otro")]
    for nombre, contenido, tipo in casos:
        assert clasificar(nombre, contenido).tipo == tipo, nombre
    # Una planilla que no cuadra sigue siendo una planilla, con la explicación del lector
    mala = clasificar("p.pdf", pdf_pila(total_cuadra=False)[0])
    assert mala.tipo == "pila" and mala.leido is None and mala.error


def test_adjuntar_varios_a_la_vez(cliente_web, s):
    from app.models import Asiento, DocumentoPendiente, Gasto
    html = adjuntar(cliente_web, ("f.xml", factura_compra("F-1", "2026-03-05", PROV, 100_000, 19_000).encode()),
                    ("pila.pdf", pdf_pila()[0]), ("simple.pdf", pdf_2593()), ("banco.csv", EXTRACTO),
                    ("carta.pdf", pdf_texto("Carta cualquiera")), ("virus.exe", b"MZ"))
    assert s.query(Gasto).count() == 1
    assert {p.tipo: p.motivo for p in s.query(DocumentoPendiente)} == {
        "pila": "por_confirmar", "2593": "por_confirmar", "extracto": "elegir_banco", "otro": "error"}
    assert s.query(Asiento).filter(~Asiento.origen.like("gasto:%")).count() == 0  # nada más se registró solo
    assert "Este tipo de archivo no se admite" in html and "/pila/?doc=" in html and "/impuestos/recibos?doc=" in html
    assert 'title="Documentos por resolver">4<' in html  # contador del menú


def test_mismo_archivo_dos_veces_y_descartar(cliente_web, s):
    from app import archivos
    from app.models import DocumentoPendiente
    carta = ("carta.pdf", pdf_texto("Carta cualquiera"))
    adjuntar(cliente_web, carta)
    adjuntar(cliente_web, carta)
    p = documento(s)
    resolver(cliente_web, p.id, accion="descartar")
    html = adjuntar(cliente_web, carta)
    p = documento(s)
    assert p.estado == "descartado" and "usted lo descartó" in html and archivos.ruta_absoluta(p.archivo).is_file()
    resolver(cliente_web, p.id, accion="reabrir")
    assert p.estado == "pendiente"


def test_pila_y_2593_se_resuelven_al_confirmarlos(cliente_web, s):
    from app.models import Banco, DocumentoPendiente, PagoImpuesto, PlanillaPila
    adjuntar(cliente_web, ("pila.pdf", pdf_pila()[0]), ("simple.pdf", pdf_2593()))
    docs = {p.tipo: Vivo(s, p) for p in s.query(DocumentoPendiente)}
    banco = s.query(Banco).filter_by(activo=True).first().id
    for tipo, ruta, fecha in (("pila", "/pila/", "2026-04-21"), ("2593", "/impuestos/recibos", "2026-05-21")):
        html = cliente_web.get(f"{ruta}?doc={docs[tipo].id}").get_data(as_text=True)
        assert docs[tipo].archivo in html, tipo
        campos = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', html))
        campos |= {n: "on" for n in re.findall(r'type="checkbox" name="((?:registrar|pagar)\w*)"', html)}
        campos |= {f"fecha_{campos['fila']}": fecha, "banco_id": str(banco), "accion": "registrar"}
        r = cliente_web.post(ruta, data=campos, follow_redirects=True)
        assert r.status_code == 200
    assert s.query(PlanillaPila).count() == 1 and s.query(PagoImpuesto).count() >= 1
    assert {p.estado for p in s.query(DocumentoPendiente)} == {"resuelto"}
    # Volver a adjuntarlos: ya están, y no vuelven a la bandeja
    html = adjuntar(cliente_web, ("pila.pdf", pdf_pila()[0]), ("simple.pdf", pdf_2593()))
    assert html.count("ya estaba registrad") == 2
    assert s.query(DocumentoPendiente).filter_by(estado="pendiente").count() == 0


def test_2593_de_otra_empresa_no_se_registra(cliente_web, s):
    from app.models import DocumentoPendiente
    html = adjuntar(cliente_web, ("simple.pdf", pdf_2593(nit="9001112223")))
    p = documento(s)
    assert p.motivo == "ajeno" and "no es el de la empresa" in html and "/impuestos/recibos?doc=" not in html
    resolver(cliente_web, p.id, accion="reintentar")
    assert p.estado == "pendiente"


def test_extracto_pide_banco_y_sigue_en_la_conciliacion(cliente_web, s):
    from app.models import Banco, DocumentoPendiente, MovimientoBanco
    adjuntar(cliente_web, ("banco.csv", EXTRACTO))
    p = documento(s)
    assert "Elija el banco" in resolver(cliente_web, p.id, accion="extracto")
    assert s.query(MovimientoBanco).count() == 0
    resolver(cliente_web, p.id, accion="extracto", banco_id=str(s.query(Banco).first().id))
    assert s.query(MovimientoBanco).count() == 2 and p.estado == "resuelto"


def test_certificacion_abre_su_formulario_con_el_archivo(cliente_web, s):
    from app.models import CertificacionParticipacion, ContratoParticipacion, DocumentoPendiente, Tercero
    k = ContratoParticipacion(nombre="Contrato", gestor=Tercero(nit="900100202", nombre="Gestor", tipo_doc="31"))
    s.add(k)
    s.commit()
    adjuntar(cliente_web, ("cert.pdf", pdf_texto("Se certifica el contrato de cuentas en participacion")))
    p = documento(s)
    ruta = f"/participacion/certificacion/nueva?doc={p.id}"
    assert "cert.pdf" in cliente_web.get(ruta).get_data(as_text=True)
    cliente_web.post(ruta, data={"doc": p.id, "contrato_id": k.id, "periodo_desde": "2026-03-01", "periodo_hasta": "2026-03-31",
                                 "fecha": "2026-03-31", "valor": "1.000.000"})
    assert s.query(CertificacionParticipacion).one().soporte_archivo == p.archivo and p.estado == "resuelto"


def test_zip_con_un_documento_bueno_y_otro_malo(cliente_web, s):
    from app.models import DocumentoPendiente, Gasto
    adjuntar(cliente_web, ("dos.zip", zip_de(buena_xml=factura_compra("F-1", "2026-03-05", PROV, 100_000, 19_000),
                                             mala_xml="esto no es un xml")))
    assert s.query(Gasto).count() == 1
    p = documento(s)
    assert p.motivo == "error" and p.nombre == "mala.xml"


def test_xml_de_otra_empresa_solo_se_descarta(cliente_web, s):
    from app.models import DocumentoPendiente, Gasto
    from ubl import contenedor
    from ubl import documento as ubl
    otra = ("900777666", "5", "OTRA EMPRESA FICTICIA")
    xml = contenedor(ubl(numero="Z-1", cufe="z1", fecha="2026-03-05", emisor=PROV, receptor=otra, base=100, iva=0),
                     "Z-1", "z1", "2026-03-05", PROV, otra)
    adjuntar(cliente_web, ("z.xml", xml.encode()))
    p = documento(s)
    assert p.motivo == "ajeno"
    resolver(cliente_web, p.id, accion="aparte")
    assert s.query(Gasto).count() == 0 and p.estado == "pendiente"


def test_correo_factura_en_bimestre_bloqueado_no_se_pierde(cliente_web, s, monkeypatch):
    from app import contab, correo
    from app.models import CorreoProcesado, DocumentoPendiente, Gasto
    bloquear(s, "2026-04-30")
    buzon(monkeypatch, [("f.xml", factura_compra("F-9", "2026-03-05", PROV, 100_000, 19_000).encode()),
                        ("f.pdf", pdf_texto("Representación gráfica".encode("latin-1", "ignore").decode("latin-1")))])
    r = correo.revisar(s)
    assert r.error is None and (r.importados, r.pendientes) == (0, 1)
    assert "Quedó en Adjuntar" in s.query(CorreoProcesado).one().resultado
    p = documento(s)
    assert (p.motivo, p.origen, p.estado) == ("bloqueado", "correo", "pendiente")
    # Sin marcar la casilla no se registra
    resolver(cliente_web, p.id, accion="reintentar")
    assert s.query(Gasto).count() == 0 and p.estado == "pendiente"
    resolver(cliente_web, p.id, accion="reintentar", mover_bloqueo="on")
    g = s.query(Gasto).one()
    assert p.estado == "resuelto" and g.origen == "correo" and g.soporte_archivo and g.xml_archivo
    assert contab.periodo_bloqueado_hasta(s) == date(2026, 4, 30)  # el bloqueo queda como estaba


def test_correo_pila_no_se_contabiliza_sola_y_otros_pdf_se_ignoran(s, monkeypatch):
    from app import correo
    from app.models import Asiento, CorreoProcesado, DocumentoPendiente
    buzon(monkeypatch, [("planilla.pdf", pdf_pila()[0])], [("promocion.pdf", pdf_texto("Ofertas del mes"))])
    r = correo.revisar(s)
    assert r.error is None and r.pendientes == 1
    p = documento(s)
    assert (p.tipo, p.motivo, p.origen) == ("pila", "por_confirmar", "correo")
    assert s.query(Asiento).count() == 0
    assert "promocion.pdf" in " ".join(m.resultado for m in s.query(CorreoProcesado))  # queda dicho en el correo leído


def test_correo_si_falla_no_queda_como_leido(s, monkeypatch):
    from app import bandeja, correo
    from app.models import CorreoProcesado, DocumentoPendiente
    buzon(monkeypatch, [("planilla.pdf", pdf_pila()[0])])

    def falla(*a, **k):
        raise OSError("disco lleno")
    with monkeypatch.context() as m:
        m.setattr(bandeja, "guardar", falla)
        assert "disco lleno" in correo.revisar(s).error
    assert s.query(CorreoProcesado).count() == 0
    assert correo.revisar(s).pendientes == 1 and s.query(DocumentoPendiente).count() == 1


def test_correo_no_repite_lo_descartado(cliente_web, s, monkeypatch):
    from app import correo
    from app.models import DocumentoPendiente, Gasto
    xml = factura_compra("F-9", "2026-03-05", PROV, 100_000, 19_000).encode()
    bloquear(s, "2026-04-30")
    adjuntar(cliente_web, ("f.xml", xml))
    resolver(cliente_web, s.query(DocumentoPendiente).one().id, accion="descartar")
    bloquear(s, "")
    buzon(monkeypatch, [("f.xml", xml)])
    correo.revisar(s)
    assert s.query(Gasto).count() == 0


def test_actualizacion_vuelve_a_leer_los_correos_bloqueados(s, monkeypatch, tmp_path):
    from app import _releer_correos_bloqueados, contab, correo
    from app.models import CorreoProcesado, DocumentoPendiente, Gasto
    s.add_all([CorreoProcesado(mensaje_id=correo._clave_mensaje("<m1@prueba>", b"1"), asunto="Mensaje 1", resultado="NO f.xml: Error al registrar: El "
                               "periodo hasta el 30/04/2026 está bloqueado porque ya se declaró."),
               CorreoProcesado(mensaje_id="m2", asunto="Otro", resultado="OK g.xml: Gasto registrado")])
    contab.set_config(s, "correos_bloqueados_releer", "")
    s.commit()
    for _ in range(2):
        _releer_correos_bloqueados(s)
    assert [m.mensaje_id for m in s.query(CorreoProcesado)] == ["m2"]
    aviso = documento(s)
    assert aviso.tipo == "correo" and aviso.estado == "pendiente"
    buzon(monkeypatch, [("f.xml", factura_compra("F-9", "2026-03-05", PROV, 100_000, 19_000).encode())])
    correo.revisar(s)
    assert s.query(Gasto).count() == 1 and aviso.estado == "resuelto"


def test_carpeta_vigilada_recibe_pdf_y_extractos(s, tmp_path):
    from app import contab, vigilancia
    from app.models import DocumentoPendiente, Gasto
    carpeta = tmp_path / "vigilada"
    carpeta.mkdir()
    contab.set_config(s, "carpeta_vigilada", str(carpeta))
    s.commit()
    (carpeta / "pila.pdf").write_bytes(pdf_pila()[0])
    (carpeta / "banco.csv").write_bytes(EXTRACTO)
    (carpeta / "ad0800111222.xml").write_text(factura_compra("F-1", "2026-03-05", PROV, 100_000, 19_000), encoding="utf-8")
    (carpeta / "ad0800111222.pdf").write_bytes(pdf_texto("Factura F-1"))
    vigilancia.revisar(s)
    assert {p.tipo for p in s.query(DocumentoPendiente)} == {"pila", "extracto"}
    assert {p.origen for p in s.query(DocumentoPendiente)} == {"carpeta"}
    assert s.query(Gasto).one().soporte_archivo  # el PDF con el nombre del XML es su soporte
    assert len(list((carpeta / "importados").glob("*.*"))) >= 4 and not (carpeta / "errores").exists()


@pytest.mark.parametrize("ruta", ["/", "/adjuntar", "/gastos/duplicados", "/historial"])
def test_pantallas_abren(cliente_web, s, ruta):
    adjuntar(cliente_web, ("carta.pdf", pdf_texto("Carta cualquiera")))
    assert cliente_web.get(ruta).status_code == 200
