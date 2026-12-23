"""Lectura de la Planilla Integrada de Liquidación de Aportes (PILA) en PDF y reparto contable de sus aportes.

El reporte que descargan los operadores de información (probado con el de Compensar) trae, en la primera página, el
encabezado (periodos, número, fecha de pago, total) y los totales por administradora de cada subsistema (salud,
pensión, riesgos laborales, cajas, parafiscales); en las siguientes, el detalle por cotizante. El texto del PDF sale
celda por celda, así que se recorre como una secuencia de valores. Antes de registrar nada se verifica que la suma de
las administradoras sea igual al total a pagar de la planilla.

Reparto (empleado dependiente):
- Pensión: 16 % del IBC; 12 % a cargo del empleador y 4 % del trabajador (Ley 100 de 1993, art. 20). El fondo de
  solidaridad pensional y los aportes voluntarios del afiliado son del trabajador.
- Salud: 12,5 %; 8,5 % del empleador y 4 % del trabajador. Por los trabajadores que devengan menos de diez salarios
  mínimos y están exonerados (art. 114-1 E.T.) solo se paga el 4 % del trabajador. La exoneración es de cada
  trabajador, así que el reparto se hace con la tasa de cada uno y se suma por EPS.
- Riesgos laborales, caja de compensación, SENA, ICBF, ESAP y MEN: a cargo del empleador.
- Intereses de mora: gasto financiero del aportante.
"""
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

CERO = Decimal("0")

SECCIONES = {
    "TOTALES SALUD": "salud",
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
RE_DOC = re.compile(r"^(CC|CE|TI|PA|PE|PT|SC|CD|RC)(\s+[A-Z0-9]*\d[A-Z0-9]*)?$")
RE_DOC_APORTANTE = re.compile(r"^(NI|NIT|CC|CE|TI|PA|PE|PT)(?:\s+(\d{5,11}(?:-\d)?))?$")
NOVEDADES = ("ING", "RET", "TDE", "TAE", "TDP", "TAP", "VSP", "VST", "SLN", "IGE", "LMA", "VAC", "AVP", "VCT", "IRL")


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
    tipo_doc: str = "CC"
    afp: str | None = None            # código de la administradora de pensiones, el mismo de la línea del resumen
    eps: str | None = None
    voluntario: Decimal = CERO        # aporte voluntario del afiliado
    solidaridad: Decimal = CERO       # fondo de solidaridad y subsistencia
    exonerado: bool | None = None     # columna «Exonerado» del detalle
    novedades: list = field(default_factory=list)  # ING, RET, VAC, SLN…
    correccion: str = ""              # planilla N: A (registro anterior) o C (corregido)
    salud_trabajador: Decimal = CERO
    pension_trabajador: Decimal = CERO

    @property
    def signo(self):
        """En una corrección, el registro anterior (A) resta y el corregido (C) suma: queda la diferencia."""
        return -1 if self.correccion == "A" else 1

    def registro(self):
        """Lo que se guarda en la planilla (JSON) para armar y volver a calcular la nómina."""
        return {k: str(v) if isinstance(v, Decimal) else v for k, v in self.__dict__.items()}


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
    exonerado: bool = False
    tipo: str | None = None  # E empleados, N correcciones, I independientes, Y…
    doc_aportante: str | None = None  # tipo de documento del aportante (NI, CC…)
    detalle_cuadra: bool = False      # los aportes del detalle suman lo de cada administradora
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
    try:
        return Decimal(t.replace("$", "").replace(".", "").replace(",", "").strip() or "0")
    except ArithmeticError as e:
        raise ValueError(f"'{t[:30]}' no es un número") from e


def _pesos(t: str) -> Decimal:
    """'$1.290.200' o '$2,918,175' (el total de nómina viene con comas) → Decimal."""
    t = t.replace("$", "").strip()
    try:
        return Decimal(re.sub(r"[.,](?=\d{3}(\D|$))", "", t).replace(",", ".") or "0")
    except ArithmeticError as e:
        raise ValueError(f"'{t[:30]}' no es un valor en pesos") from e


def _rotulo(x: str) -> str:
    """Texto en mayúsculas y sin tildes, para reconocer los rótulos como los escriba cada operador."""
    return "".join(c for c in unicodedata.normalize("NFD", x.upper()) if not unicodedata.combining(c))


def _tokens(texto: str) -> list[str]:
    return [re.sub(r"\s+", " ", x).strip() for x in texto.split("\n") if x.strip()]


def tokens_pdf(contenido: bytes) -> list[list[str]]:
    from .recibos_dian import texto_pdf
    return [_tokens(pagina) for pagina in texto_pdf(contenido)]


def _redondear(v: Decimal) -> Decimal:
    return v.quantize(Decimal("1"))


def _parte_trabajador(c: CotizanteLeido, exonerado_general: bool):
    """Lo que se le descuenta a este cotizante, según la tasa a la que se liquidó su propio aporte."""
    tasa = c.pension / c.ibc if c.ibc else CERO
    if Decimal("0.115") < tasa < Decimal("0.135"):  # licencia no remunerada: solo el 12 % del empleador
        propio = CERO
    else:  # 4 de los 16 puntos (26 en actividades de alto riesgo, donde los 10 adicionales son del empleador)
        propio = _redondear(c.pension * 4 / (26 if tasa > Decimal("0.2") else 16))
    c.pension_trabajador = propio + c.solidaridad + c.voluntario
    tasa = c.salud / c.ibc if c.ibc else CERO
    exonerado = c.exonerado if c.exonerado is not None else exonerado_general
    if Decimal("0.03") <= tasa < Decimal("0.06"):
        exonerado = True
    elif Decimal("0.11") <= tasa < Decimal("0.14"):
        exonerado = False
    if Decimal("0.075") <= tasa < Decimal("0.1"):  # licencia no remunerada: solo el 8,5 % del empleador
        c.salud_trabajador = CERO
    else:
        c.salud_trabajador = c.salud if exonerado else _redondear(c.salud * 4 / Decimal("12.5"))


def repartir(lineas, total_nomina: Decimal, cotizantes=()) -> tuple[bool, bool]:
    """Asigna a cada línea la parte del empleador y la del trabajador. Con el detalle por cotizante suma lo de cada
    uno; si el detalle no cuadra con lo pagado a la administradora, usa la tasa media de la planilla.
    Devuelve (exonerada, detalle_cuadra)."""
    salud = sum((l.cotizacion for l in lineas if l.subsistema == "salud"), CERO)
    general = total_nomina > 0 and salud / total_nomina < Decimal("0.06")
    for c in cotizantes:
        _parte_trabajador(c, general)
    cuadra = bool(cotizantes)
    for l in lineas:
        neto = l.total - l.mora
        trabajador = CERO
        if l.subsistema in ("pension", "salud"):
            es_pension = l.subsistema == "pension"
            propios = [c for c in cotizantes if (c.afp if es_pension else c.eps) == l.codigo]
            liquidado = sum((c.signo * (c.pension if es_pension else c.salud) for c in propios), CERO)
            otros = sum((c.signo * (c.solidaridad + c.voluntario) for c in propios), CERO) if es_pension else CERO
            if liquidado == l.cotizacion and otros == l.solidaridad + l.voluntario_afiliado and (propios or not neto):
                trabajador = sum((c.signo * (c.pension_trabajador if es_pension else c.salud_trabajador)
                                  for c in propios), CERO)
            else:
                cuadra = False
                if es_pension:
                    trabajador = _redondear(l.cotizacion * 4 / 16) + l.solidaridad + l.voluntario_afiliado
                else:
                    trabajador = l.cotizacion if general else _redondear(l.cotizacion * 4 / Decimal("12.5"))
        l.trabajador = min(max(trabajador, CERO), max(neto, CERO))
        l.empleador = neto - l.trabajador
    exonerado = not any(l.empleador for l in lineas if l.subsistema in ("salud", "sena", "icbf"))
    return exonerado, cuadra


def leer_pila(contenido: bytes, paginas=None) -> PilaLeida:
    """Interpreta el PDF de la PILA. Lanza ValueError con un mensaje entendible si no se puede leer o no cuadra.
    `paginas`: lo que devuelve leer_pdf, si ya se leyó."""
    from .recibos_dian import leer_pdf
    if paginas is None:
        paginas = leer_pdf(contenido)
    try:
        return _interpretar([_tokens(texto) for texto, _ in paginas], [celdas for _, celdas in paginas])
    except ValueError:
        raise
    except Exception as e:  # noqa: BLE001 — formato no previsto: se avisa para ese archivo y los demás siguen
        raise ValueError("Es una planilla con un formato que el programa todavía no sabe leer; regístrela a mano "
                         f"({type(e).__name__}).") from e


def _es_detalle(tokens):
    return any(_rotulo(y).startswith("DETALLE POR COTIZANTE") for y in tokens)


def _interpretar(paginas, celdas) -> PilaLeida:
    todos = [t for p in paginas for t in p]
    texto = _rotulo(" ".join(todos))
    if "PLANILLA INTEGRADA" not in texto or "TOTALES" not in texto:
        raise ValueError("No parece una planilla PILA (Planilla Integrada de Liquidación de Aportes).")
    try:
        cab = _encabezado(todos)
    except (ValueError, IndexError) as e:
        raise ValueError(f"No se pudo leer el encabezado de la planilla ({e}). Puede ser el formato de otro operador; "
                         "registre los aportes a mano.") from e
    # Totales por administradora: en las páginas anteriores al detalle por cotizante (normalmente solo la primera)
    lineas = _lineas([x for pag in paginas if not _es_detalle(pag) for x in pag])
    if not lineas:
        raise ValueError("No se encontraron los totales por administradora de la planilla.")
    suma = sum((l.total for l in lineas), CERO)
    if suma != cab["total"]:
        raise ValueError(f"Los totales por administradora ({suma:,.0f}) no cuadran con el total a pagar de la planilla "
                         f"({cab['total']:,.0f}); regístrela a mano.".replace(",", "."))
    avisos = []
    try:
        cotizantes = _cotizantes([p for p in paginas if _es_detalle(p)], lineas,
                                 [c for p, c in zip(paginas, celdas) if _es_detalle(p)])
    except (ValueError, IndexError, ArithmeticError):
        cotizantes = []
    exonerado, cuadra = repartir(lineas, cab["total_nomina"], cotizantes)
    p = PilaLeida(lineas=lineas, cotizantes=cotizantes, exonerado=exonerado, detalle_cuadra=cuadra,
                  advertencias=avisos, **cab)
    personas = len({c.documento for c in cotizantes})
    if not cotizantes:
        avisos.append("No se pudo leer el detalle por cotizante; los totales sí cuadran. Haga la nómina del mes a mano.")
    elif not cuadra:
        avisos.append(f"El detalle por cotizante ({personas} de {p.empleados or 'varios'} empleados leídos) no suma lo "
                      "pagado a cada administradora: se registran los aportes, pero la nómina del mes debe hacerla a mano.")
    elif p.empleados and p.empleados not in (personas, len(cotizantes)):
        avisos.append(f"El detalle trae {personas} empleado(s) y el encabezado {p.empleados}; revise la nómina del mes.")
    if cuadra and len({c.salud_trabajador == c.salud for c in cotizantes if c.salud_trabajador}) > 1:
        avisos.append("Hay trabajadores con exoneración y sin ella (art. 114-1 E.T.): la salud se repartió según la "
                      "tasa de cada uno.")
    if p.fecha_pago is None:
        avisos.append("La planilla no trae la fecha de pago; puede que aún no esté pagada. Si ya la pagó, indique la "
                      "fecha y márquela.")
    if p.tipo == "I":
        avisos.append("Es una planilla de independiente (tipo I): no es de los empleados de la empresa.")
    elif p.tipo == "N":
        avisos.append("Es una planilla de corrección (tipo N): sus diferencias se suman a la nómina de ese mes.")
    return p


def _encabezado(t: list[str]) -> dict:
    sup = [_rotulo(x) for x in t]
    i = next((k for k, x in enumerate(sup) if re.match(r"PERIODO (DE )?PENSI", x)), None)
    if i is None:
        raise ValueError("no aparece el periodo de pensión")
    ventana = t[i + 1:i + 14]
    periodos = [x for x in ventana if RE_PERIODO.match(x)]
    if len(periodos) < 2:
        raise ValueError("no aparecen los periodos")
    numeros = [x for x in ventana if re.fullmatch(r"\d{6,12}", x)]
    if not numeros:
        raise ValueError("no aparece el número de la planilla")
    fecha = None
    for x in ventana:
        m = RE_FECHA.match(x)
        if m:
            fecha = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            break
    pesos = [x for x in ventana if x.startswith("$")]
    if not pesos:
        raise ValueError("no aparece el total a pagar")
    tipo = next((x for x in ventana if re.fullmatch(r"[A-Z]", x)), None)
    # Una corrección trae también el número de la planilla que corrige (la asociada), que es anterior
    numero = max(numeros, key=int) if tipo == "N" else numeros[0]
    j = next((k for k, x in enumerate(sup) if x.startswith("TOTAL NOMINA")), None)
    total_nomina = next((_pesos(x) for x in t[j + 1:j + 4] if x.startswith("$")), CERO) if j is not None else CERO
    k = next((k for k, x in enumerate(sup) if x == "EMPLEADOS"), None)
    empleados = int(t[k + 1]) if k is not None and k + 1 < len(t) and t[k + 1].isdigit() else 0
    doc, nit = _aportante(t, sup)
    return {"numero": numero, "periodo_salud": periodos[0], "periodo_pension": periodos[1], "fecha_pago": fecha,
            "total": _pesos(pesos[0]), "total_nomina": total_nomina, "empleados": empleados, "nit_aportante": nit,
            "doc_aportante": doc, "tipo": tipo}


def _aportante(t, sup):
    """Tipo y número de documento del aportante: el primer par después de «DATOS DEL APORTANTE» (antes están los
    rótulos «NIT» de las tablas de administradoras)."""
    n = next((k for k, x in enumerate(sup) if x.startswith("DATOS DEL APORTANTE")), None)
    for k in range(n + 1, min(n + 40, len(t))) if n is not None else ():
        m = RE_DOC_APORTANTE.match(sup[k])
        if not m:
            continue
        if m.group(2):
            return m.group(1), m.group(2)
        siguiente = t[k + 1].replace(".", "") if k + 1 < len(t) else ""
        if re.fullmatch(r"\d{5,11}(-\d)?", siguiente):
            return m.group(1), siguiente
    return None, None


def _lineas(t: list[str]) -> list[LineaLeida]:
    res, seccion, i = [], None, 0
    while i < len(t):
        x = _rotulo(t[i])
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


def _novedades(celdas) -> list[tuple]:
    """Novedades marcadas en cada fila del detalle, de arriba abajo: [(novedades, corrección)]. Las marcas son «X» sin
    rótulo, así que se ubican por la columna en que están impresas. Lista vacía si no se reconocen las columnas."""
    columnas, y_titulo, x_numero = {}, None, None
    for x, y, texto in celdas:
        r = _rotulo(texto)
        if r in NOVEDADES or r in ("EXTRANJERO", "COLOM. EXTERIOR", "EXONERADO", "CORRECCION"):
            columnas.setdefault(r, x)
        elif r == "NO.":
            y_titulo, x_numero = y, x
    if len({round(x) for x in columnas.values()}) < 10 or y_titulo is None:
        return []
    filas = sorted(((y, set(), []) for x, y, t in celdas
                    if x < x_numero + 9 and y < y_titulo and re.fullmatch(r"\d{1,4}", t)), key=lambda f: -f[0])
    for x, y, texto in celdas:
        if texto not in ("X", "A", "C") or not filas or y >= y_titulo:
            continue
        # Los rótulos van en vertical: su línea base queda unos 2,4 puntos a la derecha de la marca
        columna, distancia = min(((k, abs(cx - 2.4 - x)) for k, cx in columnas.items()), key=lambda c: c[1])
        fila = min(filas, key=lambda f: abs(f[0] - y))
        if distancia > 3 or abs(fila[0] - y) > 6:
            continue
        if columna == "CORRECCION":
            fila[2].append(texto)
        elif columna in NOVEDADES:
            fila[1].add(columna)
    return [(sorted(n), c[0] if c and c[0] in "AC" else "") for _, n, c in filas]


def _cotizantes(paginas, lineas, celdas=None) -> list[CotizanteLeido]:
    codigos = {l.codigo: l.subsistema for l in lineas}
    res = []

    def empieza(t, j):  # número de fila seguido del tipo de documento; la numeración puede seguir o volver a 1
        return j + 1 < len(t) and re.fullmatch(r"\d{1,4}", t[j]) and RE_DOC.match(t[j + 1])

    for t, posiciones in zip(paginas, celdas or [()] * len(paginas)):
        # último rótulo del encabezado del detalle (si la página no lo repite, se busca desde el comienzo)
        i = len(t) - t[::-1].index("MEN") if "MEN" in t else 0
        de_la_pagina = []
        while i < len(t):
            m = empieza(t, i)
            if not m:
                i += 1
                continue
            j = i + 2
            documento = m.group(2).strip() if m.group(2) else t[j]
            if not m.group(2):
                j += 1
            nombre = []
            while j < len(t) and not re.fullmatch(r"\d{1,2}", t[j]):
                nombre.append(t[j])
                j += 1
            c = CotizanteLeido(documento=documento, nombre=" ".join(nombre), ibc=CERO, dias=0, tipo_doc=m.group(1))
            marcas = []  # lo que va entre el nombre y la primera administradora: exonerado, novedades, corrección
            # Avanza hasta cada código de administradora conocido y toma IBC, días y aporte
            while j < len(t) and not empieza(t, j) and not t[j].startswith("Este documento"):
                sub = codigos.get(t[j])
                if sub is None:
                    if not c.ibc:
                        marcas.append(t[j])
                    j += 1
                    continue
                v = t[j + 1:j + 8]
                if len(v) < 3:
                    break
                if sub == "pension":
                    c.pension, c.afp = _num(v[2]), t[j]
                    extra = [_num(x) if RE_NUM.match(x) else CERO for x in v[3:7]] + [CERO] * 4
                    c.voluntario, c.solidaridad = extra[0], extra[2] + extra[3]
                elif sub == "salud":
                    c.salud, c.eps = _num(v[2]), t[j]
                elif sub in ("arl", "ccf"):
                    setattr(c, sub, _num(v[3 if sub == "arl" and len(v) > 3 else 2]))
                if not c.ibc:
                    c.ibc, c.dias = _num(v[0]), int(_num(v[1]))
                j += 3
            c.exonerado = {"S": True, "N": False}.get(next((x for x in marcas if x in ("S", "N")), None))
            c.correccion = next((x for x in marcas if x in ("A", "C")), "")
            de_la_pagina.append(c)
            i = j
        novedades = _novedades(posiciones)
        if len(novedades) == len(de_la_pagina):
            for c, (marcadas, correccion) in zip(de_la_pagina, novedades):
                c.novedades, c.correccion = marcadas, correccion or c.correccion
        res += de_la_pagina
    return res
