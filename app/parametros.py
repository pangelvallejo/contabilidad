"""Valores que cambian cada año: UVT, salario mínimo, subsidio de transporte, y tablas y límite del SIMPLE.

Cada valor sale, en este orden, de lo que confirmó el usuario (Configuración: uvt_2027, smmlv_2027…), de lo que trae el
programa (config.py) o, si el año no tiene valor propio, del de otro año: entonces es PROVISIONAL y las pantallas lo
dicen. Los valores anunciados sin norma publicada (config.PROPUESTOS) solo los muestra la pantalla «Preparar <año>»."""
from decimal import Decimal

from . import config as cfg
from . import contab

TABLAS = {"uvt": cfg.UVT, "smmlv": cfg.SMMLV, "auxilio_transporte": cfg.AUXILIO_TRANSPORTE}
NOMBRES = {"uvt": "UVT", "smmlv": "Salario mínimo mensual", "auxilio_transporte": "Subsidio de transporte"}
FUENTES = {("uvt", 2024): "Resolución DIAN 000187 de 2023", ("uvt", 2025): "Resolución DIAN 000193 de 2024",
           ("uvt", 2026): "Resolución DIAN 000238 de 2025", ("smmlv", 2026): "Decreto 1469 de 2025",
           ("auxilio_transporte", 2026): "Decreto 1470 de 2025", ("uvt", 2027): "Resolución DIAN 000045 de 2026",
           ("smmlv", 2027): "Decreto 1985 de 2026", ("auxilio_transporte", 2027): "Decreto 1986 de 2026"}


def valor(session, clave, anio):
    """(valor, estado, año de donde sale). Estado: 'confirmado' por el usuario, 'programa' o 'provisional'."""
    tabla, guardados = TABLAS[clave], {}
    if session is not None:
        from .models import Config
        for c, v in (session.query(Config.clave, Config.valor)
                     .filter(Config.clave.like(f"{clave}!_%", escape="!"))):
            sufijo = c[len(clave) + 1:]
            if sufijo.isdigit() and v and contab.d(v) > 0:  # un cero de una versión anterior no sirve para liquidar
                guardados[int(sufijo)] = contab.d(v)
    if anio in guardados:
        return guardados[anio], "confirmado", anio
    conservado = _conservado(session, clave, anio)
    if conservado:
        return Decimal(tabla[conservado]), "provisional", conservado
    if anio in tabla:
        return Decimal(tabla[anio]), "programa", anio
    conocidos = set(tabla) | set(guardados)
    origen = max((a for a in conocidos if a <= anio), default=min(conocidos))
    return guardados.get(origen) or Decimal(tabla[origen]), "provisional", origen


def _conservado(session, clave, anio):
    """Año cuyo valor se sigue usando porque ya se usaba antes de actualizar (ver conservar_uvt_anteriores)."""
    texto = contab.config(session, f"{clave}_{anio}_provisional") if session is not None else None
    return int(texto) if texto else None


def pendientes(session, anio):
    """Claves cuyo valor de ese año no está confirmado y se toma de otro."""
    return [clave for clave in TABLAS if valor(session, clave, anio)[1] == "provisional"]


def distintos_de_la_norma(session, anio):
    """Claves en que el usuario guardó para ese año un valor que no es el de la norma que trae el programa."""
    return [clave for clave, tabla in TABLAS.items() if anio in tabla
            and valor(session, clave, anio)[1:] == ("confirmado", anio) and valor(session, clave, anio)[0] != tabla[anio]]


def normas_de_nomina(session, anio):
    """«Decreto 1985 de 2026 y Decreto 1986 de 2026» si el salario mínimo y el subsidio en uso son los de la norma."""
    claves = ("smmlv", "auxilio_transporte")
    if set(claves) & {*distintos_de_la_norma(session, anio), *pendientes(session, anio)}:
        return None
    fuentes = [FUENTES.get((c, anio)) for c in claves]
    return " y ".join(fuentes) if all(fuentes) else None


def uvt_provisional(session, anio):
    """Año de la UVT que se está usando si la de `anio` no está confirmada; None si lo está."""
    _, estado, origen = valor(session, "uvt", anio)
    return origen if estado == "provisional" else None


def propuesto(clave, anio):
    """(valor, fuente) para ofrecer en la pantalla del año, o None."""
    if anio in TABLAS[clave]:
        return Decimal(TABLAS[clave][anio]), FUENTES.get((clave, anio), "Valor que trae el programa")
    par = cfg.PROPUESTOS.get(anio, {}).get(clave)
    return (Decimal(par[0]), par[1]) if par else None


def confirmar(session, clave, anio, nuevo):
    if nuevo <= 0:
        raise ValueError(f"{NOMBRES[clave]}: escriba un valor mayor que cero.")
    contab.set_config(session, f"{clave}_{anio}", str(nuevo))
    if _conservado(session, clave, anio):
        contab.set_config(session, f"{clave}_{anio}_provisional", "")


def quitar(session, clave, anio):
    """El año vuelve al valor del programa o, si no lo trae, a provisional. Nunca queda en cero."""
    contab.set_config(session, f"{clave}_{anio}", "")


def conservar_uvt_anteriores(session):
    """Hasta la 1.7.1 el programa solo traía la UVT de 2026 y con ella liquidaba también los años anteriores. En los que
    ya tienen contabilidad se sigue usando esa, señalada como provisional, hasta que el usuario acepte la del año: así
    actualizar el programa no cambia cifras ya calculadas. Devuelve los años que quedaron así."""
    from sqlalchemy import func

    from .models import Asiento
    anios = [int(a) for (a,) in session.query(func.strftime("%Y", Asiento.fecha)).distinct() if a and int(a) < 2026]
    anios = sorted(a for a in anios if not contab.config(session, f"uvt_{a}"))
    for a in anios:
        contab.set_config(session, f"uvt_{a}_provisional", "2026")
    return anios


# ------------------------------------------------------------------ reglas por año de inicio de vigencia

def _vigente(tabla, anio):
    return tabla[max((a for a in tabla if a <= anio), default=min(tabla))]


def simple_tabla_anual(anio):
    return _vigente(cfg.SIMPLE_TABLA_ANUAL, anio)


def simple_tabla_bimestral(anio):
    return _vigente(cfg.SIMPLE_TABLA_BIMESTRAL, anio)


def simple_limite(anio):
    return _vigente(cfg.SIMPLE_LIMITE, anio)


def simple_norma(anio):
    return _vigente(cfg.SIMPLE_NORMA, anio)


def retencion_salarios_desde(anio):
    """UVT mensuales desde las que hay retención en la fuente por salarios."""
    return _vigente(cfg.RETENCION_SALARIOS_DESDE, anio)
