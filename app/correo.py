"""Lectura del buzón de correo (IMAP) para importar las facturas de proveedores que llegan por email.

Funciona con Gmail usando una "contraseña de aplicación" (requiere verificación en dos pasos) y con
cualquier proveedor IMAP. Se importan los adjuntos .zip y .xml; un PDF sin XML solo se recibe si es una
planilla PILA o un 2593, y queda por confirmar; los demás, solo si se activa en Configuración. Cada mensaje se procesa una sola vez, y lo que no se pudo registrar
queda en la bandeja de Adjuntar.
"""
import email
import hashlib
import imaplib
import re
import smtplib
import threading
from dataclasses import dataclass, field
from email.header import decode_header
from email.message import EmailMessage
from email.utils import formataddr

from . import bandeja, clasificador, contab
from .db import soltar_bloqueo
from .importacion import importar_archivo
from .models import CorreoProcesado

SERVIDORES = {"gmail": ("imap.gmail.com", 993), "outlook": ("outlook.office365.com", 993)}
SMTP = {"gmail": ("smtp.gmail.com", 465, True), "outlook": ("smtp.office365.com", 587, False)}  # (host, puerto, SSL directo)
CLAVES = ("correo_servidor", "correo_usuario", "correo_clave", "correo_carpeta", "correo_dias", "correo_filtro",
          "correo_smtp", "correo_copia")


@dataclass
class ResultadoCorreo:
    revisados: int = 0
    importados: int = 0
    pendientes: int = 0  # quedaron en la bandeja de Adjuntar
    quedan: bool = False  # hay más mensajes sin leer que los que caben en una revisión
    mensajes: list = field(default_factory=list)
    error: str | None = None
    ocupado: bool = False  # otra revisión estaba leyendo el buzón: no es una falla


def configuracion(session):
    c = {k: contab.config(session, k, "") for k in CLAVES}
    c["activo"] = bool(c["correo_usuario"] and c["correo_clave"])
    return c


def _limpio(texto):
    """Sin caracteres que la base de datos no puede guardar (los trae un nombre mal codificado)."""
    return str(texto or "").encode("utf-8", "replace").decode("utf-8")


def _decodificar(texto):
    partes = []
    try:
        trozos = decode_header(texto or "")
    except Exception:  # noqa: BLE001 — cabecera malformada
        return _limpio(texto)
    for valor, cod in trozos:
        if isinstance(valor, bytes):
            try:
                valor = valor.decode(cod or "utf-8", "replace")
            except LookupError:  # charset desconocido o 'unknown-8bit'
                valor = valor.decode("utf-8", "replace")
        partes.append(valor)
    return _limpio("".join(partes))


def _clave_mensaje(message_id, uid) -> str:
    """Identificador estable y corto del mensaje: hash del Message-ID o, si no trae, del UID IMAP."""
    base = (message_id or "").strip() or f"uid-{uid.decode() if isinstance(uid, bytes) else uid}"
    return "sha1:" + hashlib.sha1(base.encode("utf-8", "replace")).hexdigest()


def _servidor(nombre):
    nombre = (nombre or "gmail").strip().lower()
    if nombre in SERVIDORES:
        return SERVIDORES[nombre]
    host, _, puerto = nombre.partition(":")
    return host, int(puerto or 993)


def conectar(session):
    c = configuracion(session)
    soltar_bloqueo(session)  # la conexión al buzón puede tardar: sin retener la base mientras tanto
    host, puerto = _servidor(c["correo_servidor"])
    imap = imaplib.IMAP4_SSL(host, puerto, timeout=15)
    imap.login(c["correo_usuario"], c["correo_clave"])
    return imap, c


def explicar_error(e: Exception) -> str:
    """Mensaje entendible para los errores más comunes al conectar al buzón."""
    texto = str(e)
    if isinstance(e, imaplib.IMAP4.error) and ("AUTHENTICATIONFAILED" in texto.upper() or "Invalid credentials" in texto):
        return "usuario o contraseña rechazados. En Gmail debe usar una contraseña de aplicación, no la del correo."
    if isinstance(e, (OSError, TimeoutError)):
        return "no hay conexión con el servidor (revise internet, el nombre del servidor y el puerto)."
    return texto


def _smtp(c):
    """Servidor de salida: el configurado ('host:puerto[:ssl]'), o el que corresponde al proveedor del buzón."""
    propio = (c.get("correo_smtp") or "").strip().lower()
    if propio:
        partes = propio.split(":")
        host = partes[0]
        puerto = int(partes[1]) if len(partes) > 1 and partes[1].isdecimal() else 465
        return host, puerto, (partes[2] == "ssl") if len(partes) > 2 else puerto == 465
    nombre = (c.get("correo_servidor") or "gmail").strip().lower()
    if nombre in SMTP:
        return SMTP[nombre]
    host = nombre.partition(":")[0]
    return host.replace("imap.", "smtp.", 1), 465, True


def enviar(session, para, asunto, cuerpo, adjuntos=()):
    """Envía un correo desde la cuenta configurada. adjuntos: [(nombre, bytes, 'application/pdf')]."""
    c = configuracion(session)
    if not c["activo"]:
        raise ValueError("Configure el correo (usuario y contraseña de aplicación) en Configuración → Correo.")
    if not para or not re.fullmatch(r"[^\s@<>,;]+@[^\s@<>,;]+\.[^\s@<>,;]+", para.strip()):
        raise ValueError(f"El destinatario '{para}' no es un correo válido.")
    para = para.strip()
    asunto = " ".join(str(asunto).split())  # sin saltos de línea en la cabecera
    remitente = contab.config(session, "empresa_nombre", "") or c["correo_usuario"]
    msg = EmailMessage()
    msg["From"] = formataddr((remitente, c["correo_usuario"]))
    msg["To"] = para
    msg["Subject"] = asunto
    if (c.get("correo_copia") or "si") != "no":
        msg["Bcc"] = c["correo_usuario"]  # copia al propio buzón, para tener constancia
    msg.set_content(cuerpo)
    for nombre, datos, mime in adjuntos:
        tipo, _, subtipo = (mime or "application/octet-stream").partition("/")
        msg.add_attachment(datos, maintype=tipo, subtype=subtipo, filename=nombre)
    host, puerto, ssl = _smtp(c)
    soltar_bloqueo(session)  # el envío puede tardar: sin retener la base mientras tanto
    try:
        if ssl:
            with smtplib.SMTP_SSL(host, puerto, timeout=20) as smtp:
                smtp.login(c["correo_usuario"], c["correo_clave"])
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(host, puerto, timeout=20) as smtp:
                smtp.starttls()
                smtp.login(c["correo_usuario"], c["correo_clave"])
                smtp.send_message(msg)
    except smtplib.SMTPAuthenticationError as e:
        raise ValueError("El servidor de correo rechazó el usuario o la contraseña de aplicación.") from e
    except smtplib.SMTPRecipientsRefused as e:
        raise ValueError(f"El servidor rechazó el destinatario {para}.") from e
    except smtplib.SMTPSenderRefused as e:
        raise ValueError("El servidor rechazó la cuenta remitente.") from e
    except (OSError, smtplib.SMTPException) as e:
        raise ValueError(f"No se pudo enviar el correo: {explicar_error(e)}") from e
    return True


def probar(session) -> str:
    imap, c = conectar(session)
    try:
        estado, _ = imap.select(c["correo_carpeta"] or "INBOX", readonly=True)
        if estado != "OK":
            return f"Conectado, pero la carpeta '{c['correo_carpeta']}' no existe."
        return "Conexión correcta."
    finally:
        imap.logout()


def _cabeceras(imap, uids):
    """Message-ID de muchos mensajes con pocas peticiones: {uid: message_id}."""
    res = {}
    for i in range(0, len(uids), 300):
        lote = uids[i:i + 300]
        try:
            estado, partes = imap.uid("fetch", b",".join(lote).decode(), "(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
        except Exception:  # noqa: BLE001 — se vuelve al modo mensaje a mensaje
            estado, partes = "NO", []
        if estado != "OK" or not partes:
            for uid in lote:
                estado, partes = imap.uid("fetch", uid, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
                if estado == "OK" and partes and isinstance(partes[0], tuple):
                    res[uid] = email.message_from_bytes(partes[0][1]).get("Message-ID")
            continue
        for parte in partes:
            if isinstance(parte, tuple) and len(parte) >= 2:
                m = re.search(rb"UID (\d+)", parte[0] or b"")
                if m:
                    res[m.group(1)] = email.message_from_bytes(parte[1]).get("Message-ID")
    return res


def _adjuntos(msg):
    """Adjuntos a importar. Si el XML y el PDF vienen sueltos (no en ZIP), se empaquetan juntos en un ZIP en
    memoria para que el PDF quede guardado como soporte del documento, igual que cuando llegan comprimidos."""
    xmls, pdfs, zips = [], [], []
    for parte in msg.walk():
        nombre = _decodificar(parte.get_filename() or "")
        if not nombre or not re.search(r"\.(zip|xml|pdf)$", nombre, re.I):
            continue
        contenido = parte.get_payload(decode=True)
        if not contenido:
            continue
        nombre = nombre.replace("\\", "/").rsplit("/", 1)[-1]
        destino = zips if nombre.lower().endswith(".zip") else (xmls if nombre.lower().endswith(".xml") else pdfs)
        destino.append((nombre, contenido))
    import io
    import zipfile
    res = []
    if zips and pdfs and not xmls:
        # 'Factura.zip' (con el XML) más 'Factura.pdf' suelto: el PDF se mete en el ZIP para que quede como soporte
        for nombre, contenido in zips:
            try:
                buf = io.BytesIO(contenido)
                with zipfile.ZipFile(buf, "a", zipfile.ZIP_DEFLATED) as z:
                    existentes = set(z.namelist())
                    for pn, pc in pdfs:
                        if pn not in existentes:
                            z.writestr(pn, pc)
                res.append((nombre, buf.getvalue()))
            except zipfile.BadZipFile:
                res.append((nombre, contenido))
    else:
        res.extend(zips)
    if xmls and pdfs:
        buf = io.BytesIO()
        usados = set()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for nombre, contenido in xmls + pdfs:
                base, punto, ext = nombre.rpartition(".")
                n, candidato = 1, nombre
                while candidato.lower() in usados:  # dos adjuntos con el mismo nombre no se pisan
                    n += 1
                    candidato = f"{base} ({n}).{ext}" if punto else f"{nombre} ({n})"
                usados.add(candidato.lower())
                z.writestr(candidato, contenido)
        res.append((xmls[0][0][:-4] + ".zip", buf.getvalue()))
    else:
        res.extend(xmls)
    return res


def _pdf_solos(msg):
    """PDF de un mensaje que no trae ningún XML ni ZIP (con ellos, el PDF es el soporte de la factura: _adjuntos)."""
    adjuntos = []
    for parte in msg.walk():
        nombre = _decodificar(parte.get_filename() or "").replace("\\", "/").rsplit("/", 1)[-1]
        if re.search(r"\.(zip|xml)$", nombre, re.I):
            return []
        if nombre.lower().endswith(".pdf") and (contenido := parte.get_payload(decode=True)):
            adjuntos.append((nombre, contenido))
    return adjuntos


def _procesar(session, mid, crudo, res):
    """Registra lo que trae un mensaje, en una sola transacción: si algo falla, el mensaje no queda como leído."""
    msg = email.message_from_bytes(crudo)
    asunto = _decodificar(msg.get("Subject"))
    lineas = []
    # Los PDF se leen antes de tocar la base
    pdfs = [(n, c, clasificador.clasificar(n, c)) for n, c in _pdf_solos(msg)]
    aviso = bandeja.buscar(session, "correo", bandeja.huella_de(mid), mid)  # de que se debía volver a leer
    ya_registrados = (aviso.ya_registrados or "").splitlines() if aviso is not None else ()
    resultados = []
    for nombre, contenido in _adjuntos(msg):
        resultados += importar_archivo(session, nombre, contenido, origen="correo", confirmar=False,
                                       ya_registrados=ya_registrados)
    todos = contab.config(session, "correo_pdf", "no") == "si"
    for nombre, contenido, c in pdfs:
        if todos or c.tipo in ("pila", "2593"):
            resultados += bandeja.registrar(session, c, nombre, contenido, "correo")
        else:
            lineas.append(f"NO {nombre}: PDF sin XML que no es una planilla PILA ni un 2593; no se guardó.")
    lineas = [r.linea for r in resultados] + lineas
    if aviso is not None:
        aviso.estado = "resuelto"
    session.add(CorreoProcesado(mensaje_id=mid, asunto=asunto[:250],
                                resultado="\n".join(lineas) or "Sin adjuntos XML/ZIP"))
    session.commit()
    res.revisados += 1
    res.importados += sum(r.ok for r in resultados)
    res.pendientes += sum(bool(r.pendiente and r.motivo != "descartado") for r in resultados)
    if lineas:
        res.mensajes.append((asunto, lineas))


def _avisar_falla(session, mid, error):
    """El mensaje queda como leído, para no tropezar con él en cada revisión, y avisado en la bandeja."""
    session.add(CorreoProcesado(mensaje_id=mid, asunto="(mensaje con problemas)",
                                resultado=f"NO se pudo leer: {_limpio(error)[:1000]}"))
    bandeja.guardar(session, "correo", "Mensaje con problemas", None, "error",
                    "Un mensaje del buzón no se pudo leer y puede que trajera una factura. Vuelva a leerlo o descárguela de su "
                    "correo y adjúntela aquí.", clave=mid, huella=bandeja.huella_de(mid), origen="correo")
    session.commit()


_REVISANDO = threading.Lock()  # la revisión automática y la del botón no leen el buzón a la vez


def revisar(session, limite=50) -> ResultadoCorreo:
    """Busca mensajes recientes con adjuntos XML/ZIP y los importa como gastos."""
    if not _REVISANDO.acquire(blocking=False):
        return ResultadoCorreo(error="El programa ya está revisando el correo. Espere un momento y vuelva a intentarlo.",
                               ocupado=True)
    try:
        return _revisar(session, limite)
    finally:
        _REVISANDO.release()


def _revisar(session, limite):
    res = ResultadoCorreo()
    # Lo que se necesita de la base se lee antes de conectar (que suelta el bloqueo); después solo hay escrituras
    # cortas, una por mensaje.
    try:
        procesados = {m.mensaje_id for m in session.query(CorreoProcesado.mensaje_id)}
        imap, c = conectar(session)
    except Exception as e:  # noqa: BLE001
        res.error = f"No se pudo conectar al correo: {explicar_error(e)}"
        return res
    try:
        estado, datos = imap.select(c["correo_carpeta"] or "INBOX", readonly=True)
        if estado != "OK":
            res.error = f"La carpeta '{c['correo_carpeta'] or 'INBOX'}' no existe en el buzón."
            return res
        dias = int(c["correo_dias"] or 30)
        from datetime import date, timedelta
        desde = (date.today() - timedelta(days=dias)).strftime("%d-%b-%Y")
        filtro = (c["correo_filtro"] or "").strip()
        if filtro:
            # El asunto puede llevar tildes: se envía como literal UTF-8 (imaplib solo codifica ASCII).
            imap.literal = filtro.encode("utf-8")
            estado, datos = imap.uid("search", "CHARSET", "UTF-8", "SINCE", desde, "SUBJECT")
        else:
            estado, datos = imap.uid("search", None, "SINCE", desde)
        if estado != "OK":
            res.error = "La búsqueda en el buzón falló."
            return res
        ids = datos[0].split()
        cabeceras = _cabeceras(imap, ids)  # un FETCH por cada 300 mensajes, no uno por mensaje
        nuevos, sin_descargar = 0, False
        for uid in ids:  # del más antiguo al más reciente; se procesan hasta `limite` mensajes nuevos por revisión
            mid = _clave_mensaje(cabeceras.get(uid), uid)
            if mid in procesados:
                continue
            if nuevos >= limite:
                res.quedan = True
                break
            procesados.add(mid)
            nuevos += 1
            estado, partes = imap.uid("fetch", uid, "(BODY.PEEK[])")
            if estado != "OK" or not partes or not isinstance(partes[0], tuple):
                # Se deja constancia para que no vuelva a gastar cupo en cada revisión
                session.add(CorreoProcesado(mensaje_id=mid, asunto=f"(mensaje {uid.decode()})",
                                            resultado=bandeja.SIN_DESCARGAR))
                bandeja.avisar_sin_descargar(session)
                session.commit()
                res.pendientes += not sin_descargar  # un solo aviso en la bandeja para todos
                sin_descargar = True
                continue
            try:
                _procesar(session, mid, partes[0][1], res)
            except Exception as e:  # noqa: BLE001 — un mensaje con problemas no detiene la lectura de los demás
                session.rollback()
                _avisar_falla(session, mid, e)
                res.pendientes += 1
    except Exception as e:  # noqa: BLE001
        session.rollback()
        # Un disco lleno también es OSError: solo las fallas de red se explican como falta de conexión
        red = isinstance(e, (TimeoutError, ConnectionError, imaplib.IMAP4.abort))
        res.error = f"La lectura del correo se interrumpió: {'se perdió la conexión con el servidor.' if red else e}"
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass
    return res
