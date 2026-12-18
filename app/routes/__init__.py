"""Utilidades comunes de las vistas."""
import re
from datetime import date

from flask import Response, request

from ..contab import d, redondear


def fecha_arg(nombre, defecto=None):
    valor = request.args.get(nombre) or request.form.get(nombre)
    if not valor:
        return defecto
    try:
        f = date.fromisoformat(valor)
    except ValueError:
        return defecto
    return f if 2000 <= f.year <= 2100 else defecto


def periodo(hasta_hoy=False):
    """Rango desde/hasta de la consulta; por defecto el año en curso completo.
    hasta_hoy=True (estados financieros): por defecto corta hoy, igual que el balance, para que la utilidad del
    estado de resultados coincida con el resultado del ejercicio del balance de la pestaña vecina."""
    hoy = date.today()
    desde = fecha_arg("desde", date(hoy.year, 1, 1))
    hasta = fecha_arg("hasta", min(hoy, date(hoy.year, 12, 31)) if hasta_hoy else date(hoy.year, 12, 31))
    return desde, hasta


def anio_arg():
    try:
        anio = int(request.args.get("anio") or date.today().year)
    except ValueError:
        return date.today().year
    return anio if 2000 <= anio <= 2100 else date.today().year


def dinero(nombre):
    texto = (request.form.get(nombre) or "0").strip()
    try:
        return d(redondear(d(texto)))  # lo que se guarda son pesos con dos decimales: el tope se aplica ya redondeado
    except Exception as e:  # noqa: BLE001 — Decimal lanza InvalidOperation; d() ValueError (NaN, tope)
        if "demasiado grande" in str(e):
            raise ValueError(str(e)) from e
        raise ValueError(f"El valor '{texto}' no es un número válido (use 1.234.567,89).") from e


def entero_requerido(nombre, mensaje):
    """Entero obligatorio del formulario; si falta o no es numérico, un mensaje entendible en vez del error técnico."""
    valor = request.form.get(nombre, "").strip()
    if not valor.lstrip("-").isdecimal():
        raise ValueError(mensaje)
    return int(valor)


def explicar(e: Exception) -> str:
    """Texto para el usuario de un error inesperado: traduce los de la base de datos y recorta lo técnico."""
    texto = str(e)
    if "FOREIGN KEY" in texto:
        return "Hace referencia a un registro que ya no existe (cliente, categoría, cuenta o banco)."
    if "UNIQUE" in texto:
        m = re.search(r"UNIQUE constraint failed: \w+\.(\w+)", texto)
        campo = m.group(1) if m else ""
        return f"Ya existe un registro con ese mismo dato{f' ({campo})' if campo else ''}."
    if "sqlite3." in texto or "[SQL:" in texto:
        return "La base de datos rechazó la operación: " + texto.split("[SQL:")[0].split(")", 1)[-1].strip()[:200]
    return texto


def check(nombre):
    return request.form.get(nombre) in ("1", "on", "true", "si")


def descargar(contenido: bytes, nombre: str, tipo: str):
    # El nombre puede venir de datos del usuario (el nombre de un banco): sin comillas, barras ni caracteres que
    # Windows o el encabezado HTTP no admiten.
    import unicodedata
    from urllib.parse import quote
    nombre = re.sub(r'[\x00-\x1f\x7f-\x9f"\\/:*?<>|\[\]]', "-", nombre)
    # El servidor escribe los encabezados en latin-1: lo que no quepa (—, comillas tipográficas, emoji) se aproxima
    # o se reemplaza en `filename`, y el nombre completo va en `filename*` (RFC 5987), que leen los navegadores.
    respaldo = "".join(c if ord(c) < 256 else
                       (unicodedata.normalize("NFKD", c).encode("latin-1", "ignore").decode("latin-1") or "-")
                       for c in nombre)
    respaldo = re.sub(r'[\x00-\x1f\x7f-\x9f"\\]', "-", respaldo)
    return Response(contenido, mimetype=tipo,
                    headers={"Content-Disposition": f"attachment; filename=\"{respaldo}\"; "
                                                    f"filename*=UTF-8''{quote(nombre, safe='')}"})


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def destino_seguro(valor, defecto):
    """Solo permite redirigir a rutas internas de la aplicación."""
    return valor if valor and valor.startswith("/") and not valor.startswith("//") else defecto


POR_PAGINA = 100


def paginar(consulta, por_pagina=POR_PAGINA):
    """Devuelve (elementos, pagina, total_paginas) según ?pagina=."""
    try:
        pagina = max(1, int(request.args.get("pagina") or 1))
    except ValueError:
        pagina = 1
    total = consulta.order_by(None).count()
    paginas = max(1, -(-total // por_pagina))
    pagina = min(pagina, paginas)
    return consulta.offset((pagina - 1) * por_pagina).limit(por_pagina).all(), pagina, paginas


def paginar_lista(elementos, por_pagina=POR_PAGINA):
    """Como `paginar`, pero sobre una lista ya calculada (cuando los totales necesitan todos los elementos)."""
    try:
        pagina = max(1, int(request.args.get("pagina") or 1))
    except ValueError:
        pagina = 1
    paginas = max(1, -(-len(elementos) // por_pagina))
    pagina = min(pagina, paginas)
    return elementos[(pagina - 1) * por_pagina: pagina * por_pagina], pagina, paginas
