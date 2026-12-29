"""Libros y estados financieros."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import func
from sqlalchemy.orm import joinedload, selectinload

from . import contab
from .models import CERO, Asiento, Cuenta, Gasto, Movimiento, fin_de_mes

NIVELES = (1, 2, 4, 6, 8)


def _sumas_por_cuenta(session, desde=None, hasta=None, incluir_cierre=True):
    q = (session.query(Movimiento.cuenta, func.sum(Movimiento.debito), func.sum(Movimiento.credito))
         .join(Asiento))
    if not incluir_cierre:  # el asiento de cierre (tipo CI) no es un movimiento del periodo
        q = q.filter(Asiento.tipo != "CI")
    if desde:
        q = q.filter(Asiento.fecha >= desde)
    if hasta:
        q = q.filter(Asiento.fecha <= hasta)
    return {c: (contab.redondear(dbt or 0), contab.redondear(cr or 0)) for c, dbt, cr in q.group_by(Movimiento.cuenta)}


@dataclass
class FilaBalance:
    cuenta: Cuenta
    saldo_inicial: Decimal
    debitos: Decimal
    creditos: Decimal

    @property
    def saldo_final(self):
        mov = self.debitos - self.creditos
        return self.saldo_inicial + (mov if self.cuenta.naturaleza == "D" else -mov)

    @property
    def nivel(self):
        return len(self.cuenta.codigo)


CTA_RESULTADOS_ANTERIORES = "370505"


def resultado_acumulado(session, hasta: date) -> Decimal:
    """Utilidad (+) o pérdida (−) de los años cerrados antes de la fecha: clases 4 − 5 − 6 hasta el 31-12 anterior."""
    s = _sumas_por_cuenta(session, hasta=hasta)
    return _saldo_prefijo(s, "4", "C") - _saldo_prefijo(s, "5", "D") - _saldo_prefijo(s, "6", "D")


def balance_de_prueba(session, desde: date, hasta: date, nivel_max=8):
    cuentas = {c.codigo: c for c in session.query(Cuenta)}
    previas = _sumas_por_cuenta(session, hasta=date.fromordinal(desde.toordinal() - 1))
    periodo = _sumas_por_cuenta(session, desde, hasta)
    # Cierre implícito: el resultado de los años anteriores se presenta en 370505 (utilidades acumuladas).
    anteriores = resultado_acumulado(session, date(desde.year - 1, 12, 31))
    if anteriores:
        previas = dict(previas)
        dp, cp = previas.get(CTA_RESULTADOS_ANTERIORES, (CERO, CERO))
        previas[CTA_RESULTADOS_ANTERIORES] = (dp + max(-anteriores, CERO), cp + max(anteriores, CERO))
    agregados = defaultdict(lambda: [CERO, CERO, CERO, CERO])  # deb_prev, cre_prev, deb, cre
    for origen, idx in ((previas, 0), (periodo, 2)):
        for codigo, (dbt, cr) in origen.items():
            # Cada nivel del PUC más el código completo (auxiliares de 10 o más dígitos)
            for prefijo in {codigo[:n] for n in NIVELES if len(codigo) >= n} | {codigo}:
                a = agregados[prefijo]
                a[idx] += dbt
                a[idx + 1] += cr
    filas = []
    for codigo in sorted(agregados):
        if codigo not in cuentas or len(codigo) > nivel_max:
            continue
        dp, cp, dbt, cr = agregados[codigo]
        c = cuentas[codigo]
        inicial = dp - cp if c.naturaleza == "D" else cp - dp
        # Las clases 4, 5 y 6 se cierran cada año: el saldo inicial solo cuenta desde el 1 de enero.
        if codigo[0] in "456" and desde.month == 1 and desde.day == 1:
            inicial = CERO
        elif codigo[0] in "456":
            ini_anio = _sumas_por_cuenta(session, date(desde.year, 1, 1), date.fromordinal(desde.toordinal() - 1))
            dp2 = sum((v[0] for k, v in ini_anio.items() if k.startswith(codigo)), CERO)
            cp2 = sum((v[1] for k, v in ini_anio.items() if k.startswith(codigo)), CERO)
            inicial = dp2 - cp2 if c.naturaleza == "D" else cp2 - dp2
        fila = FilaBalance(c, inicial, dbt, cr)
        if fila.saldo_inicial or fila.debitos or fila.creditos:
            filas.append(fila)
    tot_d = sum((f.debitos for f in filas if f.nivel == 1), CERO)
    tot_c = sum((f.creditos for f in filas if f.nivel == 1), CERO)
    return filas, tot_d, tot_c


def _saldo_prefijo(sumas, prefijo, naturaleza):
    dbt = sum((v[0] for k, v in sumas.items() if k.startswith(prefijo)), CERO)
    cr = sum((v[1] for k, v in sumas.items() if k.startswith(prefijo)), CERO)
    return dbt - cr if naturaleza == "D" else cr - dbt


def _detalle(session, sumas, prefijos, nivel=4):
    """Filas (cuenta, saldo) agrupadas al nivel indicado, para las cuentas bajo los prefijos."""
    cuentas = {c.codigo: c for c in session.query(Cuenta)}
    grupos = defaultdict(lambda: CERO)
    for codigo in sumas:
        if any(codigo.startswith(p) for p in prefijos):
            grupos[codigo[:nivel]] = CERO
    filas = []
    for codigo in sorted(grupos):
        c = cuentas.get(codigo)
        if c is None:
            continue
        nat = cuentas[codigo[0]].naturaleza
        saldo = _saldo_prefijo(sumas, codigo, nat)
        if saldo:
            filas.append((c, saldo))
    return filas


def estado_resultados(session, desde: date, hasta: date):
    s = _sumas_por_cuenta(session, desde, hasta, incluir_cierre=False)
    ingresos_op = _saldo_prefijo(s, "41", "C")
    ingresos_no_op = _saldo_prefijo(s, "42", "C")
    gastos_admin = _saldo_prefijo(s, "51", "D")
    gastos_ventas = _saldo_prefijo(s, "52", "D")
    gastos_no_op = _saldo_prefijo(s, "53", "D")
    impuesto = _saldo_prefijo(s, "54", "D")
    utilidad_operacional = ingresos_op - gastos_admin - gastos_ventas
    antes_impuestos = utilidad_operacional + ingresos_no_op - gastos_no_op
    return {
        "ingresos_op": ingresos_op, "det_ingresos_op": _detalle(session, s, ["41"]),
        "gastos_admin": gastos_admin, "det_gastos_admin": _detalle(session, s, ["51"]),
        "gastos_ventas": gastos_ventas, "det_gastos_ventas": _detalle(session, s, ["52"]),
        "utilidad_operacional": utilidad_operacional,
        "ingresos_no_op": ingresos_no_op, "det_ingresos_no_op": _detalle(session, s, ["42"]),
        "gastos_no_op": gastos_no_op, "det_gastos_no_op": _detalle(session, s, ["53"]),
        "antes_impuestos": antes_impuestos,
        "impuesto": impuesto,
        "utilidad_neta": antes_impuestos - impuesto,
    }


@dataclass
class CuentaPresentada:
    """Cuenta que el balance presenta con otro nombre (un pasivo con saldo débito, mostrado en el activo)."""
    codigo: str
    nombre: str


# Nombre con el que se presenta en el activo el saldo débito de un grupo del pasivo
NOMBRES_SALDO_DEBITO = {"2408": "Saldo a favor de IVA (saldo débito de la 2408)"}


def pasivos_con_saldo_debito(sumas, nivel=4):
    """Grupos del pasivo (al nivel del balance) cuyo saldo neto es débito: {grupo: valor positivo}.

    Por ejemplo, la 2408 cuando el IVA descontable supera al generado (saldo a favor del F300). No son
    obligaciones sino derechos: el balance y los indicadores los presentan en el activo."""
    grupos = {codigo[:nivel] for codigo in sumas if codigo.startswith("2") and len(codigo) >= nivel}
    return {g: -saldo for g in sorted(grupos) if (saldo := _saldo_prefijo(sumas, g, "C")) < 0}


def balance_general(session, corte: date):
    s = _sumas_por_cuenta(session, hasta=corte)
    # Los grupos del pasivo con saldo débito se presentan en el activo (no como pasivo negativo); el balance sigue
    # cuadrando porque se suman a ambos lados.
    deudores = pasivos_con_saldo_debito(s)
    reclasificado = sum(deudores.values(), CERO)
    activo = _saldo_prefijo(s, "1", "D") + reclasificado
    pasivo = _saldo_prefijo(s, "2", "C") + reclasificado
    det_pasivo = [(c, v) for c, v in _detalle(session, s, ["2"]) if c.codigo not in deudores]
    det_activo = _detalle(session, s, ["1"])
    if deudores:
        cuentas = {c.codigo: c for c in session.query(Cuenta).filter(Cuenta.codigo.in_(list(deudores)))}
        for g, v in deudores.items():
            nombre = NOMBRES_SALDO_DEBITO.get(g) or f"{cuentas[g].nombre if g in cuentas else g} (saldo débito)"
            det_activo.append((CuentaPresentada(g, nombre), v))
    patrimonio = _saldo_prefijo(s, "3", "C")
    anteriores = resultado_acumulado(session, date(corte.year - 1, 12, 31))
    # Resultado del ejercicio en curso (del 1 de enero al corte), sin el asiento de cierre del propio año
    sp = _sumas_por_cuenta(session, date(corte.year, 1, 1), corte, incluir_cierre=False)
    resultado = _saldo_prefijo(sp, "4", "C") - _saldo_prefijo(sp, "5", "D") - _saldo_prefijo(sp, "6", "D")
    cerrado = (session.query(Asiento).filter(Asiento.origen == f"cierre:{corte.year}", Asiento.fecha <= corte)
               .first() is not None)
    if cerrado:  # el resultado ya quedó en 370505/371005 con el asiento de cierre
        resultado = CERO
    return {
        "activo": activo, "det_activo": det_activo,
        "pasivo": pasivo, "det_pasivo": det_pasivo,
        "patrimonio": patrimonio, "det_patrimonio": _detalle(session, s, ["3"]),
        "anteriores": anteriores,
        "resultado": resultado,
        "total_patrimonio": patrimonio + anteriores + resultado,
        "cuadre": activo - pasivo - patrimonio - anteriores - resultado,
    }


def consulta_diario(session, desde, hasta, tipo=None):
    """Consulta ordenada del libro diario (sin ejecutar), para paginar en la base de datos."""
    q = session.query(Asiento).filter(Asiento.fecha.between(desde, hasta))
    if tipo:
        q = q.filter(Asiento.tipo == tipo)
    q = q.options(selectinload(Asiento.lineas).joinedload(Movimiento.cuenta_rel),
                  selectinload(Asiento.lineas).joinedload(Movimiento.tercero), joinedload(Asiento.tercero))
    return q.order_by(Asiento.fecha, Asiento.tipo, Asiento.numero)


def libro_diario(session, desde, hasta, tipo=None):
    return consulta_diario(session, desde, hasta, tipo).all()


def libro_mayor(session, cuenta: str, desde, hasta, tercero_id=None):
    c = session.get(Cuenta, cuenta)
    q_prev = (session.query(func.sum(Movimiento.debito), func.sum(Movimiento.credito)).join(Asiento)
              .filter(Movimiento.cuenta.like(f"{cuenta}%"), Asiento.fecha < desde))
    if cuenta[:1] in ("4", "5", "6"):
        # Cierre implícito, igual que el balance de prueba: las cuentas de resultado arrancan cada 1 de enero
        q_prev = q_prev.filter(Asiento.fecha >= date(desde.year, 1, 1))
    q = (session.query(Movimiento).join(Asiento)
         .options(joinedload(Movimiento.asiento), joinedload(Movimiento.tercero), joinedload(Movimiento.cuenta_rel))
         .filter(Movimiento.cuenta.like(f"{cuenta}%"), Asiento.fecha.between(desde, hasta)))
    if tercero_id:
        q_prev = q_prev.filter(Movimiento.tercero_id == tercero_id)
        q = q.filter(Movimiento.tercero_id == tercero_id)
    dp, cp = q_prev.one()
    dp, cp = contab.redondear(dp or 0), contab.redondear(cp or 0)
    nat = c.naturaleza if c else "D"
    saldo = dp - cp if nat == "D" else cp - dp
    if cuenta and CTA_RESULTADOS_ANTERIORES.startswith(cuenta) and not tercero_id:
        # El resultado de los años no cerrados se presenta en 370505, como en el balance de prueba y el general
        anteriores = resultado_acumulado(session, date(desde.year - 1, 12, 31))
        saldo += anteriores if nat == "C" else -anteriores
    inicial = saldo
    filas = []
    for m in q.order_by(Asiento.fecha, Asiento.id, Movimiento.id):
        saldo += (m.debito - m.credito) if nat == "D" else (m.credito - m.debito)
        filas.append((m, saldo))
    return c, inicial, filas, saldo


def saldo_cuenta(session, prefijo, corte=None):
    q = (session.query(func.sum(Movimiento.debito), func.sum(Movimiento.credito)).join(Asiento)
         .filter(Movimiento.cuenta.like(f"{prefijo}%")))
    if corte:
        q = q.filter(Asiento.fecha <= corte)
    dbt, cr = q.one()
    return contab.redondear((dbt or 0)) - contab.redondear((cr or 0))


def serie_mensual(session, anio):
    """Ingresos operacionales y gastos (clases 51-53) por mes."""
    filas = []
    for mes in range(1, 13):
        inicio = date(anio, mes, 1)
        fin = date(anio + (mes == 12), (mes % 12) + 1, 1)
        s = _sumas_por_cuenta(session, inicio, date.fromordinal(fin.toordinal() - 1), incluir_cierre=False)
        ingresos = _saldo_prefijo(s, "4", "C")
        gastos = sum((_saldo_prefijo(s, p, "D") for p in ("51", "52", "53")), CERO)
        filas.append((mes, ingresos, gastos))
    return filas


def es_activo_fijo(categoria) -> bool:
    """Las compras de activos fijos (cuentas 15xx) van al balance; su gasto es la depreciación."""
    return categoria.cuenta.startswith("15")


CATEGORIA_PERSONAL = "Personal y seguridad social"
CATEGORIA_OTROS = "Otros gastos contables"


def total_gastos(session, desde, hasta) -> Decimal:
    """Gastos del periodo según el estado de resultados: clases 51, 52 y 53, sin el impuesto SIMPLE (54) ni el cierre."""
    s = _sumas_por_cuenta(session, desde, hasta, incluir_cierre=False)
    return sum((_saldo_prefijo(s, p, "D") for p in ("51", "52", "53")), CERO)


def gastos_personal(session, desde, hasta) -> Decimal:
    """Gastos de personal (5105) de la nómina, la PILA y los asientos manuales. Lo registrado como gasto con una
    categoría de la 5105 no entra aquí, porque ya sale en su propia categoría."""
    dbt, cr = (session.query(func.sum(Movimiento.debito), func.sum(Movimiento.credito)).join(Asiento)
               .filter(Movimiento.cuenta.like("5105%"), Asiento.fecha.between(desde, hasta), Asiento.tipo != "CI",
                       func.coalesce(Asiento.origen, "").notlike("gasto:%")).one())
    return contab.redondear(dbt or 0) - contab.redondear(cr or 0)


def personal_por_causar(session, hasta):
    """(último día del mes, valor) de la nómina y los aportes ya registrados del mes de `hasta` que quedan después del
    corte, porque se causan el último día."""
    fin = fin_de_mes(f"{hasta:%Y-%m}")
    if hasta >= fin:
        return fin, CERO
    valor = (session.query(func.sum(Movimiento.debito)).join(Asiento)
             .filter(Asiento.fecha > hasta, Asiento.fecha <= fin, Movimiento.cuenta.like("5%"),
                     Asiento.origen.like("nomina:%") | Asiento.origen.like("pilacausa:%")).scalar())
    return fin, contab.redondear(valor or 0)


def anios_sin_cerrar(session, desde, hasta):
    """Los años con ingresos o gastos cuyo 31 de diciembre cae en el periodo y que no tienen su asiento de cierre."""
    consulta = (session.query(func.min(Asiento.fecha)).join(Movimiento, Movimiento.asiento_id == Asiento.id)
                .filter(func.substr(Movimiento.cuenta, 1, 1).in_(("4", "5", "6"))))
    primero = desde or consulta.scalar()
    return [a for a in range(primero.year, hasta.year + 1)
            if date(a, 12, 31) <= hasta and not contab.anio_cerrado(session, a)
            and consulta.filter(Asiento.fecha.between(date(a, 1, 1), date(a, 12, 31))).scalar()] if primero else []


def gastos_por_categoria(session, desde, hasta):
    """Gastos por categoría, de mayor a menor. Además de las facturas y cuentas de cobro incluye el personal y los
    demás gastos contables (depreciación, intereses, ajustes): la suma es la del estado de resultados."""
    totales = defaultdict(lambda: CERO)
    for g in (session.query(Gasto).options(joinedload(Gasto.categoria)).filter(Gasto.fecha.between(desde, hasta))):
        if g.categoria.cuenta[:2] not in ("51", "52", "53"):  # activos fijos (balance) e impuesto SIMPLE
            continue
        totales[g.categoria.nombre] += g.signo * (g.total - g.iva_desc_valor)
    totales[CATEGORIA_PERSONAL] += gastos_personal(session, desde, hasta)
    totales[CATEGORIA_OTROS] += total_gastos(session, desde, hasta) - sum(totales.values(), CERO)
    return sorted(((k, v) for k, v in totales.items() if v), key=lambda x: -x[1])
