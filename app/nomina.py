"""Nómina: salario de cada empleado tomado de la PILA, pagos adicionales y descuentos del trabajador.

La PILA que se paga en un mes liquida los aportes del mes anterior para los dependientes (el periodo de pensión): el
IBC de cada cotizante es su salario devengado en ese mes, proporcional a los días. Con esa información se arma la
nómina del mes trabajado: salario (gasto), salud y pensión descontadas al trabajador (retenciones que cancela el
pago de la PILA) y neto por pagar. Los descuentos se reparten entre los cotizantes a partir de lo que la planilla pagó
por cuenta del trabajador, de modo que la retención de nómina y el pago de la PILA cuadran al peso.
"""
from decimal import ROUND_HALF_UP, Decimal

from . import config as cfg
from . import contab
from .models import CERO, Empleado, NominaEmpleado, Tercero


def _anual(session, clave, tabla, anio):
    valor = contab.config(session, f"{clave}_{anio}")
    if valor:
        return contab.d(valor)
    return Decimal(tabla.get(anio) or tabla[max(tabla)])


def smmlv(session, anio):
    return _anual(session, "smmlv", cfg.SMMLV, anio)


def auxilio_transporte(session, anio):
    return _anual(session, "auxilio_transporte", cfg.AUXILIO_TRANSPORTE, anio)


def valor_auxilio(session, nomina):
    """Subsidio de transporte del mes, proporcional a los días trabajados."""
    base = auxilio_transporte(session, int(nomina.periodo[:4]))
    return (base * Decimal(min(nomina.dias, 30)) / Decimal(30)).quantize(Decimal("1"), ROUND_HALF_UP)


def tiene_derecho_auxilio(session, nomina):
    """Hasta dos salarios mínimos (Ley 15 de 1959, art. 2)."""
    base = nomina.empleado.salario or nomina.salario
    return base <= 2 * smmlv(session, int(nomina.periodo[:4]))


def empleado_por_documento(session, documento, nombre, tipo_doc="13"):
    t = session.query(Tercero).filter_by(nit=documento).one_or_none()
    if t is None:
        t = Tercero(nit=documento, nombre=nombre[:200] or documento, tipo_doc=tipo_doc, es_empleado=True)
        session.add(t)
        session.flush()
    elif not t.es_empleado:
        t.es_empleado = True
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


def desde_pila(session, planilla, cotizantes):
    """Arma (o actualiza) la nómina del mes trabajado de cada cotizante de la planilla y la contabiliza.
    `cotizantes`: lista de dicts o de pila.CotizanteLeido (documento, nombre, ibc, dias, pension, salud)."""
    def campo(c, k):
        return c[k] if isinstance(c, dict) else getattr(c, k)
    filas = [c for c in cotizantes if contab.d(campo(c, "ibc")) > 0]
    if not filas:
        return []
    salud = _repartir(planilla.suma("trabajador", "salud"), [contab.d(campo(c, "salud")) for c in filas])
    pension = _repartir(planilla.suma("trabajador", "pension"), [contab.d(campo(c, "pension")) for c in filas])
    res = []
    for c, s_, p_ in zip(filas, salud, pension):
        e = empleado_por_documento(session, str(campo(c, "documento")), str(campo(c, "nombre")))
        ibc, dias = contab.d(campo(c, "ibc")), int(campo(c, "dias") or 30)
        mensual = (ibc * Decimal(30) / Decimal(dias)).quantize(Decimal("1"), ROUND_HALF_UP) if dias else ibc
        e.salario = mensual
        e.activo = True
        n = session.query(NominaEmpleado).filter_by(empleado_id=e.id, periodo=planilla.periodo_pension).one_or_none()
        if n is None:
            n = NominaEmpleado(empleado=e, periodo=planilla.periodo_pension)
            session.add(n)
        n.salario, n.dias, n.salud, n.pension, n.planilla_id = ibc, dias, s_, p_, planilla.id
        session.flush()
        contab.contabilizar_nomina(session, n)
        res.append(n)
    return res


def quitar_pila(session, planilla):
    """Al eliminar una planilla: se borran las nóminas que salieron de ella y no tienen pagos ni pagos adicionales;
    las demás se conservan (ya no dependen de la planilla) y se devuelven para avisar."""
    conservadas = []
    for n in session.query(NominaEmpleado).filter_by(planilla_id=planilla.id).all():
        if n.lineas or n.pago_fecha:
            n.planilla_id = None
            conservadas.append(n)
        else:
            contab.borrar_asientos(session, f"nomina:{n.id}")
            session.delete(n)
    return conservadas
