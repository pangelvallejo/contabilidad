"""Carpeta vigilada: los XML/ZIP que se dejen allí se importan solos; los PDF, CSV y Excel quedan en la bandeja de
Adjuntar para que el usuario los confirme.

Los archivos procesados se mueven a `importados/` y los que fallan a `errores/` (con un .txt que explica).
"""
import shutil
from pathlib import Path

from . import archivos as adjuntos, bandeja, contab, importacion
from .db import soltar_bloqueo
from .dian_xml import ArchivoLeido, _base_documento, leer_xml
from .models import Gasto


RECIBIDOS = ("registrado", "posible_duplicado", "por_confirmar", "elegir_banco")


def carpeta(session) -> Path | None:
    ruta = contab.config(session, "carpeta_vigilada")
    return Path(ruta) if ruta else None


def _libre(destino, f) -> Path:
    """Ruta en `destino` para mover el archivo sin pisar otro del mismo nombre."""
    final, n = destino / f.name, 1
    while final.exists():
        final = destino / f"{f.stem}_{n}{f.suffix}"
        n += 1
    return final


def _soporte_de_importado(session, pdf, contenido, ok_dir):
    """El PDF suelto de una factura cuyo XML ya se había importado (las versiones anteriores lo dejaban en la carpeta) es su
    soporte, no otro documento. Lo guarda si hace falta y devuelve el aviso, o None si no es de ninguna."""
    base = _base_documento(pdf.name)
    if not base or not ok_dir.is_dir():
        return None
    xml = next((x for x in ok_dir.iterdir() if x.suffix.lower() == ".xml" and _base_documento(x.name) == base), None)
    try:
        crudo = xml.read_bytes() if xml else b""
        doc = leer_xml(crudo) if crudo else None
    except Exception:  # noqa: BLE001 — un XML que no se puede leer no dice de quién es el PDF
        doc = None
    if doc is None:
        return None
    previo = importacion._existe(session, doc, "venta") or importacion._existe(session, doc, "gasto")
    if isinstance(previo, Gasto):
        if not previo.soporte_archivo:
            previo.soporte_archivo = adjuntos.guardar("gastos", pdf.name, contenido)
    elif previo is not None:
        if not previo.pdf_archivo:
            previo.pdf_archivo = adjuntos.guardar("ventas", pdf.name, contenido)
    else:
        p = bandeja.buscar(session, "xml", bandeja.huella_de(crudo), doc.cufe or "")
        if p is not None and p.estado == "pendiente":  # la factura espera en la bandeja: se le agrega su PDF
            bandeja.guardar(session, "xml", *bandeja.empacar(ArchivoLeido(xml.name, doc, crudo, contenido, pdf.name)), p.motivo,
                            p.mensaje, clave=p.clave, huella=p.huella, gasto_id=p.gasto_id, mejor=True)
    session.commit()
    return f"Es el soporte de {doc.numero}, que ya se había importado."


def revisar(session):
    """Importa los archivos nuevos de la carpeta. Devuelve lista de (archivo, ok, mensaje)."""
    base = carpeta(session)
    soltar_bloqueo(session)  # la carpeta puede estar en OneDrive o en la red: sin retener la base al recorrerla
    resultados = []
    try:
        if base is None or not base.is_dir():
            return resultados
    except (OSError, ValueError):  # ruta inválida configurada
        return resultados
    ok_dir, err_dir = base / "importados", base / "errores"
    archivos = [f for f in sorted(base.iterdir()) if f.is_file() and not f.name.startswith("~")
                and f.suffix.lower() in (".xml", ".zip", ".pdf", ".csv", ".xlsx")]
    # El PDF que acompaña a un XML con el mismo nombre es su soporte, no otro documento
    xmls = {_base_documento(f.name): f for f in archivos if f.suffix.lower() == ".xml"}
    soportes = {xmls[b]: f for f in archivos if f.suffix.lower() == ".pdf" and (b := _base_documento(f.name)) and b in xmls}
    for f in archivos:
        if f in soportes.values():
            continue
        nombre, pdf = f.name, soportes.get(f)
        try:
            contenido = f.read_bytes()
            if pdf is not None:
                nombre, contenido = bandeja.empacar(ArchivoLeido(f.name, None, contenido, pdf.read_bytes(), pdf.name))
        except OSError:
            continue  # todavía se está copiando
        if not contenido:
            continue  # vacío: una descarga sin terminar; se revisa otra vez en la próxima vuelta
        soporte = _soporte_de_importado(session, f, contenido, ok_dir) if f.suffix.lower() == ".pdf" else None
        if soporte:
            try:
                shutil.move(str(f), str(_libre(ok_dir, f)))
            except OSError:
                pass
            resultados.append((f.name, True, soporte))
            continue
        res = bandeja.recibir(session, nombre, contenido, "carpeta")
        # Lo que quedó en la bandeja no es un error, salvo una factura que no se pudo registrar
        exito = any(r.ok or r.motivo in RECIBIDOS or r.tipo != "xml" and r.pendiente for r in res)
        destino = ok_dir if exito else err_dir
        try:
            destino.mkdir(exist_ok=True)
        except OSError:
            continue
        try:
            if pdf is not None:
                shutil.move(str(pdf), str(_libre(destino, pdf)))
            final = _libre(destino, f)
            shutil.move(str(f), str(final))
            if not exito or any(not r.ok and r.motivo not in RECIBIDOS for r in res):
                # También cuando un ZIP trae documentos válidos y otros fallidos: el .txt dice cuáles.
                final.with_suffix(final.suffix + ".txt").write_text(
                    "\n".join(r.linea for r in res), encoding="utf-8")
        except OSError:
            pass
        for r in res:
            resultados.append((f.name, r.ok or r.motivo in RECIBIDOS, r.linea.split(": ", 1)[-1]))
    return resultados
