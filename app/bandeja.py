"""Bandeja de Adjuntar: los documentos recibidos que no se pudieron registrar solos, con su motivo y su archivo.

Entran por la pantalla Adjuntar, el correo, la carpeta vigilada o las pantallas de importar. Nada de lo que llega se
descarta sin que lo decida el usuario."""
import hashlib
import io
import re
import zipfile

from sqlalchemy import or_

from . import archivos, contab
from .calendario import MESES
from .db import soltar_bloqueo
from .formato import pesos
from .models import CertificacionParticipacion, CorreoProcesado, DocumentoPendiente, Gasto, PagoImpuesto, PlanillaPila

# Carpeta de adjuntos de cada tipo: las pantallas de PILA y 2593 solo leen de la suya
CARPETAS = {"pila": "pila", "2593": "impuestos", "certificacion": "participacion"}
SIN_DESCARGAR = "No se pudo descargar el mensaje del buzón"  # resultado de CorreoProcesado


def huella_de(contenido) -> str:
    return hashlib.sha1(contenido if isinstance(contenido, bytes) else contenido.encode("utf-8")).hexdigest()


def buscar(session, tipo, huella, clave=""):
    """El documento ya recibido: por su contenido o, si trae CUFE o número, por él (el mismo documento puede llegar en
    archivos distintos)."""
    q = session.query(DocumentoPendiente)
    return q.filter_by(huella=huella).first() or (q.filter_by(tipo=tipo, clave=clave).first() if clave else None)


def guardar(session, tipo, nombre, contenido, motivo, mensaje, *, clave="", huella=None, gasto_id=None,
            origen="manual", mejor=False) -> DocumentoPendiente:
    """Deja el documento en la bandeja (una sola fila por documento). Uno que el usuario ya descartó sigue descartado.
    `mejor`: el archivo de ahora trae más que el guardado (el XML con su PDF)."""
    huella = huella or huella_de(contenido)
    p = buscar(session, tipo, huella, clave)
    if p is None:
        p = DocumentoPendiente(huella=huella, origen=origen, estado="pendiente")
        session.add(p)
    elif p.estado == "resuelto":
        p.estado = "pendiente"
    if not ((p.lectura or p.motivo == "por_leer") and tipo == "otro"):  # el mismo archivo otra vez: se conserva la lectura
        p.motivo, p.mensaje = motivo, mensaje
    p.tipo, p.gasto_id = tipo, gasto_id
    p.clave = clave or p.clave or ""
    if contenido is not None and (mejor or not p.archivo or not archivos.ruta_absoluta(p.archivo).is_file()):
        p.archivo = archivos.guardar(CARPETAS.get(tipo, "pendientes"), nombre, contenido)
        p.nombre = nombre[-250:]
    p.nombre = p.nombre or nombre[-250:]
    session.flush()
    return p


def resolver(session, tipo, clave="", huella=None):
    """El documento quedó registrado: sale de la bandeja. No confirma la transacción: va en la misma del registro."""
    p = buscar(session, tipo, huella, clave)
    if p is not None and p.estado != "resuelto":
        p.estado = "resuelto"
    return p


def leer(p) -> bytes:
    """Contenido del archivo guardado."""
    ruta = archivos.ruta_absoluta(p.archivo) if p.archivo else None
    if ruta is None or not ruta.is_file():
        raise ValueError("El archivo ya no está en la carpeta de adjuntos; vuelva a adjuntarlo.")
    return ruta.read_bytes()


def empacar(leido):
    """(nombre, contenido) para guardar un XML: con su PDF, en un ZIP, para no perder ninguno de los dos."""
    nombre = leido.nombre.replace("\\", "/").rsplit("/", 1)[-1]
    if not nombre.lower().endswith((".xml", ".zip")):
        nombre += ".xml"
    if not leido.pdf:
        return nombre, leido.xml
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(nombre, leido.xml)
        z.writestr(leido.pdf_nombre, leido.pdf)
    return nombre.rsplit(".", 1)[0] + ".zip", buf.getvalue()


def recibir(session, nombre, contenido, origen="manual"):
    """Un archivo cualquiera: se reconoce (sin retener la base mientras se lee) y se registra o queda en la bandeja.
    Devuelve una lista de importacion.Resultado (un ZIP puede traer varios documentos)."""
    from . import clasificador
    soltar_bloqueo(session)
    res = registrar(session, clasificador.clasificar(nombre, contenido), nombre, contenido, origen)
    session.commit()
    return res


def registrar(session, c, nombre, contenido, origen="manual"):
    """Lo que sigue de reconocer el archivo. No confirma la transacción."""
    from pathlib import Path

    from .importacion import Resultado, importar_archivo
    nombre = nombre.replace("\\", "/").rsplit("/", 1)[-1]
    if not contenido:
        return [Resultado(nombre, False, "El archivo está vacío.", motivo="rechazado", tipo=c.tipo)]
    if Path(nombre).suffix.lower() not in archivos.EXTENSIONES_PERMITIDAS:
        return [Resultado(nombre, False, "Este tipo de archivo no se admite y no se guardó. Se reciben XML, ZIP, PDF, CSV, "
                          "Excel (.xlsx) e imágenes.", motivo="rechazado", tipo=c.tipo)]
    if c.tipo == "xml":
        return importar_archivo(session, nombre, contenido, origen="xml" if origen == "manual" else origen, confirmar=False)
    clave = c.leido.numero if c.leido is not None else ""
    huella = huella_de(contenido)
    registrado = _ya_registrado(session, c, clave, huella)
    if registrado:
        resolver(session, c.tipo, clave, huella)
        return [Resultado(nombre, False, registrado[0], registrado[1], motivo="registrado", tipo=c.tipo)]
    motivo, mensaje = _motivo(session, c)
    p = guardar(session, c.tipo, nombre, contenido, motivo, mensaje, clave=clave, huella=huella, origen=origen)
    r = Resultado(nombre, False, mensaje, motivo=motivo, pendiente=p.id, tipo=c.tipo)
    if p.estado == "descartado":
        r.motivo, r.mensaje = "descartado", "Ya lo había recibido y usted lo descartó. Puede reabrirlo."
    return [r]


def gasto_con(session, archivo):
    """El gasto que tiene ese archivo como soporte, principal o adicional."""
    q = session.query(Gasto).filter(or_(Gasto.soporte_archivo == archivo,
                                        Gasto.otros_soportes.contains(archivo, autoescape=True)))
    return next((g for g in q if archivo == g.soporte_archivo or archivo in g.soportes_extra), None)


def devolver(session, rutas):
    """Los documentos de un gasto que se eliminó vuelven a la bandeja, si ningún otro gasto los usa. Devuelve cuántos."""
    n = 0
    for p in session.query(DocumentoPendiente).filter(DocumentoPendiente.tipo == "otro", DocumentoPendiente.estado == "resuelto",
                                                      DocumentoPendiente.archivo.in_([x for x in rutas if x])):
        if gasto_con(session, p.archivo) is None:
            p.estado = "pendiente"
            n += 1
    return n


def _ya_registrado(session, c, clave, huella):
    """(mensaje, enlace) si la planilla, el formulario o la certificación ya están en la contabilidad."""
    if c.tipo == "pila" and clave:
        x = session.query(PlanillaPila).filter_by(numero=clave).first()
        return x and (f"La planilla {clave} ya estaba registrada.", f"/pila/{x.id}")
    if c.tipo == "2593" and clave:
        x = session.query(PagoImpuesto).filter_by(formulario="2593", numero_formulario=clave).first()
        return x and (f"El formulario {clave} ya estaba registrado.", f"/impuestos/simple?anio={x.anio}")
    if c.tipo in ("certificacion", "otro"):  # una escaneada no se reconoce: el usuario dijo qué era
        p = buscar(session, c.tipo, huella)
        if p is None or not p.archivo:
            return None
        x = session.query(CertificacionParticipacion).filter_by(soporte_archivo=p.archivo).first()
        if x is not None:
            return "Esta certificación ya estaba registrada.", f"/participacion/certificacion/{x.id}"
        x = gasto_con(session, p.archivo)
        return x and ("Ya es el soporte de un gasto registrado.", f"/gastos/{x.id}")
    return None


def _motivo(session, c):
    from .impuestos import nombre_bimestre
    x = c.leido
    if c.tipo == "extracto":
        return "elegir_banco", "Elija el banco al que corresponde."
    if c.tipo == "certificacion":
        return "por_confirmar", "Escriba los valores certificados para reconocer el ingreso."
    if c.tipo == "otro":
        return "error", "No se reconoció qué documento es. " + c.error
    if x is None:
        return "error", c.error
    if c.tipo == "pila":
        nomina_mes = f"{MESES[int(x.periodo_pension[5:7]) - 1]} de {x.periodo_pension[:4]}"
        return "por_confirmar", (f"Planilla {x.numero}, de {nomina_mes}, por {pesos(x.total)}. "
                                 "Falta confirmar la fecha de pago y el banco.")
    nit = (contab.config(session, "empresa_nit", "") or "").split("-")[0].replace(".", "").strip()
    if nit and x.nit[:-1] != nit and x.nit != nit:
        return "ajeno", f"El NIT del formulario ({x.nit[:-1]}-{x.nit[-1]}) no es el de la empresa: no se registra."
    return "por_confirmar", (f"Bimestre {x.bimestre} ({nombre_bimestre(x.bimestre)}) de {x.anio}, por {pesos(x.total)}. "
                             "Falta confirmar el pago y el banco.")


def reintentar(session, p, permitir=False, aparte=False):
    """Vuelve a intentar el registro con el archivo guardado. `permitir`: también en un periodo bloqueado. `aparte`:
    es un gasto distinto del que ya está registrado por el mismo valor."""
    from .importacion import Resultado, importar_archivo
    if p.tipo == "correo":
        # Se olvida que el mensaje ya se leyó: la próxima revisión del buzón lo trae de nuevo
        q = session.query(CorreoProcesado)
        leido = q.filter_by(mensaje_id=p.clave).first() if p.clave else None
        if leido is not None:
            p.ya_registrados = registrados_de(leido, p)
        q = q.filter_by(mensaje_id=p.clave) if p.clave else q.filter(CorreoProcesado.resultado.like(SIN_DESCARGAR + "%"))
        q.delete(synchronize_session=False)
        if not p.clave:
            p.estado = "resuelto"
        session.commit()
        return [Resultado(p.nombre, True, "Se volverá a leer en la próxima revisión del buzón (o ya mismo, en "
                          "Configuración → Revisar correo ahora).", tipo="correo")]
    contenido = leer(p)
    if p.tipo != "xml":
        return recibir(session, p.nombre, contenido, p.origen)
    res = importar_archivo(session, p.nombre, contenido, origen="xml" if p.origen == "manual" else p.origen,
                           permitir=permitir, aparte=aparte, confirmar=False)
    session.commit()
    return res


def documento_xml(p):
    """Lo que trae un XML de la bandeja (dian_xml.ArchivoLeido), o None si el archivo no se puede leer."""
    from .dian_xml import leer_archivo
    try:
        leidos = [x for x in leer_archivo(p.nombre, leer(p)) if x.documento is not None]
    except (ValueError, OSError):
        return None
    return next((x for x in leidos if not p.clave or x.documento.cufe == p.clave), None)


def comparacion(session, p):
    """La factura recibida y los gastos que parecen ser el mismo, del más cercano en fecha al más lejano."""
    from .importacion import buscar_posible
    leido = documento_xml(p)
    if leido is None:
        return None
    doc = leido.documento
    gastos = buscar_posible(session, doc)
    tope = contab.periodo_bloqueado_hasta(session)
    return {"doc": doc, "gastos": gastos, "tope": tope,
            "bloqueado": bool(tope) and min([doc.fecha, *(g.fecha for g in gastos)]) <= tope}


def archivos_de(session, ids, tipo):
    """Archivos de la bandeja que se van a confirmar en la pantalla de su tipo. Suelta la base: lo que sigue es leer
    los PDF."""
    filas = [session.get(DocumentoPendiente, i) for i in ids]
    res = [p.archivo for p in filas if p is not None and p.tipo == tipo and p.archivo]
    soltar_bloqueo(session)
    return res


# ------------------------------------------------------------------ correo

def avisar_sin_descargar(session):
    """Una sola fila para todos los mensajes que el buzón no dejó descargar."""
    n = session.query(CorreoProcesado).filter(CorreoProcesado.resultado.like(SIN_DESCARGAR + "%")).count()
    p = guardar(session, "correo", "Mensajes sin descargar", None, "error",
            (f"{n} mensajes del buzón no se pudieron descargar" if n != 1 else "Un mensaje del buzón no se pudo descargar")
            + ": puede que trajera una factura. Vuelva a leerlo o adjunte aquí el archivo.",
            huella=huella_de("correo-sin-descargar"), origen="correo")
    p.estado = "pendiente"  # aunque se hubiera descartado: hay un mensaje nuevo que el usuario no ha visto


def registrados_de(mensaje, aviso=None):
    """Nombres de los documentos que sí se registraron al leer un mensaje, uno por renglón, o None."""
    nombres = re.findall(r"^OK (.+?): ", mensaje.resultado or "", re.M)
    return "\n".join(dict.fromkeys([*((aviso and aviso.ya_registrados) or "").splitlines(), *nombres])) or None


def releer_correos_bloqueados(session):
    """Bases anteriores a la 1.8: el correo quedaba como leído aunque su factura no se registrara porque el periodo
    estaba bloqueado o el año cerrado. Se vuelve a leer del buzón y, mientras tanto, cada uno queda avisado en la bandeja
    por si el mensaje ya es muy antiguo. No registra nada por sí mismo."""
    n = 0
    dias = contab.config(session, "correo_dias", "30")
    for m in session.query(CorreoProcesado).filter(CorreoProcesado.resultado.like("%NO %Error al registrar: El %")).all():
        if "está bloqueado porque ya se declaró" not in m.resultado and "ya está cerrado" not in m.resultado:
            continue
        p = guardar(session, "correo", m.asunto or "(sin asunto)", None, "error",
                    f"Este correo, leído el {m.fecha:%d/%m/%Y}, trajo un documento que no se registró porque su periodo estaba "
                    f"bloqueado. El programa volverá a leerlo si es de los últimos {dias} días; si no, descárguelo de su "
                    "correo y adjúntelo aquí.", clave=m.mensaje_id, huella=huella_de(m.mensaje_id), origen="correo")
        p.ya_registrados = registrados_de(m)
        session.delete(m)
        n += 1
    session.flush()
    return n
