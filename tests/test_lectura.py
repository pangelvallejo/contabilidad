"""Lectura de soportes con Claude. La API se reemplaza por un servidor local: la petición sí viaja por HTTP."""
import base64
import io
import json
import threading
from datetime import date, timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fpdf import FPDF

CLAVE = "sk-ant-prueba-" + "x" * 30
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
AYER = date.today() - timedelta(days=1)


def _datos(**cambios):
    base = {"tipo": "cuenta_de_cobro", "numero": "7", "fecha": AYER.isoformat(), "vencimiento": None,
            "proveedor_nombre": "Papelería El Ejemplo", "proveedor_documento": "900.123.456-8",
            "proveedor_tipo_documento": "nit", "comprador_nombre": None, "comprador_documento": None,
            "descripcion": "Resma de papel", "categoria": None, "moneda": "COP", "base": 84500, "iva": 0,
            "otros_impuestos": 0, "propina": 0, "total": 84500, "a_credito": False, "cufe": None, "dudas": []}
    return base | cambios


def _respuesta(datos, fin="end_turn"):
    return 200, {"stop_reason": fin, "usage": {"input_tokens": 5000, "output_tokens": 1000},
                 "content": [{"type": "thinking", "thinking": ""},
                             {"type": "text", "text": json.dumps(datos) if isinstance(datos, dict) else datos}]}


def _error(codigo, mensaje="detalle"):
    return codigo, {"type": "error", "error": {"type": "x", "message": mensaje}}


@pytest.fixture()
def api(app, monkeypatch):
    """Servidor local en lugar de la API: `api.respuestas` es la cola y `api.recibidas` lo que se envió."""
    from app import lectura

    class Api:
        respuestas, recibidas = [], []

    Api.respuestas, Api.recibidas = [], []

    class Manejador(BaseHTTPRequestHandler):
        def do_POST(self):
            cuerpo = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            Api.recibidas.append((dict((k.lower(), v) for k, v in self.headers.items()), cuerpo))
            codigo, r = Api.respuestas.pop(0)
            crudo = r if isinstance(r, bytes) else json.dumps(r).encode()
            self.send_response(codigo)
            self.send_header("Content-Length", str(len(crudo)))
            self.end_headers()
            self.wfile.write(crudo)

        def log_message(self, *a):
            pass

    servidor = HTTPServer(("127.0.0.1", 0), Manejador)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setattr(lectura, "URL", f"http://127.0.0.1:{servidor.server_port}/v1/messages")
    monkeypatch.setattr(lectura, "REINTENTOS", (0, 0))
    lectura.guardar_clave(CLAVE)
    yield Api
    servidor.shutdown()
    servidor.server_close()


def _pdf(*renglones):
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("helvetica", size=9)
    for r in renglones or ("CUENTA DE COBRO",):
        pdf.cell(0, 8, r, new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def _adjuntar(cliente, s, nombre="recibo.png", contenido=PNG):
    from app.models import DocumentoPendiente
    cliente.post("/adjuntar", data={"archivos": (io.BytesIO(contenido), nombre)})
    return s.query(DocumentoPendiente).order_by(DocumentoPendiente.id.desc()).first().id


def _pendiente(s, pid):
    from app.models import DocumentoPendiente
    return s.get(DocumentoPendiente, pid)


def _form(s, **cambios):
    from app import lectura
    return lectura.formulario(s, _datos(**cambios))


# ------------------------------------------------------------------ de principio a fin

def test_de_la_bandeja_al_gasto(api, cliente_web, s):
    from app.models import Asiento, Gasto
    api.respuestas = [_respuesta(_datos())]
    pid = _adjuntar(cliente_web, s)
    assert "Leer con Claude" in cliente_web.get("/adjuntar").text and not api.recibidas  # nada se envía solo
    r = cliente_web.post(f"/adjuntar/{pid}", data={"accion": "leer"})
    assert r.headers["Location"].endswith(f"/gastos/nuevo?doc={pid}")
    html = cliente_web.get(f"/gastos/nuevo?doc={pid}").text
    assert 'value="84.500"' in html and "Papelería El Ejemplo" in html and "/archivo/" in html
    assert s.query(Gasto).count() == 0  # leer no registra nada
    form, _ = _form(s)
    cliente_web.post(f"/gastos/nuevo?doc={pid}", data=form | {"cuenta_pago": "110505"})
    g = s.query(Gasto).one()
    assert (g.total, g.tipo_soporte, g.proveedor.nit, g.fecha) == (Decimal(84500), "CC", "900123456", AYER)
    assert g.soporte_archivo == _pendiente(s, pid).archivo and _pendiente(s, pid).estado == "resuelto"
    assert s.query(Asiento).filter_by(origen=f"gasto:{g.id}").count() == 1
    # Repetir el envío del formulario no crea otro gasto, y adjuntar el mismo archivo avisa
    cliente_web.post(f"/gastos/nuevo?doc={pid}", data=form | {"cuenta_pago": "110505", "otro_gasto": "1"})
    assert s.query(Gasto).count() == 1
    r = cliente_web.post("/adjuntar", data={"archivos": (io.BytesIO(PNG), "otra vez.png")})
    assert "Ya es el soporte de un gasto registrado" in r.text and len(api.recibidas) == 1


def test_que_se_envia(api, cliente_web, s):
    api.respuestas = [_respuesta(_datos())]
    pid = _adjuntar(cliente_web, s)
    cliente_web.post(f"/adjuntar/{pid}", data={"accion": "leer"})
    cabeceras, cuerpo = api.recibidas[0]
    assert cabeceras["x-api-key"] == CLAVE and cabeceras["anthropic-version"] == "2026-10-21"
    imagen, texto = cuerpo["messages"][0]["content"]
    assert base64.b64decode(imagen["source"]["data"]) == PNG and imagen["source"]["media_type"] == "image/png"
    # Del programa solo salen los nombres de las categorías: ni la firma, ni terceros, ni el nombre del archivo
    from app.contab import config
    from app.models import CategoriaGasto
    lineas = [x[2:] for x in texto["text"].splitlines() if x.startswith("- ")]
    assert set(lineas) == {c.nombre for c in s.query(CategoriaGasto).filter_by(activa=True)}
    assert config(s, "empresa_nit", "901913577") not in json.dumps(cuerpo) and "recibo.png" not in json.dumps(cuerpo)


def test_sin_clave_se_registra_a_mano_con_el_documento_al_lado(app, cliente_web, s):
    from app.models import CategoriaGasto, Gasto
    pid = _adjuntar(cliente_web, s)
    html = cliente_web.get("/adjuntar").text
    assert "Leer con Claude" not in html and f"/gastos/nuevo?doc={pid}" in html
    assert "/archivo/" in cliente_web.get(f"/gastos/nuevo?doc={pid}").text
    cat = s.query(CategoriaGasto).first().id
    cliente_web.post(f"/gastos/nuevo?doc={pid}", data={"tipo_soporte": "RE", "fecha": AYER.isoformat(), "categoria_id": cat,
                                                       "subtotal": "5000", "cuenta_pago": "110505"})
    assert s.query(Gasto).one().soporte_archivo == _pendiente(s, pid).archivo
    r = cliente_web.post(f"/adjuntar/{pid}", data={"accion": "leer"}, follow_redirects=True)
    assert r.status_code == 200


def test_error_al_guardar_conserva_documento_y_datos(api, cliente_web, s):
    from app.models import Gasto
    pid = _adjuntar(cliente_web, s)
    r = cliente_web.post(f"/gastos/nuevo?doc={pid}", data={"tipo_soporte": "RE", "fecha": AYER.isoformat(), "categoria_id": "",
                                                           "subtotal": "5000", "descripcion": "taxi"})
    assert "taxi" in r.text and "/archivo/" in r.text and s.query(Gasto).count() == 0
    api.respuestas = [_respuesta(_datos(dudas=["Renglón borroso."]))]
    cliente_web.post(f"/adjuntar/{pid}", data={"accion": "leer"})
    r = cliente_web.post(f"/gastos/nuevo?doc={pid}", data={"tipo_soporte": "RE", "fecha": AYER.isoformat(), "categoria_id": "",
                                                           "subtotal": "7000", "descripcion": "taxi"})
    assert "Renglón borroso." in r.text and 'value="7000"' in r.text  # los avisos siguen y manda lo que escribió el usuario
    assert _pendiente(s, pid).estado == "pendiente"


def test_lo_que_no_es_gasto_se_queda_en_la_bandeja(api, cliente_web, s):
    api.respuestas = [_respuesta(_datos(tipo="no_es_un_gasto", dudas=["Es un contrato."]))]
    pid = _adjuntar(cliente_web, s)
    r = cliente_web.post(f"/adjuntar/{pid}", data={"accion": "leer"})
    assert r.headers["Location"].endswith("/adjuntar")
    assert "Es un contrato." in _pendiente(s, pid).mensaje and _pendiente(s, pid).estado == "pendiente"


def test_adjuntar_de_nuevo_no_borra_la_lectura(api, cliente_web, s):
    api.respuestas = [_respuesta(_datos())]
    pid = _adjuntar(cliente_web, s)
    cliente_web.post(f"/adjuntar/{pid}", data={"accion": "leer"})
    assert _adjuntar(cliente_web, s) == pid
    p = _pendiente(s, pid)
    assert p.motivo == "leido" and p.lectura and "Leído" in p.mensaje


# ------------------------------------------------------------------ comprobaciones

def test_lo_que_no_se_leyo_queda_vacio(s):
    form, avisos = _form(s, fecha=None, base=None, total=None, proveedor_documento=None, numero=None)
    assert form["fecha"] == "" and form["subtotal"] == "" and form["nuevo_nit"] == ""
    texto = " ".join(avisos)
    assert "No se leyó la fecha" in texto and "No se leyó la base" in texto and "No se leyó el NIT" in texto


def test_fecha_no_leida_no_se_reemplaza_por_hoy(api, cliente_web, s):
    api.respuestas = [_respuesta(_datos(fecha=None))]
    pid = _adjuntar(cliente_web, s)
    cliente_web.post(f"/adjuntar/{pid}", data={"accion": "leer"})
    assert 'name="fecha" value=""' in cliente_web.get(f"/gastos/nuevo?doc={pid}").text


@pytest.mark.parametrize("cambios, aviso", [
    ({"total": 90000}, "suman"), ({"iva": 40000, "total": 124500}, "19 %"),
    ({"proveedor_documento": "900.123.456-1"}, "dígito de verificación"),
    ({"fecha": (date.today() + timedelta(days=3)).isoformat()}, "futura"), ({"fecha": "2020-01-01"}, "más de un año"),
    ({"comprador_documento": "800.111.222-3", "comprador_nombre": "Otra Empresa"}, "a nombre de otro"),
    ({"a_credito": None}, "ya se pagó"), ({"base": -84500, "total": -84500}, "negativos"),
    ({"propina": 8450, "total": 92950}, "propina"), ({"dudas": ["El número está borroso."]}, "borroso"),
    ({"iva": None, "total": None}, "No se leyó el IVA"), ({"tipo": "factura_del_exterior", "moneda": ""}, "No se leyó la moneda"),
    ({"proveedor_tipo_documento": "exterior"}, "su país")])
def test_avisos(s, cambios, aviso):
    from app import contab
    contab.set_config(s, "empresa_nit", "901000001")
    _, limpio = _form(s)
    assert not limpio
    _, avisos = _form(s, **cambios)
    assert aviso in " ".join(avisos)


@pytest.mark.parametrize("moneda", ["usd", "US$", "USD$", "dólares", "U.S.D."])
def test_otra_moneda_no_se_registra_como_pesos(s, moneda):
    form, avisos = _form(s, moneda=moneda, base=20, total=20)
    assert form["subtotal"] == "" and "USD 20" in form["notas"] and "otra moneda" in " ".join(avisos)


@pytest.mark.parametrize("moneda", ["COP", "$", "", None, "pesos colombianos", "Pesos M/cte", "COL$"])
def test_pesos(s, moneda):
    assert _form(s, moneda=moneda)[0]["subtotal"] == "84.500"
    assert _form(s, moneda="" if moneda == "" else None, tipo="factura_del_exterior")[0]["subtotal"] == ""


@pytest.mark.parametrize("escrito, nit", [
    ("9001234568", "900123456"), ("900123456 8", "900123456"), ("900.123.456–8", "900123456"), ("NIT 900.123.456-8", "900123456"),
    ("900.123.456-8 IVA RESPONSABLE", "900123456"), ("900123456", "900123456"), ("C.C. 1.020.304.050", "1020304050"),
    ("52.123.456 de Bogotá", "52123456"), ("no dice", ""),
    ("NIT 900.123.456-8 Tel 300 123 4567", "900123456"), ("Tel. 300 123 4567 NIT 900.123.456-8", "900123456"),
    ("NIT 900.123.456-8 Res. 18764012345678", "900123456"), ("Cédula de ciudadanía número 1.020.304.050 Cel 3001234567", "1020304050"),
    ("Número de Identificación Tributaria 900.123.456-8", "900123456"), ("C.C. 79'456.123", "79456123"),
    ("C.C. 1'020.304.050", "1020304050"), ("Marcel 79.456.123 2", "79456123"), ("900.123.456 1", "900123456")])
def test_nit_como_venga_escrito(s, escrito, nit):
    assert _form(s, proveedor_documento=escrito)[0]["nuevo_nit"] == nit


def test_proveedor_registrado_solo_como_cliente(api, cliente_web, s):
    from app.models import Gasto, Tercero
    t = Tercero(nit="900123456", nombre="Papelería El Ejemplo SAS", es_cliente=True)
    s.add(t)
    s.commit()
    tid = t.id
    api.respuestas = [_respuesta(_datos())]
    pid = _adjuntar(cliente_web, s)
    cliente_web.post(f"/adjuntar/{pid}", data={"accion": "leer"})
    assert f'<option value="{tid}" selected>' in cliente_web.get(f"/gastos/nuevo?doc={pid}").text
    cliente_web.post(f"/gastos/nuevo?doc={pid}", data=_form(s)[0] | {"cuenta_pago": "110505"})
    assert s.query(Gasto).one().proveedor_id == tid and s.get(Tercero, tid).es_proveedor


def test_nombre_de_otro_proveedor(s):
    from app.models import Tercero
    s.add(Tercero(nit="900123456", nombre="Software Ficticio S.A.S.", es_proveedor=True))
    s.flush()
    assert "ese NIT está registrado como" in " ".join(_form(s, proveedor_nombre="Ferretería El Tornillo SAS")[1])
    assert "ese NIT está registrado como" not in " ".join(_form(s, proveedor_nombre="Software Ficticio Ltda")[1])


@pytest.mark.parametrize("comprador, descontable", [("901.000.001", True), ("9010000011", None), ("", False), ("800.111.222-3", False)])
def test_iva_descontable_solo_a_nombre_de_la_firma(s, comprador, descontable):
    from app import contab
    from app.dian_xml import digito_verificacion
    from app.models import CategoriaGasto
    contab.set_config(s, "empresa_nit", "901000001-" + digito_verificacion("901000001"))
    if descontable is None:  # con el DV pegado
        comprador, descontable = "901000001" + digito_verificacion("901000001"), True
    cat = s.query(CategoriaGasto).filter_by(iva_descontable_def=True, activa=True).first().nombre
    form, avisos = _form(s, tipo="factura_electronica", iva=16055, total=100555, comprador_documento=comprador, categoria=cat)
    assert form["iva_descontable"] == ("on" if descontable else "")
    assert ("no descontable" in " ".join(avisos)) is not descontable


def test_activo_fijo_de_un_proveedor_habitual(s):
    from app.models import CategoriaGasto, Gasto, Tercero
    t = Tercero(nit="900123456", nombre="Papelería El Ejemplo SAS", es_proveedor=True)
    activo = s.query(CategoriaGasto).filter(CategoriaGasto.cuenta.like("15%")).first()
    otras = s.query(CategoriaGasto).filter(~CategoriaGasto.cuenta.like("15%"), CategoriaGasto.activa.is_(True)).limit(2).all()
    s.add_all([t, Gasto(tipo_soporte="FE", numero="1", fecha=AYER, proveedor=t, categoria=otras[0], subtotal=1, total=1, revisado=True)])
    s.flush()
    form, avisos = _form(s, categoria=activo.nombre)
    assert form["categoria_id"] == str(activo.id) and "activo fijo" in " ".join(avisos)
    form, avisos = _form(s, categoria=otras[1].nombre)
    assert form["categoria_id"] == str(otras[0].id) and otras[1].nombre in " ".join(avisos)


def _gasto_del_extracto(s, dias=4):
    from app import contab
    from app.models import CategoriaGasto, Gasto
    g = Gasto(origen="banco", tipo_soporte="OT", fecha=AYER - timedelta(days=dias), subtotal=84500, total=84500, revisado=True,
              categoria=s.query(CategoriaGasto).filter_by(activa=True).first(), forma_pago="contado", cuenta_pago="110505")
    s.add(g)
    s.flush()
    contab.contabilizar_gasto(s, g)
    s.commit()
    return g.id


def test_pago_ya_registrado_desde_el_extracto(api, cliente_web, s):
    from app.models import Gasto
    gid = _gasto_del_extracto(s)
    api.respuestas = [_respuesta(_datos())]
    pid = _adjuntar(cliente_web, s)
    cliente_web.post(f"/adjuntar/{pid}", data={"accion": "leer"})
    assert f'name="unir_a" value="{gid}"' in cliente_web.get(f"/gastos/nuevo?doc={pid}").text
    datos = _form(s)[0] | {"cuenta_pago": "110505"}
    r = cliente_web.post(f"/gastos/nuevo?doc={pid}", data=datos)
    assert "Puede que este gasto ya esté registrado" in r.text and s.query(Gasto).count() == 1
    r = cliente_web.post(f"/gastos/nuevo?doc={pid}", data={"unir_a": gid})
    assert r.headers["Location"].endswith(f"/gastos/{gid}") and _pendiente(s, pid).estado == "resuelto"
    s.expire_all()
    assert s.get(Gasto, gid).soporte_archivo == _pendiente(s, pid).archivo


@pytest.mark.parametrize("suyo, leido, cambios, avisa", [
    ("FE-0010", "FE10", {}, True), ("FE10", "10", {}, True), ("7", "N.º 7", {}, True), ("CC-07", "7", {}, True),
    ("Cta. de cobro 7", "7", {}, True), ("7", "8", {}, False), ("0098431", "7", {"origen": "banco"}, True),
    ("DS-5", "7", {"tipo_soporte": "DS"}, True), ("S/N", "S/N", {"total": 9000}, False), ("7", "7", {"total": 9000}, True)])
def test_cuando_avisa_que_puede_estar_repetido(s, suyo, leido, cambios, avisa):
    from app import lectura
    from app.models import CategoriaGasto, Gasto, Tercero
    t = Tercero(nit="900123456", nombre="Papelería El Ejemplo SAS", es_proveedor=True)
    valores = {"tipo_soporte": "CC", "total": 84500, "origen": "manual"} | cambios
    s.add_all([t, Gasto(numero=suyo, fecha=AYER - timedelta(days=2), proveedor=t, subtotal=1, categoria=s.query(CategoriaGasto).first(), **valores)])
    s.flush()
    form, _ = _form(s, numero=leido)
    assert (lectura.repetido(s, _datos(numero=leido), form) is not None) is avisa
    # Si no se leyó el proveedor, basta el mismo número, valor y fecha cercana
    if avisa and suyo == leido == "7" and not cambios:
        assert lectura.repetido(s, _datos(), _form(s, proveedor_documento="")[0]) is not None


def test_categoria_desactivada(s):
    from app.models import CategoriaGasto, Gasto, Tercero
    t = Tercero(nit="900123456", nombre="Papelería El Ejemplo SAS", es_proveedor=True)
    cat = s.query(CategoriaGasto).filter_by(activa=True).order_by(CategoriaGasto.id.desc()).first()
    s.add_all([t, Gasto(tipo_soporte="FE", numero="1", fecha=AYER, proveedor=t, categoria=cat, subtotal=1, total=1, revisado=True)])
    cat.activa = False
    s.flush()
    form, avisos = _form(s)
    assert s.get(CategoriaGasto, int(form["categoria_id"])).activa and "desactivada" in " ".join(avisos)


def test_deshacer_en_bancos_devuelve_el_documento(cliente_web, s):
    from app.models import Banco, CategoriaGasto, Gasto, MovimientoBanco
    m = MovimientoBanco(banco_id=s.query(Banco).filter_by(activo=True).first().id, fecha=AYER, descripcion="PAGO", valor=-84500, huella="h")
    s.add(m)
    s.commit()
    mid = m.id
    cliente_web.post(f"/bancos/movimiento/{mid}", data={"accion": "gasto", "categoria_id": s.query(CategoriaGasto).first().id})
    pid = _adjuntar(cliente_web, s)
    cliente_web.post(f"/gastos/nuevo?doc={pid}", data={"unir_a": s.query(Gasto).one().id})
    s.expire_all()
    assert _pendiente(s, pid).estado == "resuelto"
    cliente_web.post(f"/bancos/movimiento/{mid}", data={"accion": "pendiente"})
    s.expire_all()
    assert s.query(Gasto).count() == 0 and _pendiente(s, pid).estado == "pendiente"


@pytest.mark.parametrize("nit", ["800.999.888-3", "800999888 3", "8009998883", "800999888"])
def test_proveedor_nuevo_escrito_de_otra_forma(cliente_web, s, nit):
    from app.dian_xml import digito_verificacion
    from app.models import CategoriaGasto, Tercero
    nit = nit.replace("3", digito_verificacion("800999888"))
    s.add(Tercero(nit="800999888", nombre="Proveedor Ficticio", es_proveedor=True))
    s.commit()
    antes, cat = s.query(Tercero).count(), s.query(CategoriaGasto).first().id
    datos = {"tipo_soporte": "RE", "fecha": AYER.isoformat(), "categoria_id": cat, "subtotal": "5000", "cuenta_pago": "110505",
             "proveedor_id": "nuevo", "nuevo_nombre": "Proveedor Ficticio", "nuevo_nit": nit}
    cliente_web.post("/gastos/nuevo", data=datos)
    assert s.query(Tercero).count() == antes


def _gasto_con_proveedor_nuevo(cliente, s, nit, tipo="31"):
    from app.models import CategoriaGasto, Gasto
    cliente.post("/gastos/nuevo", data={
        "tipo_soporte": "RE", "fecha": AYER.isoformat(), "categoria_id": s.query(CategoriaGasto).first().id, "subtotal": "5000",
        "cuenta_pago": "110505", "proveedor_id": "nuevo", "nuevo_nombre": "Nuevo Ficticio", "nuevo_nit": nit, "nuevo_tipo_doc": tipo})
    return s.query(Gasto).one().proveedor


@pytest.mark.parametrize("nit, tipo", [("98-7654321", "31"), ("IE6388047V", "31"), ("GB 123 4567 89", "31"), ("AB123456", "13")])
def test_documento_con_otra_forma_no_se_recorta(cliente_web, s, nit, tipo):
    from app.models import Tercero
    s.add(Tercero(nit="7654321", nombre="Persona Ficticia", tipo_doc="13", es_empleado=True))
    s.commit()
    assert _gasto_con_proveedor_nuevo(cliente_web, s, nit, tipo).nit == nit


@pytest.mark.parametrize("guardado", ["900.123.456-8", "900123456-8", "9001234568"])
def test_proveedor_viejo_con_el_dv_en_el_nit(cliente_web, s, guardado):
    from app.models import Tercero
    t = Tercero(nit=guardado, nombre="Papelería El Ejemplo", es_proveedor=True)
    s.add(t)
    s.commit()
    tid = t.id
    assert _form(s)[0].get("proveedor_id") == str(tid)
    assert _gasto_con_proveedor_nuevo(cliente_web, s, guardado).id == tid


def test_editar_con_otro_archivo_conserva_el_recibido(cliente_web, s):
    from app.models import CategoriaGasto, Gasto
    pid = _adjuntar(cliente_web, s)
    datos = {"tipo_soporte": "RE", "fecha": AYER.isoformat(), "categoria_id": s.query(CategoriaGasto).first().id, "subtotal": "5000",
             "cuenta_pago": "110505"}
    cliente_web.post(f"/gastos/nuevo?doc={pid}", data=datos)
    gid = s.query(Gasto).one().id
    cliente_web.post(f"/gastos/{gid}", data=datos | {"accion": "guardar", "soporte": (io.BytesIO(PNG + b"1"), "otro.png")})
    s.expire_all()
    g = s.get(Gasto, gid)
    assert g.soporte_archivo != _pendiente(s, pid).archivo and g.soportes_extra == [_pendiente(s, pid).archivo]


def test_otro_gasto_por_el_mismo_valor(api, cliente_web, s):
    from app.models import Gasto
    _gasto_del_extracto(s)
    pid = _adjuntar(cliente_web, s)
    cliente_web.post(f"/gastos/nuevo?doc={pid}", data=_form(s)[0] | {"cuenta_pago": "110505", "otro_gasto": "1"})
    assert s.query(Gasto).count() == 2


def test_eliminar_el_gasto_devuelve_el_documento(api, cliente_web, s):
    from app.models import Gasto
    api.respuestas = [_respuesta(_datos())]
    pid = _adjuntar(cliente_web, s)
    cliente_web.post(f"/adjuntar/{pid}", data={"accion": "leer"})
    datos = _form(s)[0] | {"cuenta_pago": "110505"}
    cliente_web.post(f"/gastos/nuevo?doc={pid}", data=datos)
    g = s.query(Gasto).one()
    g.soporte_archivo, g.otros_soportes = "gastos/x.pdf", g.soporte_archivo  # quedó como segundo soporte
    s.commit()
    gid = g.id
    r = cliente_web.post("/adjuntar", data={"archivos": (io.BytesIO(PNG), "recibo.png")})
    assert "Ya es el soporte de un gasto registrado" in r.text and _pendiente(s, pid).estado == "resuelto"
    cliente_web.post(f"/gastos/{gid}", data={"accion": "eliminar"})
    s.expire_all()
    assert _pendiente(s, pid).estado == "pendiente" and _pendiente(s, pid).lectura
    assert "recibo.png" in cliente_web.get("/adjuntar").text


def test_no_se_paga_dos_veces_la_misma_lectura(api, cliente_web, s):
    api.respuestas = [_respuesta(_datos()), _respuesta(_datos(total=1))]
    pid = _adjuntar(cliente_web, s)
    for _ in range(2):
        cliente_web.post(f"/adjuntar/{pid}", data={"accion": "leer"})
    assert len(api.recibidas) == 1 and json.loads(_pendiente(s, pid).lectura)["total"] == 84500


def test_costo_con_modelo_de_respaldo(s):
    from app import lectura
    intento = {"input_tokens": 5000, "output_tokens": 1000}
    r = {"usage": intento | {"iterations": [intento | {"type": "message", "model": lectura.MODELO},
                                            intento | {"type": "fallback_message", "model": "otro"}]}}
    assert lectura._costo(r) == Decimal("0.04") + Decimal("0.05")


def test_el_esquema_cabe_en_los_limites_de_la_api():
    from app import lectura
    assert sum(isinstance(c.get("type"), list) for c in lectura.CAMPOS.values()) <= 16


def test_nota_credito_toma_el_iva_de_su_factura(cliente_web, s):
    from app.models import CategoriaGasto, Gasto, Tercero
    t = Tercero(nit="900123456", nombre="Papelería El Ejemplo SAS", es_proveedor=True)
    cat = s.query(CategoriaGasto).filter_by(activa=True).first()
    f = Gasto(tipo_soporte="FE", numero="F1", fecha=AYER, proveedor=t, categoria=cat, subtotal=100000, iva=19000, total=119000,
              iva_descontable=False, forma_pago="credito", revisado=True)
    s.add_all([t, f])
    s.commit()
    cliente_web.post("/gastos/nuevo", data={"tipo_soporte": "NC", "numero": "NC1", "fecha": AYER.isoformat(), "categoria_id": cat.id,
                                            "proveedor_id": t.id, "referencia_id": f.id, "subtotal": "100000", "iva": "19000",
                                            "iva_descontable": "on", "cuenta_pago": "110505"})
    nc = s.query(Gasto).filter_by(numero="NC1").one()
    assert nc.iva_descontable is False
    # Una de antes, distinta de su factura y en un periodo ya declarado, se puede anotar
    from app import contab
    nc.iva_descontable = True
    contab.contabilizar_gasto(s, nc)
    contab.set_config(s, "periodo_bloqueado_hasta", date.today().isoformat())
    s.commit()
    nid = nc.id
    cliente_web.post(f"/gastos/{nid}", data={
        "accion": "guardar", "tipo_soporte": "NC", "numero": "NC1", "fecha": AYER.isoformat(), "categoria_id": cat.id,
        "proveedor_id": t.id, "referencia_id": f.id, "subtotal": "100000", "iva": "19000", "iva_descontable": "on",
        "forma_pago": nc.forma_pago, "cuenta_pago": nc.cuenta_pago or "", "notas": "anotada"})
    s.expire_all()
    assert s.get(Gasto, nid).notas == "anotada" and s.get(Gasto, nid).iva_descontable


def test_el_nit_propio_no_queda_como_proveedor(s):
    from app import contab
    contab.set_config(s, "empresa_nit", "900123456")
    form, avisos = _form(s)
    assert form.get("nuevo_nit") == "" and "su propia firma" in " ".join(avisos)


def test_proveedor_conocido_y_numero_repetido(s):
    from app.models import CategoriaGasto, Gasto, Tercero
    t = Tercero(nit="900123456", nombre="Papeleria El Ejemplo SAS", es_proveedor=True)
    cat = s.query(CategoriaGasto).order_by(CategoriaGasto.id.desc()).first()
    s.add_all([t, Gasto(tipo_soporte="CC", numero="No. 7", fecha=AYER, proveedor=t, categoria=cat, subtotal=1, total=1)])
    s.flush()
    from app import lectura
    for numero in ("NO 7", "007", "CUENTA DE COBRO 7", "N° 7"):
        form, _ = _form(s, numero=numero)
        assert form["proveedor_id"] == str(t.id) and form["categoria_id"] == str(cat.id)  # manda el historial
        assert lectura.repetido(s, _datos(numero=numero), form) is not None, numero
    assert lectura.repetido(s, _datos(numero="8"), _form(s, numero="8")[0]) is None


def test_categoria_propuesta_solo_si_existe(s):
    from app.models import CategoriaGasto
    cat = s.query(CategoriaGasto).order_by(CategoriaGasto.id.desc()).first()
    assert _form(s, categoria=cat.nombre.upper())[0]["categoria_id"] == str(cat.id)
    assert s.get(CategoriaGasto, int(_form(s, categoria="Inventada")[0]["categoria_id"])) is not None


def test_cufe_solo_si_esta_en_el_texto(s):
    from app import lectura
    cufe = "ab12" * 24
    datos = _datos(tipo="factura_electronica", cufe=cufe)
    assert lectura.formulario(s, datos)[0]["cufe"] == ""
    form, avisos = lectura.formulario(s, datos, f"CUFE: {cufe[:50]}\n{cufe[50:]}")
    assert form["cufe"] == cufe and form["tipo_soporte"] == "FE" and "XML" in " ".join(avisos)


def test_el_texto_del_documento_no_se_ejecuta(api, cliente_web, s):
    api.respuestas = [_respuesta(_datos(proveedor_nombre="<script>alert(1)</script>", dudas=["<img src=x onerror=1>"]))]
    pid = _adjuntar(cliente_web, s)
    cliente_web.post(f"/adjuntar/{pid}", data={"accion": "leer"})
    for html in (cliente_web.get(f"/gastos/nuevo?doc={pid}").text, cliente_web.get("/adjuntar").text):
        assert "<script>alert" not in html and "<img src=x" not in html


# ------------------------------------------------------------------ fallas de la API

@pytest.mark.parametrize("respuestas, mensaje", [
    ([_error(401)], "no aceptó la clave"), ([_error(402)], "saldo"), ([_error(400, "campo raro")], "campo raro"),
    ([_error(429)] * 3, "límite"), ([_error(529)] * 3, "no está disponible"), ([(200, b"<html>portal</html>")], "no vino de Claude"),
    ([_respuesta("", "refusal")], "no quiso"), ([_respuesta("{", "max_tokens")], "completa"),
    ([_respuesta("[]")], "completa"), ([_respuesta({"tipo": "raro"})], "completa"),
    ([_respuesta("", "schema_enforcement_failed")] * 2, "completa")])
def test_fallas(api, cliente_web, s, respuestas, mensaje):
    api.respuestas = list(respuestas)
    pid = _adjuntar(cliente_web, s)
    r = cliente_web.post(f"/adjuntar/{pid}", data={"accion": "leer"}, follow_redirects=True)
    assert mensaje in r.text and not api.respuestas and CLAVE not in r.text
    p = _pendiente(s, pid)
    assert p.estado == "pendiente" and p.lectura is None
    api.respuestas = [_respuesta(_datos())]  # se puede volver a intentar
    cliente_web.post(f"/adjuntar/{pid}", data={"accion": "leer"})
    assert _pendiente(s, pid).lectura


def test_reintenta_si_esta_ocupado_o_falla_el_formato(api, cliente_web, s):
    from app import lectura
    api.respuestas = [_error(529), _respuesta("", "schema_enforcement_failed"), _respuesta(_datos())]
    pid = _adjuntar(cliente_web, s)
    cliente_web.post(f"/adjuntar/{pid}", data={"accion": "leer"})
    assert _pendiente(s, pid).motivo == "leido"
    assert lectura.uso(s) == {"lecturas": 2, "usd": Decimal("0.08")}  # las dos que se cobran


def test_sin_conexion(api, cliente_web, s, monkeypatch):
    from app import lectura
    monkeypatch.setattr(lectura, "URL", "http://127.0.0.1:9/")
    pid = _adjuntar(cliente_web, s)
    r = cliente_web.post(f"/adjuntar/{pid}", data={"accion": "leer"}, follow_redirects=True)
    assert "No hubo conexión con Claude" in r.text


def test_tope_mensual(api, cliente_web, s):
    from app import contab, lectura
    contab.set_config(s, "claude_tope", "0.03")
    s.commit()
    api.respuestas = [_respuesta(_datos())]
    uno, dos = _adjuntar(cliente_web, s), _adjuntar(cliente_web, s, "b.png", PNG + b"0")
    cliente_web.post(f"/adjuntar/{uno}", data={"accion": "leer"})
    r = cliente_web.post(f"/adjuntar/{dos}", data={"accion": "leer"}, follow_redirects=True)
    assert "el tope es US$0.03" in r.text and len(api.recibidas) == 1
    assert lectura.uso(s, "2020-01")["lecturas"] == 0


@pytest.mark.parametrize("nombre, contenido, mensaje", [
    ("foto.heic", b"x", ".heic"), ("grande.png", PNG + b"0" * (7 * 1024 * 1024), "7 MB"), ("malo.pdf", b"%PDF-roto", "PDF"),
    ("foto.jpg", b"\0\0\0\x18ftypheic", ".heic"), ("pagina.png", b"<html></html>", "no es una imagen"), ("otro.pdf", b"hola", "PDF")])
def test_archivos_que_no_se_envian(api, cliente_web, s, nombre, contenido, mensaje):
    pid = _adjuntar(cliente_web, s, nombre, contenido)
    r = cliente_web.post(f"/adjuntar/{pid}", data={"accion": "leer"}, follow_redirects=True)
    assert mensaje in r.text and not api.recibidas


def test_pdf_largo_no_se_envia(api, s):
    from app import lectura
    pdf = FPDF()
    for _ in range(16):
        pdf.add_page()
    with pytest.raises(ValueError, match="16 páginas"):
        lectura.leer(s, "contrato.pdf", bytes(pdf.output()))
    assert not api.recibidas


# ------------------------------------------------------------------ configuración

def test_clave_en_configuracion(app, cliente_web, s, tmp_path):
    from app import config, lectura
    r = cliente_web.post("/configuracion/", data={"accion": "claude", "clave_claude": "otra cosa"}, follow_redirects=True)
    assert "sk-ant-" in r.text and not lectura.activa()
    r = cliente_web.post("/configuracion/", data={"accion": "claude", "clave_claude": f" {CLAVE} ", "claude_tope": "5,5"},
                         follow_redirects=True)
    assert lectura.clave() == CLAVE and CLAVE not in r.text and lectura.tope(s) == Decimal("5.5")
    cliente_web.post("/configuracion/", data={"accion": "claude", "clave_claude": "", "claude_tope": "5,5"})
    assert lectura.clave() == CLAVE  # vacío la conserva
    # No queda en la base de datos ni en el historial, así que no viaja en los respaldos
    s.remove()
    assert CLAVE.encode() not in config.DB_PATH.read_bytes()
    cliente_web.post("/configuracion/", data={"accion": "quitar_claude"})
    assert not lectura.activa()


def test_una_clave_mala_no_reemplaza_la_que_servia(api, cliente_web, s):
    from app import lectura
    mala = "sk-ant-mala-" + "y" * 30
    api.respuestas = [_error(401), _error(401)]
    r = cliente_web.post("/configuracion/", data={"accion": "probar_claude", "clave_claude": mala}, follow_redirects=True)
    assert "Se conservó la clave anterior" in r.text and lectura.clave() == CLAVE
    cliente_web.post("/configuracion/", data={"accion": "claude", "clave_claude": mala, "claude_tope": "0"})
    assert lectura.clave() == CLAVE
    lectura.quitar_clave()
    cliente_web.post("/configuracion/", data={"accion": "probar_claude", "clave_claude": mala})
    assert not lectura.activa()


def test_probar(api, cliente_web, s):
    api.respuestas = [_respuesta(_datos(fecha="2026-01-15")), _respuesta(_datos(total=1))]
    r = cliente_web.post("/configuracion/", data={"accion": "probar_claude"}, follow_redirects=True)
    assert "Funciona: Claude leyó bien" in r.text
    r = cliente_web.post("/configuracion/", data={"accion": "probar_claude"}, follow_redirects=True)
    assert "no leyó bien el recibo de prueba" in r.text


# ------------------------------------------------------------------ correo

def test_pdf_del_correo_solo_si_se_activa(api, s):
    from email.message import EmailMessage
    from app import contab, correo
    from app.models import DocumentoPendiente
    msg = EmailMessage()
    msg["Subject"] = "Recibo"
    msg.set_content("adjunto")
    msg.add_attachment(_pdf(), maintype="application", subtype="pdf", filename="recibo.pdf")
    correo._procesar(s, "<uno@x>", msg.as_bytes(), correo.ResultadoCorreo())
    assert s.query(DocumentoPendiente).count() == 0
    contab.set_config(s, "correo_pdf", "si")
    correo._procesar(s, "<dos@x>", msg.as_bytes(), correo.ResultadoCorreo())
    p = s.query(DocumentoPendiente).one()
    assert (p.tipo, p.origen, p.estado) == ("otro", "correo", "pendiente") and not api.recibidas  # no se envía sola


# ------------------------------------------------------------------ el XML que llega después

@pytest.mark.parametrize("iva_leido", [19000, 9000])
def test_xml_despues_de_registrar_el_pdf(cliente_web, s, iva_leido):
    """El XML confirma las cifras y queda guardado en el gasto; si no coinciden, espera en la bandeja a que se corrija."""
    from app.models import CategoriaGasto, DocumentoPendiente, Gasto, Tercero
    from test_adjuntar import PROV
    from ubl import factura_compra
    t = Tercero(nit=PROV[0], nombre=PROV[2], es_proveedor=True)
    s.add(t)
    s.commit()
    datos = {"tipo_soporte": "FE", "numero": "F-1", "cufe": "AB12" * 24, "fecha": AYER.isoformat(), "proveedor_id": t.id,
             "categoria_id": s.query(CategoriaGasto).filter_by(activa=True).first().id, "subtotal": "100000",
             "iva": str(iva_leido), "cuenta_pago": "110505"}
    pid = _adjuntar(cliente_web, s, "factura.pdf", _pdf("FACTURA F-1"))
    cliente_web.post(f"/gastos/nuevo?doc={pid}", data=datos)
    xml = factura_compra("F-1", AYER.isoformat(), PROV, 100000, 19000, cufe="ab12" * 24).encode()
    r = cliente_web.post("/adjuntar", data={"archivos": (io.BytesIO(xml), "f.xml")}, follow_redirects=True)
    s.expire_all()
    g = s.query(Gasto).one()
    if iva_leido == 19000:
        assert g.xml_archivo and "Se guardó su XML" in r.text
        return
    p = s.query(DocumentoPendiente).filter_by(tipo="xml").one()
    assert not g.xml_archivo and p.estado == "pendiente" and "corrija el gasto" in p.mensaje
    cliente_web.post(f"/gastos/{g.id}", data=datos | {"iva": "19000", "accion": "guardar"})
    cliente_web.post(f"/adjuntar/{p.id}", data={"accion": "reintentar"})
    s.expire_all()
    assert s.query(Gasto).one().xml_archivo and _pendiente(s, p.id).estado == "resuelto"


def test_xml_con_propina_y_otra_fecha(cliente_web, s):
    from app.models import CategoriaGasto, Gasto, Tercero
    from test_adjuntar import PROV
    from ubl import factura_compra
    t = Tercero(nit=PROV[0], nombre=PROV[2], es_proveedor=True)
    s.add(t)
    s.commit()
    cliente_web.post("/gastos/nuevo", data={
        "tipo_soporte": "FE", "numero": "1", "cufe": "ab12" * 24, "fecha": (AYER - timedelta(days=40)).isoformat(), "proveedor_id": t.id,
        "categoria_id": s.query(CategoriaGasto).filter_by(activa=True).first().id, "subtotal": "100000", "iva": "19000",
        "otros_impuestos": "10000", "cuenta_pago": "110505"})
    xml = factura_compra("F-1", AYER.isoformat(), PROV, 100000, 19000, cufe="ab12" * 24).encode()
    texto = cliente_web.post("/adjuntar", data={"archivos": (io.BytesIO(xml), "f.xml")}, follow_redirects=True).text
    s.expire_all()
    assert s.query(Gasto).one().xml_archivo and "propina" in texto and "el XML dice" in texto and "con el número 1" in texto


# ------------------------------------------------------------------ soportes que el usuario manda a su buzón

BUZON, MIO = "buzon.ejemplo@gmail.com", "yo@ejemplo.com"


def _imagen(ancho=1179, alto=2556, relleno=b""):
    """Cabecera de un PNG de ese tamaño: el programa solo mira las medidas."""
    return b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + ancho.to_bytes(4, "big") + alto.to_bytes(4, "big") + b"\x08\x06\0\0\0" + relleno


def _correo(*adjuntos, de=MIO, para=BUZON, asunto="Taxi", **cabeceras):
    from email.message import EmailMessage
    from email.utils import format_datetime
    from datetime import datetime
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = f"Persona Ficticia <{de}>", para, asunto
    msg["Date"] = format_datetime(datetime.now().astimezone() - timedelta(days=2))
    for k, v in cabeceras.items():
        if v is not None:
            msg[k.replace("_", "-")] = v
    if "Authentication_Results" not in cabeceras and de != BUZON:
        msg["Authentication-Results"] = f"mx.google.com; dmarc=pass (p=NONE) header.from={de.partition('@')[2]}"
    msg.set_content("Enviado desde mi iPhone")
    for nombre, contenido in adjuntos:
        msg.add_attachment(contenido, maintype="image", subtype="png", filename=nombre, disposition="inline")
    return msg


@pytest.fixture()
def buzon(app, s, monkeypatch):
    """Buzón simulado: `buzon.carpetas` tiene los mensajes de cada carpeta."""
    from app import contab, correo

    class Buzon:
        carpetas, config = {"INBOX": []}, {}

        def llega(self, *mensajes, carpeta="INBOX"):
            for m in mensajes:
                m["Message-ID"] = f"<{carpeta}-{len(self.carpetas.setdefault(carpeta, []))}@prueba>"
                self.carpetas[carpeta].append(m)

        def select(self, carpeta, readonly=True):
            self.actual = self.carpetas.get(carpeta)
            return ("OK" if self.actual is not None else "NO"), [b""]

        def logout(self):
            pass

        def uid(self, cmd, *args):
            if cmd == "search":
                de = args[-1].strip('"').lower() if "FROM" in args else ""
                asunto = getattr(self, "literal", None) if "SUBJECT" in args else None
                self.literal = None
                return "OK", [b" ".join(str(i).encode() for i, m in enumerate(self.actual, 1) if de in m["From"].lower()
                                        and (not asunto or asunto.decode() in m["Subject"]))]
            ids = [int(x) for x in (args[0].decode() if isinstance(args[0], bytes) else args[0]).split(",") if x]
            return "OK", [(b"%d (UID %d" % (i, i), self.actual[i - 1].as_bytes()) for i in ids]

    b = Buzon()
    b.carpetas = {"INBOX": []}
    contab.set_config(s, "correo_usuario", BUZON)
    contab.set_config(s, "correo_clave", "x")
    contab.set_config(s, "correo_soportes", MIO)
    s.commit()

    def conectar(session):
        c = correo.configuracion(session)
        correo.soltar_bloqueo(session)  # como el de verdad
        return b, c

    monkeypatch.setattr(correo, "conectar", conectar)
    return b


def test_captura_enviada_al_buzon(api, cliente_web, s, buzon):
    from app import correo, lectura
    from app.models import DocumentoPendiente, Gasto
    buzon.llega(_correo(("image0.png", _imagen())))
    r = correo.revisar(s)
    assert (r.error, r.pendientes, r.por_leer, r.mensajes) == (None, 1, 1, [])
    p = s.query(DocumentoPendiente).one()
    assert (p.motivo, p.origen) == ("por_leer", "correo") and "«Taxi»" in p.mensaje
    assert "próxima revisión" in cliente_web.get("/adjuntar").text
    api.respuestas.append(_respuesta(_datos()))
    assert lectura.leer_cola(s) == 1
    pedido = json.dumps(api.recibidas[0][1], ensure_ascii=False)
    assert f"se envió el {(date.today() - timedelta(days=2)).isoformat()}" in pedido and '"image/png"' in pedido
    s.expire_all()
    p = s.query(DocumentoPendiente).one()
    assert p.motivo == "leido" and s.query(Gasto).count() == 0  # nada se registra sin confirmar
    pagina = cliente_web.get("/adjuntar").text
    assert "Revisar y registrar" in pagina and "se actualiza sola" not in pagina
    assert "84.500" in cliente_web.get(f"/gastos/nuevo?doc={p.id}").text
    assert correo.revisar(s).revisados == 0 and lectura.leer_cola(s) == 0 and len(api.recibidas) == 1


def test_varias_imagenes_con_el_mismo_nombre(api, s, buzon):
    from app import correo
    from app.models import DocumentoPendiente
    buzon.llega(_correo(("image0.png", _imagen()), ("image0.png", _imagen(relleno=b"2"))))
    assert correo.revisar(s).por_leer == 2 and s.query(DocumentoPendiente).filter_by(motivo="por_leer").count() == 2


def test_pdf_de_una_captura_de_pagina_completa(api, s, buzon):
    from app import correo
    from app.models import DocumentoPendiente
    buzon.llega(_correo(("Recibo", _pdf("Recibo de caja", "Total 84.500"))))
    assert correo.revisar(s).por_leer == 1 and s.query(DocumentoPendiente).one().nombre == "Recibo.pdf"


@pytest.mark.parametrize("cambios", [
    {"de": "otro@ejemplo.com"}, {"para": f"{BUZON}, cliente@ejemplo.com"}, {"Cc": "cliente@ejemplo.com"},
    {"para": "cliente@ejemplo.com"}, {"X_Contabilidad": "1"}, {"Bcc": "cliente@ejemplo.com"},
    {"para": "undisclosed-recipients:;", "Cc": BUZON}, {"Cc": "Cliente SA"},
    {"Auto_Submitted": "auto-generated"}, {"X_MS_Exchange_Generated_Message_Source": "Mailbox Rules Agent"}])
def test_solo_se_envia_lo_que_el_usuario_mando_a_su_buzon(api, s, buzon, cambios):
    from app import correo, lectura
    from app.models import DocumentoPendiente
    buzon.llega(_correo(("contrato.png", _imagen()), ("contrato.pdf", _pdf("Contrato")), **cambios))
    assert correo.revisar(s).por_leer == 0 and lectura.leer_cola(s) == 0
    assert s.query(DocumentoPendiente).count() == 0 and api.recibidas == []


def test_lo_que_envia_el_programa_queda_marcado(s, buzon, monkeypatch):
    from app import correo
    enviados = []

    class Smtp:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def login(self, *a): pass
        def send_message(self, m): enviados.append(m)

    monkeypatch.setattr(correo.smtplib, "SMTP_SSL", Smtp)
    correo.enviar(s, BUZON, "Estado de cuenta", "Adjunto")
    assert not correo._es_soporte(enviados[0], [BUZON], BUZON)


def test_direccion_de_gmail_con_puntos_o_etiqueta():
    from app import correo
    m = _correo(de="Buzon.Ejemplo@gmail.com", para="buzonejemplo+recibos@gmail.com")
    assert correo._es_soporte(m, ["buzonejemplo@gmail.com"], BUZON)


def test_logo_de_la_firma_no_es_un_soporte(api, s, buzon):
    from app import correo
    from app.models import CorreoProcesado, DocumentoPendiente
    buzon.llega(_correo(("logo.png", _imagen(600, 180)), ("image0.png", _imagen())), _correo())
    assert correo.revisar(s).por_leer == 1
    assert s.query(DocumentoPendiente).filter_by(tipo="otro").one().nombre == "image0.png"
    textos = [m.resultado for m in s.query(CorreoProcesado).order_by(CorreoProcesado.id)]
    assert "logo de una firma" in textos[0] and "no traía una imagen" in textos[1]


@pytest.mark.parametrize("resultado, comprobado", [
    (None, False), ("mx.google.com; dkim=pass header.i=@ejemplo.com; dmarc=pass (p=NONE) header.from=ejemplo.com", True),
    ("mx.google.com; spf=pass (google.com: domain of yo@ejemplo.com designates 1.2.3.4) smtp.mailfrom=yo@ejemplo.com", True),
    ("mx.google.com; dkim=pass header.i=@ejemplo.com header.s=s1", True),
    ("mx.google.com; spf=fail smtp.mailfrom=x@malo.example; dmarc=fail (p=NONE) header.from=ejemplo.com", False),
    ("mx.google.com; spf=pass smtp.mailfrom=x@malo.example; dkim=pass header.i=@malo.example", False),
    ("mx.google.com; spf=pass smtp.mailfrom=x@ejemplo.com.malo.example", False),
    ("mx.google.com; spf=pass smtp.mailfrom=x@mi-ejemplo.com", False), ("otro.example; dmarc=pass", False),
    ("mx.google.com; spf=pass smtp.mailfrom=x@correo.ejemplo.com", True),
    ("mx.google.com; arc=pass (i=1 dmarc=pass fromdomain=malo.example); dmarc=fail header.from=ejemplo.com", False),
    ("mx.google.com; arc=pass (i=1 dmarc=pass fromdomain=malo.example); spf=pass smtp.mailfrom=x@malo.example", False),
    ('mx.google.com; spf=pass smtp.mailfrom="b+yo=ejemplo.com@malo.example"', False),
    ('mx.google.com; spf=pass smtp.mailfrom="dmarc=pass@malo.example"', False),
    ("mx.google.com; dkim=pass header.i=ejemplo.com@malo.example", False)])
def test_remitente_falsificado_no_se_lee_solo(api, cliente_web, s, buzon, resultado, comprobado):
    from app import correo, lectura
    from app.models import DocumentoPendiente
    buzon.llega(_correo(("image0.png", _imagen()), Authentication_Results=resultado))
    assert correo.revisar(s).por_leer == comprobado
    p = s.query(DocumentoPendiente).one()  # en ningún caso se pierde
    if not comprobado:
        assert "no confirma" in p.mensaje and lectura.leer_cola(s) == 0 and "Leer con Claude" in cliente_web.get("/adjuntar").text


def test_el_buzon_se_envia_a_si_mismo(api, s, buzon):
    from app import contab, correo
    contab.set_config(s, "correo_soportes", BUZON)
    s.commit()
    buzon.llega(_correo(("image0.png", _imagen()), de=BUZON))
    assert correo.revisar(s).por_leer == 1


def test_la_base_queda_libre_mientras_se_habla_con_el_correo(api, s, buzon, monkeypatch):
    from app import correo
    libres, uid = [], type(buzon).uid

    def espia(self, *a):
        libres.append(not s().in_transaction())
        return uid(self, *a)

    monkeypatch.setattr(type(buzon), "uid", espia)
    buzon.llega(_correo(("a.png", _imagen())), _correo(("b.png", _imagen(relleno=b"4"))), _correo(de="otro@ejemplo.com"))
    correo.revisar(s)
    correo.revisar(s)
    assert len(libres) > 8 and all(libres)


def test_captura_recortada_o_mensaje_sin_imagen(api, s, buzon):
    from app import correo
    from app.models import DocumentoPendiente
    buzon.llega(_correo(("recorte.png", _imagen(1179, 380))), _correo(("chica.png", _imagen(148, 320))),
                _correo(("cuenta.docx", b"PK\x03\x04"), asunto="Cuenta"))
    r = correo.revisar(s)
    assert (r.por_leer, r.pendientes) == (2, 3)
    aviso = s.query(DocumentoPendiente).filter_by(tipo="correo").one()
    assert aviso.nombre == "Cuenta" and "envíelo de nuevo como imagen o PDF" in aviso.mensaje


def test_captura_junto_a_una_factura_xml(api, s, buzon):
    from app import correo
    from app.models import DocumentoPendiente
    buzon.llega(_correo(("f.xml", b"<x/>"), ("logo.png", _imagen(900, 400)), ("image0.png", _imagen())))
    assert correo.revisar(s).por_leer == 1
    assert s.query(DocumentoPendiente).filter_by(motivo="por_leer").one().nombre == "image0.png"


def test_medidas():
    from app import lectura
    jpg = b"\xff\xd8\xff\xe0\0\x04ab\xff\xc0\0\x11\x08" + (2556).to_bytes(2, "big") + (1179).to_bytes(2, "big") + b"\x03"
    assert lectura.medidas(jpg) == lectura.medidas(_imagen()) == (1179, 2556)
    assert lectura.medidas(b"\xff\xd8\xff") is lectura.medidas(b"\xff\xd8" + b"\xff" * 9) is None is lectura.medidas(b"RIFF")


def test_captura_aunque_las_facturas_esten_en_otra_carpeta(api, s, buzon):
    from app import contab, correo
    contab.set_config(s, "correo_carpeta", "Facturas")
    contab.set_config(s, "correo_filtro", "factura")
    s.commit()
    buzon.llega(_correo(("image0.png", _imagen())), _correo(("x.png", _imagen(relleno=b"3")), de="otro@ejemplo.com"))
    buzon.llega(_correo(de="proveedor@ejemplo.com", asunto="factura 1"), carpeta="Facturas")
    contab.set_config(s, "correo_pdf", "si")
    s.commit()
    buzon.llega(_correo(("contrato.pdf", _pdf("Contrato")), para="cliente@ejemplo.com", Cc=BUZON))
    r = correo.revisar(s)
    assert (r.error, r.revisados, r.por_leer, r.pendientes) == (None, 2, 1, 1)  # lo demás de INBOX no se mira


def test_la_captura_va_antes_que_el_resto_del_buzon(api, s, buzon):
    from app import correo
    buzon.llega(*[_correo(de="boletin@ejemplo.com") for _ in range(5)], _correo(("image0.png", _imagen())))
    r = correo.revisar(s, limite=3)
    assert r.por_leer == 1 and r.quedan


def test_al_escribir_el_correo_se_leen_las_capturas_ya_recibidas(api, cliente_web, s, buzon):
    from app import contab, correo
    from app.models import CorreoProcesado
    contab.set_config(s, "correo_soportes", "")
    s.commit()
    buzon.llega(_correo(de="boletin@ejemplo.com"), _correo(("image0.png", _imagen())), _correo(("recibo.pdf", _pdf("Recibo")), asunto="Hotel"))
    assert correo.revisar(s).por_leer == 0 and correo.revisar(s).revisados == 0
    cliente_web.post("/configuracion/", data={"accion": "empresa", "correo_soportes": "no-es-correo"})
    assert contab.config(s, "correo_soportes", "") == ""
    cliente_web.post("/configuracion/", data={"accion": "empresa", "correo_soportes": f" {MIO.upper()}, yo@gmail.com"})
    assert contab.config(s, "correo_soportes", "") == f"{MIO} yo@gmail.com"
    assert f"{MIO}, yo@gmail.com" in cliente_web.get("/configuracion/").text
    vistos = {m.mensaje_id for m in s.query(CorreoProcesado)}
    r = correo.revisar(s)
    assert r.por_leer == r.revisados == 2 and correo.revisar(s).revisados == 0
    assert {m.mensaje_id for m in s.query(CorreoProcesado)} == vistos


def test_heic_y_sin_clave_quedan_en_adjuntar(api, cliente_web, s, buzon):
    from app import correo, lectura
    from app.models import DocumentoPendiente
    buzon.llega(_correo(("IMG_1.HEIC", b"\0\0\0\x18ftypheic" + b"\0" * 50)))
    r = correo.revisar(s)
    assert (r.pendientes, r.por_leer) == (1, 0) and "guárdelo como JPG" in cliente_web.get("/adjuntar").text
    lectura.quitar_clave()
    buzon.llega(_correo(("image0.png", _imagen())))
    assert correo.revisar(s).por_leer == 0 and lectura.leer_cola(s) == 0
    assert s.query(DocumentoPendiente).filter_by(motivo="error").count() == 2


def test_sin_conexion_se_intenta_de_nuevo(api, s, buzon):
    from app import correo, lectura
    from app.models import DocumentoPendiente
    buzon.llega(_correo(("a.png", _imagen())), _correo(("b.png", _imagen(relleno=b"4"))))
    correo.revisar(s)
    api.respuestas += [_error(529)] * 3
    assert lectura.leer_cola(s) == 0 and len(api.recibidas) == 3  # el segundo espera
    p = s.query(DocumentoPendiente).order_by(DocumentoPendiente.id).first()
    assert p.motivo == "por_leer" and "lo intentará de nuevo" in p.mensaje
    api.respuestas += [_respuesta(_datos()), _respuesta("", "refusal")]  # el que falló va de último
    assert lectura.leer_cola(s) == 1
    assert [x.motivo for x in s.query(DocumentoPendiente).order_by(DocumentoPendiente.id)] == ["error", "leido"]
    assert lectura.leer_cola(s) == 0 and len(api.recibidas) == 5


def test_si_tarda_demasiado_no_se_repite_sola(api, s, buzon, monkeypatch):
    from app import correo, lectura
    from app.models import DocumentoPendiente
    buzon.llega(_correo(("a.png", _imagen())), _correo(("b.png", _imagen(relleno=b"4"))))
    correo.revisar(s)
    original, veces = lectura.urlopen, []

    def lento(*a, **k):
        veces.append(1)
        if len(veces) == 1:
            raise TimeoutError
        return original(*a, **k)

    monkeypatch.setattr(lectura, "urlopen", lento)
    api.respuestas.append(_respuesta(_datos()))
    assert lectura.leer_cola(s) == 1 and lectura.leer_cola(s) == 0 and len(veces) == 2
    p = s.query(DocumentoPendiente).order_by(DocumentoPendiente.id).first()
    assert p.motivo == "error" and "tardó demasiado" in p.mensaje


@pytest.mark.parametrize("falla", [ConnectionResetError(), __import__("http.client").client.IncompleteRead(b"{")])
def test_conexion_cortada_despues_de_enviar_no_se_repite_sola(api, s, buzon, monkeypatch, falla):
    from app import correo, lectura
    from app.models import DocumentoPendiente
    buzon.llega(_correo(("a.png", _imagen())))
    correo.revisar(s)
    veces = []

    def corta(*a, **k):
        veces.append(1)
        raise falla

    monkeypatch.setattr(lectura, "urlopen", corta)
    assert lectura.leer_cola(s) == lectura.leer_cola(s) == 0 and veces == [1]
    assert "Se cortó la conexión" in s.query(DocumentoPendiente).one().mensaje


def test_sin_saldo_espera(api, s, buzon):
    from app import correo, lectura
    from app.models import DocumentoPendiente
    buzon.llega(_correo(("a.png", _imagen())))
    correo.revisar(s)
    api.respuestas.append(_error(400, "Your credit balance is too low"))
    assert lectura.leer_cola(s) == 0
    p = s.query(DocumentoPendiente).one()
    assert p.motivo == "por_leer" and "no tiene saldo" in p.mensaje


def test_la_cola_lee_lo_que_llega_mientras_tanto_y_suelta_el_candado(api, cliente_web, s, buzon, monkeypatch):
    from app import correo, lectura
    buzon.llega(_correo(("a.png", _imagen())))
    correo.revisar(s)
    original = lectura.leer

    def leer(session, *a):
        if len(buzon.carpetas["INBOX"]) == 1:
            buzon.llega(_correo(("b.png", _imagen(relleno=b"4"))))
            correo.revisar(session)
            assert lectura.leyendo_cola() and "location.reload" in cliente_web.get("/adjuntar").text
        return original(session, *a)

    monkeypatch.setattr(lectura, "leer", leer)
    api.respuestas += [_respuesta(_datos()), _respuesta(_datos(numero="8"))]
    assert lectura.leer_cola(s) == 2 and not lectura.leyendo_cola()
    monkeypatch.setattr(lectura, "_siguiente", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        lectura.leer_cola(s)
    assert not lectura.leyendo_cola()


def test_adjuntar_a_mano_lo_que_esta_por_leer(api, cliente_web, s, buzon):
    from app import correo, lectura
    from app.models import DocumentoPendiente
    buzon.llega(_correo(("a.png", _imagen())))
    correo.revisar(s)
    _adjuntar(cliente_web, s, "copia.png", _imagen())
    assert s.query(DocumentoPendiente).one().motivo == "por_leer"
    pagina = cliente_web.get("/adjuntar").text  # nadie está leyendo: se puede leer ya, y la página no se recarga
    assert "Leer con Claude" in pagina and "location.reload" not in pagina
    lectura.quitar_clave()
    assert "actívelo en Configuración" in cliente_web.get("/adjuntar").text


def test_tope_y_boton_del_correo(api, cliente_web, s, buzon, monkeypatch):
    from app import contab, lectura, tareas
    from app.models import DocumentoPendiente
    llamadas = []
    monkeypatch.setattr(tareas, "leer_aparte", lambda: llamadas.append(1))
    contab.set_config(s, "claude_tope", "0")
    s.commit()
    buzon.llega(_correo(("a.png", _imagen())))
    pagina = cliente_web.post("/adjuntar/correo", follow_redirects=True).text
    assert "Llegó un soporte que usted envió. Claude lo está leyendo" in pagina and llamadas == [1]
    cliente_web.post("/adjuntar/correo")
    assert llamadas == [1, 1]  # vuelve a intentar lo que quedó de antes
    assert lectura.leer_cola(s) == 0 and api.recibidas == []
    s.expire_all()
    assert "tope" in s.query(DocumentoPendiente).one().mensaje


def test_comprobante_de_transferencia(s):
    from app import lectura
    form, avisos = lectura.formulario(s, _datos(tipo="comprobante_de_pago"))
    assert form["tipo_soporte"] == "OT" and any("no la factura" in a for a in avisos)
