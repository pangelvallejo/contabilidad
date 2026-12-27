"""Lectura del buzón de correo (IMAP) para importar las facturas de proveedores que llegan por email.

Funciona con Gmail usando una "contraseña de aplicación" (requiere verificación en dos pasos) y con
cualquier proveedor IMAP. Se importan los adjuntos .zip y .xml; un PDF sin XML solo se recibe si es una
planilla PILA o un 2593, y queda por confirmar; los demás, solo si se activa en Configuración. De los correos propios
que el usuario escriba allí también se reciben capturas, fotos y PDF: quedan en Adjuntar y Claude los lee (ver lectura.py).
Cada mensaje se procesa una sola vez, y lo que no se pudo registrar queda en la bandeja de Adjuntar.
"""
import email
import hashlib
import imaplib
import re
import smtplib
import threading
from dataclasses import dataclass, field
from datetime import datetime
from email.header import decode_header
from email.message import EmailMessage
from email.utils import formataddr, getaddresses, parsedate_to_datetime

from . import bandeja, clasificador, contab, lectura
from .db import soltar_bloqueo
from .importacion import importar_archivo
from .models import CorreoProcesado

SERVIDORES = {"gmail": ("imap.gmail.com", 993), "outlook": ("outlook.office365.com", 993)}
SMTP = {"gmail": ("smtp.gmail.com", 465, True), "outlook": ("smtp.office365.com", 587, False)}  # (host, puerto, SSL directo)
CLAVES = ("correo_servidor", "correo_usuario", "correo_clave", "correo_carpeta", "correo_dias", "correo_filtro",
          "correo_smtp", "correo_copia", "correo_soportes")
MARCA = "X-Contabilidad"  # cabecera de lo que envía el programa: su copia en el buzón no es un soporte
SIN_ADJUNTOS = "Sin adjuntos XML/ZIP"


@dataclass
class ResultadoCorreo:
    revisados: int = 0
    importados: int = 0
    pendientes: int = 0  # quedaron en la bandeja de Adjuntar
    por_leer: int = 0  # de los pendientes, los que va a leer Claude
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
    msg[MARCA] = "1"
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


def _cabeceras(imap, uids, campos="HEADER.FIELDS (MESSAGE-ID)"):
    """Cabeceras de muchos mensajes con pocas peticiones: {uid: mensaje sin cuerpo}."""
    res = {}
    for i in range(0, len(uids), 300):
        lote = uids[i:i + 300]
        try:
            estado, partes = imap.uid("fetch", b",".join(lote).decode(), f"(UID BODY.PEEK[{campos}])")
        except Exception:  # noqa: BLE001 — se vuelve al modo mensaje a mensaje
            estado, partes = "NO", []
        if estado != "OK" or not partes:
            for uid in lote:
                estado, partes = imap.uid("fetch", uid, f"(BODY.PEEK[{campos}])")
                if estado == "OK" and partes and isinstance(partes[0], tuple):
                    res[uid] = email.message_from_bytes(partes[0][1])
            continue
        for parte in partes:
            if isinstance(parte, tuple) and len(parte) >= 2:
                m = re.search(rb"UID (\d+)", parte[0] or b"")
                if m:
                    res[m.group(1)] = email.message_from_bytes(parte[1])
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


# ------------------------------------------------------------------ soportes que envía el usuario

def leer_direcciones(texto) -> list[str]:
    """Correos separados por comas, espacios o renglones. ValueError si alguno no es válido."""
    direcciones = [x.lower() for x in re.split(r"[\s,;]+", texto or "") if x]
    for x in direcciones:
        if not re.fullmatch(r"[a-z0-9._%+'-]+@[a-z0-9-]+(\.[a-z0-9-]+)+", x):
            raise ValueError(f"«{x}» no es un correo válido.")
    return list(dict.fromkeys(direcciones))


def _misma(direccion):
    """La dirección sin lo que Gmail ignora: los puntos y lo que sigue a un «+»."""
    usuario, _, dominio = direccion.strip().lower().partition("@")
    if dominio in ("gmail.com", "googlemail.com"):
        return usuario.partition("+")[0].replace(".", "") + "@gmail.com"
    return f"{usuario}@{dominio}"


def _direcciones(msg, *cabeceras):
    return {_misma(d) for _, d in getaddresses([str(v) for c in cabeceras for v in msg.get_all(c, [])]) if "@" in d}


def _es_soporte(msg, mios, buzon) -> bool:
    """Un mensaje del usuario solo para este buzón. El que también va a un cliente, o el que su correo reenvía solo por una
    regla, puede llevar documentos reservados."""
    de = _direcciones(msg, "From")
    automatico = ((msg.get("Auto-Submitted") or "no").partition(";")[0].strip().lower() != "no"
                  or any(msg.get(c) is not None for c in (MARCA, "X-MS-Exchange-Generated-Message-Source",
                                                          "X-MS-Exchange-Inbox-Rules-Loop")))
    destinos = getaddresses([str(v) for c in ("To", "Cc", "Bcc") for v in msg.get_all(c, [])])
    return (bool(de) and de <= {_misma(x) for x in mios} and not automatico and all("@" in d for _, d in destinos)
            and _direcciones(msg, "To", "Cc", "Bcc") == {_misma(buzon)})


def _comprobado(msg, buzon) -> bool:
    """Si el servidor que recibió el mensaje confirma que salió del correo que dice: el remitente se puede falsificar.
    Solo vale la primera cabecera, que es la que pone ese servidor. Lo que el buzón se envía a sí mismo no la trae."""
    de, r = _direcciones(msg, "From"), str(msg.get("Authentication-Results") or "")
    if not r.strip():
        return de == {_misma(buzon)}
    # Fuera los comentarios y los usuarios entre comillas: ahí puede escribir cualquiera
    r = re.sub(r'"[^"]*(@[^"@]*)"', r"x\1", re.sub(r"\([^()]*\)", " ", r)).lower()
    servidor, *partes = [" ".join(x.split()) for x in r.split(";")]
    if _misma(buzon).endswith("@gmail.com") and servidor.split(" ")[0] != "mx.google.com":
        return False
    dmarc = [x for x in partes if x.startswith("dmarc=")]
    if dmarc:
        return all(re.match(r"dmarc=pass\b", x) for x in dmarc)
    dominio = re.escape(next(iter(de)).partition("@")[2])
    propio = rf"(spf=pass .*smtp\.mailfrom=|dkim=pass .*header\.[id]=)([^\s@]*@)?([\w-]+\.)*{dominio}( |$)"
    return any(re.match(propio, x) for x in partes)


def _soportes(msg, con_factura=False):
    """([(nombre, contenido)], [renglones de lo que no se tomó]) de las imágenes y los PDF de un mensaje del usuario.
    `con_factura`: trae además un XML o ZIP; sus PDF ya van con él, y las imágenes menores suelen ser logos."""
    docs, chicas, omitidos = [], [], []
    for parte in msg.walk():
        if parte.is_multipart() or not (contenido := parte.get_payload(decode=True)):
            continue
        ext = lectura.EXTENSIONES.get(lectura.formato_real(contenido))
        if ext is None or (con_factura and ext == ".pdf"):
            continue
        original = _decodificar(parte.get_filename() or "").replace("\\", "/").rsplit("/", 1)[-1]
        nombre = (original.rpartition(".")[0] or original or "imagen")[-150:] + ext
        medidas = lectura.medidas(contenido)
        if medidas and (min(medidas) < (500 if con_factura else 250) or medidas[0] > 3 * medidas[1]):
            chicas.append((nombre, contenido, min(medidas)))
        else:
            docs.append((nombre, contenido))
    if not docs and not con_factura:  # si es lo único que trae, es una captura recortada y no el logo de una firma
        docs = [(n, c) for n, c, lado in chicas if lado >= 100]
    for nombre, contenido, _ in chicas:
        if (nombre, contenido) not in docs:
            omitidos.append(f"NO {nombre}: es una imagen pequeña, como el logo de una firma; no se tomó.")
    return docs, omitidos


def _enviado(msg):
    """Cuándo se envió, en la hora de este computador. Ahora, si la cabecera no sirve."""
    ahora = datetime.now()
    try:
        fecha = parsedate_to_datetime(msg.get("Date"))
        fecha = fecha.astimezone().replace(tzinfo=None) if fecha.tzinfo else fecha
        return min(fecha, ahora)
    except (TypeError, ValueError, OverflowError, OSError):
        return ahora


def guardar_remitentes(session, texto):
    """Desde qué correos envía soportes el usuario. Al agregar uno, la próxima revisión mira lo que ya había enviado."""
    nuevos = leer_direcciones(texto)
    agregados = set(nuevos) - set((contab.config(session, "correo_soportes", "") or "").split())
    contab.set_config(session, "correo_soportes", " ".join(nuevos))
    if agregados:
        contab.set_config(session, "correo_releer", "si")


def _olvidar(session, claves, procesados):
    """De los mensajes del usuario leídos antes de que autorizara su correo, los que no dejaron nada: se leen otra vez."""
    for m in session.query(CorreoProcesado).filter(CorreoProcesado.resultado.like(SIN_ADJUNTOS + "%")
                                                   | CorreoProcesado.resultado.like("NO %PDF sin XML que no es%")).all():
        if m.mensaje_id in claves and "\nOK " not in m.resultado and "Quedó en Adjuntar" not in m.resultado:
            procesados.discard(m.mensaje_id)
            session.delete(m)
    contab.set_config(session, "correo_releer", "")
    session.commit()


def _procesar(session, mid, crudo, res, mios=(), buzon=""):
    """Registra lo que trae un mensaje, en una sola transacción: si algo falla, el mensaje no queda como leído."""
    msg = email.message_from_bytes(crudo)
    asunto = _decodificar(msg.get("Subject"))
    lineas = []
    # Los PDF se leen antes de tocar la base
    adjuntos, sueltos = _adjuntos(msg), _pdf_solos(msg)
    mio = bool(mios) and _es_soporte(msg, mios, buzon)
    if mio:
        sueltos, lineas = _soportes(msg, con_factura=bool(adjuntos))
    pdfs = [(n, c, clasificador.clasificar(n, c)) for n, c in sueltos]
    aviso = bandeja.buscar(session, "correo", bandeja.huella_de(mid), mid)  # de que se debía volver a leer
    ya_registrados = (aviso.ya_registrados or "").splitlines() if aviso is not None else ()
    resultados = []
    for nombre, contenido in adjuntos:
        resultados += importar_archivo(session, nombre, contenido, origen="correo", confirmar=False,
                                       ya_registrados=ya_registrados)
    todos = mio or contab.config(session, "correo_pdf", "no") == "si"
    silencio = []  # lo que va a leer Claude se avisa junto
    for nombre, contenido, c in pdfs:
        if todos or c.tipo in ("pila", "2593"):
            recibidos = bandeja.registrar(session, c, nombre, contenido, "correo")
            resultados += recibidos
            if mio and c.tipo == "otro":
                for r in recibidos:
                    if lectura.encolar(session, r, asunto, _enviado(msg), _comprobado(msg, buzon)):
                        silencio.append(r.linea)
        else:
            lineas.append(f"NO {nombre}: PDF sin XML que no es una planilla PILA ni un 2593; no se guardó.")
    lineas = [r.linea for r in resultados] + lineas
    if aviso is not None:
        aviso.estado = "resuelto"
    vacio = mio and not resultados
    if vacio:
        bandeja.guardar(session, "correo", asunto or "(sin asunto)", None, "error",
                        "Este mensaje que usted envió no traía una captura, una foto ni un PDF que se pueda leer. Si era un "
                        "soporte, envíelo de nuevo como imagen o PDF, o adjúntelo aquí.", clave=mid,
                        huella=bandeja.huella_de(mid), origen="correo")
        lineas = lineas or ["NO Mensaje suyo: no traía una imagen ni un PDF."]
    session.add(CorreoProcesado(mensaje_id=mid, asunto=asunto[:250],
                                resultado="\n".join(lineas) or SIN_ADJUNTOS))
    session.commit()
    res.revisados += 1
    res.importados += sum(r.ok for r in resultados)
    res.pendientes += vacio + sum(bool(r.pendiente and r.motivo != "descartado") for r in resultados)
    res.por_leer += len(silencio)
    if lineas := [x for x in lineas if x not in silencio]:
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
        releer = contab.config(session, "correo_releer", "") == "si"
        imap, c = conectar(session)
    except Exception as e:  # noqa: BLE001
        res.error = f"No se pudo conectar al correo: {explicar_error(e)}"
        return res
    mios, buzon = (c.get("correo_soportes") or "").split(), c.get("correo_usuario") or ""
    try:
        dias = int(c["correo_dias"] or 30)
        from datetime import date, timedelta
        desde = (date.today() - timedelta(days=dias)).strftime("%d-%b-%Y")
        cuenta = {"nuevos": 0, "sin_descargar": False}
        # Primero lo que envió el usuario: a la bandeja de entrada, sin el filtro ni la carpeta de las facturas
        if mios and imap.select("INBOX", readonly=True)[0] == "OK":
            propios = []
            for x in mios:
                estado, datos = imap.uid("search", None, "SINCE", desde, "FROM", f'"{x}"')
                propios += datos[0].split() if estado == "OK" and datos and datos[0] else []
            cabeceras = {u: m for u, m in _cabeceras(imap, sorted(set(propios), key=int), "HEADER").items()
                         if _es_soporte(m, mios, buzon)}
            if releer:
                _olvidar(session, {_clave_mensaje(m.get("Message-ID"), u) for u, m in cabeceras.items()}, procesados)
            _leer_mensajes(session, imap, cabeceras, procesados, limite, res, cuenta, mios, buzon)
        estado, datos = imap.select(c["correo_carpeta"] or "INBOX", readonly=True)
        if estado != "OK":
            res.error = f"La carpeta '{c['correo_carpeta'] or 'INBOX'}' no existe en el buzón."
            return res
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
        _leer_mensajes(session, imap, {u: cabeceras.get(u) for u in ids}, procesados, limite, res, cuenta, mios, buzon)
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


def _leer_mensajes(session, imap, cabeceras, procesados, limite, res, cuenta, mios, buzon):
    """Del más antiguo al más reciente; se procesan hasta `limite` mensajes nuevos por revisión."""
    for uid, cabecera in cabeceras.items():
        mid = _clave_mensaje(cabecera.get("Message-ID") if cabecera is not None else None, uid)
        if mid in procesados:
            continue
        if cuenta["nuevos"] >= limite:
            res.quedan = True
            break
        procesados.add(mid)
        cuenta["nuevos"] += 1
        estado, partes = imap.uid("fetch", uid, "(BODY.PEEK[])")
        if estado != "OK" or not partes or not isinstance(partes[0], tuple):
            # Se deja constancia para que no vuelva a gastar cupo en cada revisión
            session.add(CorreoProcesado(mensaje_id=mid, asunto=f"(mensaje {uid.decode()})",
                                        resultado=bandeja.SIN_DESCARGAR))
            bandeja.avisar_sin_descargar(session)
            session.commit()
            res.pendientes += not cuenta["sin_descargar"]  # un solo aviso en la bandeja para todos
            cuenta["sin_descargar"] = True
            continue
        try:
            _procesar(session, mid, partes[0][1], res, mios, buzon)
        except Exception as e:  # noqa: BLE001 — un mensaje con problemas no detiene la lectura de los demás
            session.rollback()
            _avisar_falla(session, mid, e)
            res.pendientes += 1
