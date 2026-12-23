"""Generación de asientos contables a partir de los documentos.

Cada documento (factura, recaudo, gasto, pago) es dueño de sus asientos, identificados por
`origen`. Al crear o editar un documento se regeneran; al borrarlo, se eliminan.
"""
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import func, or_

from .models import CERO, Asiento, Config, Movimiento, PagoImpuesto

TOPE_VALOR = Decimal("1e13")  # SQLite guarda los montos como REAL de 64 bits: por debajo de 10 billones conserva los centavos

# Cuentas usadas por los asientos automáticos
CTA_CLIENTES = "130505"
CTA_INGRESOS = "415595"
CTA_DEVOLUCIONES = "417505"
CTA_IVA_GENERADO = "240805"
CTA_IVA_DESCONTABLE = "240810"
CTA_IVA_PAGADO_2593 = "240815"
CTA_RETEIVA = "135517"
CTA_ANTICIPO_SIMPLE = "135595"
CTA_SIMPLE_POR_PAGAR = "240405"
CTA_GASTO_SIMPLE = "540505"
CTA_PROVEEDORES = "220505"
CTA_ANTICIPOS_CLIENTES = "280505"
CTA_SOCIOS = "235505"
CTA_CAJA = "110505"
CTA_PARTICIPACION_POR_COBRAR = "138010"
CTA_INGRESOS_PARTICIPACION = "415510"
CTA_GASTOS_BANCARIOS = "530505"  # GMF y cargos que el banco descuenta de los rendimientos

TIPOS_ASIENTO = {
    "FV": "Factura de venta",
    "NC": "Nota crédito venta",
    "ND": "Nota débito venta",
    "RI": "Retención de IVA",
    "RC": "Recibo de caja",
    "CA": "Cruce de anticipo",
    "FC": "Gasto / compra",
    "CE": "Comprobante de egreso",
    "IM": "Pago de impuestos",
    "CP": "Cuentas en participación",
    "SS": "Planilla de seguridad social (PILA)",
    "NM": "Nómina",
    "AJ": "Ajuste / manual",
    "CI": "Cierre de ejercicio",
}


class ErrorContable(Exception):
    pass


class PeriodoBloqueado(ErrorContable):
    """La fecha está en un periodo ya declarado: se puede registrar con permiso expreso (ver bloqueo_movido)."""


def d(valor) -> Decimal:
    if valor is None or valor == "":
        return CERO
    if isinstance(valor, Decimal):
        if abs(valor) >= TOPE_VALOR:
            raise ValueError(f"'{valor}' es un valor demasiado grande (el máximo es 9.999.999.999.999).")
        return valor
    if isinstance(valor, str):
        valor = valor.replace("$", "").replace(" ", "").strip() or "0"
        # Formato colombiano 1.234.567,89 -> 1234567.89; "1.234.567" o "250.000" -> miles
        if "," in valor:
            valor = valor.replace(".", "").replace(",", ".")
        elif valor.count(".") > 1 or (valor.count(".") == 1 and len(valor.split(".")[1]) == 3):
            valor = valor.replace(".", "")
    res = Decimal(str(valor))
    if not res.is_finite():
        raise ValueError(f"'{valor}' no es un número.")
    if abs(res) >= TOPE_VALOR:
        raise ValueError(f"'{valor}' es un valor demasiado grande (el máximo es 9.999.999.999.999).")
    return res


def redondear(valor, unidad="0.01") -> Decimal:
    return d(valor).quantize(Decimal(unidad), rounding=ROUND_HALF_UP)


def config(session, clave, defecto=None):
    c = session.get(Config, clave)
    return c.valor if c and c.valor not in (None, "") else defecto


def set_config(session, clave, valor):
    c = session.get(Config, clave)
    if c is None:
        c = Config(clave=clave)
        session.add(c)
    c.valor = valor


def periodo_bloqueado_hasta(session):
    """Fecha hasta la cual la contabilidad está cerrada (se fija al pagar el 2593 o al cerrar el año)."""
    valor = config(session, "periodo_bloqueado_hasta")
    try:
        return date.fromisoformat(valor) if valor else None
    except ValueError:
        return None


def verificar_periodo(session, fecha, forzar=False, incluso_anio_cerrado=False):
    """Rechaza movimientos en el periodo bloqueado por declaración (que `forzar` sí puede saltar: causaciones y
    pagos de impuestos) y en un año ya cerrado, que solo saltan el cierre y la reapertura del año
    (`incluso_anio_cerrado`): un asiento más en un año cerrado deja su cierre incompleto y descuadra el balance."""
    if not fecha:
        return
    tope = periodo_bloqueado_hasta(session)
    if not forzar and tope and fecha <= tope:
        raise PeriodoBloqueado(
            f"El periodo hasta el {tope:%d/%m/%Y} está bloqueado porque ya se declaró. "
            "Para corregirlo cambie la fecha de bloqueo en Configuración.")
    if incluso_anio_cerrado:
        return
    if anio_cerrado(session, fecha.year):
        raise ErrorContable(f"El año {fecha.year} ya está cerrado: su asiento de cierre quedaría incompleto. "
                            "Reábralo en Contabilidad → Cierre del ejercicio, registre el movimiento y vuelva a cerrarlo.")


def anio_cerrado(session, anio) -> bool:
    """¿El año ya tiene su asiento de cierre?"""
    return session.query(Asiento.id).filter_by(origen=f"cierre:{anio}").first() is not None


def _siguiente_numero(session, tipo):
    return (session.query(func.max(Asiento.numero)).filter(Asiento.tipo == tipo).scalar() or 0) + 1


def guardar_asiento(session, *, origen, tipo, fecha, descripcion, tercero_id, lineas, asiento=None, forzar=False,
                    incluso_anio_cerrado=False):
    """Crea o reemplaza el asiento (origen, tipo). `lineas`: (cuenta, débito, crédito, tercero_id, detalle).

    Las líneas con valor cero se omiten; si no queda ninguna, el asiento se elimina.
    Rechaza fechas dentro de un periodo bloqueado, salvo `forzar` (cierres y causaciones), y dentro de un año
    cerrado, salvo `incluso_anio_cerrado` (el propio asiento de cierre). Ver verificar_periodo.
    """
    lineas = [(c, redondear(db), redondear(cr), t, det) for c, db, cr, t, det in lineas
              if redondear(db) != 0 or redondear(cr) != 0]
    if asiento is None and origen is not None:
        asiento = session.query(Asiento).filter_by(origen=origen, tipo=tipo).one_or_none()
    if asiento is None and not lineas:
        return None  # no había asiento y no hay nada que registrar: no toca el periodo
    if asiento is not None and asiento.fecha == fecha and asiento.tercero_id == tercero_id:
        actuales = [(l.cuenta, l.debito, l.credito, l.tercero_id) for l in asiento.lineas]
        if actuales == [(c, db, cr, t) for c, db, cr, t, _ in lineas]:
            # Nada cambió en cuentas ni valores: solo se actualizan los textos, sin contar como modificación
            # del periodo (referencia de un recaudo, descripción de un gasto, notas de una factura).
            asiento.descripcion = descripcion[:250]
            for l, (_, _, _, _, det) in zip(asiento.lineas, lineas):
                l.descripcion = det or None
            return asiento
    if asiento is not None:
        verificar_periodo(session, asiento.fecha, forzar, incluso_anio_cerrado)
    if not lineas:
        session.delete(asiento)
        return None
    verificar_periodo(session, fecha, forzar, incluso_anio_cerrado)
    total_d = sum(l[1] for l in lineas)
    total_c = sum(l[2] for l in lineas)
    if total_d != total_c:
        raise ErrorContable(f"El asiento {tipo} '{descripcion}' no cuadra: débitos {total_d} ≠ créditos {total_c}")
    if asiento is None:
        asiento = Asiento(tipo=tipo, numero=_siguiente_numero(session, tipo), origen=origen)
        session.add(asiento)
    asiento.fecha = fecha
    asiento.descripcion = descripcion[:250]
    asiento.tercero_id = tercero_id
    asiento.lineas.clear()
    session.flush()
    for cuenta, debito, credito, tercero, detalle in lineas:
        asiento.lineas.append(Movimiento(cuenta=cuenta, debito=debito, credito=credito,
                                         tercero_id=tercero, descripcion=(detalle or None)))
    session.flush()
    return asiento


def borrar_asientos(session, origen, forzar=False, incluso_anio_cerrado=False):
    for a in session.query(Asiento).filter_by(origen=origen).all():
        verificar_periodo(session, a.fecha, forzar, incluso_anio_cerrado)
        session.delete(a)
    session.flush()


# ------------------------------------------------------------------ ventas

def contabilizar_venta(session, doc):
    origen = f"venta:{doc.id}"
    t = doc.cliente_id
    ingreso = doc.total - doc.iva
    desc = f"{doc.tipo} {doc.numero} {doc.cliente.nombre if doc.cliente else ''}".strip()
    if doc.anulada:
        borrar_asientos(session, origen)
        return
    if doc.tipo == "NC":
        lineas = [
            (CTA_DEVOLUCIONES, ingreso, 0, t, desc),
            (CTA_IVA_GENERADO, doc.iva, 0, t, desc),
            (CTA_CLIENTES, 0, doc.total, t, desc),
        ]
    else:
        lineas = [
            (CTA_CLIENTES, doc.total, 0, t, desc),
            (CTA_INGRESOS, 0, ingreso, t, desc),
            (CTA_IVA_GENERADO, 0, doc.iva, t, desc),
        ]
    guardar_asiento(session, origen=origen, tipo=doc.tipo, fecha=doc.fecha, descripcion=desc,
                    tercero_id=t, lineas=lineas)

    if doc.tipo == "NC":
        # La NC reversa la parte de la reteIVA de la factura que excede la del IVA que sigue vigente, en su fecha
        # (o en la de la retención, si el cliente la practicó después de la NC).
        rev = doc.reteiva_reversada or CERO
        guardar_asiento(session, origen=origen, tipo="RI", fecha=doc.fecha_reversion,
                        descripcion=f"Reversión reteIVA {doc.numero}", tercero_id=t,
                        lineas=[(CTA_CLIENTES, rev, 0, t, None), (CTA_RETEIVA, 0, rev, t, None)])
        return
    rete = doc.reteiva_valor if doc.reteiva_aplica else CERO
    guardar_asiento(session, origen=origen, tipo="RI", fecha=doc.reteiva_fecha or doc.fecha,
                    descripcion=f"ReteIVA {doc.numero}", tercero_id=t,
                    lineas=[(CTA_RETEIVA, rete, 0, t, None), (CTA_CLIENTES, 0, rete, t, None)])


def contabilizar_recaudo(session, rec):
    t = rec.cliente_id
    desc = f"Recaudo {rec.cliente.nombre if rec.cliente else ''} {rec.referencia or ''}".strip()
    lineas = [(rec.banco.cuenta, rec.valor, 0, t, desc)]
    for ap in rec.aplicaciones:
        lineas.append((CTA_CLIENTES, 0, ap.valor, t, f"Abono {ap.documento.numero}"))
    if rec.anticipo_inicial > 0:  # lo cruzado después con facturas tiene su propio asiento (cruce:<id>)
        lineas.append((CTA_ANTICIPOS_CLIENTES, 0, rec.anticipo_inicial, t, "Saldo sin aplicar"))
    guardar_asiento(session, origen=f"recaudo:{rec.id}", tipo="RC", fecha=rec.fecha, descripcion=desc,
                    tercero_id=t, lineas=lineas)


def contabilizar_cruce_anticipo(session, c):
    """Aplicación de un anticipo de cliente a una factura, en la fecha del cruce: Dr 280505 / Cr 130505."""
    t = c.recaudo.cliente_id
    desc = f"Cruce anticipo {c.documento.numero} {c.recaudo.cliente.nombre if c.recaudo.cliente else ''}".strip()
    guardar_asiento(session, origen=f"cruce:{c.id}", tipo="CA", fecha=c.fecha, descripcion=desc, tercero_id=t,
                    lineas=[(CTA_ANTICIPOS_CLIENTES, c.valor, 0, t, f"Anticipo del recaudo del {c.recaudo.fecha:%d/%m/%Y}"),
                            (CTA_CLIENTES, 0, c.valor, t, f"Abono {c.documento.numero}")])


def contabilizar_otro_ingreso(session, oi):
    """Dr banco (neto) y Dr gastos bancarios (descuentos) contra Cr la cuenta de ingreso elegida (valor bruto)."""
    desc = f"{oi.concepto} {oi.referencia or ''}".strip()
    lineas = [(oi.banco.cuenta, oi.neto, 0, oi.tercero_id, desc),
              (CTA_GASTOS_BANCARIOS, oi.descuentos, 0, oi.tercero_id, "Descuentos del banco (GMF, cargos)"),
              (oi.cuenta, 0, oi.valor, oi.tercero_id, desc)]
    guardar_asiento(session, origen=f"otroingreso:{oi.id}", tipo="RC", fecha=oi.fecha, descripcion=desc,
                    tercero_id=oi.tercero_id, lineas=lineas)


def contabilizar_certificacion_participacion(session, c):
    """Ingreso certificado por el socio gestor: Dr cuenta por cobrar al gestor / Cr ingresos por cuentas en
    participación. Sin IVA: el gestor lo factura y lo declara."""
    t = c.contrato.gestor_id
    desc = f"Cuentas en participación {c.contrato.nombre} {c.referencia or ''}".strip()
    lineas = [(CTA_PARTICIPACION_POR_COBRAR, c.valor, 0, t, desc), (CTA_INGRESOS_PARTICIPACION, 0, c.valor, t, desc)]
    guardar_asiento(session, origen=f"participacion:{c.id}", tipo="CP", fecha=c.fecha, descripcion=desc,
                    tercero_id=t, lineas=lineas)


def contabilizar_pago_participacion(session, p):
    """Transferencia del gestor: Dr banco / Cr cuenta por cobrar al gestor."""
    c = p.certificacion
    t = c.contrato.gestor_id
    desc = f"Pago cuentas en participación {c.contrato.nombre} {p.referencia or ''}".strip()
    lineas = [(p.banco.cuenta, p.valor, 0, t, desc), (CTA_PARTICIPACION_POR_COBRAR, 0, p.valor, t, desc)]
    guardar_asiento(session, origen=f"pagoparticipacion:{p.id}", tipo="RC", fecha=p.fecha, descripcion=desc,
                    tercero_id=t, lineas=lineas)


# Aportes de la PILA: el gasto del empleador, por subsistema, se causa el último día del mes trabajado contra el pasivo
# con cada administradora; ese pasivo también recibe lo que la nómina le descuenta al trabajador, y el pago de la
# planilla lo cancela.
CUENTAS_PILA = {"pension": "510570", "salud": "510569", "arl": "510568", "ccf": "510572", "icbf": "510575",
                "sena": "510578", "esap": "510595", "men": "510595"}
CTA_SUELDOS = "510506"
CTA_INTERESES = "530520"
CTA_SALUD_TRABAJADOR = "237005"
CTA_ARL_POR_PAGAR = "237006"
CTA_PARAFISCALES_POR_PAGAR = "237010"
CTA_PENSION_TRABAJADOR = "238030"
CTA_SALARIOS_POR_PAGAR = "250505"
CUENTAS_PASIVO_PILA = {"salud": CTA_SALUD_TRABAJADOR, "arl": CTA_ARL_POR_PAGAR, "pension": CTA_PENSION_TRABAJADOR}
CUENTA_TRABAJADOR = {"salud": CTA_SALUD_TRABAJADOR, "pension": CTA_PENSION_TRABAJADOR}


# Prestaciones sociales por pagar: las causa el cierre del año (app/prestaciones.py) y las cancela el pago
PASIVO_PRESTACIONES = {"cesantias": "251010", "intereses_cesantias": "251505", "prima": "252005", "vacaciones": "252505"}


def cuenta_pasivo_pila(subsistema):
    return CUENTAS_PASIVO_PILA.get(subsistema, CTA_PARAFISCALES_POR_PAGAR)


def contabilizar_pila(session, p, sin=()):
    """Dos asientos por planilla, con cada línea a nombre de su administradora:
    - causación (`pilacausa:<id>`), el último día del mes trabajado: Dr aportes del empleador (5105xx), Cr el pasivo
      con la administradora (237005, 237006, 237010, 238030);
    - pago (`pila:<id>`), en su fecha: Dr esos pasivos por la parte del empleador y la del trabajador (que acreditó la
      nómina), Dr intereses de mora (530520), Cr banco.
    Si el año del mes trabajado ya estaba cerrado al registrarla, no se toca: ver _pago_pila_anio_cerrado (`sin`: ids de
    planillas cuyos pagos no se tienen en cuenta)."""
    desc = f"PILA {p.numero} salud {p.periodo_salud} pensión {p.periodo_pension}"
    if p.causacion is None:
        p.causacion = "pago" if anio_cerrado(session, p.fecha_causacion.year) else "mes"
    causa, pago = [], []
    if p.causacion == "mes":
        for l in p.lineas:
            nombre, pasivo = l.nombre[:60], cuenta_pasivo_pila(l.subsistema)
            causa.append((CUENTAS_PILA.get(l.subsistema, "510595"), l.empleador, 0, l.tercero_id,
                          f"Aporte empleador {nombre}"))
            causa.append((pasivo, 0, l.empleador, l.tercero_id, f"Aporte empleador {nombre}"))
            pago.append((pasivo, l.empleador + l.trabajador, 0, l.tercero_id, f"Aportes {nombre}"))
        guardar_asiento(session, origen=f"pilacausa:{p.id}", tipo="SS", fecha=p.fecha_causacion,
                        descripcion=f"Aportes del empleador {p.periodo_pension} (PILA {p.numero})", tercero_id=None,
                        lineas=causa)
    else:
        pago = _pago_pila_anio_cerrado(session, p, sin)
    for l in p.lineas:
        pago.append((CTA_INTERESES, l.mora, 0, l.tercero_id, f"Intereses de mora {l.nombre[:60]}"))
    pago.append((p.banco.cuenta, 0, p.total, None, desc))
    guardar_asiento(session, origen=f"pila:{p.id}", tipo="SS", fecha=p.fecha, descripcion=desc, tercero_id=None,
                    lineas=pago)


def _pago_pila_anio_cerrado(session, p, sin=()):
    """Débitos del pago de una planilla cuyo mes trabajado es de un año ya cerrado. Lo que ese año dejó por pagar se
    cancela y lo que no alcanzó a causar es gasto en la fecha del pago:
    - la parte de cada trabajador cancela primero lo que la nómina le descontó a él y después lo que haya a nombre de
      la administradora o sin un empleado (saldos iniciales); lo que falte va a sueldos;
    - el aporte del empleador solo cancela lo segundo. Nunca toca lo descontado a un empleado, que espera su planilla."""
    from .models import Empleado, LineaPila, PlanillaPila, Tercero
    anio = p.fecha_causacion.year
    otras = [f"pila:{i}" for (i,) in session.query(PlanillaPila.id)
             .filter(PlanillaPila.periodo_pension.like(f"{anio}-%"), PlanillaPila.id.notin_([p.id, *sin]))]
    # Lo que queda por pagar del año cerrado: su saldo final menos lo que ya cancelaron otras planillas de ese año
    consulta = (session.query(Movimiento.cuenta, Movimiento.tercero_id, func.sum(Movimiento.credito - Movimiento.debito))
                .join(Asiento).filter(or_(Asiento.fecha <= date(anio, 12, 31), Asiento.origen.in_(otras)),
                                      Movimiento.cuenta.in_({cuenta_pasivo_pila(x) for x in CUENTAS_PILA}))
                .group_by(Movimiento.cuenta, Movimiento.tercero_id))
    saldos = {(cuenta, tercero): redondear(v or 0) for cuenta, tercero, v in consulta}
    # Un tercero con saldo contrario no deja más por pagar que el neto de la cuenta
    disponible = {c: max(sum((v for (cta, _), v in saldos.items() if cta == c), CERO), CERO) for c, _ in saldos}
    empleados = {t for (t,) in session.query(Empleado.tercero_id)}
    administradoras = {t for (t,) in session.query(LineaPila.tercero_id).distinct() if t}
    cotizantes = p.cotizantes
    por_documento = {nit: t for nit, t in session.query(Tercero.nit, Tercero.id)
                     .filter(Tercero.nit.in_({str(c.get("documento")) for c in cotizantes}))}
    lineas = []

    def cancelar(l, valor, terceros):
        """Debita el pasivo de esos terceros hasta donde alcance y devuelve lo que falta."""
        cuenta = cuenta_pasivo_pila(l.subsistema)
        for t in terceros:
            v = min(valor, saldos.get((cuenta, t), CERO), disponible.get(cuenta, CERO))
            if v > 0:
                lineas.append((cuenta, v, 0, t, f"Aportes {anio} {l.nombre[:60]}"))
                saldos[cuenta, t] -= v
                disponible[cuenta] -= v
                valor -= v
        return valor

    def de_los_trabajadores(l):
        """Cancela lo descontado a los empleados de la planilla: a cada uno, hasta el aporte que trae de él."""
        falta = l.trabajador
        campo = {"salud": "eps", "pension": "afp"}.get(l.subsistema)
        if campo is None or not falta:
            return falta
        if p.detalle_cuadra is False or not any(c.get(f"{l.subsistema}_trabajador") for c in cotizantes):
            # No se sabe cuánto es de cada uno: los de la planilla y, si no se pudieron leer, cualquiera
            return cancelar(l, falta, sorted(set(por_documento.values()) & empleados or empleados))
        partes = {}
        for c in cotizantes:
            if c.get(campo) in (l.codigo, None):
                t = por_documento.get(str(c.get("documento")))
                partes[t] = partes.get(t, CERO) + (-1 if c.get("correccion") == "A" else 1) * d(c.get(f"{l.subsistema}_trabajador"))
        for t, valor in partes.items():
            if t in empleados and valor > 0:
                valor = min(valor, falta)
                falta -= valor - cancelar(l, valor, [t])
        return falta

    def sin_empleado(l):
        cuenta = cuenta_pasivo_pila(l.subsistema)
        return sorted((t for cta, t in saldos if cta == cuenta and t not in empleados
                       and (t == l.tercero_id or t not in administradoras)), key=lambda t: (t != l.tercero_id, t or 0))

    faltan = [(l, de_los_trabajadores(l)) for l in p.lineas]
    faltan = [(l, cancelar(l, falta, sin_empleado(l))) for l, falta in faltan]
    for l, falta in faltan:
        lineas.append((CTA_SUELDOS, falta, 0, l.tercero_id,
                       f"Aporte del trabajador de {p.periodo_pension} no descontado en {anio}"))
        lineas.append((CUENTAS_PILA.get(l.subsistema, "510595"), cancelar(l, l.empleador, sin_empleado(l)), 0,
                       l.tercero_id, f"Aporte empleador {p.periodo_pension} {l.nombre[:60]}"))
    return lineas


def recontabilizar_pilas_anio_cerrado(session, anio, sin=()):
    """Vuelve a contabilizar, en el orden en que se registraron, los pagos de las planillas de un año cerrado: lo que
    canceló la planilla que se elimina (`sin`: ids que no cuentan) queda disponible para las demás."""
    from .models import PlanillaPila
    planillas = (session.query(PlanillaPila).filter_by(causacion="pago")
                 .filter(PlanillaPila.periodo_pension.like(f"{anio}-%"), PlanillaPila.id.notin_(list(sin)))
                 .order_by(PlanillaPila.id).all())
    for i, p in enumerate(planillas):
        contabilizar_pila(session, p, sin=[*sin, *(x.id for x in planillas[i + 1:])])


def contabilizar_nomina(session, n, aporte=None, sin=()):
    """Nómina de un empleado en el mes, al último día: Dr sueldos y pagos adicionales (5105xx), Cr salud y pensión
    descontadas al trabajador (las cancela el pago de la PILA), Cr los demás descuentos y Cr salarios por pagar por el
    neto. La salud y la pensión van a nombre de la EPS y del fondo cuando la PILA del mes los identifica; si todavía no
    ha llegado, a nombre del empleado, y al registrarla se vuelve a contabilizar. `aporte`: lo que dicen de él las
    planillas del mes, si ya se calculó (al eliminar una planilla, sin contarla). `sin`: orígenes que no cuentan en el
    saldo de las prestaciones por pagar."""
    from .models import CONCEPTOS_NOMINA, DESCUENTOS_NOMINA
    from .nomina import reparto_terceros
    from .prestaciones import anio_de_linea
    t = n.empleado.tercero_id
    desc = f"Nómina {n.periodo} {n.empleado.nombre}"[:250]
    lineas = [(CTA_SUELDOS, n.salario, 0, t, f"Salario {n.dias} días")]
    # Lo que corresponde a un año anterior ya causado (los intereses de enero) cancela lo que ese año dejó por pagar; lo
    # del mismo año va al gasto, y el cierre lo resta de lo que causa
    causadas, anteriores = {}, {l.concepto for l in n.lineas if l.concepto in PASIVO_PRESTACIONES
                                and anio_de_linea(n, l.concepto, n.empleado) < n.fecha.year}
    if (anteriores and session.query(Asiento.id)
            .filter(Asiento.origen.like("prestaciones:%"), Asiento.fecha < n.fecha).first()):
        causadas = {c: max(saldo_prestacion(session, c, t, n.fecha, [f"nomina:{n.id}", *sin]), CERO) for c in anteriores}
    for l in n.lineas:
        contra = min(l.valor, causadas.get(l.concepto, CERO))
        if contra:
            causadas[l.concepto] -= contra
            lineas.append((PASIVO_PRESTACIONES[l.concepto], contra, 0, t, l.nombre[:120]))
        lineas.append((CONCEPTOS_NOMINA.get(l.concepto, ("", "510595"))[1], l.valor - contra, 0, t, l.nombre[:120]))
    for subsistema, etiqueta in (("salud", "Salud"), ("pension", "Pensión")):
        lineas += [(CUENTA_TRABAJADOR[subsistema], 0, valor, tercero or t, f"{etiqueta} de {n.empleado.nombre}"[:120])
                   for tercero, valor in reparto_terceros(session, n, subsistema, aporte)]
    for x in n.descuentos:
        lineas.append((DESCUENTOS_NOMINA.get(x.concepto, ("", "238095"))[1], 0, x.valor, t, x.nombre[:120]))
    neto = n.neto
    lineas.append((CTA_SALARIOS_POR_PAGAR, max(-neto, CERO), max(neto, CERO), t, "Neto a pagar"))
    guardar_asiento(session, origen=f"nomina:{n.id}", tipo="NM", fecha=n.fecha, descripcion=desc, tercero_id=t,
                    lineas=lineas)


def contabilizar_pago_nomina(session, n):
    """Pago al empleado: Dr salarios por pagar, Cr banco."""
    origen = f"pagonomina:{n.id}"
    if not n.pago_fecha or not n.pago_banco_id or not n.pago_valor:
        borrar_asientos(session, origen)
        return
    from .models import Banco
    banco = session.get(Banco, n.pago_banco_id)
    t = n.empleado.tercero_id
    desc = f"Pago nómina {n.periodo} {n.empleado.nombre}"[:250]
    guardar_asiento(session, origen=origen, tipo="CE", fecha=n.pago_fecha, descripcion=desc, tercero_id=t,
                    lineas=[(CTA_SALARIOS_POR_PAGAR, n.pago_valor, 0, t, desc), (banco.cuenta, 0, n.pago_valor, t, desc)])


def saldo_prestacion(session, concepto, tercero_id, hasta, sin=()):
    """Lo que se le debe a un empleado de una prestación causada en años anteriores, a una fecha y sin contar los orígenes
    `sin`. Lo causado el 31 de diciembre del mismo año (que sigue en libros al reabrirlo) no se debía todavía."""
    q = (session.query(func.sum(Movimiento.credito - Movimiento.debito)).join(Asiento)
         .filter(Movimiento.cuenta == PASIVO_PRESTACIONES[concepto], Movimiento.tercero_id == tercero_id,
                 Asiento.fecha <= hasta, or_(Asiento.origen.is_(None), Asiento.origen.notin_([*sin, f"prestaciones:{hasta.year}"]))))
    return redondear(q.scalar() or 0)


def contabilizar_pago_prestacion(session, p, sin=()):
    """Pago de una prestación: si es de un año anterior, Dr la cuenta por pagar hasta lo que se le deba al empleado por ese
    concepto y Dr gasto (5105xx) por lo que falte; si es del mismo año, todo al gasto, porque el cierre resta lo pagado de
    lo que causa. Cr banco. En las cesantías la línea del banco lleva el fondo."""
    from .models import CONCEPTOS_NOMINA
    t, origen = p.empleado.tercero_id, f"pagoprestacion:{p.id}"
    contra = CERO
    if p.anio < p.fecha.year:
        contra = min(p.valor, max(saldo_prestacion(session, p.concepto, t, p.fecha, [origen, *sin]), CERO))
    desc = f"{p.nombre} {p.empleado.nombre}"[:250]
    guardar_asiento(session, origen=origen, tipo="CE", fecha=p.fecha, descripcion=desc, tercero_id=t,
                    lineas=[(PASIVO_PRESTACIONES[p.concepto], contra, 0, t, desc),
                            (CONCEPTOS_NOMINA[p.concepto][1], p.valor - contra, 0, t, desc),
                            (p.banco.cuenta, 0, p.valor, p.fondo_id or t, desc)])


class bloqueo_movido:
    """Permite registrar documentos en meses ya bloqueados (declarados) cuando el usuario lo pide expresamente: corre
    la fecha de bloqueo al día anterior a la primera fecha y, al salir, la deja donde estaba. Los años cerrados siguen
    protegidos (guardar_asiento los rechaza aparte)."""

    def __init__(self, session, fechas, permitir):
        self.session, self.fechas, self.permitir = session, [f for f in fechas if f], permitir
        self.original = None

    def __enter__(self):
        self.original = periodo_bloqueado_hasta(self.session)
        if self.original and self.fechas and min(self.fechas) <= self.original:
            if not self.permitir:
                raise PeriodoBloqueado(f"La contabilidad está bloqueada hasta el {self.original:%d/%m/%Y}. Marque «Permitir "
                                    "registrar en meses bloqueados» o cambie la fecha en Configuración.")
            primero = min(self.fechas)
            set_config(self.session, "periodo_bloqueado_hasta", date.fromordinal(primero.toordinal() - 1).isoformat())
        return self

    def __exit__(self, tipo, valor, traza):
        if self.original is not None:
            actual = periodo_bloqueado_hasta(self.session)
            if actual is None or actual < self.original:
                set_config(self.session, "periodo_bloqueado_hasta", self.original.isoformat())
        return False


# ------------------------------------------------------------------ gastos

def socio_id(session):
    """Tercero del socio que paga gastos de la firma de su bolsillo (Configuración), o None."""
    from .models import Tercero
    valor = config(session, "socio_tercero_id")
    if not valor or not str(valor).isdigit():
        return None
    return int(valor) if session.get(Tercero, int(valor)) is not None else None


def _tercero_cuenta_pago(session, origen, cuenta, proveedor_id):
    """Tercero de la línea de la cuenta con que se pagó: si la pagó el socio (235505) y está configurado, el socio,
    para que la deuda con él quede a su nombre en el auxiliar y en el 1009; si no, el proveedor. Un asiento ya
    registrado en un periodo que no se puede modificar conserva el tercero con que se registró."""
    if cuenta != CTA_SOCIOS:
        return proveedor_id
    socio = socio_id(session)
    if socio is None:
        return proveedor_id
    previo = session.query(Asiento).filter_by(origen=origen).first()
    if previo is not None:
        anterior = next((l.tercero_id for l in previo.lineas if l.cuenta == CTA_SOCIOS), socio)
        if anterior != socio:
            try:
                verificar_periodo(session, previo.fecha)
            except ErrorContable:
                return anterior
    return socio


def contabilizar_gasto(session, g):
    origen = f"gasto:{g.id}"
    t = g.proveedor_id
    nombre = g.proveedor.nombre if g.proveedor else ""
    desc = f"{g.numero or g.tipo_soporte} {nombre} {g.descripcion or ''}".strip()
    iva_desc = g.iva_desc_valor
    costo = g.total - iva_desc
    contra = CTA_PROVEEDORES if g.forma_pago == "credito" else (g.cuenta_pago or CTA_CAJA)
    tc = _tercero_cuenta_pago(session, origen, contra, t)
    if g.tipo_soporte == "NC":  # nota crédito de proveedor: reversa gasto e IVA descontable
        lineas = [(contra, g.total, 0, tc, desc), (g.categoria.cuenta, 0, costo, t, desc),
                  (CTA_IVA_DESCONTABLE, 0, iva_desc, t, desc)]
    else:
        lineas = [(g.categoria.cuenta, costo, 0, t, desc), (CTA_IVA_DESCONTABLE, iva_desc, 0, t, desc),
                  (contra, 0, g.total, tc, desc)]
    guardar_asiento(session, origen=origen, tipo="FC", fecha=g.fecha, descripcion=desc, tercero_id=t,
                    lineas=lineas)


def contabilizar_pago_gasto(session, p):
    g = p.gasto
    desc = f"Pago {g.numero or ''} {g.proveedor.nombre if g.proveedor else ''}".strip()
    origen = f"pagogasto:{p.id}"
    guardar_asiento(session, origen=origen, tipo="CE", fecha=p.fecha, descripcion=desc,
                    tercero_id=g.proveedor_id,
                    lineas=[(CTA_PROVEEDORES, p.valor, 0, g.proveedor_id, desc),
                            (p.cuenta_pago, 0, p.valor,
                             _tercero_cuenta_pago(session, origen, p.cuenta_pago, g.proveedor_id), desc)])


# ------------------------------------------------------------------ impuestos

def pago_lleva_reteiva(session, p) -> bool:
    """¿El asiento de este pago 2593 reclasifica reteIVA (tiene línea en 135517)?"""
    return (session.query(Movimiento.id).join(Asiento)
            .filter(Asiento.origen == f"impuesto:{p.id}", Movimiento.cuenta == CTA_RETEIVA).first() is not None)


_lleva_reteiva = pago_lleva_reteiva  # nombre anterior


def _reteiva_reclasificada_por_otros(session, p):
    """ReteIVA del bimestre que ya reclasificaron los demás pagos 2593 (créditos netos a 135517)."""
    otros = [f"impuesto:{oid}" for (oid,) in session.query(PagoImpuesto.id)
             .filter_by(formulario="2593", anio=p.anio, bimestre=p.bimestre).filter(PagoImpuesto.id != p.id)]
    if not otros:
        return CERO
    total = (session.query(func.coalesce(func.sum(Movimiento.credito - Movimiento.debito), 0)).join(Asiento)
             .filter(Asiento.origen.in_(otros), Movimiento.cuenta == CTA_RETEIVA).scalar())
    return redondear(total or 0)


def recontabilizar_pagos_bimestre(session, anio, bimestre, excepto=None):
    """Tras eliminar un pago 2593 que llevaba reteIVA: si ningún otro pago del bimestre la lleva, el primero que
    queda la asume. Si otro ya la lleva, no se toca ningún asiento (lo que falte lo aplicará el próximo pago)."""
    restantes = (session.query(PagoImpuesto).filter_by(formulario="2593", anio=anio, bimestre=bimestre)
                 .filter(PagoImpuesto.id != (excepto or 0)).order_by(PagoImpuesto.id).all())
    if not restantes or any(pago_lleva_reteiva(session, p) for p in restantes):
        return
    primero = restantes[0]
    try:
        contabilizar_pago_impuesto(session, primero)
    except ErrorContable as e:
        raise ErrorContable(f"La reteIVA del bimestre pasaría al pago del {primero.fecha:%d/%m/%Y}, que no se puede "
                            f"modificar: {e}") from e


def reparar_reteiva_duplicada(session):
    """Bases creadas con versiones anteriores a la 1.4.3: si un bimestre tenía varios pagos 2593, cada uno había
    reclasificado la reteIVA. Deja la reclasificación solo en el primero. Devuelve los bimestres reparados."""
    reparados = []
    pagos = session.query(PagoImpuesto).filter_by(formulario="2593").filter(PagoImpuesto.bimestre.isnot(None)).all()
    grupos = {}
    for p in pagos:
        grupos.setdefault((p.anio, p.bimestre), []).append(p)
    for clave, lista in grupos.items():
        if len(lista) < 2:
            continue
        con_rete = [p for p in lista if session.query(Movimiento.id).join(Asiento)
                    .filter(Asiento.origen == f"impuesto:{p.id}", Movimiento.cuenta == CTA_RETEIVA).first()]
        if len(con_rete) > 1:
            # Del último al primero: cada uno descuenta lo que los demás ya llevan, así queda todo en el primero.
            # Solo se mueven cuentas de balance (reteIVA contra IVA generado), así que el cierre de un año ya
            # cerrado sigue completo y la reparación puede aplicarse también allí.
            for p in sorted(lista, key=lambda x: -x.id):
                contabilizar_pago_impuesto(session, p, forzar=True, incluso_anio_cerrado=True)
            reparados.append(clave)
    return reparados


def _simple_pagado_despues_del_anio(session, p):
    """Anticipo SIMPLE de un 2593 pagado después del 31 de diciembre de su año (el bimestre 6 se paga en enero).

    Si el impuesto del año ya se causó (asiento simple:<año>), el pago cancela el pasivo que dejó esa causación
    (240405) y lo que exceda es saldo a favor (135595). Si todavía no se ha causado, cancela el saldo crédito que
    tenga la 240405 a la fecha del pago (el que deja un asiento de saldos iniciales en el primer año de uso) y el
    resto queda como anticipo (135595): la causación anual lo vuelve a contabilizar contra el pasivo. Así la 240405
    nunca queda con saldo débito."""
    causacion = session.query(Asiento).filter_by(origen=f"simple:{p.anio}").first()
    mismos = (session.query(PagoImpuesto)
              .filter(PagoImpuesto.formulario == "2593", PagoImpuesto.anio == p.anio,
                      PagoImpuesto.fecha > date(p.anio, 12, 31), PagoImpuesto.id != p.id).all())
    if causacion is not None:
        pasivo = sum((l.credito - l.debito for l in causacion.lineas if l.cuenta == CTA_SIMPLE_POR_PAGAR), CERO)
    else:
        # Saldo crédito de la 240405 a la fecha del pago, sin los 2593 del mismo año pagados después del 31 de
        # diciembre (los anteriores a este se descuentan abajo, en orden de fecha)
        excluir = [f"impuesto:{q.id}" for q in mismos] + ([f"impuesto:{p.id}"] if p.id is not None else [])
        pasivo = redondear(session.query(func.coalesce(func.sum(Movimiento.credito - Movimiento.debito), 0))
                           .join(Asiento).filter(Movimiento.cuenta == CTA_SIMPLE_POR_PAGAR, Asiento.fecha <= p.fecha,
                                                 or_(Asiento.origen.is_(None), Asiento.origen.notin_(excluir)))
                           .scalar() or 0)
    # Lo que ya cancelaron los demás 2593 del mismo año pagados después del 31 de diciembre, en orden de fecha
    anteriores = [f"impuesto:{q.id}" for q in mismos if (q.fecha, q.id) < (p.fecha, p.id or 0) or p.id is None]
    if anteriores:
        pasivo -= redondear(session.query(func.coalesce(func.sum(Movimiento.debito - Movimiento.credito), 0))
                            .join(Asiento).filter(Asiento.origen.in_(anteriores),
                                                  Movimiento.cuenta == CTA_SIMPLE_POR_PAGAR).scalar() or 0)
    contra_pasivo = min(p.valor_simple, max(pasivo, CERO))
    resto = ("Saldo a favor del SIMPLE" if causacion is not None
             else "Anticipo SIMPLE pagado antes de causar el impuesto del año")
    return [(CTA_SIMPLE_POR_PAGAR, contra_pasivo, 0, None, "Anticipo SIMPLE (incluye ICA consolidado)"),
            (CTA_ANTICIPO_SIMPLE, p.valor_simple - contra_pasivo, 0, None, resto)]


def recontabilizar_2593_despues_del_anio(session, anio):
    """Vuelve a contabilizar, en orden de fecha, los 2593 del año pagados después del 31 de diciembre (bimestre 6):
    cada uno cancela el pasivo SIMPLE que dejaron los anteriores y lleva el exceso a la 135595. Se usa al causar el
    año y al registrar o eliminar uno de esos pagos (uno con fecha anterior a otro ya registrado cambia el reparto
    de los posteriores), para que no quede a la vez pasivo por pagar y saldo a favor."""
    for p in (session.query(PagoImpuesto).filter(PagoImpuesto.formulario == "2593", PagoImpuesto.anio == anio,
                                                 PagoImpuesto.fecha > date(anio, 12, 31))
              .order_by(PagoImpuesto.fecha, PagoImpuesto.id).all()):
        if p.total > 0:
            contabilizar_pago_impuesto(session, p, forzar=True)


def contabilizar_pago_impuesto(session, p, forzar=False, incluso_anio_cerrado=False):
    periodo = f"bimestre {p.bimestre} de {p.anio}" if p.bimestre else str(p.anio)
    desc = f"Formulario {p.formulario} {periodo}"
    if p.formulario == "2593":
        # El anticipo bimestral (que incluye el ICA consolidado) se reconoce como gasto del impuesto SIMPLE del año
        # al pagarlo; al cierre, causar_simple_anual ajusta la diferencia con el impuesto anual. El del bimestre 6 se
        # paga en enero: cancela el pasivo que dejó la causación del año anterior (o queda como anticipo hasta ella).
        if p.fecha.year > p.anio:
            lineas = _simple_pagado_despues_del_anio(session, p)
        else:
            cta_simple = CTA_GASTO_SIMPLE
            if p.id is not None:
                # Los pagos contabilizados antes de la 1.6 quedaron como anticipo (135595) y el cierre del año ya los
                # cruzó: al recontabilizarlos se conserva esa cuenta para no duplicar el gasto.
                previo = session.query(Asiento).filter_by(origen=f"impuesto:{p.id}").first()
                if previo is not None and any(l.cuenta == CTA_ANTICIPO_SIMPLE for l in previo.lineas):
                    cta_simple = CTA_ANTICIPO_SIMPLE
            lineas = [(cta_simple, p.valor_simple, 0, None, "Anticipo SIMPLE (incluye ICA consolidado)")]
        lineas += [(CTA_IVA_PAGADO_2593, p.valor_iva, 0, None, "IVA bimestral"),
                   (p.banco.cuenta, 0, p.total, None, desc)]
        if p.bimestre:
            # La reteIVA que practicaron los clientes en el bimestre se aplica contra el IVA generado. Cada pago
            # reclasifica solo lo que los demás pagos del bimestre no hayan reclasificado: un pago complementario
            # aplica únicamente la reteIVA que entró después del principal.
            from .impuestos import resumen_iva_bimestre
            rete = resumen_iva_bimestre(session, p.anio, p.bimestre).reteiva - _reteiva_reclasificada_por_otros(session, p)
            if rete > 0:
                lineas += [(CTA_IVA_GENERADO, rete, 0, None, "ReteIVA aplicada"),
                           (CTA_RETEIVA, 0, rete, None, "ReteIVA aplicada")]
            elif rete < 0:  # notas crédito del bimestre que reversaron reteIVA ya aplicada en un bimestre anterior
                lineas += [(CTA_RETEIVA, -rete, 0, None, "ReteIVA reversada por notas crédito"),
                           (CTA_IVA_GENERADO, 0, -rete, None, "ReteIVA reversada por notas crédito")]
    else:  # saldo de declaración anual: 260 cancela SIMPLE por pagar; 300 cancela IVA
        cta = CTA_SIMPLE_POR_PAGAR if p.formulario == "260" else CTA_IVA_PAGADO_2593
        lineas = [(cta, p.total, 0, None, desc), (p.banco.cuenta, 0, p.total, None, desc)]
    guardar_asiento(session, origen=f"impuesto:{p.id}", tipo="IM", fecha=p.fecha, descripcion=desc,
                    tercero_id=None, lineas=lineas, forzar=forzar, incluso_anio_cerrado=incluso_anio_cerrado)
