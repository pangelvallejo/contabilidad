"""Hallazgos de la auditoría de la 1.6.0: conciliación bancaria, tareas en segundo plano y seguridad del sistema."""
import io
import sqlite3
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

from app import bancos, config, contab, correo, respaldo, sistema, tareas
from app.models import Asiento, Banco, CategoriaGasto, Gasto, MovimientoBanco, Recaudo, Tercero

D = Decimal


def _proveedor(s):
    prov = Tercero(nit="900111222", nombre="Proveedor Ficticio", es_proveedor=True)
    s.add(prov)
    s.commit()
    return prov


def _categoria(s):
    return s.query(CategoriaGasto).filter(CategoriaGasto.cuenta.like("51%")).first()


# ------------------------------------------------------------------ 46: la NC de contado es dinero que entra

def test_nc_de_contado_solo_concilia_con_entradas(cliente_web, s):
    b = s.query(Banco).first()
    prov = _proveedor(s)
    base = dict(proveedor_id=prov.id, categoria_id=_categoria(s).id, forma_pago="contado", cuenta_pago=b.cuenta,
                iva="0", otros_impuestos="0")
    cliente_web.post("/gastos/nuevo", data=dict(base, tipo_soporte="FE", numero="F-1", fecha="2026-03-05",
                                                subtotal="500000"))
    fe = s.query(Gasto).filter_by(numero="F-1").one()
    cliente_web.post("/gastos/nuevo", data=dict(base, tipo_soporte="NC", numero="NC-1", fecha="2026-03-10",
                                                subtotal="100000", referencia_id=fe.id))
    s.expire_all()
    nc = s.query(Gasto).filter_by(numero="NC-1").one()
    assert nc.forma_pago == "contado" and nc.cuenta_pago == b.cuenta
    entra = MovimientoBanco(banco_id=b.id, fecha=date(2026, 3, 10), descripcion="REINTEGRO PROVEEDOR",
                            valor=D("100000"), huella="nc-entra")
    sale = MovimientoBanco(banco_id=b.id, fecha=date(2026, 3, 11), descripcion="TRANSFERENCIA", valor=D("-100000"),
                           huella="nc-sale")
    s.add_all([entra, sale])
    s.commit()
    assert ("gasto", nc.id) not in {(c[0], c[1]) for c in bancos.candidatos(s, sale)}
    assert ("gasto", nc.id) in {(c[0], c[1]) for c in bancos.candidatos(s, entra)}
    # La factura de contado (salida) sigue siendo candidata de las salidas, no de las entradas
    sale_fe = MovimientoBanco(banco_id=b.id, fecha=date(2026, 3, 5), descripcion="PAGO FACTURA", valor=D("-500000"),
                              huella="fe-sale")
    s.add(sale_fe)
    s.commit()
    assert ("gasto", fe.id) in {(c[0], c[1]) for c in bancos.candidatos(s, sale_fe)}
    assert bancos.conciliar_automatico(s, b.id) == 2
    s.expire_all()
    assert s.get(MovimientoBanco, entra.id).origen_tipo == "gasto" and s.get(MovimientoBanco, entra.id).origen_id == nc.id
    assert s.get(MovimientoBanco, sale.id).estado == "pendiente"


# ------------------------------------------------------------------ 47: documentos conciliados no cambian en silencio

def _conciliar_con_documentos(cliente_web, s):
    b = s.query(Banco).first()
    cliente = Tercero(nit="800333444", nombre="Cliente Ficticio", es_cliente=True)
    s.add(cliente)
    m1 = MovimientoBanco(banco_id=b.id, fecha=date(2026, 3, 2), descripcion="CONSIGNACION", valor=D("1190000"),
                         huella="r1")
    m2 = MovimientoBanco(banco_id=b.id, fecha=date(2026, 3, 3), descripcion="PAGO SERVICIO", valor=D("-500000"),
                         huella="g1")
    s.add_all([m1, m2])
    s.commit()
    cliente_web.post(f"/bancos/movimiento/{m1.id}", data={"accion": "recaudo", "cliente_id": cliente.id})
    cliente_web.post(f"/bancos/movimiento/{m2.id}", data={"accion": "gasto", "categoria_id": _categoria(s).id,
                                                          "tipo_soporte": "RE"})
    s.expire_all()
    assert s.get(MovimientoBanco, m1.id).estado == "conciliado" and s.get(MovimientoBanco, m2.id).estado == "conciliado"
    return b, cliente, s.get(MovimientoBanco, m1.id), s.get(MovimientoBanco, m2.id)


def test_recaudo_conciliado_no_cambia_valor_ni_banco(cliente_web, s):
    b, cliente, m1, _ = _conciliar_con_documentos(cliente_web, s)
    rec = s.get(Recaudo, m1.origen_id)
    datos = {"guardar": "1", "fecha": "2026-03-02", "banco_id": b.id, "valor": "1.000.000", "referencia": "x"}
    r = cliente_web.post(f"/recaudos/{rec.id}", data=datos, follow_redirects=True)
    assert "deshaga la conciliación" in r.get_data(as_text=True)
    s.expire_all()
    assert s.get(Recaudo, rec.id).valor == D("1190000")
    r = cliente_web.post(f"/recaudos/{rec.id}", data={**datos, "valor": "1.190.000", "fecha": "2026-03-20"},
                         follow_redirects=True)
    assert "deshaga la conciliación" in r.get_data(as_text=True)
    # Cambiar solo la referencia sí se permite
    r = cliente_web.post(f"/recaudos/{rec.id}", data={**datos, "valor": "1.190.000", "referencia": "Consignación marzo"},
                         follow_redirects=True)
    assert "Recaudo guardado" in r.get_data(as_text=True)


def test_gasto_conciliado_no_cambia_valor_ni_forma_de_pago(cliente_web, s):
    b, _, _, m2 = _conciliar_con_documentos(cliente_web, s)
    g = s.get(Gasto, m2.origen_id)
    datos = {"tipo_soporte": "RE", "fecha": "2026-03-03", "categoria_id": g.categoria_id, "subtotal": "500.000",
             "iva": "0", "otros_impuestos": "0", "forma_pago": "credito", "cuenta_pago": b.cuenta,
             "descripcion": "Servicio"}
    r = cliente_web.post(f"/gastos/{g.id}", data=datos, follow_redirects=True)
    assert "deshaga la conciliación" in r.get_data(as_text=True)
    s.expire_all()
    assert s.get(Gasto, g.id).forma_pago == "contado"
    r = cliente_web.post(f"/gastos/{g.id}", data={**datos, "forma_pago": "contado", "subtotal": "450.000"},
                         follow_redirects=True)
    assert "deshaga la conciliación" in r.get_data(as_text=True)
    # La revisión masiva tampoco lo pasa a crédito
    r = cliente_web.post("/gastos/revisar", data={"id": [str(g.id)], f"ok_{g.id}": "on",
                                                  f"categoria_{g.id}": str(g.categoria_id), f"forma_{g.id}": "credito"},
                         follow_redirects=True)
    assert "deshaga la conciliación" in r.get_data(as_text=True)
    s.expire_all()
    assert s.get(Gasto, g.id).forma_pago == "contado"
    # Cambiar la descripción sí se permite
    r = cliente_web.post(f"/gastos/{g.id}", data={**datos, "forma_pago": "contado", "descripcion": "Servicio de marzo"},
                         follow_redirects=True)
    assert "Cambios guardados" in r.get_data(as_text=True)


def test_asiento_manual_conciliado_no_cambia_linea_del_banco(cliente_web, s):
    b = s.query(Banco).first()
    m = MovimientoBanco(banco_id=b.id, fecha=date(2026, 4, 2), descripcion="APORTE SOCIO", valor=D("300000"),
                        huella="a1")
    s.add(m)
    s.commit()
    cliente_web.post(f"/bancos/movimiento/{m.id}", data={"accion": "ingreso", "cuenta": "310505"})
    s.expire_all()
    m = s.get(MovimientoBanco, m.id)
    assert m.estado == "conciliado" and m.origen_tipo == "asiento"
    a = s.get(Asiento, m.origen_id)
    datos = {"fecha": "2026-04-02", "descripcion": "Aporte", "cuenta": [b.cuenta, "310505"], "tercero": ["", ""],
             "debito": ["350000", "0"], "credito": ["0", "350000"], "detalle": ["", ""]}
    r = cliente_web.post(f"/contabilidad/asiento/{a.id}", data=datos, follow_redirects=True)
    assert "deshaga la conciliación" in r.get_data(as_text=True)
    s.expire_all()
    assert sum(l.debito for l in s.get(Asiento, a.id).lineas) == D("300000")
    r = cliente_web.post(f"/contabilidad/asiento/{a.id}", data={**datos, "debito": ["300000", "0"],
                                                               "credito": ["0", "300000"], "descripcion": "Aporte abril"},
                         follow_redirects=True)
    assert "Asiento guardado" in r.get_data(as_text=True)


def test_otro_ingreso_conciliado_no_cambia_fecha(cliente_web, s):
    b = s.query(Banco).first()
    m = MovimientoBanco(banco_id=b.id, fecha=date(2026, 4, 30), descripcion="ABONO INTERESES", valor=D("5000"),
                        huella="oi1")
    s.add(m)
    s.commit()
    cliente_web.post(f"/bancos/movimiento/{m.id}", data={"accion": "ingreso", "cuenta": "421005"})
    s.expire_all()
    oi_id = s.get(MovimientoBanco, m.id).origen_id
    datos = {"fecha": "2026-06-30", "banco_id": b.id, "cuenta": "421005", "concepto": "Intereses", "valor": "5.000",
             "descuentos": "0"}
    r = cliente_web.post(f"/bancos/ingresos/{oi_id}", data=datos, follow_redirects=True)
    assert "deshaga la conciliación" in r.get_data(as_text=True)


# ------------------------------------------------------------------ 49: nombre del banco con caracteres de Excel

def test_excel_de_banco_con_barra_en_el_nombre(cliente_web, s):
    b = s.query(Banco).first()
    b.nombre = 'Ahorros 1/2 [*?:\\] "A"'
    s.commit()
    r = cliente_web.get(f"/bancos/movimientos?banco={b.id}&xlsx=1")
    assert r.status_code == 200
    wb = load_workbook(io.BytesIO(r.data))
    assert wb.sheetnames[0].startswith("Ahorros 1")
    disposicion = r.headers["Content-Disposition"]
    nombre = disposicion.split('filename="', 1)[1].rsplit('"', 1)[0]
    assert not any(c in nombre for c in '/\\"*?:[]')


# ------------------------------------------------------------------ 51: sin bloqueo de escritura durante E/S lenta

def _base_bloqueada():
    con = sqlite3.connect(config.DB_PATH, timeout=0.2, isolation_level=None)
    try:
        con.execute("BEGIN IMMEDIATE")
        con.execute("ROLLBACK")
        return False
    except sqlite3.OperationalError:
        return True
    finally:
        con.close()


def _fabrica():
    from sqlalchemy.orm import sessionmaker
    from app import db
    return sessionmaker(bind=db.engine)


def test_revision_de_correo_no_bloquea_la_base_durante_la_conexion(s, monkeypatch):
    contab.set_config(s, "correo_usuario", "buzon@ejemplo.test")
    contab.set_config(s, "correo_clave", "clave-ficticia")
    s.commit()
    s.remove()
    observado = {}

    class ImapFalso:
        def __init__(self, *a, **k):
            observado["al_conectar"] = _base_bloqueada()

        def login(self, *a):
            pass

        def select(self, *a, **k):
            return "OK", [b"0"]

        def uid(self, *a):
            observado["al_buscar"] = _base_bloqueada()
            return "OK", [b""]

        def logout(self):
            pass

    monkeypatch.setattr(correo.imaplib, "IMAP4_SSL", ImapFalso)
    tareas.ciclo_correo(_fabrica())
    assert observado == {"al_conectar": False, "al_buscar": False}


def test_envio_de_correo_no_bloquea_la_base_durante_smtp(s, monkeypatch):
    contab.set_config(s, "correo_usuario", "buzon@ejemplo.test")
    contab.set_config(s, "correo_clave", "clave-ficticia")
    s.commit()
    s.remove()
    observado = {}

    class SmtpFalso:
        def __init__(self, *a, **k):
            observado["al_conectar"] = _base_bloqueada()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def login(self, *a):
            pass

        def send_message(self, msg):
            observado["enviado"] = msg["To"]

    monkeypatch.setattr(correo.smtplib, "SMTP_SSL", SmtpFalso)
    sesion = _fabrica()()
    try:
        correo.enviar(sesion, "destino@ejemplo.test", "Prueba", "Texto")
    finally:
        sesion.close()
    assert observado == {"al_conectar": False, "enviado": "destino@ejemplo.test"}


def test_respaldo_no_bloquea_la_base_mientras_comprime(s, tmp_path, monkeypatch):
    contab.set_config(s, "carpeta_respaldo", str(tmp_path / "resp"))
    s.commit()
    s.remove()
    (config.ADJUNTOS_DIR / "soporte.pdf").write_bytes(b"%PDF-1.4 ficticio")
    observado = []
    original = zipfile.ZipFile.write

    def escribir(self, *a, **k):
        observado.append(_base_bloqueada())
        return original(self, *a, **k)

    monkeypatch.setattr(zipfile.ZipFile, "write", escribir)
    tareas.ciclo_respaldo(_fabrica())
    assert observado and not any(observado)
    assert list((tmp_path / "resp").glob("respaldo_*.zip"))
    assert contab.config(s, "ultimo_respaldo")


def test_buscar_actualizacion_no_bloquea_la_base_durante_la_descarga(cliente_web, s, monkeypatch):
    observado = {}

    def urlopen_falso(*a, **k):
        observado["bloqueada"] = _base_bloqueada()
        raise OSError("sin red")

    monkeypatch.setattr(sistema, "urlopen", urlopen_falso)
    cliente_web.post("/configuracion/", data={"accion": "buscar_actualizacion"})
    assert observado == {"bloqueada": False}


# ------------------------------------------------------------------ 53 y 58: DNS rebinding

def test_host_ajeno_se_rechaza_aunque_venga_del_propio_pc(cliente_web, s):
    local = {"REMOTE_ADDR": "127.0.0.1"}
    r = cliente_web.get("/configuracion/", headers={"Host": "atacante.example:5050"}, environ_base=local)
    assert r.status_code == 400
    r = cliente_web.post("/terceros/nuevo", headers={"Host": "atacante.example:5050",
                                                     "Origin": "http://atacante.example:5050"},
                         data={"nit": "123", "nombre": "INYECTADO"}, environ_base=local)
    assert r.status_code == 400
    assert s.query(Tercero).filter_by(nombre="INYECTADO").count() == 0
    # Los nombres legítimos siguen funcionando
    for host in ("127.0.0.1:5050", "localhost:5050", "[::1]:5050", "localhost"):
        assert cliente_web.get("/salud", headers={"Host": host}, environ_base=local).status_code == 200


def test_host_de_la_red_local_sigue_funcionando(cliente_web, s):
    contab.set_config(s, "acceso_red", "si")
    contab.set_config(s, "clave_acceso", "clave-de-prueba")
    s.commit()
    remoto = {"REMOTE_ADDR": "192.168.1.30"}
    cab = {"Host": "192.168.1.10:5050"}
    assert cliente_web.post("/acceso", data={"clave": "clave-de-prueba"}, headers=cab,
                            environ_base=remoto).status_code == 302
    assert cliente_web.get("/ventas", headers=cab, environ_base=remoto).status_code == 200
    assert cliente_web.get("/ventas", headers={"Host": "atacante.example:5050"}, environ_base=remoto).status_code == 400


# ------------------------------------------------------------------ 54: restauración programada visible

def test_restauracion_pendiente_se_avisa_y_se_puede_cancelar(cliente_web, s, tmp_path):
    contab.set_config(s, "carpeta_respaldo", str(tmp_path / "resp"))
    s.commit()
    z = respaldo.crear_respaldo(s)
    r = cliente_web.post("/configuracion/", data={"accion": "restaurar", "respaldo_existente": z.name})
    assert r.status_code == 302 and (config.DATOS_DIR / sistema.ARCHIVO_RESTAURAR).exists()
    texto = cliente_web.get("/").get_data(as_text=True)
    assert "restauración pendiente" in texto.lower()
    r = cliente_web.post("/configuracion/", data={"accion": "cancelar_restauracion"}, follow_redirects=True)
    assert "cancelada" in r.get_data(as_text=True).lower()
    assert not (config.DATOS_DIR / sistema.ARCHIVO_RESTAURAR).exists()
    assert "restauración pendiente" not in cliente_web.get("/").get_data(as_text=True).lower()


def test_restauracion_aplicada_se_avisa_en_el_tablero(app, s, tmp_path):
    from app import create_app
    from app.db import Session, engine
    contab.set_config(s, "carpeta_respaldo", str(tmp_path / "resp"))
    s.commit()
    z = respaldo.crear_respaldo(s)
    sistema.programar_restauracion(Path(z).read_bytes())
    Session.remove()
    engine.dispose()
    app2 = create_app(config.DATOS_DIR)
    texto = app2.test_client().get("/").get_data(as_text=True)
    assert "contabilidad_antes_de_restaurar_" in texto


# ------------------------------------------------------------------ 56: cambiar la clave cierra las sesiones remotas

def test_cambiar_clave_de_red_cierra_sesiones_remotas(cliente_web, s):
    contab.set_config(s, "acceso_red", "si")
    contab.set_config(s, "clave_acceso", "vieja-ficticia")
    s.commit()
    remoto = {"REMOTE_ADDR": "192.168.1.50"}
    assert cliente_web.post("/acceso", data={"clave": "vieja-ficticia"}, environ_base=remoto).status_code == 302
    assert cliente_web.get("/configuracion/", environ_base=remoto).status_code == 200
    local = cliente_web.application.test_client()
    local.post("/configuracion/", data={"accion": "empresa", "clave_acceso": "nueva-ficticia"})
    assert contab.config(s, "clave_acceso") == "nueva-ficticia"
    r = cliente_web.get("/configuracion/", environ_base=remoto)
    assert r.status_code == 302 and "/acceso" in r.headers["Location"]
    assert cliente_web.post("/acceso", data={"clave": "nueva-ficticia"}, environ_base=remoto).status_code == 302
    assert cliente_web.get("/configuracion/", environ_base=remoto).status_code == 200


# ------------------------------------------------------------------ 57: '%' en la carpeta del programa

def test_script_de_actualizacion_escapa_el_porcentaje(tmp_path, monkeypatch):
    raiz = tmp_path / "Contabilidad 100%"
    raiz.mkdir()
    monkeypatch.setattr(sistema, "RAIZ", raiz)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("paquete/app/__init__.py", "VERSION = '9'")
    script = sistema.preparar_actualizacion(buf.getvalue(), tmp_path / "act 50%")
    texto = script.read_text(encoding="utf-8")
    assert "Contabilidad 100%%" in texto and "act 50%%" in texto
    sin_dobles = texto.replace("%%", "")
    assert "%" not in sin_dobles


# ------------------------------------------------------------------ Revisión: corregir la fecha sin romper la conciliación

def test_gasto_conciliado_cambia_soporte_y_fecha_si_sigue_coincidiendo(cliente_web, s):
    b, _, _, m2 = _conciliar_con_documentos(cliente_web, s)  # gasto RE creado desde el extracto del 03/03
    prov = _proveedor(s)
    g = s.get(Gasto, m2.origen_id)
    datos = {"tipo_soporte": "FE", "numero": "FE-77", "proveedor_id": prov.id, "fecha": "2026-03-01",
             "categoria_id": g.categoria_id, "subtotal": "420.168", "iva": "79.832", "otros_impuestos": "0",
             "forma_pago": "contado", "cuenta_pago": b.cuenta, "descripcion": "Servicio"}
    r = cliente_web.post(f"/gastos/{g.id}", data=datos, follow_redirects=True)
    assert "Cambios guardados" in r.get_data(as_text=True)
    s.expire_all()
    g = s.get(Gasto, g.id)
    assert (g.tipo_soporte, g.fecha, g.total) == ("FE", date(2026, 3, 1), D("500000"))
    mov = s.get(MovimientoBanco, m2.id)
    assert (mov.estado, mov.origen_tipo, mov.origen_id) == ("conciliado", "gasto", g.id)
    # Una fecha lejos de la línea sí exige deshacer, y el aviso dice que 'Deshacer' elimina el gasto creado aquí
    r = cliente_web.post(f"/gastos/{g.id}", data={**datos, "fecha": "2026-02-01"}, follow_redirects=True)
    texto = r.get_data(as_text=True)
    assert "deshaga la conciliación" in texto and "lo elimina" in texto
    s.expire_all()
    assert s.get(Gasto, g.id).fecha == date(2026, 3, 1)


def test_recaudo_otro_ingreso_y_asiento_conciliados_corrigen_la_fecha_cercana(cliente_web, s):
    b, cliente, m1, _ = _conciliar_con_documentos(cliente_web, s)
    rec = s.get(Recaudo, m1.origen_id)
    r = cliente_web.post(f"/recaudos/{rec.id}", data={"guardar": "1", "fecha": "2026-03-04", "banco_id": b.id,
                                                       "valor": "1.190.000"}, follow_redirects=True)
    assert "Recaudo guardado" in r.get_data(as_text=True)
    s.expire_all()
    assert s.get(Recaudo, rec.id).fecha == date(2026, 3, 4) and s.get(MovimientoBanco, m1.id).estado == "conciliado"

    m = MovimientoBanco(banco_id=b.id, fecha=date(2026, 4, 30), descripcion="ABONO INTERESES", valor=D("5000"),
                        huella="oi-rev")
    m3 = MovimientoBanco(banco_id=b.id, fecha=date(2026, 4, 2), descripcion="APORTE SOCIO", valor=D("300000"),
                         huella="as-rev")
    s.add_all([m, m3])
    s.commit()
    cliente_web.post(f"/bancos/movimiento/{m.id}", data={"accion": "ingreso", "cuenta": "421005"})
    cliente_web.post(f"/bancos/movimiento/{m3.id}", data={"accion": "ingreso", "cuenta": "310505"})
    s.expire_all()
    oi_id, as_id = s.get(MovimientoBanco, m.id).origen_id, s.get(MovimientoBanco, m3.id).origen_id
    r = cliente_web.post(f"/bancos/ingresos/{oi_id}", data={"fecha": "2026-05-01", "banco_id": b.id, "cuenta": "421005",
                                                          "concepto": "Intereses", "valor": "5.000", "descuentos": "0"},
                         follow_redirects=True)
    assert "deshaga la conciliación" not in r.get_data(as_text=True)
    datos = {"fecha": "2026-04-01", "descripcion": "Aporte", "cuenta": [b.cuenta, "310505"], "tercero": ["", ""],
             "debito": ["300000", "0"], "credito": ["0", "300000"], "detalle": ["", ""]}
    r = cliente_web.post(f"/contabilidad/asiento/{as_id}", data=datos, follow_redirects=True)
    assert "Asiento guardado" in r.get_data(as_text=True)
    s.expire_all()
    assert s.get(Asiento, as_id).fecha == date(2026, 4, 1)
    assert s.get(MovimientoBanco, m.id).estado == s.get(MovimientoBanco, m3.id).estado == "conciliado"
    from app.models import OtroIngreso
    assert s.get(OtroIngreso, oi_id).fecha == date(2026, 5, 1)


# ------------------------------------------------------------------ Revisión: nombre del archivo fuera de latin-1

def test_excel_de_banco_con_nombre_fuera_de_latin1(cliente_web, s):
    b = s.query(Banco).first()
    b.nombre = "Nequi — “principal” Ñandú"
    s.commit()
    r = cliente_web.get(f"/bancos/movimientos?banco={b.id}&xlsx=1")
    assert r.status_code == 200
    disposicion = r.headers["Content-Disposition"]
    disposicion.encode("latin-1")  # http.server (el servidor real) codifica los encabezados en latin-1 estricto
    assert 'filename="' in disposicion and "filename*=UTF-8''" in disposicion
    from urllib.parse import unquote
    assert "Nequi — “principal” Ñandú" in unquote(disposicion.split("filename*=UTF-8''", 1)[1])


def test_excel_de_banco_con_nombre_fuera_de_latin1_en_servidor_real(app, s):
    import threading
    import urllib.request
    from werkzeug.serving import make_server
    b = s.query(Banco).first()
    b.nombre = "Nequi — principal"
    s.commit()
    servidor = make_server("127.0.0.1", 0, app)
    hilo = threading.Thread(target=servidor.serve_forever, daemon=True)
    hilo.start()
    try:
        url = f"http://127.0.0.1:{servidor.server_port}/bancos/movimientos?banco={b.id}&xlsx=1"
        sin_proxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with sin_proxy.open(url, timeout=10) as r:
            assert r.status == 200 and r.read()[:2] == b"PK"
    finally:
        servidor.shutdown()
        servidor.server_close()


# ------------------------------------------------------------------ Revisión: apagar el acceso en red cierra las sesiones

def test_desactivar_acceso_en_red_cierra_sesiones_remotas(cliente_web, s):
    contab.set_config(s, "acceso_red", "si")
    contab.set_config(s, "clave_acceso", "vieja-ficticia")
    s.commit()
    remoto = {"REMOTE_ADDR": "192.168.1.50"}
    assert cliente_web.post("/acceso", data={"clave": "vieja-ficticia"}, environ_base=remoto).status_code == 302
    assert cliente_web.get("/configuracion/", environ_base=remoto).status_code == 200
    local = cliente_web.application.test_client()
    local.post("/configuracion/", data={"accion": "empresa", "acceso_red": "no"})
    assert cliente_web.get("/configuracion/", environ_base=remoto).status_code == 403
    local.post("/configuracion/", data={"accion": "empresa", "acceso_red": "si"})
    assert contab.config(s, "clave_acceso") == "vieja-ficticia"
    r = cliente_web.get("/configuracion/", environ_base=remoto)
    assert r.status_code == 302 and "/acceso" in r.headers["Location"]
    # Guardar de nuevo con el acceso ya activo no cierra la sesión recién abierta
    assert cliente_web.post("/acceso", data={"clave": "vieja-ficticia"}, environ_base=remoto).status_code == 302
    local.post("/configuracion/", data={"accion": "empresa", "acceso_red": "si"})
    assert cliente_web.get("/configuracion/", environ_base=remoto).status_code == 200
