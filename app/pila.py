"""Lectura de la Planilla Integrada de Liquidación de Aportes (PILA) en PDF y reparto contable de sus aportes.

El reporte que descargan los operadores de información (probado con el de Compensar) trae, en la primera página, el
encabezado (periodos, número, fecha de pago, total) y los totales por administradora de cada subsistema (salud,
pensión, riesgos laborales, cajas, parafiscales); en las siguientes, el detalle por cotizante. El texto del PDF sale
celda por celda, así que se recorre como una secuencia de valores. Antes de registrar nada se verifica que la suma de
las administradoras sea igual al total a pagar de la planilla.

Reparto (empleado dependiente):
- Pensión: 16 % del IBC; 12 % a cargo del empleador y 4 % del trabajador (Ley 100 de 1993, art. 20). El fondo de
  solidaridad pensional y los aportes voluntarios del afiliado son del trabajador.
- Salud hasta 2026: 12,5 %; 8,5 % del empleador y 4 % del trabajador. Por los trabajadores que devengan menos de diez
  salarios mínimos y están exonerados (art. 114-1 E.T.) solo se paga el 4 % del trabajador. La exoneración es de cada
  trabajador, así que el reparto se hace con la tasa de cada uno y se suma por EPS.
- Salud desde 2027 (Ley 2646 de 2026, arts. 23 y 25): quien devenga hasta tres salarios mínimos sigue igual, con el 4 %
  del trabajador. Desde ahí el trabajador paga entre 4,5 % y 6,5 % de su IBC y el empleador exonerado, 15 % de lo que el
  IBC pase de tres mínimos (más 5 % al ICBF y 3 % al SENA). La planilla trae un solo valor de salud por trabajador: se
  compara con lo que da la ley y, si no coincide, se avisa.
- Riesgos laborales, caja de compensación, SENA, ICBF, ESAP y MEN: a cargo del empleador.
- Intereses de mora: gasto financiero del aportante.
"""
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_CEILING, Decimal

CERO = Decimal("0")

# Salud a cargo del trabajador desde 2027: (hasta cuántos salarios mínimos de IBC, tarifa). Art. 204 de la Ley 100 de 1993,
# modificado por el art. 25 de la Ley 2646 de 2026.
SALUD_TRABAJADOR = ((3, Decimal("0.04")), (4, Decimal("0.045")), (10, Decimal("0.055")), (20, Decimal("0.06")),
                    (25, Decimal("0.065")))
SALUD_EMPLEADOR_EXCESO = Decimal("0.15")  # sobre lo que el IBC pase de tres mínimos (art. 114-1 E.T.)
SALUD_EMPLEADOR_PLENA = Decimal("0.085")  # el empleador sin exoneración, sobre todo el IBC
TOPE_EXENTO = 3
TASA_MINIMA = Decimal("0.04")             # salud del trabajador que devenga hasta tres mínimos (y de todos hasta 2026)
TASA_PENSION = Decimal("0.16")
TOLERANCIA = Decimal(100)                 # pesos: el IBC se aproxima y al llevarlo a 30 días la diferencia crece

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
    ibc_diferencia: Decimal | None = None  # corrección sin pensión de 2027 en adelante: lo que cambia el IBC del mes

    @property
    def signo(self):
        """En una corrección, el registro anterior (A) resta y el corregido (C) suma: queda la diferencia."""
        return -1 if self.correccion == "A" else 1

    def registro(self):
        """Lo que se guarda en la planilla (JSON) para armar y volver a calcular la nómina."""
        return {k: str(v) if isinstance(v, Decimal) else v for k, v in self.__dict__.items()
                if k != "ibc_diferencia" or v is not None}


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
    avisos_salud: list = field(default_factory=list)  # salud que no coincide con lo que da la ley desde 2027
    sin_coincidir: int = 0            # trabajadores cuya salud no coincide con la ley
    con_tarifas_2027: int = 0         # trabajadores de más de tres mínimos con la salud repartida según la ley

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


def techo_100(v):
    """Los aportes a seguridad social se aproximan al múltiplo de 100 superior."""
    return (Decimal(v) / 100).to_integral_value(rounding=ROUND_CEILING) * 100


def tarifa_salud_trabajador(ibc_mensual, minimo, holgura=CERO):
    """Tarifa de salud a cargo del trabajador desde 2027, según su IBC del mes en salarios mínimos. `holgura`: pesos que
    puede sumar llevar a 30 días el IBC aproximado de un mes incompleto (ver holgura_por_dias)."""
    return next((t for hasta, t in SALUD_TRABAJADOR if ibc_mensual <= hasta * minimo + holgura), SALUD_TRABAJADOR[-1][1])


def holgura_por_dias(dias):
    return Decimal(30) / dias if 0 < dias < 30 else CERO


def _minimo_del_programa(anio):
    from . import parametros
    return parametros.valor(None, "smmlv", anio)[0]


@dataclass
class Acumulado:
    """Lo que las demás planillas del mes ya traen de un trabajador, sin sus licencias no remuneradas."""
    ibc: Decimal = CERO
    dias: int = 0
    salud: Decimal = CERO
    pension: Decimal = CERO
    trabajador: Decimal = CERO

    def sumar(self, c: dict, tipo):
        """`c`: un cotizante de una planilla de tipo `tipo`, como se guarda (ver CotizanteLeido.registro)."""
        if "SLN" in (c.get("novedades") or []):
            return
        v = {k: Decimal(str(c.get(k) or 0)) for k in ("ibc", "dias", "salud", "salud_trabajador", "pension")}
        signo = -1 if c.get("correccion") == "A" else 1
        if tipo == "N" and not c.get("correccion"):  # solo la diferencia: el IBC puede venir completo
            diferencia = c.get("ibc_diferencia")
            v["ibc"] = Decimal(str(diferencia)) if diferencia is not None else v["pension"] / TASA_PENSION
            self.dias = max(self.dias, int(v["dias"]))
        else:
            self.dias += signo * int(v["dias"])
        self.ibc += signo * v["ibc"]
        self.salud += signo * v["salud"]
        self.pension += signo * v["pension"]
        self.trabajador += signo * v["salud_trabajador"]


def _liquidaciones(ibc, dias, minimos):
    """[(tarifa, parte del trabajador, parte del empleador, exceso sobre tres mínimos o None)] de las formas en que un
    operador puede liquidar la salud de ese IBC desde 2027; la primera es la de la ley con el primer salario mínimo. En un
    mes incompleto los tres mínimos se pueden mirar por los días o por el mes, y junto a la frontera de un tramo el
    redondeo del IBC puede llevar al vecino. El exceso es None con el 8,5 % del empleador sin exoneración."""
    res = []
    for exonerado in (True, False):
        for minimo in minimos:
            for parte in dict.fromkeys((Decimal(dias) / 30, Decimal(1))):
                mes, holgura = ibc / parte, holgura_por_dias(dias)
                exceso = max(ibc - TOPE_EXENTO * minimo * parte, CERO)
                empleador = exceso * SALUD_EMPLEADOR_EXCESO if exonerado else ibc * SALUD_EMPLEADOR_PLENA
                for tarifa in dict.fromkeys(tarifa_salud_trabajador(mes + x, minimo, holgura) for x in (0, -TOLERANCIA, TOLERANCIA)):
                    res.append((tarifa, techo_100(ibc * tarifa), techo_100(empleador), exceso if exonerado else None))
    return res


def _asignar(filas, valor):
    """Reparte entre los registros de un trabajador la salud a su cargo: según el IBC, sin pasar de lo pagado en cada uno."""
    valor, ibc = max(valor, CERO), sum((f.ibc for f in filas), CERO)
    for f in filas:
        f.salud_trabajador = min(_redondear(valor * f.ibc / ibc), f.salud)
    resto = valor - sum((f.salud_trabajador for f in filas), CERO)
    for f in filas:
        parte = max(min(resto, f.salud - f.salud_trabajador), -f.salud_trabajador)
        f.salud_trabajador += parte
        resto -= parte


def _salud_2027(p, previos, minimo_de):
    """Corrige la parte del trabajador en la salud de quien devenga más de tres salarios mínimos desde 2027 (arts. 23 y 25
    de la Ley 2646 de 2026) y avisa lo que no coincide con la ley. `previos`: {documento: Acumulado} de las demás planillas
    del mes: los tramos son del mes, así que una adicional o una corrección paga la diferencia.

    La planilla de diciembre de 2026 trae la salud de enero de 2027: se reparte con la regla que muestre lo pagado."""
    p.con_tarifas_2027, p.sin_coincidir, p.avisos_salud = 0, 0, []
    if max(p.periodo_salud, p.periodo_pension) < "2027-01" or p.tipo == "I":  # la de un independiente tiene otras tarifas
        return
    minimo, repartidos, excesos = minimo_de(int(p.periodo_pension[:4])), set(), []
    minimos = list(dict.fromkeys((minimo, minimo_de(int(p.periodo_salud[:4])))))
    grupos = {}
    for c in p.cotizantes:
        c.ibc_diferencia = None
        if c.ibc:
            grupos.setdefault((c.documento, c.correccion), []).append(c)
    for (documento, correccion), registros in grupos.items():
        previo = previos.get(documento) if not correccion else None
        ok, exceso = _salud_del_trabajador(p, registros, previo, minimo, minimos)
        if ok:
            repartidos.add(documento)
        excesos.append(exceso)
    p.con_tarifas_2027 = len(repartidos)
    if repartidos and p.tipo != "N" and not previos and None not in excesos:
        _revisar_parafiscales(p, sum(excesos, CERO), len(repartidos))


def _salud_del_trabajador(p, registros, previo, minimo, minimos):
    """(¿se repartió como manda la ley desde 2027?, exceso sobre tres mínimos o None si no se sabe) de un trabajador."""
    from .formato import pesos
    de_2027, suelta = p.periodo_pension >= "2027-01", p.tipo == "N" and not registros[0].correccion
    filas = [f for f in registros if "SLN" not in f.novedades]
    sln = [f for f in registros if "SLN" in f.novedades
           and f.ibc * 30 / (f.dias or 30) > TOPE_EXENTO * minimo + holgura_por_dias(f.dias)]

    def licencias():  # no hay salario del que descontar: lo que se paga es del empleador
        for f in sln:
            if not de_2027 or abs(f.salud - f.ibc * TASA_MINIMA) > TOLERANCIA:
                f.salud_trabajador = CERO
    if de_2027:
        licencias()
    if not filas:
        return False, CERO
    if suelta and previo is None:
        return _correccion_sin_ordinaria(p, filas, minimo), None
    c, previo = filas[0], previo or Acumulado()
    ibc, pagado = sum((f.ibc for f in filas), CERO), sum((f.salud for f in filas), CERO)
    if suelta and not pagado:
        return False, CERO  # corrige riesgos o caja
    dias = sum(f.dias for f in filas)
    dias = min(max(dias, previo.dias) if suelta else dias + previo.dias, 30) or 30
    if not suelta:
        diferencias = [ibc]
    elif c.pension:
        diferencias = [sum((f.pension for f in filas), CERO) / TASA_PENSION]
    elif previo.pension:
        diferencias = [CERO]  # cotiza a pensión y no se corrige: repite el IBC
    else:  # pensionado: no se sabe si el IBC viene completo o es solo la diferencia
        diferencias = [max(ibc - previo.ibc, CERO), ibc] if ibc >= previo.ibc else [ibc]
    margen, primera = 2 * TOLERANCIA * (len(filas) + bool(previo.ibc)), None
    for i, diferencia in enumerate(diferencias):
        total = previo.ibc + diferencia
        if total * 30 / dias <= TOPE_EXENTO * minimo + holgura_por_dias(dias):
            if any(abs(pagado + previo.salud - total * t) <= margen for t in (TASA_MINIMA, Decimal("0.125"))):
                return False, CERO  # no pasa de tres mínimos y lo pagado lo confirma
            continue
        plena = c.exonerado is not True or total * 30 / dias >= 10 * minimo
        if not de_2027 and (abs(pagado + previo.salud - total * TASA_MINIMA) <= margen
                            or plena and abs(pagado + previo.salud - total * Decimal("0.125")) <= margen):
            return False, CERO  # diciembre de 2026 con las tarifas anteriores
        for tarifa, trabajador, empleador, exceso in _liquidaciones(total, dias, minimos):
            if i == 0:
                primera = primera or (diferencia, trabajador, empleador)
            if abs(pagado + previo.salud - trabajador - empleador) > margen:
                continue
            _asignar(filas, trabajador - previo.trabajador)
            if suelta and not c.pension:
                c.ibc_diferencia = diferencia
            licencias()
            queda = previo.trabajador + sum((f.salud_trabajador for f in filas), CERO)
            if abs(queda - trabajador) > margen:
                p.avisos_salud.append(
                    f"{c.nombre}: por el orden en que se registraron las planillas del mes quedan {pesos(queda)} de salud a su "
                    f"cargo y le corresponden {pesos(trabajador)}. Después de registrar esta, elimine la otra planilla del mes y "
                    "vuelva a registrarla: el reparto queda bien.")
            if exceso is None and c.exonerado:
                p.avisos_salud.append(
                    f"{c.nombre}: la planilla liquidó el 8,5 % de salud del empleador sobre todo el IBC. Un empleador exonerado "
                    "paga el 15 % de lo que pase de tres salarios mínimos (Ley 2646 de 2026, art. 23): revísela con el operador.")
            return True, exceso
    if primera is None:
        return False, CERO  # no pasa de tres mínimos
    diferencia, trabajador, empleador = primera
    _asignar(filas, trabajador - previo.trabajador)
    if suelta and not c.pension:
        c.ibc_diferencia = diferencia
    if c.correccion != "A":  # el registro anterior de una corrección es el que se está arreglando
        p.sin_coincidir += 1
        otras = f" (con las otras planillas del mes, {pesos(pagado + previo.salud)})" if previo.salud else ""
        p.avisos_salud.append(
            f"{c.nombre} devenga más de tres salarios mínimos y la planilla liquidó {pesos(pagado)} de salud{otras}. Con las reglas "
            f"que rigen desde 2027 serían unos {pesos(trabajador + empleador)} en el mes (Ley 2646 de 2026, arts. 23 y 25). Se tomó "
            f"{pesos(sum((f.salud_trabajador for f in filas), CERO))} como parte del trabajador: revise la planilla con el operador.")
    return False, None


def _correccion_sin_ordinaria(p, filas, minimo):
    """Una corrección que solo trae la diferencia, sin la planilla que corrige registrada. Si todo lo corregido pasa de tres
    mínimos, el empleador paga 15 % de esa base; si no, no se puede separar con certeza y se avisa."""
    from .formato import pesos
    ok = False
    for c in filas:
        base = c.pension / TASA_PENSION if c.pension else c.ibc
        propio = c.salud - base * SALUD_EMPLEADOR_EXCESO
        if any(abs(c.salud - base * t) <= TOLERANCIA for t in (TASA_MINIMA, SALUD_EMPLEADOR_PLENA, Decimal("0.125"))):
            continue  # las tarifas de quien no pasa de tres mínimos
        if 0 <= propio <= c.salud and any(abs(propio - base * t) <= 2 * TOLERANCIA for _, t in SALUD_TRABAJADOR[1:]):
            c.salud_trabajador, ok = _redondear(propio), True
        elif c.salud:
            tarifa = tarifa_salud_trabajador(max(c.ibc, base), minimo)
            c.salud_trabajador = min(techo_100(base * tarifa), c.salud)
            p.sin_coincidir += 1
            p.avisos_salud.append(
                f"{c.nombre}: no se pudo separar con certeza la salud de la corrección ({pesos(c.salud)}). Se tomó "
                f"{pesos(c.salud_trabajador)} como parte del trabajador. Registre primero la planilla que corrige.")
    return ok


def _revisar_parafiscales(p, exceso, personas):
    """SENA 3 % e ICBF 5 % sobre lo que cada trabajador pase de tres mínimos (art. 23). Su base puede no ser igual al IBC de
    salud, así que solo se avisa una diferencia de más del 10 %."""
    from .formato import pesos
    for clave, tarifa in (("sena", Decimal("0.03")), ("icbf", Decimal("0.05"))):
        pagado, ley = sum((l.cotizacion for l in p.lineas if l.subsistema == clave), CERO), exceso * tarifa
        if abs(pagado - ley) > max(2 * TOLERANCIA * personas, ley / 10):
            p.avisos_salud.append(
                f"{NOMBRES_SUBSISTEMA[clave]}: la planilla liquidó {pesos(pagado)} y, por quienes devengan más de tres salarios "
                f"mínimos, serían unos {pesos(techo_100(ley))} (Ley 2646 de 2026, art. 23). Revísela con el operador.")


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


def orden_de_registro(p):
    """Clave para registrar varias planillas: las correcciones van después de lo que corrigen."""
    return p.periodo_pension, p.tipo == "N", len(p.numero), p.numero


def repartir(p: PilaLeida, minimo_de=_minimo_del_programa, previos=None):
    """Asigna a cada línea de la planilla leída la parte del empleador y la del trabajador. Con el detalle por cotizante
    suma lo de cada uno; si el detalle no cuadra con lo pagado a la administradora, usa la tasa media de la planilla.
    `minimo_de(año)`: el salario mínimo. `previos`: lo que traen las otras planillas del mes (ver _salud_2027). Al leer el PDF
    no se consulta la base, para no retenerla: se repite con esos datos antes de mostrarla o registrarla."""
    lineas, total_nomina, cotizantes = p.lineas, p.total_nomina, p.cotizantes
    salud = sum((l.cotizacion for l in lineas if l.subsistema == "salud"), CERO)
    general = total_nomina > 0 and salud / total_nomina < Decimal("0.06")
    for c in cotizantes:
        _parte_trabajador(c, general)
    _salud_2027(p, previos or {}, minimo_de)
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
                elif p.periodo_pension >= "2027-01" and salud and total_nomina:
                    # La misma proporción de los que sí se leyeron o, sin ellos, el 4 % que paga por lo menos el trabajador
                    leida = sum((c.signo * c.salud for c in propios), CERO)
                    parte = (sum((c.signo * c.salud_trabajador for c in propios), CERO) / leida if leida > 0
                             else total_nomina * TASA_MINIMA / salud)
                    trabajador = _redondear(l.cotizacion * min(parte, Decimal(1)))
                else:
                    trabajador = l.cotizacion if general else _redondear(l.cotizacion * 4 / Decimal("12.5"))
        l.trabajador = min(max(trabajador, CERO), max(neto, CERO))
        l.empleador = neto - l.trabajador
    p.exonerado = not any(l.empleador for l in lineas if l.subsistema in ("salud", "sena", "icbf"))
    p.detalle_cuadra = cuadra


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
    p = PilaLeida(lineas=lineas, cotizantes=cotizantes, advertencias=avisos, **cab)
    repartir(p)
    cuadra = p.detalle_cuadra
    personas = len({c.documento for c in cotizantes})
    if not cotizantes:
        avisos.append("No se pudo leer el detalle por cotizante; los totales sí cuadran. Haga la nómina del mes a mano.")
    elif not cuadra:
        avisos.append(f"El detalle por cotizante ({personas} de {p.empleados or 'varios'} empleados leídos) no suma lo "
                      "pagado a cada administradora: se registran los aportes, pero la nómina del mes debe hacerla a mano.")
    elif p.empleados and p.empleados not in (personas, len(cotizantes)):
        avisos.append(f"El detalle trae {personas} empleado(s) y el encabezado {p.empleados}; revise la nómina del mes.")
    if (cuadra and p.periodo_pension < "2027-01" and not (p.con_tarifas_2027 or p.avisos_salud)
            and len({c.salud_trabajador == c.salud for c in cotizantes if c.salud_trabajador}) > 1):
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
