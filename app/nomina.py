"""Nómina: salario de cada empleado tomado de la PILA, pagos adicionales y descuentos del trabajador.

La PILA que se paga en un mes liquida los aportes del mes anterior para los dependientes (el periodo de pensión): el
IBC de cada cotizante es, por regla general, su salario devengado en ese mes, proporcional a los días. Con esa
información se arma la nómina del mes trabajado: salario (gasto), salud y pensión descontadas al trabajador (las cancela
el pago de la PILA) y neto por pagar.

La nómina de un mes es la suma de todas las planillas de ese mes (la ordinaria, las adicionales y las correcciones): al
registrar o eliminar una se vuelve a calcular con las que quedan. Cada planilla guarda en `detalle` sus registros por
cotizante, así que siempre se sabe de dónde salió cada valor.

El IBC no es el salario en tres casos: salario integral (se cotiza sobre el 70 %, art. 132 CST y art. 18 de la Ley 100
de 1993), salarios de más de 25 mínimos (tope del IBC) y licencia no remunerada (SLN: se cotiza sin que haya salario). En
ellos se usa el salario de la ficha del empleado, o se avisa.
"""
import json
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

from . import contab, parametros
from .models import CERO, Empleado, LineaNomina, LineaPila, NominaEmpleado, PlanillaPila, Tercero, fin_de_mes

TOPE_IBC = 25               # salarios mínimos (Ley 100 de 1993, art. 18)
MINIMO_INTEGRAL = 13        # salarios mínimos: diez más el factor prestacional del 30 % (art. 132 CST)
PARTE_INTEGRAL = Decimal("0.7")
# Salud a cargo del trabajador desde 2027, si devenga más de tres salarios mínimos: (hasta cuántos mínimos de IBC, %)
SALUD_TRABAJADOR_2027 = ((4, Decimal("4.5")), (10, Decimal("5.5")), (20, Decimal(6)), (25, Decimal("6.5")))
TOLERANCIA = Decimal(100)   # pesos: el IBC se aproxima y al llevarlo a 30 días la diferencia crece
# Novedades de la PILA en que el trabajador no presta el servicio: por esos días no hay subsidio de transporte
AUSENCIAS = {"VAC", "IGE", "LMA", "IRL"}
TIPOS_DOC = {"CC": "13", "CE": "22", "TI": "12", "RC": "11", "PA": "41", "PE": "47", "PT": "48", "CD": "42"}
# Entidades que la planilla trae sin NIT
PARAFISCALES = {"sena": ("899999034", "1", "SERVICIO NACIONAL DE APRENDIZAJE SENA"),
                "icbf": ("899999239", "2", "INSTITUTO COLOMBIANO DE BIENESTAR FAMILIAR ICBF")}


def smmlv(session, anio):
    return parametros.valor(session, "smmlv", anio)[0]


def auxilio_transporte(session, anio):
    return parametros.valor(session, "auxilio_transporte", anio)[0]


def valores_provisionales(session, anio):
    """Año de donde se toman el salario mínimo y el subsidio cuando los de `anio` no se han registrado, o None."""
    usados = {parametros.valor(session, clave, anio)[2] for clave in ("smmlv", "auxilio_transporte")}
    return min(usados) if usados != {anio} else None


def _auxilio_de(session, periodo, dias):
    base = auxilio_transporte(session, int(periodo[:4]))
    return (base * Decimal(min(dias, 30)) / Decimal(30)).quantize(Decimal("1"), ROUND_HALF_UP)


def dias_de_vacaciones(session, n):
    """Días de vacaciones disfrutadas en el mes: los que escribió el usuario o, si no, los que marca la PILA."""
    if n.dias_vacaciones is not None or not n.planilla_id:
        return n.dias_vacaciones or 0
    a = aporte_de(session, n)
    return a.vacaciones if a is not None and a.parcial else 0


def valor_auxilio(session, nomina):
    """Subsidio de transporte del mes, proporcional a los días trabajados."""
    return _auxilio_de(session, nomina.periodo, nomina.dias_auxilio)


def texto_auxilio(dias):
    return f"Subsidio de transporte {dias} días"


def ajustar_auxilio(session, n, dias_antes):
    """Si cambian los días con subsidio de transporte (`dias_antes`: los que había), el que calculó el programa se
    recalcula; el que el usuario escribió a mano no se toca."""
    if dias_antes == n.dias_auxilio:
        return
    for l in n.lineas:
        if (l.concepto == "auxilio_transporte" and l.descripcion == texto_auxilio(dias_antes)
                and l.valor == _auxilio_de(session, n.periodo, dias_antes)):
            l.valor, l.descripcion = valor_auxilio(session, n), texto_auxilio(n.dias_auxilio)


def tiene_derecho_auxilio(session, nomina):
    """Hasta dos salarios mínimos, inclusive (Ley 15 de 1959, art. 2): cuentan el salario de la ficha y lo que devengó en
    el mes, llevado a 30 días."""
    tope, e = 2 * smmlv(session, int(nomina.periodo[:4])), nomina.empleado
    del_mes = nomina.salario * 30 / min(nomina.dias, 30) if nomina.dias else nomina.salario
    return not e.salario_integral and (e.salario or CERO) <= tope and del_mes <= tope + TOLERANCIA


def falta_auxilio(session, n):
    """¿Tiene derecho al subsidio de transporte del mes y todavía no está en la nómina?"""
    return (not (n.sin_auxilio or n.pago_fecha) and n.empleado.con_auxilio and n.salario > 0 and n.dias_auxilio > 0
            and tiene_derecho_auxilio(session, n) and not any(l.concepto == "auxilio_transporte" for l in n.lineas))


def agregar_auxilio(session, n):
    """Agrega el subsidio de transporte a una nómina recién creada. Con los valores del año sin registrar no lo agrega:
    quedaría con los de otro año. ¿Lo agregó?"""
    if not falta_auxilio(session, n) or valores_provisionales(session, int(n.periodo[:4])):
        return False
    n.lineas.append(LineaNomina(concepto="auxilio_transporte", valor=valor_auxilio(session, n),
                                descripcion=texto_auxilio(n.dias_auxilio), automatica=True))
    session.flush()
    return True


def _techo_100(v):
    """Los aportes a seguridad social se aproximan al múltiplo de 100 superior."""
    return (Decimal(v) / 100).to_integral_value(rounding=ROUND_CEILING) * 100


def descuentos_estimados(session, empleado, salario, periodo, dias=30):
    """Salud y pensión del trabajador antes de que llegue la PILA, liquidadas como las liquida el operador: el aporte
    total aproximado al 100 superior y de ahí la parte del trabajador, más el fondo de solidaridad pensional desde
    cuatro mínimos (Ley 100 de 1993, art. 27). Devuelve (salud, pensión)."""
    minimo = smmlv(session, int(periodo[:4]))
    base = salario * PARTE_INTEGRAL if empleado.salario_integral else salario
    base = min(base, TOPE_IBC * minimo * dias / 30).quantize(Decimal("1"), ROUND_CEILING)
    mensual = base * 30 / dias / minimo  # en salarios mínimos
    # Exonerado (art. 114-1 E.T.): devenga menos de diez salarios mínimos
    if salario * 30 / dias < 10 * minimo:
        salud = _techo_100(base * Decimal("0.04"))
    else:
        salud = (_techo_100(base * Decimal("0.125")) * 4 / Decimal("12.5")).quantize(Decimal("1"))
    pension = (_techo_100(base * Decimal("0.16")) / 4).quantize(Decimal("1"))
    if mensual >= 4:
        medio = _techo_100(base * Decimal("0.005"))
        adicional = CERO if mensual < 16 else min(Decimal(int(mensual) - 15) * Decimal("0.002"), Decimal("0.01"))
        pension += 2 * medio + _techo_100(base * adicional)
    return salud, pension


def crear_a_mano(session, empleado, periodo):
    """Nómina de un mes sin PILA: salario base (proporcional en el mes de ingreso) y descuentos estimados. None si el
    empleado todavía no había ingresado."""
    if empleado.salario <= 0:
        raise ValueError(f"Indique el salario mensual de {empleado.nombre} en su ficha.")
    dias, ingreso = 30, empleado.fecha_ingreso
    if ingreso and ingreso > fin_de_mes(periodo):
        return None
    if ingreso and f"{ingreso:%Y-%m}" == periodo:
        dias = max(31 - ingreso.day, 1)
    salario = (empleado.salario * dias / 30).quantize(Decimal("1"), ROUND_HALF_UP) if dias < 30 else empleado.salario
    salud, pension = descuentos_estimados(session, empleado, salario, periodo, dias)
    n = NominaEmpleado(empleado=empleado, periodo=periodo, dias=dias, salario=salario, salud=salud, pension=pension,
                       origen="manual")
    session.add(n)
    session.flush()
    agregar_auxilio(session, n)
    contab.contabilizar_nomina(session, n)
    return n


def requiere_retencion(session, n):
    """Aviso, no cálculo: ¿la base gravable aproximada del mes pasa de donde empieza la tabla del art. 383 E.T. (95 UVT,
    y 65 desde 2027)? Base: pagos laborales sin cesantías, menos salud y pensión, menos el 25 % exento (art. 206, num. 10,
    E.T.)."""
    if any(x.concepto == "retencion" for x in n.descuentos):
        return False
    from .impuestos import uvt
    pagos = n.salario + sum((l.valor for l in n.lineas if l.concepto not in ("cesantias", "intereses_cesantias")), CERO)
    anio = int(n.periodo[:4])
    return (pagos - n.salud - n.pension) * Decimal("0.75") > parametros.retencion_salarios_desde(anio) * uvt(anio, session)


def empleado_por_documento(session, documento, nombre, tipo_doc="13"):
    t = session.query(Tercero).filter_by(nit=documento).one_or_none()
    if t is None:
        t = Tercero(nit=documento, nombre=nombre[:200] or documento, tipo_doc=tipo_doc, es_empleado=True)
        session.add(t)
        session.flush()
    else:
        t.es_empleado = True
        if tipo_doc != "13" and t.tipo_doc in (None, "13"):  # la PILA dice que no es una cédula de ciudadanía
            t.tipo_doc = tipo_doc
    e = session.query(Empleado).filter_by(tercero_id=t.id).one_or_none()
    if e is None:
        e = Empleado(tercero_id=t.id, tercero=t)
        session.add(e)
        session.flush()
    return e


def _repartir(total, pesos):
    """Reparte `total` en proporción a `pesos`, en pesos enteros y sin perder ni sobrar nada."""
    suma = sum(pesos, CERO)
    if not pesos:
        return []
    if suma <= 0:
        partes = [CERO] * len(pesos)
        partes[0] = total
        return partes
    partes = [(total * p / suma).quantize(Decimal("1"), ROUND_HALF_UP) for p in pesos]
    partes[-1] += total - sum(partes, CERO)
    return partes


# ------------------------------------------------------------------ de las planillas a la nómina

@dataclass
class Aporte:
    """Lo que las planillas de un mes dicen de un empleado, ya sumado."""
    nombre: str = ""
    tipo_doc: str = "CC"
    ibc: Decimal = CERO                 # devengado: sin los registros de licencia no remunerada
    dias: int = 0
    ausencias: int = 0                  # de esos días, los de vacaciones, incapacidad o licencia remunerada
    vacaciones: int = 0                 # y los de vacaciones (o licencia remunerada: la PILA las marca igual)
    salud: Decimal = CERO               # parte del trabajador
    pension: Decimal = CERO             # parte del trabajador, con solidaridad y voluntario
    sln_ibc: Decimal = CERO
    sln_dias: int = 0
    terceros: dict = field(default_factory=dict)    # {(subsistema, tercero_id): valor}
    planillas: list = field(default_factory=list)   # las que lo traen, en orden de pago

    @property
    def vacio(self):
        return not (self.ibc or self.salud or self.pension or self.sln_ibc)

    @property
    def parcial(self):
        """¿La ausencia es solo de una parte del mes? Marcada en todo el mes no se sabe si fueron todos los días o si el
        operador puso la marca en el único registro: se avisa y no se descuenta nada."""
        return self.ausencias < self.dias

    @property
    def sin_auxilio(self):
        return self.ausencias if self.parcial else 0


def _ibc_corregido(ibc, pension, salud, ibc_antes, pension_antes):
    """Diferencia de IBC de una corrección (planilla N) que no trae el registro anterior. El aporte pagado es solo la
    diferencia, y el IBC puede venir completo: entonces la diferencia es la que corresponde a ese aporte. Una corrección
    de tarifa, de riesgos o de caja repite el IBC y no cambia el salario.
    `salud`: la parte del trabajador (4 %); solo se usa con quien no cotiza a pensión (los pensionados)."""
    if pension:
        aporte, tasa = pension, Decimal("0.16")
    elif pension_antes or not salud:
        return CERO
    else:
        aporte, tasa = salud, Decimal("0.04")
    if abs(ibc * tasa - aporte) <= 100:
        return ibc
    if abs(ibc - ibc_antes) <= TOLERANCIA:
        return CERO
    return min(ibc, (aporte / tasa).quantize(Decimal("1"), ROUND_HALF_UP))


def _sumar_planilla(res, p, documento=None):
    """Acumula en `res` {documento: Aporte} los registros de una planilla. Varias filas del mismo empleado (vacaciones,
    incapacidad, cambio de salario van en registro aparte) se suman; los días, con tope de 30."""
    administradora = {l.codigo: l.tercero_id for l in p.lineas if l.subsistema in ("salud", "pension")}
    dias, antes = {}, {doc: (a.ibc, a.pension) for doc, a in res.items()}
    for c in p.cotizantes:
        doc = str(c["documento"])
        if documento is not None and doc != documento:
            continue
        a = res.setdefault(doc, Aporte(nombre=str(c.get("nombre") or ""), tipo_doc=c.get("tipo_doc") or "CC"))
        signo = -1 if c.get("correccion") == "A" else 1
        ibc, dias_c = contab.d(c.get("ibc")), int(c.get("dias") or 0)
        salud, pension = contab.d(c.get("salud_trabajador")), contab.d(c.get("pension_trabajador"))
        if p.tipo == "N" and not c.get("correccion"):
            ibc = _ibc_corregido(ibc, contab.d(c.get("pension")), salud, *antes.get(doc, (CERO, CERO)))
        if "SLN" in (c.get("novedades") or []):
            a.sln_ibc += signo * ibc
            a.sln_dias += signo * dias_c
        else:
            a.ibc += signo * ibc
            novedades = set(c.get("novedades") or [])
            fila = dias.setdefault(doc, [0, 0, 0])  # días, de ellos ausencias y de ellos vacaciones
            for i, cuenta in enumerate((True, novedades & AUSENCIAS, "VAC" in novedades)):
                fila[i] += signo * dias_c if cuenta else 0
        a.salud += signo * salud
        a.pension += signo * pension
        for sub, codigo, valor in (("salud", c.get("eps"), salud), ("pension", c.get("afp"), pension)):
            clave = (sub, administradora.get(codigo) if codigo else None)
            a.terceros[clave] = a.terceros.get(clave, CERO) + signo * valor
        if p not in a.planillas:
            a.planillas.append(p)
    for doc, fila in dias.items():
        a = res[doc]
        # Una corrección sin registro anterior repite los días que ya trajo la planilla ordinaria
        repetidos = p.tipo == "N" and not any(c.get("correccion") for c in p.cotizantes)
        a.dias, a.ausencias, a.vacaciones = (min(max(v, d_) if repetidos else v + d_, 30) for v, d_ in
                                             zip((a.dias, a.ausencias, a.vacaciones), fila))


def aportes_del_mes(session, periodo, documento=None, sin=None):
    """{documento: Aporte} con todas las planillas del mes trabajado cuyo detalle cuadra. `sin`: id de una planilla que
    no se cuenta. Tampoco cuentan las que quedaron en la fecha de pago porque el año estaba cerrado: no pasan por la
    nómina. Las correcciones van al final, después de lo que corrigen."""
    res = {}
    planillas = session.query(PlanillaPila).filter_by(periodo_pension=periodo).all()
    for p in sorted(planillas, key=lambda p: (p.tipo == "N", p.fecha, p.id)):
        if p.id != sin and p.causacion != "pago" and p.detalle_cuadra is not False:
            _sumar_planilla(res, p, documento)
    return {d_: a for d_, a in res.items() if not a.vacio}


def aporte_de(session, n, sin=None):
    return aportes_del_mes(session, n.periodo, n.empleado.documento, sin).get(n.empleado.documento)


def reparto_terceros(session, n, subsistema, aporte=None):
    """[(tercero, valor)] del descuento de salud o pensión: la EPS o el fondo de cada parte según las planillas del
    mes; None (el propio empleado) mientras no haya planilla. Si el usuario ajustó el descuento, la diferencia queda en
    la administradora principal."""
    total = n.salud if subsistema == "salud" else n.pension
    a = (aporte or aporte_de(session, n)) if n.planilla_id else None
    partes = {t: v for (sub, t), v in a.terceros.items() if sub == subsistema and v > 0} if a else {}
    if not partes:
        return [(None, total)]
    diferencia = total - sum(partes.values(), CERO)
    for t in sorted(partes, key=lambda t: -partes[t]):
        v = max(partes[t] + diferencia, CERO)
        diferencia += partes[t] - v
        partes[t] = v
        if not diferencia:
            break
    return list(partes.items())


def _ultimo_periodo(session, empleado, salvo=None):
    return (session.query(NominaEmpleado.periodo).filter(NominaEmpleado.empleado_id == empleado.id,
                                                         NominaEmpleado.periodo != (salvo or ""))
            .order_by(NominaEmpleado.periodo.desc()).limit(1).scalar() or "")


def salario_del_mes(session, e, a, periodo):
    """(salario del mes, salario mensual según el IBC, avisos). El IBC es el salario, salvo cuando no puede serlo:
    integral (70 %) o tope de 25 mínimos. Nunca cambia el salario de la ficha: las diferencias se avisan."""
    from .formato import pesos
    minimo, avisos, dias = smmlv(session, int(periodo[:4])), [], a.dias or 30
    base = e.salario or CERO
    mensual = (a.ibc * 30 / dias).quantize(Decimal("1"), ROUND_HALF_UP)
    if a.sln_ibc or a.sln_dias:
        avisos.append(f"{e.nombre}: tuvo licencia no remunerada (SLN, {a.sln_dias} día(s)); el IBC de ese registro "
                      f"({pesos(a.sln_ibc)}) no es salario y no se sumó a la nómina.")
    if not a.ibc:
        return CERO, base, avisos
    tope = TOPE_IBC * minimo
    en_tope = mensual >= tope - TOLERANCIA
    proporcional = (base * dias / 30).quantize(Decimal("1"), ROUND_HALF_UP)

    def cerca(x, y):
        return abs(x - y) <= TOLERANCIA
    if e.salario_integral:
        if base and cerca(mensual, min(base * PARTE_INTEGRAL, tope)):
            return proporcional, base, avisos
        completo = (mensual / PARTE_INTEGRAL).quantize(Decimal("1"), ROUND_HALF_UP)
        if base:
            avisos.append(f"{e.nombre}: el IBC ({pesos(mensual)} al mes) no es el 70 % de su salario integral "
                          f"({pesos(base)}); se tomó como salario del mes el IBC dividido en 0,7. Revíselo.")
        elif en_tope:
            avisos.append(f"{e.nombre}: el IBC está en el tope de 25 salarios mínimos; escriba su salario en la ficha.")
        return (a.ibc / PARTE_INTEGRAL).quantize(Decimal("1"), ROUND_HALF_UP), completo, avisos
    if en_tope:
        if base > mensual + TOLERANCIA:
            avisos.append(f"{e.nombre}: el IBC está en el tope de 25 salarios mínimos ({pesos(tope)}), así que se "
                          f"conservó el salario de su ficha ({pesos(base)}).")
            return proporcional, base, avisos
        avisos.append(f"{e.nombre}: el IBC está en el tope de 25 salarios mínimos ({pesos(tope)}); si gana más, "
                      "escriba el salario del mes en «Pago y ajustes» y en su ficha.")
        return a.ibc, mensual, avisos
    if base >= MINIMO_INTEGRAL * minimo and cerca(mensual, base * PARTE_INTEGRAL):
        avisos.append(f"{e.nombre}: el IBC es el 70 % del salario de su ficha ({pesos(base)}), que se conservó. Si "
                      "tiene salario integral, márquelo en su ficha.")
        return proporcional, base, avisos
    if base and not cerca(mensual, base) and periodo >= _ultimo_periodo(session, e):
        avisos.append(f"{e.nombre}: según el IBC ganó {pesos(mensual)} al mes y su ficha dice {pesos(base)}. La nómina "
                      "del mes quedó con el IBC y la ficha no se cambió; si le cambió el salario, actualícela.")
    return a.ibc, mensual, avisos


def avisos_de(session, n):
    """Avisos sobre el salario de una nómina que salió de la PILA (se muestran en la pantalla del mes)."""
    a = aporte_de(session, n) if n.planilla_id else None
    propios = salario_del_mes(session, n.empleado, a, n.periodo)[2] + aviso_ausencias(n, a) if a else []
    return propios + aviso_aportes_2027(session, n)


def salud_trabajador_2027(session, n):
    """(tarifa, valor) de la salud a cargo del trabajador desde 2027 (art. 204 de la Ley 100 de 1993, modificado por el art. 25
    de la Ley 2646 de 2026), o None si la nómina es anterior o el trabajador no devenga más de tres salarios mínimos."""
    if n.periodo < "2027-01" or not n.dias:
        return None
    minimo, mes = smmlv(session, int(n.periodo[:4])), Decimal(30) / min(n.dias, 30)
    if n.salario * mes <= 3 * minimo + TOLERANCIA:
        return None
    ibc = n.salario * PARTE_INTEGRAL if n.empleado.salario_integral else n.salario
    ibc = min(ibc, TOPE_IBC * minimo / mes)
    tarifa = next(t for hasta, t in SALUD_TRABAJADOR_2027 if ibc * mes <= hasta * minimo + TOLERANCIA)
    return tarifa, (ibc * tarifa / 100).quantize(Decimal("1E2"), ROUND_CEILING).quantize(Decimal("1"))


def aviso_aportes_2027(session, n):
    """El programa todavía no liquida ni reparte la salud, el SENA y el ICBF de quien devenga más de tres mínimos con las
    reglas de 2027 (arts. 23 y 25 de la Ley 2646 de 2026). Sin PILA, avisa hasta que el descuento sea el de la ley. Con PILA
    avisa siempre, también si ya se pagó: la planilla cambia el descuento y el gasto del empleador."""
    from .formato import pesos
    if (salud := salud_trabajador_2027(session, n)) is None:
        return []
    tarifa, valor = salud
    if not n.planilla_id and abs(n.salud - valor) <= TOLERANCIA:
        return []
    texto = (f"{n.empleado.nombre} devenga más de tres salarios mínimos. Desde 2027 le corresponde pagar de salud el "
             f"{str(tarifa).replace('.', ',')} % de su base de cotización, unos {pesos(valor)} (Ley 2646 de 2026, art. 25), y "
             f"la nómina tiene {pesos(n.salud)}. El programa todavía no hace ese cálculo: si es distinto, corríjalo en «Pago y "
             "ajustes».")
    if n.planilla_id:
        texto += (" La salud de la PILA suma lo del trabajador y lo del empleador, así que el gasto del empleador de esa "
                  "planilla también puede estar mal repartido: revíselo con su contador.")
    return [texto]


def aviso_ausencias(n, a):
    """Días de vacaciones, incapacidad o licencia que trae la PILA, mientras la nómina esté sin pagar."""
    if n.pago_fecha or not a.ausencias or not any(l.concepto == "auxilio_transporte" for l in n.lineas):
        return []
    if a.parcial and n.dias_sin_auxilio == a.ausencias:
        return []  # ya se descontaron y se ven en «Días sin subsidio»
    cuantos = f"{a.ausencias} día(s)" if a.parcial else "el mes completo"
    return [f"{n.empleado.nombre}: la PILA marca {cuantos} con vacaciones, incapacidad o licencia, y por esos días no se "
            f"paga subsidio de transporte. La nómina lo tiene por {n.dias_auxilio} días: si no es correcto, escriba los "
            "«Días sin subsidio» en «Pago y ajustes»."]


def salario_segun_pila(session, n):
    """Salario mensual que resulta de la PILA del mes, para llevarlo a la ficha con un clic; None si ya es el mismo."""
    a = aporte_de(session, n) if n.planilla_id else None
    if a is None or not a.ibc:
        return None
    mensual = salario_del_mes(session, n.empleado, a, n.periodo)[1]
    return mensual if abs(mensual - n.empleado.salario) > TOLERANCIA else None


def _valores(session, e, a, periodo):
    if a is None:
        return CERO, CERO, CERO
    return salario_del_mes(session, e, a, periodo)[0], a.salud, a.pension


def _aplicar(session, n, a, antes=None, reponer=False):
    """Lleva a la nómina lo que dicen las planillas. Si el usuario la había ajustado, conserva su ajuste y solo suma la
    diferencia entre lo que decían antes las planillas y lo que dicen ahora. `reponer`: también los días sin subsidio que
    haya escrito el usuario."""
    dias = n.dias_auxilio
    nuevos = _valores(session, n.empleado, a, n.periodo)
    if n.ajustada:
        previos = _valores(session, n.empleado, antes, n.periodo)
        n.salario, n.salud, n.pension = (max(actual + nuevo - viejo, CERO) for actual, nuevo, viejo in
                                         zip((n.salario, n.salud, n.pension), nuevos, previos))
    else:
        n.salario, n.salud, n.pension = nuevos
        n.dias = a.dias or (30 if a.ibc else 0)
    a_mano = any(l.concepto == "auxilio_transporte" and not l.automatica for l in n.lineas)
    if not (n.pago_fecha or a_mano) and (reponer or (n.dias_sin_auxilio or 0) == (antes.sin_auxilio if antes else 0)):
        n.dias_sin_auxilio = a.sin_auxilio
    n.planilla_id = a.planillas[0].id
    session.flush()
    ajustar_auxilio(session, n, dias)
    session.flush()
    contab.contabilizar_nomina(session, n, a)


def planillas_que_se_mueven(session, periodo, eliminada=None):
    """Planillas ya registradas en su fecha de pago (año cerrado) cuyos asientos pueden cambiar al registrar otra del
    mes `periodo` o al eliminar `eliminada`: si el año se reabrió, las de ese mes pasan a él; si se elimina una de un
    año cerrado, las demás de ese año se vuelven a calcular."""
    q = session.query(PlanillaPila).filter_by(causacion="pago")
    if eliminada is not None:
        if eliminada.causacion != "pago":
            return []
        q = q.filter(PlanillaPila.periodo_pension.like(f"{periodo[:4]}-%"), PlanillaPila.id != eliminada.id)
    elif contab.anio_cerrado(session, int(periodo[:4])):
        return []
    else:
        q = q.filter_by(periodo_pension=periodo)
    return q.order_by(PlanillaPila.fecha, PlanillaPila.id).all()


def pasar_a_su_mes(session, periodo, avisos=None, recien_creados=None):
    """Año reabierto: las planillas del mes que se habían registrado en su fecha de pago pasan a causarse en su mes y a
    la nómina, para que la que se va a registrar se sume a ellas y nada quede contado dos veces."""
    for p in planillas_que_se_mueven(session, periodo):
        p.causacion = "mes"
        session.flush()
        contab.contabilizar_pila(session, p)
        if avisos is not None:
            avisos.append(f"La planilla {p.numero} se había registrado con {periodo[:4]} cerrado; como ese año ya está "
                          f"abierto, sus aportes pasaron a {periodo} y a la nómina de ese mes.")
        desde_pila(session, p, avisos, recien_creados)


def desde_pila(session, planilla, avisos=None, recien_creados=None):
    """Arma (o vuelve a calcular) la nómina del mes trabajado de cada cotizante de la planilla y la contabiliza.
    `avisos`: lista donde se agregan los mensajes para el usuario. `recien_creados`: ids de los empleados creados en
    esta misma carga, que sí toman el salario de la planilla más reciente."""
    avisos = [] if avisos is None else avisos
    recien_creados = set() if recien_creados is None else recien_creados
    periodo = planilla.periodo_pension
    if contab.anio_cerrado(session, int(periodo[:4])):
        avisos.append(f"El año {periodo[:4]} ya está cerrado: la planilla {planilla.numero} se registró en su fecha de "
                      f"pago, con los aportes del empleador de {periodo} como gasto de ese día, y la nómina de "
                      f"{periodo} no se tocó.")
        return []
    if planilla.detalle_cuadra is False:
        avisos.append(f"Planilla {planilla.numero}: el detalle por cotizante no se pudo usar, así que no se armó la "
                      f"nómina de {periodo}. Créela a mano en Nómina con lo descontado a cada empleado.")
        return []
    documentos = {str(c["documento"]) for c in planilla.cotizantes}
    ahora, antes = aportes_del_mes(session, periodo), aportes_del_mes(session, periodo, sin=planilla.id)
    res = []
    for doc in sorted(documentos & set(ahora)):
        a = ahora[doc]
        e = empleado_por_documento(session, doc, a.nombre, TIPOS_DOC.get(a.tipo_doc, "13"))
        if not e.salario:
            recien_creados.add(e.id)
        elif not e.activo and periodo > _ultimo_periodo(session, e, periodo):
            avisos.append(f"{e.nombre} está marcado como retirado y aparece en la planilla de {periodo}; si volvió a "
                          "la empresa, actívelo en su ficha.")
        n = session.query(NominaEmpleado).filter_by(empleado_id=e.id, periodo=periodo).one_or_none()
        nueva = n is None
        if nueva:
            n = NominaEmpleado(empleado=e, periodo=periodo, dias=a.dias, origen="pila")
            session.add(n)
        elif n.planilla_id is None:
            n.origen = "manual"
            n.previo = json.dumps({k: str(getattr(n, k) or 0)
                                   for k in ("dias", "salario", "salud", "pension", "dias_sin_auxilio")})
        elif planilla.tipo != "N":
            avisos.append(f"{e.nombre} ya estaba en otra planilla de {periodo}: se sumó lo que agrega la "
                          f"{planilla.numero}. Revise la nómina del mes.")
        if e.id in recien_creados and a.ibc and periodo >= _ultimo_periodo(session, e, periodo):
            e.salario = CERO
            e.salario = salario_del_mes(session, e, a, periodo)[1]
        avisos += salario_del_mes(session, e, a, periodo)[2]
        _aplicar(session, n, a, antes.get(doc))
        avisos += aviso_aportes_2027(session, n)
        if nueva and agregar_auxilio(session, n):
            contab.contabilizar_nomina(session, n, a)
        avisos += aviso_ausencias(n, a)
        res.append(n)
    return res


def recalcular(session, n):
    """Descarta los ajustes a mano y vuelve a tomar de las planillas del mes el salario y los descuentos."""
    a = aporte_de(session, n)
    if a is None:
        raise ValueError("Ese empleado no está en ninguna planilla de este mes.")
    n.ajustada = False
    _aplicar(session, n, a, reponer=True)


def quitar_pila(session, planilla):
    """Antes de eliminar una planilla, vuelve a calcular las nóminas de su mes con las que quedan. Una nómina creada a
    mano antes de la planilla recupera sus valores; la que nació de la planilla se borra, salvo que ya tenga pagos o
    pagos adicionales. Devuelve (conservadas, borradas)."""
    conservadas, borradas = [], 0
    periodo = planilla.periodo_pension
    if planilla.causacion == "pago":  # el año del mes trabajado estaba cerrado: no se tocó su nómina
        contab.recontabilizar_pilas_anio_cerrado(session, int(periodo[:4]), sin=[planilla.id])
        return conservadas, borradas
    documentos = {str(c["documento"]) for c in planilla.cotizantes}
    ahora, sin = aportes_del_mes(session, periodo), aportes_del_mes(session, periodo, sin=planilla.id)
    for n in session.query(NominaEmpleado).filter_by(periodo=periodo).all():
        doc = n.empleado.documento
        if n.planilla_id is None or (doc not in documentos and n.planilla_id != planilla.id):
            continue
        if doc in sin:
            _aplicar(session, n, sin[doc], ahora.get(doc))
            continue
        agregadas = [l for l in n.lineas if not l.automatica]  # el subsidio que puso el programa se va con la nómina
        if n.origen != "manual" and not (agregadas or n.descuentos or n.pago_fecha):
            contab.borrar_asientos(session, f"nomina:{n.id}")
            session.delete(n)
            borradas += 1
            continue
        if n.previo and not n.ajustada:
            dias, previo = n.dias_auxilio, json.loads(n.previo)
            n.dias, n.dias_sin_auxilio = int(previo["dias"]), int(previo.get("dias_sin_auxilio", 0))
            n.salario, n.salud, n.pension = (Decimal(previo[k]) for k in ("salario", "salud", "pension"))
            ajustar_auxilio(session, n, dias)
        n.planilla_id, n.previo, n.ajustada, n.origen = None, None, False, "manual"
        session.flush()
        contab.contabilizar_nomina(session, n)
        conservadas.append(n)
    session.flush()
    return conservadas, borradas


# ------------------------------------------------------------------ planillas

def tercero_administradora(session, nit_con_dv, nombre, subsistema=None):
    """La administradora (EPS, AFP, ARL, caja) como tercero; se crea si no existe. El SENA y el ICBF vienen en la
    planilla sin NIT."""
    if not nit_con_dv:
        if subsistema not in PARAFISCALES:
            return None
        nit, dv, nombre = PARAFISCALES[subsistema]
    else:
        nit, _, dv = nit_con_dv.partition("-")
    t = session.query(Tercero).filter_by(nit=nit).one_or_none()
    if t is None:
        t = Tercero(nit=nit, dv=dv or None, nombre=nombre[:200], tipo_doc="31", es_proveedor=True)
        session.add(t)
        session.flush()
    return t.id


def reparar_planillas_170(session):
    """Bases de la 1.7.0: el gasto de los aportes del empleador quedó en la fecha de pago y los descuentos de la nómina a
    nombre del empleado. Lleva cada planilla ya registrada al esquema de causación, sin tocar años cerrados ni las
    declaraciones (los aportes no entran en el IVA ni en el SIMPLE): corre la fecha de bloqueo y la restituye.
    Es idempotente: las que ya pasaron tienen `causacion`. Devuelve los números de las planillas reparadas."""
    from .db import soltar_bloqueo
    for l in session.query(LineaPila).filter(LineaPila.tercero_id.is_(None), LineaPila.subsistema.in_(PARAFISCALES)):
        # Aun en años cerrados: es un dato de la planilla para la exógena, no cambia asientos
        l.tercero_id = tercero_administradora(session, None, l.nombre, l.subsistema)
    pendientes = [p for p in session.query(PlanillaPila).filter(PlanillaPila.causacion.is_(None))
                  .order_by(PlanillaPila.fecha, PlanillaPila.id)
                  if not contab.anio_cerrado(session, p.fecha_causacion.year)
                  and not contab.anio_cerrado(session, p.fecha.year)]
    datos = [(p.id, p.archivo) for p in pendientes]
    soltar_bloqueo(session)  # leer los PDF no debe retener la base
    leidas = {i: _releer(archivo) for i, archivo in datos}
    reparadas = []
    meses = {}
    for p in pendientes:
        meses.setdefault(p.periodo_pension, []).append(p)
    for periodo, planillas in sorted(meses.items()):
        numeros = [p.numero for p in planillas]
        try:
            fechas = [fin_de_mes(periodo)] + [p.fecha for p in planillas]
            with contab.bloqueo_movido(session, fechas, True), session.begin_nested():
                _reparar_mes(session, periodo, planillas, leidas)
            session.commit()
            reparadas += numeros
        except Exception as e:  # noqa: BLE001 — una planilla que no se pueda pasar no impide las demás ni el arranque
            session.rollback()
            print(f"[actualización] la(s) planilla(s) {', '.join(numeros)} no se pudieron pasar a causación: {e}")
    return reparadas


def _releer(archivo):
    """La planilla leída otra vez de su PDF, para completar datos que la 1.7.0 no guardaba. None si no se puede."""
    from . import archivos, pila
    try:
        return pila.leer_pila(archivos.ruta_absoluta(archivo).read_bytes()) if archivo else None
    except Exception:  # noqa: BLE001 — sin el PDF se usa el detalle guardado
        return None


def _reparar_mes(session, periodo, planillas, leidas):
    anteriores = {}  # {documento: valores que dejó la 1.7.0}: el último registro de la última planilla
    for p in sorted(planillas, key=lambda p: p.id):
        filas = [c for c in p.cotizantes if contab.d(c.get("ibc")) > 0]
        salud = _repartir(p.suma("trabajador", "salud"), [contab.d(c.get("salud")) for c in filas])
        pension = _repartir(p.suma("trabajador", "pension"), [contab.d(c.get("pension")) for c in filas])
        for c, s_, p_ in zip(filas, salud, pension):
            anteriores[str(c["documento"])] = (contab.d(c["ibc"]), int(c.get("dias") or 30), s_, p_)
    for p in planillas:
        leida = leidas.get(p.id)
        if leida is not None and leida.numero == p.numero and leida.total == p.total:
            _completar(p, leida)
        else:
            _completar_sin_pdf(p)
        p.causacion = "mes"
    session.flush()
    for p in planillas:
        contab.contabilizar_pila(session, p)
    aportes = aportes_del_mes(session, periodo)
    for n in session.query(NominaEmpleado).filter_by(periodo=periodo).all():
        a = aportes.get(n.empleado.documento)
        if n.planilla_id is None or a is None:
            continue
        nace = min(p.creado for p in a.planillas)
        n.origen = n.origen or ("manual" if n.creado and nace and n.creado < nace else "pila")
        sin_cambios = anteriores.get(n.empleado.documento) == (n.salario, n.dias, n.salud, n.pension)
        if sin_cambios:
            _aplicar(session, n, a)
        else:  # el usuario la había ajustado: se respeta
            n.ajustada = True
            session.flush()
            contab.contabilizar_nomina(session, n)


def _completar(p, leida):
    p.tipo, p.exonerado, p.detalle_cuadra = leida.tipo, leida.exonerado, leida.detalle_cuadra
    p.detalle = json.dumps([c.registro() for c in leida.cotizantes], ensure_ascii=False)
    nuevas = {(l.subsistema, l.codigo): l for l in leida.lineas}
    for l in p.lineas:
        x = nuevas.get((l.subsistema, l.codigo))
        if x is not None and x.total == l.total:
            l.empleador, l.trabajador = x.empleador, x.trabajador
            l.voluntario = x.voluntario_afiliado + x.voluntario_aportante


def _completar_sin_pdf(p):
    """Sin el PDF, reparte lo pagado por cada subsistema entre los cotizantes guardados, como hacía la 1.7.0, y
    reconoce la administradora cuando hay una sola."""
    filas = p.cotizantes
    if not filas:
        p.detalle_cuadra = False
        return
    for sub, codigo in (("salud", "eps"), ("pension", "afp")):
        codigos = [l.codigo for l in p.lineas if l.subsistema == sub]
        for c, v in zip(filas, _repartir(p.suma("trabajador", sub), [contab.d(c.get(sub)) for c in filas])):
            c[f"{sub}_trabajador"] = str(v)
            c[codigo] = codigos[0] if len(codigos) == 1 else None
    p.detalle, p.detalle_cuadra = json.dumps(filas, ensure_ascii=False), True
