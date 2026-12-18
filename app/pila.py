"""Lectura de la Planilla Integrada de Liquidación de Aportes (PILA) en PDF y reparto contable de sus aportes.

El reporte que descargan los operadores de información (probado con el de Compensar) trae, en la primera página, el
encabezado (periodos, número, fecha de pago, total) y los totales por administradora de cada subsistema (salud,
pensión, riesgos laborales, cajas, parafiscales); en las siguientes, el detalle por cotizante. El texto del PDF sale
celda por celda, así que se recorre como una secuencia de valores. Antes de registrar nada se verifica que la suma de
las administradoras sea igual al total a pagar de la planilla.

Reparto (empleado dependiente):
- Pensión: 16 % del IBC; 12 % a cargo del empleador y 4 % del trabajador (Ley 100 de 1993, art. 20). El fondo de
  solidaridad pensional y los aportes voluntarios del afiliado son del trabajador.
- Salud: 12,5 %; 8,5 % del empleador y 4 % del trabajador. Si el aportante está exonerado (art. 114-1 E.T.) solo se
  paga el 4 % del trabajador.
- Riesgos laborales, caja de compensación, SENA, ICBF, ESAP y MEN: a cargo del empleador.
- Intereses de mora: gasto financiero del aportante.
"""
import io
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

CERO = Decimal("0")

SECCIONES = {
    "TOTALES SALUD": "salud",
    "TOTALES PENSIÓN": "pension",
    "TOTALES PENSION": "pension",
    "TOTALES RIESGOS LABORALES": "arl",
    "TOTALES CAJAS": "ccf",
    "TOTALES PARAFISCALES": "parafiscales",
}
NOMBRES_SUBSISTEMA = {"salud": "Salud", "pension": "Pensión", "arl": "Riesgos laborales", "ccf": "Caja de compensación",
                      "sena": "SENA", "icbf": "ICBF", "esap": "ESAP", "men": "MEN"}
RE_NIT = re.compile(r"^\d{6,10}-\d$")
RE_NUM = re.compile(r"^\d{1,3}(\.\d{3})*$|^\d+$")
RE_PERIODO = re.compile(r"^(20\d\d)-(0[1-9]|1[0-2])$")
RE_FECHA = re.compile(r"^(\d{2})/(\d{2})/(\d{4})$")
RE_DOC = re.compile(r"^(CC|CE|TI|PA|PE|PT|SC|CD|RC)(\s+\d+)?$")


@dataclass
class LineaLeida:
    subsistema: str          # salud | pension | arl | ccf | sena | icbf | esap | men
    codigo: str              # código de la administradora (EPS010, 230201, 14-11, CCF22, SENA…)
    nombre: str
    nit: str | None          # con DV, como viene en la planilla (los parafiscales no traen NIT)
    cotizacion: Decimal      # cotización obligatoria
    total: Decimal           # lo que se paga a la administradora (incluye mora)
    mora: Decimal = CERO
    solidaridad: Decimal = CERO       # fondo de solidaridad y subsistencia (pensión)
    voluntario_afiliado: Decimal = CERO
    voluntario_aportante: Decimal = CERO
    afiliados: int = 0
    empleador: Decimal = CERO         # parte del aporte (sin mora) a cargo del empleador
    trabajador: Decimal = CERO        # parte descontada al trabajador


@dataclass
class CotizanteLeido:
    documento: str
    nombre: str
    ibc: Decimal
    dias: int
    pension: Decimal = CERO
    salud: Decimal = CERO
    arl: Decimal = CERO
    ccf: Decimal = CERO
    parafiscales: Decimal = CERO


@dataclass
class PilaLeida:
    numero: str
    periodo_salud: str       # AAAA-MM
    periodo_pension: str     # AAAA-MM (para dependientes, el mes anterior)
    fecha_pago: date | None
    total: Decimal
    total_nomina: Decimal
    empleados: int
    nit_aportante: str | None
    exonerado: bool
    lineas: list = field(default_factory=list)
    cotizantes: list = field(default_factory=list)
    advertencias: list = field(default_factory=list)

    @property
    def mora(self):
        return sum((l.mora for l in self.lineas), CERO)

    @property
    def empleador(self):
        return sum((l.empleador for l in self.lineas), CERO)

    @property
    def trabajador(self):
        return sum((l.trabajador for l in self.lineas), CERO)

    @property
    def pension_empleador(self):
        """Aportes a pensión a cargo del empleador: descuento del anticipo SIMPLE (casilla 45 del 2593)."""
        return sum((l.empleador for l in self.lineas if l.subsistema == "pension"), CERO)

    def por_subsistema(self):
        res = {}
        for l in self.lineas:
            r = res.setdefault(l.subsistema, {"total": CERO, "empleador": CERO, "trabajador": CERO, "mora": CERO})
            r["total"] += l.total
            r["empleador"] += l.empleador
            r["trabajador"] += l.trabajador
            r["mora"] += l.mora
        return res


def _num(t: str) -> Decimal:
    return Decimal(t.replace("$", "").replace(".", "").replace(",", "").strip() or "0")


def _pesos(t: str) -> Decimal:
    """'$1.290.200' o '$2,918,175' (el total de nómina viene con comas) → Decimal."""
    t = t.replace("$", "").strip()
    return Decimal(re.sub(r"[.,](?=\d{3}(\D|$))", "", t).replace(",", ".") or "0")


def tokens_pdf(contenido: bytes) -> list[list[str]]:
    from .recibos_dian import texto_pdf
    return [[re.sub(r"\s+", " ", x).strip() for x in pagina.split("\n") if x.strip()] for pagina in texto_pdf(contenido)]


def _redondear(v: Decimal) -> Decimal:
    return v.quantize(Decimal("1"))


def repartir(lineas, total_nomina: Decimal) -> bool:
    """Asigna a cada línea la parte del empleador y la del trabajador. Devuelve si el aportante está exonerado de
    la salud del empleador (se deduce de la tasa: con exoneración la salud es el 4 % del IBC; sin ella, 12,5 %)."""
    salud = sum((l.cotizacion for l in lineas if l.subsistema == "salud"), CERO)
    exonerado = total_nomina > 0 and salud / total_nomina < Decimal("0.06")
    for l in lineas:
        neto = l.total - l.mora
        if l.subsistema == "pension":
            trabajador = _redondear(l.cotizacion * Decimal(4) / Decimal(16)) + l.solidaridad + l.voluntario_afiliado
        elif l.subsistema == "salud":
            trabajador = l.cotizacion if exonerado else _redondear(l.cotizacion * Decimal(4) / Decimal("12.5"))
        else:
            trabajador = CERO
        l.trabajador = min(max(trabajador, CERO), max(neto, CERO))
        l.empleador = neto - l.trabajador
    return exonerado


def leer_pila(contenido: bytes) -> PilaLeida:
    """Interpreta el PDF de la PILA. Lanza ValueError con un mensaje entendible si no se puede leer o no cuadra."""
    paginas = tokens_pdf(contenido)
    todos = [t for p in paginas for t in p]
    texto = " ".join(todos).upper()
    if "PLANILLA INTEGRADA" not in texto or "TOTALES" not in texto:
        raise ValueError("No parece una planilla PILA (Planilla Integrada de Liquidación de Aportes).")
    try:
        cab = _encabezado(todos)
    except (ValueError, IndexError) as e:
        raise ValueError(f"No se pudo leer el encabezado de la planilla ({e}).") from e
    # Totales por administradora: en las páginas anteriores al detalle por cotizante (normalmente solo la primera)
    resumen = [x for pag in paginas if not any(y.upper().startswith("DETALLE POR COTIZANTE") for y in pag) for x in pag]
    lineas = _lineas(resumen)
    if not lineas:
        raise ValueError("No se encontraron los totales por administradora de la planilla.")
    suma = sum((l.total for l in lineas), CERO)
    if suma != cab["total"]:
        raise ValueError(f"Los totales por administradora ({suma:,.0f}) no cuadran con el total a pagar de la planilla "
                         f"({cab['total']:,.0f}); regístrela a mano.".replace(",", "."))
    exonerado = repartir(lineas, cab["total_nomina"])
    p = PilaLeida(lineas=lineas, exonerado=exonerado, **cab)
    try:
        p.cotizantes = _cotizantes([pag for pag in paginas
                                    if any(y.upper().startswith("DETALLE POR COTIZANTE") for y in pag)], lineas)
    except (ValueError, IndexError):
        p.cotizantes = []
    if not p.cotizantes:
        p.advertencias.append("No se pudo leer el detalle por cotizante; los totales sí cuadran.")
    if p.fecha_pago is None:
        p.advertencias.append("La planilla no trae la fecha de pago; indíquela.")
    return p


def _encabezado(t: list[str]) -> dict:
    sup = [x.upper() for x in t]
    i = next(k for k, x in enumerate(sup) if x.startswith("PERIODO PENSI"))
    ventana = t[i + 1:i + 14]
    periodos = [x for x in ventana if RE_PERIODO.match(x)]
    if len(periodos) < 2:
        raise ValueError("periodos")
    numero = next(x for x in ventana if re.fullmatch(r"\d{6,12}", x))
    fecha = None
    for x in ventana:
        m = RE_FECHA.match(x)
        if m:
            fecha = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            break
    total = next(_pesos(x) for x in ventana if x.startswith("$"))
    j = next((k for k, x in enumerate(sup) if x.startswith("TOTAL NÓMINA") or x.startswith("TOTAL NOMINA")), None)
    total_nomina = next((_pesos(x) for x in t[j + 1:j + 4] if x.startswith("$")), CERO) if j is not None else CERO
    k = next((k for k, x in enumerate(sup) if x == "EMPLEADOS"), None)
    empleados = int(t[k + 1]) if k is not None and k + 1 < len(t) and t[k + 1].isdigit() else 0
    n = next((k for k, x in enumerate(sup) if x in ("NI", "NIT")), None)
    nit = t[n + 1] if n is not None and n + 1 < len(t) and RE_NIT.match(t[n + 1]) else None
    return {"numero": numero, "periodo_salud": periodos[0], "periodo_pension": periodos[1], "fecha_pago": fecha,
            "total": total, "total_nomina": total_nomina, "empleados": empleados, "nit_aportante": nit}


def _lineas(t: list[str]) -> list[LineaLeida]:
    res, seccion, i = [], None, 0
    while i < len(t):
        x = t[i].upper()
        if x in SECCIONES:
            seccion = SECCIONES[x]
        elif x.startswith("TOTALES"):
            seccion = None if x != "TOTALES PARAFISCALES" else "parafiscales"
        elif seccion == "parafiscales" and x in ("SENA", "ICBF", "ESAP", "MEN"):
            nums = []
            j = i + 1
            while j < len(t) and RE_NUM.match(t[j]) and len(nums) < 5:
                nums.append(_num(t[j]))
                j += 1
            if len(nums) >= 4 and (nums[0] or nums[-2]):
                res.append(LineaLeida(x.lower(), x, x, None, cotizacion=nums[0], mora=nums[2], total=nums[3],
                                      afiliados=int(nums[4]) if len(nums) > 4 else 0))
            i = j
            continue
        elif seccion and seccion != "parafiscales" and i + 2 < len(t) and RE_NIT.match(t[i + 2]):
            nums = []
            j = i + 3
            # la fila termina donde empieza la siguiente administradora (código, nombre, NIT): los códigos de las AFP
            # también son números
            while j < len(t) and RE_NUM.match(t[j]) and not (j + 2 < len(t) and RE_NIT.match(t[j + 2])):
                nums.append(_num(t[j]))
                j += 1
            if len(nums) >= 3:
                res.append(_linea(seccion, t[i], t[i + 1], t[i + 2], nums))
            i = j
            continue
        i += 1
    return res


def _linea(seccion, codigo, nombre, nit, n) -> LineaLeida:
    l = LineaLeida(seccion, codigo, nombre, nit, cotizacion=n[0], total=n[-2], afiliados=int(n[-1]))
    if seccion == "salud" and len(n) == 9:      # cot, UPC, incapacidades, licencias, días mora, mora, mora UPC, total
        l.mora = n[5] + n[6]
    elif seccion == "pension" and len(n) == 10:  # cot, vol. afiliado, vol. aportante, FSP sol., FSP subs., días, moras
        l.voluntario_afiliado, l.voluntario_aportante, l.solidaridad = n[1], n[2], n[3] + n[4]
        l.mora = n[6] + n[7]
    elif seccion == "arl" and len(n) == 8:      # cot, neto, días mora, mora, subtotal, fondo riesgos, total
        l.mora = n[3]
    elif seccion == "ccf" and len(n) == 5:      # aporte, días mora, mora, total
        l.mora = n[2]
    else:  # estructura distinta: la mora es lo que excede a la cotización
        l.mora = max(l.total - l.cotizacion, CERO)
    return l


def _cotizantes(paginas, lineas) -> list[CotizanteLeido]:
    codigos = {l.codigo: l.subsistema for l in lineas}
    res = []
    for t in paginas:
        try:
            inicio = len(t) - 1 - t[::-1].index("MEN")  # último rótulo del encabezado del detalle
        except ValueError:
            continue
        i, esperado = inicio + 1, 1
        while i < len(t):
            if t[i] == str(esperado) and i + 1 < len(t) and RE_DOC.match(t[i + 1]):
                m = RE_DOC.match(t[i + 1])
                j = i + 2
                documento = m.group(2).strip() if m.group(2) else t[j]
                if not m.group(2):
                    j += 1
                nombre = []
                while j < len(t) and not re.fullmatch(r"\d{1,2}", t[j]):
                    nombre.append(t[j])
                    j += 1
                c = CotizanteLeido(documento=documento, nombre=" ".join(nombre), ibc=CERO, dias=0)
                # Avanza hasta cada código de administradora conocido y toma IBC, días y aporte
                while j < len(t) and not (t[j] == str(esperado + 1) and j + 1 < len(t) and RE_DOC.match(t[j + 1])):
                    sub = codigos.get(t[j])
                    if sub and j + 3 < len(t):
                        ibc, dias = _num(t[j + 1]), int(_num(t[j + 2]))
                        valor = _num(t[j + 4]) if sub == "arl" and j + 4 < len(t) else _num(t[j + 3])
                        if sub in ("pension", "salud", "arl", "ccf"):
                            setattr(c, sub, valor)
                        if not c.ibc:
                            c.ibc, c.dias = ibc, dias
                    if t[j].startswith("Este documento"):
                        break
                    j += 1
                res.append(c)
                esperado += 1
                i = j
                continue
            i += 1
    return res
