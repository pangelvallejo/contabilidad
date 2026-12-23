"""Reconoce qué documento es un archivo (factura electrónica, PILA, 2593, certificación, extracto) para llevarlo a su
sitio. Solo lee: nunca escribe en la base."""
from dataclasses import dataclass

from . import bancos, pila, recibos_dian
from .importacion import normalizar

NOMBRES = {"xml": "Factura electrónica", "pila": "Planilla PILA", "2593": "Formulario 2593",
           "certificacion": "Certificación de cuentas en participación", "extracto": "Extracto bancario",
           "correo": "Mensaje del correo", "otro": "Sin reconocer"}


@dataclass
class Clasificacion:
    tipo: str
    leido: object = None  # PilaLeida o Recibo2593 cuando el PDF se pudo leer
    error: str = ""       # por qué no se pudo leer, aunque se sepa qué es


def clasificar(nombre: str, contenido: bytes) -> Clasificacion:
    nombre = nombre.lower()
    if nombre.endswith((".xml", ".zip")):
        return Clasificacion("xml")
    if nombre.endswith(".pdf"):
        return _pdf(contenido)
    if nombre.endswith((".csv", ".xlsx", ".txt")):
        try:
            _, mapa = bancos.detectar_columnas(bancos.leer_tabla(nombre, contenido))
        except bancos.TablaDemasiadoGrande as e:
            return Clasificacion("otro", error=str(e))
        except Exception:  # noqa: BLE001 — archivo dañado o con otra estructura
            mapa = {}
        return Clasificacion("extracto") if mapa else Clasificacion(
            "otro", error="No parece un extracto: no tiene columnas de fecha y valor, o de débito y crédito.")
    return Clasificacion("otro")


def _pdf(contenido):
    try:
        paginas = recibos_dian.leer_pdf(contenido)  # una sola lectura, con tiempo máximo, para todos los intentos
    except ValueError as e:
        return Clasificacion("otro", error=str(e))
    textos = [t for t, _ in paginas]
    todo = normalizar(" ".join(textos))
    try:
        return Clasificacion("pila", pila.leer_pila(contenido, paginas))
    except ValueError as e:
        if "planilla integrada" in todo and "aportes" in todo:
            return Clasificacion("pila", error=str(e))
    try:
        return Clasificacion("2593", recibos_dian.leer_2593(contenido, textos))
    except ValueError as e:
        if "2593" in todo and "anticipo simple" in todo:
            return Clasificacion("2593", error=str(e))
    if "cuentas en participacion" in todo and "certific" in todo:
        return Clasificacion("certificacion")
    if "firma deudor solidario o subsidiario" in todo or "recibo oficial de pago" in todo:
        return Clasificacion("otro", error="Parece el recibo de pago (formulario 490), que no trae los ingresos ni el detalle "
                                           "del anticipo. Adjunte el Formulario 2593 del mismo bimestre.")
    if not todo.strip():
        return Clasificacion("otro", error="El PDF no trae texto: parece una imagen escaneada.")
    return Clasificacion("otro")
