"""Formatos de presentación en español de Colombia."""
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from markupsafe import Markup

MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre"]


def pesos(valor, decimales=False, signo=True):
    if valor is None or valor == "":
        return ""
    valor = Decimal(str(valor))
    if not decimales and valor == valor.to_integral_value():
        texto = f"{abs(valor):,.0f}"
    else:
        texto = f"{abs(valor):,.2f}"
    texto = texto.replace(",", "X").replace(".", ",").replace("X", ".")
    prefijo = "$ " if signo else ""
    # Signo menos tipográfico (U+2212): del mismo ancho que las cifras, no se confunde con un guion
    return f"\u2212{prefijo}{texto}" if valor < 0 else f"{prefijo}{texto}"


def numero(valor):
    return pesos(valor, signo=False)


def fecha(valor):
    if not valor:
        return ""
    if isinstance(valor, str):
        valor = date.fromisoformat(valor)
    return valor.strftime("%d/%m/%Y")


def fecha_larga(valor):
    return f"{valor.day} de {MESES[valor.month - 1]} de {valor.year}" if valor else ""


def entrada(valor):
    """Valor para un campo de formulario, con separador de miles: 1274400.00 -> 1.274.400; 1234.5 -> 1.234,50.
    contab.d() interpreta ambos formatos al guardar."""
    if isinstance(valor, Decimal):
        texto = pesos(valor, decimales=valor != valor.to_integral_value(), signo=False)
        return texto.replace("\u2212", "-")  # en un campo se escribe con el guion del teclado
    return "" if valor is None else valor


def monto(valor, signo=True, salida=False):
    """Cifra de una celda de detalle: el cero sale como '—' atenuado y el negativo entre paréntesis.
    En totales, liquidaciones, talón y KPI se usa |pesos, porque allí un cero es un resultado.
    salida=True: paréntesis sin rojo, para egresos (flujo de efectivo)."""
    if valor is None or valor == "":
        return ""
    v = Decimal(str(valor))
    if v == 0:
        return Markup('<span class="cero">—</span>')
    if v < 0:
        clase = "salida" if salida else "neg"
        return Markup('<span class="%s">(%s)</span>') % (clase, pesos(abs(v), signo=signo))
    return pesos(v, signo=signo)


def mil(valor):
    """Redondeo al múltiplo de 1.000 más cercano (art. 577 E.T.), solo para presentar los formularios DIAN."""
    if valor is None or valor == "":
        return valor
    return (Decimal(str(valor)) / 1000).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * 1000


def plural(n, singular, plural_=None):
    """'1 factura' / '5 facturas'. Si no se da el plural, se agrega 's'."""
    return f"{numero(n)} {singular if n == 1 else (plural_ or singular + 's')}"


def url_con(args, **cambios):
    """Query string con los parámetros actuales y los cambios indicados (None quita el parámetro)."""
    from urllib.parse import urlencode
    pares = [(k, v) for k in args for v in args.getlist(k) if k not in cambios]
    pares += [(k, v) for k, v in cambios.items() if v is not None and v != ""]
    return "?" + urlencode(pares)
