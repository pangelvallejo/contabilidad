"""Informes gerenciales y financieros adicionales: flujo de efectivo, cambios en el patrimonio, comparativos,
estado de resultados mensual, indicadores, cuentas por pagar por edades, gastos por proveedor, rentabilidad por
cliente y asunto, presupuesto, comparación SIMPLE vs régimen ordinario e informe de conciliación bancaria."""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy.orm import selectinload

from . import cartera, contab, impuestos, reportes
from .models import (CERO, Asiento, Asunto, Banco, CategoriaGasto, Cuenta, DocumentoVenta, Gasto, Movimiento,
                     MovimientoBanco, Presupuesto)

PREFIJO_EFECTIVO = "11"


def _dia_anterior(f: date) -> date:
    return f - timedelta(days=1)


def _pct(parte, total):
    if not total:
        return None
    return (Decimal(parte) / Decimal(total) * 100).quantize(Decimal("0.1"))


# Quienes firman los estados financieros, con el largo máximo de cada dato. Se guardan en la configuración.
FIRMAS = {"eeff_representante": 60, "eeff_representante_doc": 40, "eeff_contador": 60, "eeff_contador_tp": 40}


def datos_firma(session) -> dict:
    """Los firmantes y si se pidió la certificación la última vez («si» o vacío)."""
    return {k: contab.config(session, k, "") for k in (*FIRMAS, "eeff_certificar")}


# ------------------------------------------------------------------ flujo de efectivo (método directo)

CONCEPTOS_FLUJO = [
    # (clave, nombre, actividad)
    ("clientes", "Recaudos de clientes", "operacion"),
    ("otros_ingresos", "Otros ingresos recibidos (intereses, reintegros)", "operacion"),
    ("proveedores", "Pagos a proveedores y gastos (incluido su IVA)", "operacion"),
    ("empleados", "Pagos a empleados, seguridad social y parafiscales", "operacion"),
    ("impuestos", "Impuestos pagados (recibos 2593, declaraciones)", "operacion"),
    ("activos", "Compra de activos fijos", "inversion"),
    ("socios", "Socios: aportes, préstamos y reembolsos", "financiacion"),
]
# Para asientos manuales o de conciliación se clasifica por la cuenta de contrapartida,
# del prefijo más específico al más general.
PREFIJOS_FLUJO = [("5105", "empleados"), ("2370", "empleados"), ("238030", "empleados"), ("2365", "impuestos"), ("1355", "impuestos"), ("1330", "proveedores"), ("13", "clientes"), ("28", "clientes"),
                  ("4", "otros_ingresos"), ("2355", "socios"), ("22", "proveedores"), ("23", "proveedores"),
                  ("24", "impuestos"), ("25", "empleados"), ("26", "proveedores"), ("5", "proveedores"),
                  ("6", "proveedores"), ("15", "activos"), ("16", "activos"), ("12", "activos"),
                  ("21", "socios"), ("3", "socios")]
# Los asientos que genera el programa se clasifican por su origen (más fiable que la cuenta: el IVA de una
# compra de contado es parte del pago al proveedor, no un impuesto pagado).
ORIGEN_FLUJO = {"recaudo": "clientes", "otroingreso": "otros_ingresos", "gasto": "proveedores",
                "pagogasto": "proveedores", "impuesto": "impuestos", "pagoparticipacion": "clientes", "pila": "empleados",
                "pagonomina": "empleados", "pagoprestacion": "empleados"}
ACTIVIDADES = [("operacion", "Actividades de operación"), ("inversion", "Actividades de inversión"),
               ("financiacion", "Actividades de financiación"), ("otros", "Otros movimientos")]


def flujo_de_efectivo(session, desde: date, hasta: date):
    """Entradas y salidas de caja y bancos clasificadas por la contrapartida de cada asiento.

    En un asiento cuadrado, la variación del efectivo es igual a (créditos − débitos) de las demás líneas,
    así que cada contrapartida explica exactamente su parte del movimiento, incluso en asientos mixtos."""
    conceptos = {c[0]: CERO for c in CONCEPTOS_FLUJO}
    conceptos["otros"] = CERO
    # Préstamos del socio (2355) son financiación aunque 23 esté en "proveedores"
    asientos = (session.query(Asiento).options(selectinload(Asiento.lineas))
                .join(Movimiento).filter(Asiento.fecha.between(desde, hasta), Asiento.tipo != "CI",
                                         Movimiento.cuenta.like(f"{PREFIJO_EFECTIVO}%")).distinct().all())
    from .models import CategoriaGasto, Gasto, PagoGasto
    pagos_de_activos = {str(pid) for pid, in session.query(PagoGasto.id).join(Gasto).join(CategoriaGasto)
                        .filter(CategoriaGasto.cuenta.like("15%"))}
    for a in asientos:
        efectivo = sum((m.debito - m.credito for m in a.lineas if m.cuenta.startswith(PREFIJO_EFECTIVO)), CERO)
        if efectivo == 0:  # traslado entre cuentas propias
            continue
        origen, _, oid = (a.origen or "").partition(":")
        por_origen = ORIGEN_FLUJO.get(origen)
        if por_origen in ("proveedores",) and (any(m.cuenta.startswith("15") for m in a.lineas)
                                               or (origen == "pagogasto" and oid in pagos_de_activos)):
            por_origen = "activos"  # compra o pago de un activo fijo (también el pago de uno comprado a crédito)
        for m in a.lineas:
            if m.cuenta.startswith(PREFIJO_EFECTIVO):
                continue
            aporte = m.credito - m.debito
            if por_origen:
                conceptos[por_origen] += aporte
                continue
            for prefijo, clave in PREFIJOS_FLUJO:
                if m.cuenta.startswith(prefijo):
                    conceptos[clave] += aporte
                    break
            else:
                conceptos["otros"] += aporte
    saldo_inicial = reportes.saldo_cuenta(session, PREFIJO_EFECTIVO, _dia_anterior(desde))
    saldo_final = reportes.saldo_cuenta(session, PREFIJO_EFECTIVO, hasta)
    secciones = []
    for clave_act, nombre_act in ACTIVIDADES:
        filas = [(nombre, conceptos[clave]) for clave, nombre, act in CONCEPTOS_FLUJO if act == clave_act]
        if clave_act == "otros":
            filas = [("Otros movimientos", conceptos["otros"])]
        filas = [f for f in filas if f[1]]
        total = sum((v for _, v in filas), CERO)
        if filas:
            secciones.append({"nombre": nombre_act, "filas": filas, "total": total})
    neto = sum((s["total"] for s in secciones), CERO)
    return {"secciones": secciones, "neto": neto, "saldo_inicial": saldo_inicial, "saldo_final": saldo_final,
            "cuadre": saldo_inicial + neto - saldo_final}


# ------------------------------------------------------------------ cambios en el patrimonio

def cambios_patrimonio(session, anio: int):
    """Saldo inicial, aumentos, disminuciones y saldo final de cada cuenta del patrimonio más el resultado."""
    desde, hasta = date(anio, 1, 1), date(anio, 12, 31)
    cuentas = {c.codigo: c for c in session.query(Cuenta).filter(Cuenta.codigo.like("3%"))}
    previas = reportes._sumas_por_cuenta(session, hasta=_dia_anterior(desde))
    # Sin el asiento de cierre del propio año: el resultado se presenta en su fila, no trasladado a 3705/3710.
    periodo = reportes._sumas_por_cuenta(session, desde, hasta, incluir_cierre=False)
    grupos = sorted({c[:4] for c in list(previas) + list(periodo) if c.startswith("3")})
    filas = []
    for g in grupos:
        c = cuentas.get(g)
        if c is None:
            continue
        inicial = reportes._saldo_prefijo(previas, g, "C")
        aumentos = sum((v[1] for k, v in periodo.items() if k.startswith(g)), CERO)
        disminuciones = sum((v[0] for k, v in periodo.items() if k.startswith(g)), CERO)
        if inicial or aumentos or disminuciones:
            filas.append({"cuenta": f"{c.codigo} {c.nombre}", "inicial": inicial, "aumentos": aumentos,
                          "disminuciones": disminuciones, "final": inicial + aumentos - disminuciones})
    # resultado_acumulado solo contiene lo no cerrado (el asiento CI deja 4/5/6 en cero), así que no se duplica
    # con el saldo de 3705/3710 que viene de los años ya cerrados.
    anteriores = reportes.resultado_acumulado(session, _dia_anterior(desde))
    if anteriores:
        filas.append({"cuenta": "Resultados de ejercicios anteriores (sin cerrar)", "inicial": anteriores,
                      "aumentos": CERO, "disminuciones": CERO, "final": anteriores})
    er = reportes.estado_resultados(session, desde, hasta)
    resultado = er["utilidad_neta"]
    filas.append({"cuenta": "Resultado del ejercicio", "inicial": CERO, "aumentos": max(resultado, CERO),
                  "disminuciones": max(-resultado, CERO), "final": resultado})
    total = {k: sum((f[k] for f in filas), CERO) for k in ("inicial", "aumentos", "disminuciones", "final")}
    return filas, total


# ------------------------------------------------------------------ comparativos y análisis

def periodo_comparable(desde: date, hasta: date, modo="anio"):
    """'anio': mismas fechas del año anterior; 'anterior': el periodo inmediatamente anterior de igual duración."""
    if modo == "anterior":
        if desde.day == 1 and hasta == _fin_de_mes(hasta):
            # Meses completos: el mismo número de meses justo antes (abril ↔ marzo, 2028 ↔ 2027)
            meses = (hasta.year - desde.year) * 12 + hasta.month - desde.month + 1
            h = _dia_anterior(desde)
            d0 = _restar_meses(desde, meses)
            return d0, h
        dias = (hasta - desde).days
        h = _dia_anterior(desde)
        return h - timedelta(days=dias), h
    return _anio_anterior(desde), _anio_anterior(hasta)


def _fin_de_mes(f: date) -> date:
    siguiente = date(f.year + (f.month == 12), f.month % 12 + 1, 1)
    return siguiente - timedelta(days=1)


def _restar_meses(f: date, meses: int) -> date:
    indice = f.year * 12 + (f.month - 1) - meses
    return date(indice // 12, indice % 12 + 1, 1)


def _anio_anterior(f: date) -> date:
    try:
        return f.replace(year=f.year - 1)
    except ValueError:  # 29 de febrero
        return f.replace(year=f.year - 1, day=28)


# Filas fijas del estado de resultados, en su orden; las demás son detalle por cuenta del grupo que las precede.
FILAS_FIJAS_ER = ["Ingresos operacionales", "(−) Gastos de administración", "(−) Gastos de ventas",
                  "Utilidad operacional", "(+) Ingresos no operacionales", "(−) Gastos no operacionales",
                  "Utilidad antes de impuestos", "(−) Impuesto SIMPLE", "Utilidad neta"]


def _orden_filas_er(ers):
    """Orden común de las filas de varios estados de resultados: cada cuenta de detalle queda bajo su grupo
    aunque solo tenga saldo en alguno de ellos (un mes o el periodo comparable)."""
    detalle = defaultdict(set)
    for er in ers:
        grupo = None
        for k, _, _ in _filas_er(er):
            if k in FILAS_FIJAS_ER:
                grupo = k
            else:
                detalle[grupo].add(k)
    orden = sorted(detalle[None])
    for g in FILAS_FIJAS_ER:
        orden.append(g)
        orden += sorted(detalle[g])  # las etiquetas empiezan por el código de la cuenta
    return orden


def _filas_er(er):
    """Filas (etiqueta, valor, estilo) del estado de resultados, con el detalle por cuenta."""
    filas = [("Ingresos operacionales", er["ingresos_op"], "grupo")]
    filas += [(f"   {c.codigo} {c.nombre}", v, "") for c, v in er["det_ingresos_op"]]
    filas.append(("(−) Gastos de administración", er["gastos_admin"], "grupo"))
    filas += [(f"   {c.codigo} {c.nombre}", v, "") for c, v in er["det_gastos_admin"]]
    if er["gastos_ventas"]:
        filas.append(("(−) Gastos de ventas", er["gastos_ventas"], "grupo"))
    filas.append(("Utilidad operacional", er["utilidad_operacional"], "total"))
    filas.append(("(+) Ingresos no operacionales", er["ingresos_no_op"], "grupo"))
    filas.append(("(−) Gastos no operacionales", er["gastos_no_op"], "grupo"))
    filas.append(("Utilidad antes de impuestos", er["antes_impuestos"], "total"))
    filas.append(("(−) Impuesto SIMPLE", er["impuesto"], ""))
    filas.append(("Utilidad neta", er["utilidad_neta"], "total"))
    return filas


def comparativo_resultados(session, desde, hasta, modo="anio"):
    """Estado de resultados del periodo frente al comparable, con variación absoluta y relativa (análisis
    horizontal) y participación sobre los ingresos (análisis vertical)."""
    d2, h2 = periodo_comparable(desde, hasta, modo)
    actual, anterior = reportes.estado_resultados(session, desde, hasta), reportes.estado_resultados(session, d2, h2)
    a = {k: v for k, v, _ in _filas_er(actual)}
    b = {k: v for k, v, _ in _filas_er(anterior)}
    estilos = {k: e for k, _, e in _filas_er(actual)}
    estilos.update({k: e for k, _, e in _filas_er(anterior) if k not in estilos})
    orden = _orden_filas_er([actual, anterior])  # las cuentas del periodo anterior quedan junto a su grupo
    base_a, base_b = actual["ingresos_op"] + actual["ingresos_no_op"], anterior["ingresos_op"] + anterior["ingresos_no_op"]
    filas = []
    for k in orden:
        va, vb = a.get(k, CERO), b.get(k, CERO)
        if not va and not vb:
            continue
        filas.append({"concepto": k, "actual": va, "anterior": vb, "variacion": va - vb,
                      "variacion_pct": _pct(va - vb, abs(vb)) if vb else None,
                      "vertical_actual": _pct(va, base_a), "vertical_anterior": _pct(vb, base_b),
                      "estilo": estilos.get(k, "")})
    return {"filas": filas, "desde": desde, "hasta": hasta, "desde2": d2, "hasta2": h2}


def comparativo_balance(session, corte, modo="anio"):
    corte2 = periodo_comparable(corte, corte, modo)[1]
    a, b = reportes.balance_general(session, corte), reportes.balance_general(session, corte2)

    def filas_de(bg):
        """Filas del balance agrupadas por sección, para que las cuentas que solo trae una fecha queden en su sección."""
        return [
            [("ACTIVO", bg["activo"], "grupo")]
            + [(f"   {c.codigo} {c.nombre}", v, "") for c, v in bg["det_activo"]],
            [("PASIVO", bg["pasivo"], "grupo")]
            + [(f"   {c.codigo} {c.nombre}", v, "") for c, v in bg["det_pasivo"]],
            [("PATRIMONIO", bg["total_patrimonio"], "grupo")]
            + [(f"   {c.codigo} {c.nombre}", v, "") for c, v in bg["det_patrimonio"]],
            [("   Resultados de ejercicios anteriores", bg["anteriores"], ""),
             ("   Resultado del ejercicio", bg["resultado"], ""),
             ("Total pasivo y patrimonio", bg["pasivo"] + bg["total_patrimonio"], "total")],
        ]
    sa, sb = filas_de(a), filas_de(b)
    fa, fb = [f for sec in sa for f in sec], [f for sec in sb for f in sec]
    da, db = {k: v for k, v, _ in fa}, {k: v for k, v, _ in fb}
    estilos = {k: e for k, _, e in fa + fb}
    # Las filas que solo trae el periodo anterior (p. ej. la 2408 por pagar cuando hoy es saldo a favor) van al
    # final de su sección, no después del total.
    orden = []
    for seca, secb in zip(sa, sb):
        orden += [k for k, _, _ in seca] + [k for k, _, _ in secb if k not in da]
    filas = []
    for k in orden:
        va, vb = da.get(k, CERO), db.get(k, CERO)
        if not va and not vb:
            continue
        filas.append({"concepto": k, "actual": va, "anterior": vb, "variacion": va - vb,
                      "variacion_pct": _pct(va - vb, abs(vb)) if vb else None,
                      "vertical_actual": _pct(va, a["activo"]), "vertical_anterior": _pct(vb, b["activo"]),
                      "estilo": estilos.get(k, "")})
    return {"filas": filas, "corte": corte, "corte2": corte2, "cuadre": a["cuadre"] or b["cuadre"]}


def resultados_mensuales(session, anio: int):
    """Estado de resultados con una columna por mes y el total del año."""
    meses = []
    for mes in range(1, 13):
        inicio = date(anio, mes, 1)
        fin = _dia_anterior(date(anio + (mes == 12), (mes % 12) + 1, 1))
        meses.append(reportes.estado_resultados(session, inicio, fin))
    anual = reportes.estado_resultados(session, date(anio, 1, 1), date(anio, 12, 31))
    claves = _orden_filas_er(meses + [anual])
    estilos = {k: e for er in meses + [anual] for k, _, e in _filas_er(er)}
    filas = []
    for k in claves:
        valores = [dict((kk, vv) for kk, vv, _ in _filas_er(er)).get(k, CERO) for er in meses]
        total = dict((kk, vv) for kk, vv, _ in _filas_er(anual)).get(k, CERO)
        if any(valores) or total:
            filas.append({"concepto": k, "meses": valores, "total": total, "estilo": estilos.get(k, "")})
    return filas


# ------------------------------------------------------------------ indicadores

def indicadores(session, anio: int, corte: date | None = None):
    corte = corte or date.today()
    if corte.year != anio:
        corte = date(anio, 12, 31)
    inicio = date(anio, 1, 1)
    er = reportes.estado_resultados(session, inicio, corte)
    bg = reportes.balance_general(session, corte)
    sumas = reportes._sumas_por_cuenta(session, hasta=corte)
    corrientes = ("21", "22", "23", "24", "25", "28")
    # Un pasivo corriente con saldo débito (p. ej. el saldo a favor de IVA en la 2408) es un activo corriente,
    # igual que en el balance: no se resta del pasivo.
    deudores = sum((v for g, v in reportes.pasivos_con_saldo_debito(sumas).items() if g.startswith(corrientes)), CERO)
    activo_corriente = sum((reportes._saldo_prefijo(sumas, p, "D") for p in ("11", "12", "13")), CERO) + deudores
    pasivo_corriente = sum((reportes._saldo_prefijo(sumas, p, "C") for p in corrientes), CERO) + deudores
    ingresos = er["ingresos_op"] + er["ingresos_no_op"]
    gastos = er["gastos_admin"] + er["gastos_ventas"] + er["gastos_no_op"]
    dias = (corte - inicio).days + 1
    _, tot_cartera = cartera.cartera_por_edades(session, corte)
    cartera_total = tot_cartera["total"]
    vencida = cartera_total - tot_cartera["Por vencer"]
    ingresos_dia = ingresos / Decimal(dias) if dias else CERO
    # La cartera incluye IVA y los ingresos no: se compara en la misma base (sin IVA).
    from .config import TARIFA_IVA
    cartera_sin_iva = cartera_total / (1 + Decimal(str(TARIFA_IVA)))
    dso = (cartera_sin_iva / ingresos_dia).quantize(Decimal("1")) if ingresos_dia else None
    meses = Decimal(corte.month) if corte.year == anio else Decimal(12)
    er_ant = reportes.estado_resultados(session, *periodo_comparable(inicio, corte))
    ingresos_ant = er_ant["ingresos_op"] + er_ant["ingresos_no_op"]
    proy = impuestos.proyeccion_anual(session, anio, corte)
    efectivo = reportes.saldo_cuenta(session, PREFIJO_EFECTIVO, corte)
    gasto_mensual = gastos / meses if meses else CERO
    return [
        {"grupo": "Rentabilidad", "nombre": "Margen operacional", "valor": _pct(er["utilidad_operacional"], ingresos),
         "formato": "pct", "ayuda": "Utilidad operacional / ingresos. Cuánto queda de cada peso facturado después de los gastos del despacho."},
        {"grupo": "Rentabilidad", "nombre": "Margen neto", "valor": _pct(er["utilidad_neta"], ingresos), "formato": "pct",
         "ayuda": "Utilidad neta / ingresos (ya con el impuesto SIMPLE causado)."},
        {"grupo": "Rentabilidad", "nombre": "Gastos sobre ingresos", "valor": _pct(gastos, ingresos), "formato": "pct",
         "ayuda": "Qué porcentaje de los ingresos se va en gastos."},
        {"grupo": "Rentabilidad", "nombre": "Crecimiento de ingresos vs. año anterior",
         "valor": _pct(ingresos - ingresos_ant, ingresos_ant) if ingresos_ant else None, "formato": "pct",
         "ayuda": "Mismo periodo del año anterior."},
        {"grupo": "Rentabilidad", "nombre": "Ingreso promedio mensual", "valor": (ingresos / meses).quantize(Decimal("1")) if meses else CERO,
         "formato": "pesos", "ayuda": f"Ingresos de {anio} divididos por los meses transcurridos."},
        {"grupo": "Rentabilidad", "nombre": "Punto de equilibrio mensual", "valor": gasto_mensual.quantize(Decimal("1")),
         "formato": "pesos", "ayuda": "Gasto promedio mensual: lo mínimo que hay que facturar al mes para no perder."},
        {"grupo": "Liquidez y endeudamiento", "nombre": "Razón corriente", "valor": (activo_corriente / pasivo_corriente).quantize(Decimal("0.01")) if pasivo_corriente else None,
         "formato": "veces", "ayuda": "Activo corriente / pasivo corriente. Mayor que 1 significa que hay con qué pagar lo que vence pronto."},
        {"grupo": "Liquidez y endeudamiento", "nombre": "Efectivo disponible", "valor": efectivo, "formato": "pesos", "ayuda": "Caja y bancos a la fecha."},
        {"grupo": "Liquidez y endeudamiento", "nombre": "Meses de gastos cubiertos", "valor": (efectivo / gasto_mensual).quantize(Decimal("0.1")) if gasto_mensual else None,
         "formato": "veces", "ayuda": "Efectivo / gasto promedio mensual: cuántos meses aguanta el despacho sin facturar."},
        {"grupo": "Liquidez y endeudamiento", "nombre": "Endeudamiento", "valor": _pct(bg["pasivo"], bg["activo"]), "formato": "pct",
         "ayuda": "Pasivo / activo."},
        {"grupo": "Cartera", "nombre": "Días promedio de cobro (DSO)", "valor": dso, "formato": "dias",
         "ayuda": "Cartera pendiente (sin IVA) / ingreso diario promedio. Cuántos días tardan en pagarle en promedio."},
        {"grupo": "Cartera", "nombre": "Cartera vencida sobre total", "valor": _pct(vencida, cartera_total), "formato": "pct",
         "ayuda": "Parte de la cartera que ya pasó su fecha de vencimiento."},
        {"grupo": "Impuestos", "nombre": "Carga tributaria estimada (SIMPLE + IVA neto)", "valor": _pct(proy.carga_total, proy.ingresos_proyectados) if proy.ingresos_proyectados else None,
         "formato": "pct", "ayuda": "Impuestos proyectados del año sobre los ingresos proyectados."},
        {"grupo": "Impuestos", "nombre": "Tarifa SIMPLE aplicable", "valor": (proy.tarifa * 100).quantize(Decimal("0.1")), "formato": "pct",
         "ayuda": "Según los ingresos proyectados del año (art. 908 E.T.)."},
    ]


# ------------------------------------------------------------------ cuentas por pagar

EDADES_CXP = cartera.EDADES


def saldo_gasto_al(g: Gasto, al: date) -> Decimal:
    return g.saldo_al(al)


def facturas_por_pagar(session, al: date | None = None, proveedor_id=None):
    """Facturas a crédito con saldo a la fecha. Las notas crédito a crédito sin factura asociada rebajan el saldo
    de las facturas más antiguas del mismo proveedor (así el total coincide con la 2205 y el 1009)."""
    al = al or date.today()
    q = (session.query(Gasto).options(selectinload(Gasto.pagos), selectinload(Gasto.notas_credito),
                                      selectinload(Gasto.proveedor), selectinload(Gasto.categoria))
         .filter(Gasto.forma_pago == "credito", Gasto.tipo_soporte != "NC", Gasto.fecha <= al))
    q_nc = session.query(Gasto).filter(Gasto.fecha <= al, Gasto.forma_pago == "credito", Gasto.tipo_soporte == "NC",
                                       Gasto.referencia_id.is_(None))
    if proveedor_id:
        q = q.filter(Gasto.proveedor_id == proveedor_id)
        q_nc = q_nc.filter(Gasto.proveedor_id == proveedor_id)
    res = []
    for g in q.order_by(Gasto.fecha, Gasto.id):
        saldo = saldo_gasto_al(g, al)
        if saldo > 0:
            res.append([g, saldo])
    sueltas = defaultdict(lambda: CERO)
    for nc in q_nc:
        sueltas[nc.proveedor_id] += nc.total
    if sueltas:
        for fila in sorted(res, key=lambda f: (f[0].vencimiento or f[0].fecha, f[0].fecha, f[0].id)):
            credito = sueltas.get(fila[0].proveedor_id, CERO)
            if credito > 0:
                aplicado = min(credito, fila[1])
                fila[1] -= aplicado
                sueltas[fila[0].proveedor_id] = credito - aplicado
    return [(g, saldo) for g, saldo in res if saldo > 0]


def notas_credito_proveedor_mal_a_credito(session):
    """NC de proveedor por pagar (rebajan la 2205) que no caben en lo pendiente de su factura. La 1.6.0 importaba
    toda NC a crédito, aun sobre facturas de contado o ya pagadas: su reintegro es al banco y, mientras no se
    corrijan, la 2205 no coincide con las cuentas por pagar ni con el 1009."""
    res = []
    for nc in (session.query(Gasto).filter(Gasto.tipo_soporte == "NC", Gasto.forma_pago == "credito",
                                           Gasto.referencia_id.isnot(None)).order_by(Gasto.fecha, Gasto.id)):
        try:
            if nc.forma_pago_nota_credito(nc.referencia, None) != "credito":
                res.append(nc)
        except ValueError:  # supera lo que queda de la factura
            res.append(nc)
    return res


def cuentas_por_pagar_edades(session, al: date | None = None):
    al = al or date.today()
    proveedores = {}
    for g, saldo in facturas_por_pagar(session, al):
        clave = g.proveedor_id or 0
        fila = proveedores.setdefault(clave, {"proveedor": g.proveedor, "total": CERO, **{e[0]: CERO for e in EDADES_CXP}})
        dias = (al - (g.vencimiento or g.fecha)).days
        for nombre, desde, hasta in EDADES_CXP:
            if desde is None and dias <= 0 or desde is not None and dias >= desde and (hasta is None or dias <= hasta):
                fila[nombre] += saldo
                break
        fila["total"] += saldo
    # Las notas crédito sin factura asociada ya rebajaron las facturas más antiguas en facturas_por_pagar
    proveedores = {k: f for k, f in proveedores.items() if f["total"] > 0}
    filas = sorted(proveedores.values(), key=lambda f: -f["total"])
    totales = {"total": sum((f["total"] for f in filas), CERO)}
    for e in EDADES_CXP:
        totales[e[0]] = sum((f[e[0]] for f in filas), CERO)
    return filas, totales


def gastos_por_proveedor(session, desde, hasta):
    totales = defaultdict(lambda: {"total": CERO, "iva": CERO, "n": 0, "proveedor": None})
    for g in (session.query(Gasto).options(selectinload(Gasto.proveedor), selectinload(Gasto.categoria))
              .filter(Gasto.fecha.between(desde, hasta))):
        if reportes.es_activo_fijo(g.categoria):  # compra de un activo: no es gasto (se deprecia)
            continue
        f = totales[g.proveedor_id or 0]
        f["proveedor"] = g.proveedor
        f["total"] += g.signo * (g.total - g.iva_desc_valor)
        f["iva"] += g.signo * g.iva_desc_valor
        f["n"] += 1 if g.tipo_soporte != "NC" else 0
    filas = sorted((f for f in totales.values() if f["total"] or f["iva"]), key=lambda f: -f["total"])
    total = sum((f["total"] for f in filas), CERO)
    for f in filas:
        f["pct"] = _pct(f["total"], total)
    return filas, total


def gastos_por_categoria_mensual(session, anio: int):
    """Gastos por categoría y mes, con el personal y los demás gastos contables: los totales son los del estado de
    resultados de cada mes."""
    tabla = defaultdict(lambda: [CERO] * 12)
    for i in range(12):
        inicio = date(anio, i + 1, 1)
        for nombre, valor in reportes.gastos_por_categoria(session, inicio, _fin_de_mes(inicio)):
            tabla[nombre][i] = valor
    filas = [(nombre, meses, sum(meses, CERO)) for nombre, meses in tabla.items()]
    filas.sort(key=lambda f: -f[2])
    totales = [sum((f[1][i] for f in filas), CERO) for i in range(12)]
    return filas, totales, sum(totales, CERO)


# ------------------------------------------------------------------ rentabilidad por cliente y asunto

def rentabilidad(session, desde, hasta):
    """Ingresos (sin IVA, netos de NC) menos gastos imputados a cada cliente/asunto."""
    por_cliente = defaultdict(lambda: {"ingresos": CERO, "gastos": CERO, "reembolsables": CERO, "asuntos": {}})
    ventas = (session.query(DocumentoVenta).options(selectinload(DocumentoVenta.cliente), selectinload(DocumentoVenta.asunto))
              .filter(DocumentoVenta.fecha.between(desde, hasta), DocumentoVenta.anulada.is_(False)))
    clientes = {}
    for v in ventas:
        clientes[v.cliente_id] = v.cliente
        c = por_cliente[v.cliente_id]
        c["ingresos"] += v.signo * v.ingreso
        if v.asunto_id:
            a = c["asuntos"].setdefault(v.asunto_id, {"asunto": v.asunto, "ingresos": CERO, "gastos": CERO})
            a["ingresos"] += v.signo * v.ingreso
    gastos = (session.query(Gasto).options(selectinload(Gasto.asunto).selectinload(Asunto.cliente))
              .filter(Gasto.fecha.between(desde, hasta), Gasto.asunto_id.isnot(None)))
    for g in gastos:
        cid = g.asunto.cliente_id
        clientes.setdefault(cid, g.asunto.cliente)
        c = por_cliente[cid]
        costo = g.signo * (g.total - g.iva_desc_valor)
        c["gastos"] += costo
        if g.reembolsable and not g.reembolsado:
            c["reembolsables"] += costo
        a = c["asuntos"].setdefault(g.asunto_id, {"asunto": g.asunto, "ingresos": CERO, "gastos": CERO})
        a["gastos"] += costo
    filas = []
    for cid, c in por_cliente.items():
        margen = c["ingresos"] - c["gastos"]
        asuntos = sorted(c["asuntos"].values(), key=lambda a: -(a["ingresos"] - a["gastos"]))
        for a in asuntos:
            a["margen"] = a["ingresos"] - a["gastos"]
            a["margen_pct"] = _pct(a["margen"], a["ingresos"])
        filas.append({"cliente": clientes.get(cid), "ingresos": c["ingresos"], "gastos": c["gastos"], "margen": margen,
                      "margen_pct": _pct(margen, c["ingresos"]), "reembolsables": c["reembolsables"], "asuntos": asuntos})
    filas.sort(key=lambda f: -f["margen"])
    totales = {k: sum((f[k] for f in filas), CERO) for k in ("ingresos", "gastos", "margen", "reembolsables")}
    return filas, totales


def gastos_reembolsables_pendientes(session):
    return (session.query(Gasto).options(selectinload(Gasto.asunto).selectinload(Asunto.cliente), selectinload(Gasto.proveedor))
            .filter(Gasto.reembolsable.is_(True), Gasto.reembolsado.is_(False), Gasto.tipo_soporte != "NC")
            .order_by(Gasto.fecha).all())


# ------------------------------------------------------------------ presupuesto

def presupuesto_del_anio(session, anio: int) -> dict:
    return {p.clave: p.valor for p in session.query(Presupuesto).filter_by(anio=anio)}


def guardar_presupuesto(session, anio: int, valores: dict):
    actuales = {p.clave: p for p in session.query(Presupuesto).filter_by(anio=anio)}
    for clave, valor in valores.items():
        valor = contab.redondear(valor or 0)
        if clave in actuales:
            actuales[clave].valor = valor
        elif valor:
            session.add(Presupuesto(anio=anio, clave=clave, valor=valor))


def presupuesto_vs_real(session, anio: int, corte: date | None = None):
    """Compara lo presupuestado (anual, prorrateado a los meses transcurridos) con lo ejecutado."""
    corte = corte or date.today()
    if corte.year > anio:
        corte = date(anio, 12, 31)
    elif corte.year < anio:
        corte = date(anio, 1, 1)
    meses = corte.month
    inicio_anio, fin_anio = date(anio, 1, 1), date(anio, 12, 31)
    factor = Decimal((corte - inicio_anio).days + 1) / Decimal((fin_anio - inicio_anio).days + 1)
    pres = presupuesto_del_anio(session, anio)
    inicio = date(anio, 1, 1)
    # Lo real sale de la contabilidad causada (clase 4, sin el asiento de cierre), como el estado de resultados,
    # y no de la base del SIMPLE, que puede estar en base de caja.
    er = reportes.estado_resultados(session, inicio, corte)
    ingresos_real = er["ingresos_op"] + er["ingresos_no_op"]
    filas = []

    def fila(nombre, clave, real, inversion=False):
        anual = pres.get(clave, CERO)
        esperado = contab.redondear(anual * factor)
        filas.append({"concepto": nombre, "clave": clave, "anual": anual, "esperado": esperado, "real": real,
                      "diferencia": real - esperado, "ejecucion_anual": _pct(real, anual), "ejecucion": _pct(real, esperado),
                      "inversion": inversion})
    fila("Ingresos", "ingresos", ingresos_real)
    reales = defaultdict(lambda: CERO)
    for g in session.query(Gasto).filter(Gasto.fecha.between(inicio, corte)):
        reales[g.categoria_id] += g.signo * (g.total - g.iva_desc_valor)
    categorias = session.query(CategoriaGasto).order_by(CategoriaGasto.nombre).all()
    total_gasto_pres = total_gasto_real = CERO
    total_inv_pres = total_inv_real = CERO
    for c in categorias:
        clave = f"categoria:{c.id}"
        if clave in pres or reales.get(c.id):
            # Las compras de activos fijos son inversión: van al balance y su gasto es la depreciación
            inversion = reportes.es_activo_fijo(c)
            fila(c.nombre, clave, reales.get(c.id, CERO), inversion)
            if inversion:
                total_inv_pres += pres.get(clave, CERO)
                total_inv_real += reales.get(c.id, CERO)
            else:
                total_gasto_pres += pres.get(clave, CERO)
                total_gasto_real += reales.get(c.id, CERO)
    # Sueldos, prestaciones y aportes del empleador: se presupuestan en un solo renglón
    personal = reportes.gastos_personal(session, inicio, corte)
    if personal or pres.get("personal"):
        fila(reportes.CATEGORIA_PERSONAL, "personal", personal)
        total_gasto_pres += pres.get("personal", CERO)
        total_gasto_real += personal
    # Depreciación, intereses, gastos bancarios descontados de rendimientos y ajustes manuales: gastos sin factura
    otros = er["gastos_admin"] + er["gastos_ventas"] + er["gastos_no_op"] - total_gasto_real
    if otros:
        fila("Depreciación y otros gastos contables", "otros_contables", otros)
        total_gasto_real += otros
    return {"filas": filas, "meses": meses, "corte": corte, "categorias": categorias,
            "total_gastos_anual": total_gasto_pres, "total_gastos_real": total_gasto_real,
            "total_gastos_esperado": contab.redondear(total_gasto_pres * factor),
            "total_inversion_anual": total_inv_pres, "total_inversion_real": total_inv_real,
            "total_inversion_esperado": contab.redondear(total_inv_pres * factor),
            "utilidad_presupuestada": pres.get("ingresos", CERO) - total_gasto_pres,
            "utilidad_real": ingresos_real - total_gasto_real}


# ------------------------------------------------------------------ SIMPLE vs régimen ordinario

TARIFA_RENTA_ORDINARIA = Decimal("0.35")
SOBRETASA_ORDINARIO = Decimal("0.05")


def comparar_regimenes(session, anio: int, corte: date | None = None):
    """Estimación: impuesto SIMPLE consolidado frente a renta ordinaria (35 % sobre la utilidad) más ICA.
    Es una aproximación para decidir cada enero si conviene seguir en el SIMPLE."""
    proy = impuestos.proyeccion_anual(session, anio, corte)
    inicio = date(anio, 1, 1)
    fin = min(corte or date.today(), date(anio, 12, 31)) if (corte or date.today()).year >= anio else date(anio, 12, 31)
    er = reportes.estado_resultados(session, inicio, fin)
    factor = (proy.ingresos_proyectados / proy.ingresos_a_la_fecha) if proy.ingresos_a_la_fecha else Decimal(1)
    gastos = er["gastos_admin"] + er["gastos_ventas"] + er["gastos_no_op"]
    gastos_proy = contab.redondear(gastos * factor, "1")
    ingresos = proy.ingresos_proyectados
    ica_por_mil = impuestos.ica_por_mil(session)
    ica = contab.redondear(ingresos * ica_por_mil / 1000, "1")
    # En el ordinario el ICA pagado es deducible de la renta (art. 115 E.T.). Desde 2027 se puede escoger, en cambio, un
    # descuento del 50 % (art. 69 de la Ley 2646 de 2026): la pantalla lo advierte y la estimación no lo calcula.
    utilidad_fiscal = max(ingresos - gastos_proy - ica, CERO)
    # Sobretasa de 5 puntos con renta líquida desde 38.000 UVT (art. 240 E.T., par. 8, y art. 70 de la Ley 2646 de 2026).
    # En 2029 y 2030 puede bajar o no aplicar según el PIB: se advierte y no se suma.
    umbral = 38000 * impuestos.uvt(anio, session)
    sobretasa = SOBRETASA_ORDINARIO if anio in (2027, 2028) else CERO
    tarifa = TARIFA_RENTA_ORDINARIA + (sobretasa if utilidad_fiscal >= umbral else CERO)
    posible = contab.redondear(utilidad_fiscal * SOBRETASA_ORDINARIO, "1") if (anio in (2029, 2030)
                                                                             and utilidad_fiscal >= umbral) else CERO
    renta = contab.redondear(utilidad_fiscal * tarifa, "1")
    renta_neta = renta
    ordinario = renta + ica
    # Los aportes a pensión del empleador se descuentan del SIMPLE, menos del ICA que incluye (art. 903 par. 4 E.T.).
    # En el ordinario ya están entre los gastos deducibles.
    pension = contab.redondear(impuestos.pension_empleador_pagada(session, inicio, fin) * factor, "1")
    descuento_pension = min(pension, max(proy.simple_proyectado - ica, CERO))
    simple = proy.simple_proyectado - descuento_pension
    # Renta líquida en que ambos cuestan igual: 0,35·renta + ICA = SIMPLE. Si llega al umbral de la sobretasa, con 0,40, y
    # nunca por debajo del umbral, donde el costo del ordinario salta
    indiferente = (simple - ica) / TARIFA_RENTA_ORDINARIA
    if sobretasa and indiferente >= umbral:
        indiferente = max((simple - ica) / (TARIFA_RENTA_ORDINARIA + sobretasa), umbral)
    return {"proyeccion": proy, "ingresos": ingresos, "gastos": gastos_proy, "utilidad": utilidad_fiscal,
            "renta": renta, "ica": ica, "ica_por_mil": ica_por_mil, "renta_neta": renta_neta, "ordinario": ordinario,
            "simple": simple, "simple_bruto": proy.simple_proyectado, "descuento_pension": descuento_pension,
            "tarifa_simple": proy.tarifa, "diferencia": ordinario - simple,
            "sobretasa": tarifa > TARIFA_RENTA_ORDINARIA, "sobretasa_posible": posible, "tarifa_renta": tarifa, "margen": _pct(utilidad_fiscal, ingresos),
            # Con la misma definición de margen que c.margen (renta líquida tras deducir el ICA)
            "margen_indiferencia": _pct(indiferente, ingresos) if ingresos else None}


# ------------------------------------------------------------------ informe de conciliación bancaria

def informe_conciliacion(session, banco: Banco, corte: date, saldo_extracto: Decimal | None):
    """Saldo según libros, partidas en libros que no aparecen en el extracto, partidas del extracto sin registrar
    y el saldo que debería mostrar el extracto.

    Lo registrado en libros antes de la primera línea importada (saldos iniciales, movimientos de meses cuyo extracto
    no se importó) se da por incluido en el saldo con que empieza ese extracto. La excepción es lo que ya se vinculó
    con una línea posterior al corte: un pago del 30 que el banco cobró el 3 estaba en tránsito y se lista.
    También cuenta como anterior el asiento manual de saldos iniciales (contra patrimonio) con la misma fecha de esa
    primera línea, salvo que el extracto traiga ese día una línea por el mismo valor (un aporte que sí entró)."""
    saldo_libros = reportes.saldo_cuenta(session, banco.cuenta, corte)
    # Solo cuentan las líneas del extracto hasta el corte: una partida de libros cruzada con una línea posterior
    # todavía no aparece en el extracto de esa fecha.
    conciliados = {(m.origen_tipo, m.origen_id) for m in session.query(MovimientoBanco)
                   .filter_by(banco_id=banco.id, estado="conciliado").filter(MovimientoBanco.fecha <= corte)}
    lineas_banco = session.query(MovimientoBanco).filter_by(banco_id=banco.id)
    primera_linea = lineas_banco.order_by(MovimientoBanco.fecha).first()
    desde_extracto = primera_linea.fecha if primera_linea else None
    vinculados = {(m.origen_tipo, m.origen_id) for m in lineas_banco.filter_by(estado="conciliado")}
    ese_dia = {m.valor for m in lineas_banco.filter_by(fecha=desde_extracto)} if desde_extracto else set()
    en_libros_sin_extracto, anteriores = [], []
    movs = (session.query(Movimiento).join(Asiento).options(selectinload(Movimiento.asiento))
            .filter(Movimiento.cuenta == banco.cuenta, Asiento.fecha <= corte).all())
    for m in movs:
        a = m.asiento
        if a.origen and ":" in a.origen:
            tipo, _, oid = a.origen.partition(":")
            if tipo == "venta" or tipo.startswith("depre") or tipo in ("simple", "cierre"):
                continue
            clave = (tipo, int(oid) if oid.isdecimal() else None)
        else:
            clave = ("asiento", a.id)
        if clave in conciliados:
            continue
        saldo_inicial = (a.fecha == desde_extracto and a.origen is None and m.debito - m.credito not in ese_dia
                         and any(l.cuenta.startswith("3") for l in a.lineas))
        if desde_extracto and (a.fecha < desde_extracto or saldo_inicial) and clave not in vinculados:
            anteriores.append((a, m.debito - m.credito))
        else:
            en_libros_sin_extracto.append((a, m.debito - m.credito))
    for partidas in (en_libros_sin_extracto, anteriores):
        partidas.sort(key=lambda par: (par[0].fecha, par[0].id))
    pendientes = (session.query(MovimientoBanco).filter_by(banco_id=banco.id, estado="pendiente")
                  .filter(MovimientoBanco.fecha <= corte).order_by(MovimientoBanco.fecha).all())
    # Líneas del extracto hasta el corte cuyo documento se registró en libros DESPUÉS del corte (consignación del
    # 31 registrada el 1.º): el extracto ya las tiene y los libros al corte todavía no.
    posteriores = []
    for m in (session.query(MovimientoBanco).filter_by(banco_id=banco.id, estado="conciliado")
              .filter(MovimientoBanco.fecha <= corte).order_by(MovimientoBanco.fecha)):
        if m.origen_tipo == "asiento":
            a = session.get(Asiento, m.origen_id)
        else:
            a = session.query(Asiento).filter_by(origen=f"{m.origen_tipo}:{m.origen_id}").order_by(Asiento.id).first()
        if a is not None and a.fecha > corte:
            m.registrado_el = a.fecha
            posteriores.append(m)
    pendientes = pendientes + posteriores
    total_libros_sin_extracto = sum((v for _, v in en_libros_sin_extracto), CERO)
    total_pendientes = sum((m.valor for m in pendientes), CERO)
    extracto_esperado = saldo_libros - total_libros_sin_extracto + total_pendientes
    return {"banco": banco, "corte": corte, "saldo_libros": saldo_libros, "en_libros": en_libros_sin_extracto,
            "total_en_libros": total_libros_sin_extracto, "pendientes": pendientes, "total_pendientes": total_pendientes,
            "extracto_esperado": extracto_esperado, "saldo_extracto": saldo_extracto,
            "diferencia": (saldo_extracto - extracto_esperado) if saldo_extracto is not None else None,
            "tiene_extracto": primera_linea is not None, "posteriores": posteriores, "desde_extracto": desde_extracto,
            "anteriores": anteriores, "total_anteriores": sum((v for _, v in anteriores), CERO)}


# ------------------------------------------------------------------ resumen mensual (para el correo)

@dataclass
class ResumenMes:
    anio: int
    mes: int
    ingresos: Decimal = CERO
    gastos: Decimal = CERO
    recaudado: Decimal = CERO
    cartera: Decimal = CERO
    cartera_vencida: Decimal = CERO
    efectivo: Decimal = CERO
    por_pagar: Decimal = CERO
    simple_estimado: Decimal = CERO
    alertas: list = field(default_factory=list)


def resumen_mensual(session, anio: int, mes: int) -> ResumenMes:
    from .models import PagoParticipacion, Recaudo
    inicio = date(anio, mes, 1)
    fin = _dia_anterior(date(anio + (mes == 12), (mes % 12) + 1, 1))
    er = reportes.estado_resultados(session, inicio, fin)
    r = ResumenMes(anio, mes)
    r.ingresos = er["ingresos_op"] + er["ingresos_no_op"]
    r.gastos = er["gastos_admin"] + er["gastos_ventas"] + er["gastos_no_op"]
    # Recaudos de clientes y pagos del socio gestor, como en el tablero
    r.recaudado = sum((x.valor for modelo in (Recaudo, PagoParticipacion)
                       for x in session.query(modelo).filter(modelo.fecha.between(inicio, fin))), CERO)
    _, tot = cartera.cartera_por_edades(session, fin)
    r.cartera, r.cartera_vencida = tot["total"], tot["total"] - tot["Por vencer"]
    r.efectivo = reportes.saldo_cuenta(session, PREFIJO_EFECTIVO, fin)
    r.por_pagar = cuentas_por_pagar_edades(session, fin)[1]["total"]
    bim = impuestos.bimestre_de(fin)
    r.simple_estimado = impuestos.recibo_2593(session, anio, bim).total  # del bimestre que incluye el mes
    return r
