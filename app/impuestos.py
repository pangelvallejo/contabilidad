"""IVA bimestral, recibo 2593, declaración anual SIMPLE (F260) e IVA anual (F300)."""
import calendar
import json
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import func
from sqlalchemy.orm import selectinload

from . import config as cfg
from . import contab, parametros
from .models import CERO, Asiento, AplicacionRecaudo, DocumentoVenta, Gasto, Movimiento, PagoImpuesto, Recaudo

MIL = Decimal("1000")
ICA_BOGOTA_POR_MIL = Decimal("9.66")  # actividades jurídicas (CIIU 6910) en Bogotá; se puede cambiar en Configuración


def redondeo_dian(valor: Decimal) -> Decimal:
    """Los valores de declaraciones y recibos se aproximan al múltiplo de mil más cercano."""
    return (Decimal(valor) / MIL).quantize(Decimal("1"), rounding="ROUND_HALF_UP") * MIL


def rango_bimestre(anio, bim):
    inicio = date(anio, 2 * bim - 1, 1)
    mes_fin = 2 * bim
    return inicio, date(anio, mes_fin, calendar.monthrange(anio, mes_fin)[1])


def bimestre_de(f: date) -> int:
    return (f.month + 1) // 2


def nombre_bimestre(bim):
    a, b = cfg.BIMESTRES[bim]
    return f"{a}-{b}"


def uvt(anio, session=None):
    """UVT del año: la registrada por el usuario, la del programa o, si falta, la de otro año (ver parametros.valor)."""
    return parametros.valor(session, "uvt", anio)[0]


def tarifa(ingresos: Decimal, anio: int, tabla, session=None) -> Decimal:
    """Art. 908 E.T.: cada tramo va desde el límite anterior (inclusive) hasta el siguiente (exclusive)."""
    en_uvt = ingresos / uvt(anio, session)
    for hasta, t in tabla:
        if en_uvt < hasta:
            return Decimal(str(t))
    return Decimal(str(tabla[-1][1]))


def ica_por_mil(session) -> Decimal:
    return contab.d(contab.config(session, "ica_por_mil", str(ICA_BOGOTA_POR_MIL)))


def no_participan(session):
    """Documentos de los empleados cuyo aporte a pensión no da descuento, según la marca de su ficha."""
    from .models import Empleado
    return {e.documento for e in session.query(Empleado).filter(Empleado.participa_actividad.is_(False))}


def pension_descontable(p, excluidos) -> Decimal:
    """Pensión a cargo del empleador de una planilla (sin mora), sin la de los empleados `excluidos`. Si el detalle por
    empleado no cuadra con lo pagado no se puede separar, y cuenta completa."""
    total = p.pension_empleador
    if not excluidos or p.detalle_cuadra is False:
        return total
    fuera = CERO
    for c in p.cotizantes:
        if str(c.get("documento")) in excluidos:
            propio = contab.d(c.get("pension_trabajador")) - contab.d(c.get("solidaridad")) - contab.d(c.get("voluntario"))
            fuera += (-1 if c.get("correccion") == "A" else 1) * (contab.d(c.get("pension")) - propio)
    return total - fuera


def pension_empleador_pagada(session, inicio: date, fin: date) -> Decimal:
    """Aportes a pensión a cargo del empleador de las planillas PILA pagadas en el periodo (sin mora), de los empleados que
    dan derecho al descuento."""
    from .models import PlanillaPila
    excluidos = no_participan(session)
    return sum((pension_descontable(p, excluidos) for p in session.query(PlanillaPila).options(selectinload(PlanillaPila.lineas))
                .filter(PlanillaPila.fecha.between(inicio, fin))), CERO)


# ------------------------------------------------------------------------- IVA

@dataclass
class ResumenIVA:
    inicio: date
    fin: date
    ventas: list = field(default_factory=list)
    gastos: list = field(default_factory=list)
    retenciones: list = field(default_factory=list)
    ingresos_gravados: Decimal = CERO      # base de los documentos con IVA (tarifa general), neta de notas crédito
    devoluciones_gravadas: Decimal = CERO  # base de las notas crédito con IVA (devoluciones en ventas gravadas)
    ingresos_no_gravados: Decimal = CERO   # ingresos sin IVA: exentos, excluidos o no gravados, netos de notas crédito
    devoluciones_no_gravadas: Decimal = CERO  # base de las notas crédito sin IVA (devoluciones en ventas no gravadas)
    iva_generado: Decimal = CERO
    iva_devoluciones: Decimal = CERO
    compras_base: Decimal = CERO           # base de las compras y servicios con IVA
    compras_no_gravadas: Decimal = CERO    # compras y gastos sin IVA (cuentas de cobro, GMF, etc.)
    iva_descontable: Decimal = CERO
    iva_no_descontable: Decimal = CERO
    reteiva: Decimal = CERO
    pagado: Decimal = CERO
    saldo_favor_anterior: Decimal = CERO  # solo si se configuró arrastrar el saldo a favor entre bimestres

    @property
    def ingresos(self):
        """Ingresos de las facturas y notas del periodo, sin IVA (gravados y no gravados)."""
        return self.ingresos_gravados + self.ingresos_no_gravados

    @property
    def ingresos_gravados_brutos(self):
        """Base gravada de las facturas, antes de notas crédito: la que corresponde al IVA generado (19 %)."""
        return self.ingresos_gravados + self.devoluciones_gravadas

    @property
    def ingresos_no_gravados_brutos(self):
        """Ingresos sin IVA de las facturas, antes de notas crédito: el formulario los pide en bruto."""
        return self.ingresos_no_gravados + self.devoluciones_no_gravadas

    @property
    def iva_generado_neto(self):
        return self.iva_generado - self.iva_devoluciones

    @property
    def neto(self):
        """Positivo: IVA a pagar. Negativo: saldo a favor del periodo."""
        return self.iva_generado_neto - self.iva_descontable - self.reteiva

    @property
    def neto_con_arrastre(self):
        return self.neto - self.saldo_favor_anterior

    @property
    def a_pagar(self):
        return redondeo_dian(max(self.neto_con_arrastre, CERO))

    @property
    def saldo_favor_siguiente(self):
        return max(-self.neto_con_arrastre, CERO)


def resumen_iva(session, inicio: date, fin: date) -> ResumenIVA:
    r = ResumenIVA(inicio, fin)
    r.ventas = (session.query(DocumentoVenta)
                .filter(DocumentoVenta.fecha.between(inicio, fin), DocumentoVenta.anulada.is_(False))
                .order_by(DocumentoVenta.fecha).all())
    for v in r.ventas:
        # Solo es base gravada lo que lleva IVA: base_gravada si viene del XML (facturas mixtas); si no, el ingreso.
        gravado = CERO
        if v.iva > 0:
            gravado = min(v.base_gravada, v.ingreso) if v.base_gravada and v.base_gravada > 0 else v.ingreso
        if v.tipo == "NC":
            r.iva_devoluciones += v.iva
            r.devoluciones_gravadas += gravado
            r.devoluciones_no_gravadas += v.ingreso - gravado
        else:
            r.iva_generado += v.iva
        r.ingresos_gravados += v.signo * gravado
        r.ingresos_no_gravados += v.signo * (v.ingreso - gravado)
    r.gastos = session.query(Gasto).filter(Gasto.fecha.between(inicio, fin)).order_by(Gasto.fecha).all()
    for g in r.gastos:
        if g.iva:
            r.compras_base += g.signo * g.subtotal
        else:
            r.compras_no_gravadas += g.signo * g.subtotal
        r.iva_descontable += g.signo * g.iva_desc_valor
        r.iva_no_descontable += g.signo * (g.iva - g.iva_desc_valor)
    candidatos = (session.query(DocumentoVenta)
                  .filter(DocumentoVenta.reteiva_aplica.is_(True), DocumentoVenta.anulada.is_(False),
                          DocumentoVenta.tipo != "NC",
                          func.coalesce(DocumentoVenta.reteiva_fecha, DocumentoVenta.fecha).between(inicio, fin))
                  .order_by(DocumentoVenta.fecha).all())
    # Notas crédito que reversaron en el periodo parte de la reteIVA de la factura que anulan (en la fecha de la
    # reversión: la de la NC, o la de la retención si el cliente la practicó después)
    fecha_rev = func.coalesce(DocumentoVenta.reteiva_reversada_fecha, DocumentoVenta.fecha)
    reversiones = (session.query(DocumentoVenta)
                   .filter(DocumentoVenta.tipo == "NC", DocumentoVenta.anulada.is_(False),
                           DocumentoVenta.reteiva_reversada != 0, fecha_rev.between(inicio, fin))
                   .order_by(fecha_rev).all())
    r.retenciones = candidatos + reversiones
    r.reteiva = (sum((v.reteiva_valor for v in candidatos), CERO)
                 - sum((v.reteiva_reversada for v in reversiones), CERO))
    return r


def resumen_iva_bimestre(session, anio, bim) -> ResumenIVA:
    r = resumen_iva(session, *rango_bimestre(anio, bim))
    r.pagado = sum((p.valor_iva for p in session.query(PagoImpuesto)
                    .filter_by(formulario="2593", anio=anio, bimestre=bim)), CERO)
    if contab.config(session, "iva_arrastre_saldo_favor", "no") == "si":
        if bim > 1:
            r.saldo_favor_anterior = resumen_iva_bimestre(session, anio, bim - 1).saldo_favor_siguiente
        elif session.query(DocumentoVenta).filter(DocumentoVenta.fecha < date(anio, 1, 1)).first() is not None:
            r.saldo_favor_anterior = resumen_iva_bimestre(session, anio - 1, 6).saldo_favor_siguiente
    return r


@dataclass
class ProyeccionAnual:
    anio: int
    corte: date
    ingresos_a_la_fecha: Decimal
    ingresos_proyectados: Decimal
    tarifa: Decimal
    simple_proyectado: Decimal
    anticipos_pagados: Decimal
    iva_neto_a_la_fecha: Decimal
    iva_neto_proyectado: Decimal
    supera_limite: bool
    dias: int = 0
    descuento_pension: Decimal = CERO  # aportes a pensión descontados (o por descontar) en los 2593 hasta el corte

    @property
    def confiable(self):
        return self.dias >= 30  # con menos de un mes de datos la extrapolación no dice nada

    @property
    def simple_pendiente(self):
        return max(self.simple_proyectado - self.anticipos_pagados - self.descuento_pension, CERO)

    @property
    def carga_total(self):
        return self.simple_proyectado + max(self.iva_neto_proyectado, CERO)


def proyeccion_anual(session, anio, corte: date | None = None) -> ProyeccionAnual:
    """Estima el impuesto SIMPLE y el IVA neto del año con el ritmo de ingresos hasta la fecha de corte."""
    hoy = corte or date.today()
    fin = date(anio, 12, 31)
    corte = min(hoy, fin) if hoy.year >= anio else fin
    inicio = date(anio, 1, 1)
    ingresos = ingresos_brutos(session, inicio, corte)
    dias = (corte - inicio).days + 1
    dias_anio = (fin - inicio).days + 1
    factor = Decimal(dias_anio) / Decimal(dias) if corte < fin and dias >= 30 else Decimal(1)
    proyectados = contab.redondear(ingresos * factor, "1")
    t = tarifa(proyectados, anio, parametros.simple_tabla_anual(anio), session)
    anticipos = sum((p.valor_simple for p in session.query(PagoImpuesto).filter_by(formulario="2593", anio=anio)), CERO)
    iva = resumen_iva(session, inicio, corte)
    pension = sum((x.tomado for x in descuentos_pension(session, anio, bimestre_de(corte))), CERO)
    return ProyeccionAnual(anio, corte, ingresos, proyectados, t, redondeo_dian(max(proyectados, CERO) * t), anticipos,
                           iva.neto, contab.redondear(iva.neto * factor, "1"),
                           proyectados >= uvt(anio, session) * parametros.simple_limite(anio), dias, pension)


# ---------------------------------------------------------------------- SIMPLE

def _recaudos_con_documentos(session, inicio, fin, solo_electronicos=False):
    """Recaudos del periodo con sus aplicaciones y facturas ya cargadas (tres consultas en vez de dos por recaudo)."""
    q = (session.query(Recaudo).filter(Recaudo.fecha.between(inicio, fin))
         .options(selectinload(Recaudo.aplicaciones).selectinload(AplicacionRecaudo.documento)))
    if solo_electronicos:
        q = q.filter(Recaudo.medio_electronico.is_(True))
    return q.all()


def _cruces_del_periodo(session, inicio, fin, solo_electronicos=False):
    """Anticipos de clientes cruzados con facturas en el periodo: el ingreso se percibe en la fecha del cruce.

    Regla de la base caja: el anticipo no cuenta cuando entra el dinero sino cuando se cruza con la factura. Lo
    recibido por anticipado por rentas aún no causadas se grava en el periodo en que se causan (art. 27 E.T.), y
    mientras no se cruza es un pasivo con el cliente (280505) que puede devolverse. Así cuenta una sola vez (el
    recaudo sin aplicar no suma) y un anticipo de diciembre cruzado en enero es ingreso del año siguiente."""
    from .models import CruceAnticipo
    q = (session.query(CruceAnticipo).filter(CruceAnticipo.fecha.between(inicio, fin))
         .options(selectinload(CruceAnticipo.documento), selectinload(CruceAnticipo.recaudo)))
    if solo_electronicos:
        q = q.join(Recaudo).filter(Recaudo.medio_electronico.is_(True))
    return q.all()


def _ingreso_percibido(session, aplicaciones, cruces) -> Decimal:
    """Parte de ingreso (sin IVA) de lo cobrado en el periodo: abonos de recaudos (`aplicaciones`) y anticipos cruzados
    (`cruces`, que cuentan en la fecha del cruce).

    Cada abono reconoce, en proporción a lo pagado, el ingreso que le faltaba a la factura sobre lo que le faltaba
    por cobrar a su fecha: total menos reteIVA, menos las notas crédito con fecha hasta ese día (netas de la reteIVA
    que reversan) y menos lo ya abonado antes. Así una nota crédito posterior no cambia lo reconocido en abonos anteriores (bimestres ya declarados) y lo
    reconocido por factura nunca supera su ingreso neto de las notas a esa fecha."""
    calculado = {}

    def secuencia(doc):
        eventos = [(a.recaudo.fecha, 0, a.id, ("ap", a.id), a.valor) for a in doc.aplicaciones]
        eventos += [(c.fecha, 1, c.id, ("cr", c.id), c.valor) for c in doc.cruces]
        notas = session.query(DocumentoVenta).filter_by(referencia_id=doc.id, tipo="NC", anulada=False).all()
        reteiva = doc.reteiva_valor if doc.reteiva_aplica else CERO
        reconocido = cobrado = CERO
        for fecha, _, _, clave, valor_abono in sorted(eventos):
            previas = [n for n in notas if n.fecha <= fecha]
            por_reconocer = doc.ingreso - sum((n.ingreso for n in previas), CERO) - reconocido
            # La reteIVA que reversan las notas crédito vuelve a ser cobrable (como en cartera.saldo_documento): sin
            # sumarla, el saldo quedaba menor que el real y el abono reconocía más ingreso del que le correspondía.
            # Cuenta desde la nota, igual que la reteIVA de la factura se descuenta desde el primer abono.
            por_cobrar = (doc.total - reteiva - sum((n.total - (n.reteiva_reversada or CERO) for n in previas), CERO)
                          - cobrado)
            valor = CERO
            if por_cobrar > 0 and por_reconocer > 0:
                valor = min(valor_abono * por_reconocer / por_cobrar, por_reconocer)
            calculado[clave] = valor
            reconocido += valor
            cobrado += valor_abono

    total = CERO
    for clave, doc in [(("ap", a.id), a.documento) for a in aplicaciones] + [(("cr", c.id), c.documento) for c in cruces]:
        if clave not in calculado:
            secuencia(doc)
        total += calculado.get(clave, CERO)
    return total


def ingresos_brutos(session, inicio: date, fin: date, base: str | None = None) -> Decimal:
    """Ingresos brutos (ordinarios y extraordinarios) del periodo, netos de notas crédito."""
    base = base or contab.config(session, "simple_base", "causacion")
    if base == "caja":
        total = _ingreso_percibido(session, [ap for rec in _recaudos_con_documentos(session, inicio, fin)
                                             for ap in rec.aplicaciones], _cruces_del_periodo(session, inicio, fin))
        # Cuentas en participación (no llevan IVA): lo que el socio gestor transfirió en el periodo. Las certificaciones
        # reconocidas al importar un 2593 (declarada_2593) cuentan en su fecha, el bimestre en que se declararon, y su
        # pago posterior no se vuelve a sumar: así el bimestre y el F260 coinciden con lo declarado en los 2593.
        from .models import CertificacionParticipacion, PagoParticipacion
        total += sum((c.valor for c in session.query(CertificacionParticipacion)
                      .filter(CertificacionParticipacion.fecha.between(inicio, fin),
                              CertificacionParticipacion.declarada_2593.is_(True))), CERO)
        total += sum((p.valor for p in session.query(PagoParticipacion).join(CertificacionParticipacion)
                      .filter(PagoParticipacion.fecha.between(inicio, fin),
                              CertificacionParticipacion.declarada_2593.isnot(True))), CERO)
        # otros ingresos (financieros, recuperaciones) según contabilidad
        total += _saldo_clase(session, inicio, fin, prefijo="42")
        return contab.redondear(total)
    return _saldo_clase(session, inicio, fin, prefijo="4")


def _saldo_clase(session, inicio, fin, prefijo):
    q = (session.query(func.coalesce(func.sum(Movimiento.credito - Movimiento.debito), 0))
         .join(Asiento).filter(Asiento.fecha.between(inicio, fin), Movimiento.cuenta.like(f"{prefijo}%"),
                               Asiento.tipo != "CI"))  # el asiento de cierre no es un ingreso del periodo
    return contab.redondear(q.scalar() or 0)


@dataclass
class DescuentoPension:
    """Aportes a pensión del empleador que se pueden descontar en el 2593 de un bimestre (art. 903 par. 4 E.T.)."""
    pagada: Decimal = CERO        # pensión del empleador de las PILA pagadas en el bimestre (casilla 45)
    anterior: Decimal = CERO      # lo que no se alcanzó a descontar en los bimestres anteriores (casilla 46)
    limite: Decimal = CERO        # componente nacional del anticipo: el descuento no cubre el ICA consolidado
    tomado: Decimal = CERO        # lo descontado en el recibo pagado o, si no se ha pagado, lo que se puede descontar

    @property
    def disponible(self):
        return self.pagada + self.anterior


def excedente_pension_anterior(session, anio) -> Decimal:
    """Pensión del empleador pagada en años anteriores que no se alcanzó a descontar. Es solo un aviso: el parágrafo 4
    del art. 903 E.T. permite tomar el exceso en los recibos siguientes, pero no es claro que pase de un año gravable
    a otro, así que ningún cálculo la resta. Los años sin ningún 2593 registrado no cuentan: no se sabe qué se
    descontó."""
    from .models import PlanillaPila
    recibos = (session.query(PagoImpuesto).filter(PagoImpuesto.formulario == "2593", PagoImpuesto.anio < anio,
                                                  PagoImpuesto.anio >= anio - 10).all())
    if not recibos:
        return CERO
    primero = min(r.anio for r in recibos)
    movimientos, excluidos = {}, no_participan(session)  # {(año, bimestre): [pagado, descontado]}
    for p in (session.query(PlanillaPila).options(selectinload(PlanillaPila.lineas))
              .filter(PlanillaPila.fecha.between(date(primero, 1, 1), date(anio - 1, 12, 31)))):
        movimientos.setdefault((p.fecha.year, bimestre_de(p.fecha)), [CERO, CERO])[0] += pension_descontable(p, excluidos)
    for r in recibos:
        movimientos.setdefault((r.anio, r.bimestre), [CERO, CERO])[1] += r.aportes_pension or CERO
    saldo = CERO
    con_recibo = {r.anio for r in recibos}
    for previo in range(primero, anio):
        for b in range(1, 7):
            pagado, tomado = movimientos.get((previo, b), (CERO, CERO))
            saldo = max(saldo + pagado - tomado, CERO)
        if previo not in con_recibo:
            saldo = CERO
    return saldo


def _anticipo_simple(session, anio, bim):
    ingresos = ingresos_brutos(session, *rango_bimestre(anio, bim))
    t = tarifa(ingresos, anio, parametros.simple_tabla_bimestral(anio), session)
    return ingresos, t, redondeo_dian(max(ingresos, CERO) * t)


def descuentos_pension(session, anio, hasta_bim=6) -> list[DescuentoPension]:
    """Descuento de pensión de los bimestres 1 a `hasta_bim`. En un bimestre pagado vale lo que descontó el recibo;
    en uno sin pagar se estima con las PILA pagadas en el bimestre más el excedente de los bimestres anteriores del
    mismo año (la misma cuenta de la pantalla Seguridad social)."""
    res, excedente = [], CERO
    pagada = {b: pension_empleador_pagada(session, *rango_bimestre(anio, b)) for b in range(1, hasta_bim + 1)}
    recibos = session.query(PagoImpuesto).filter_by(formulario="2593", anio=anio).all()
    for b in range(1, hasta_bim + 1):
        x = DescuentoPension(pagada[b], excedente)
        pagos = [p for p in recibos if p.bimestre == b]
        if pagos or x.disponible:
            ingresos, _, anticipo = _anticipo_simple(session, anio, b)
            ica = sum((p.componente_ica or CERO for p in pagos), CERO) or \
                redondeo_dian(max(ingresos, CERO) * ica_por_mil(session) / MIL)
            x.limite = max(anticipo - ica, CERO)
            if pagos:
                x.tomado = min(sum((p.aportes_pension or CERO for p in pagos), CERO), max(anticipo, CERO))
            else:
                x.tomado = min(redondeo_dian(x.disponible), x.limite)
        excedente = max(x.disponible - x.tomado, CERO)
        res.append(x)
    return res


@dataclass
class Recibo2593:
    anio: int
    bimestre: int
    inicio: date
    fin: date
    ingresos: Decimal
    tarifa: Decimal
    anticipo_simple: Decimal
    iva: ResumenIVA
    pagos: list
    vencimiento: date | None
    pension: DescuentoPension = field(default_factory=DescuentoPension)

    @property
    def iva_a_pagar(self):
        return self.iva.a_pagar

    @property
    def pension_pila(self):
        """Aportes a pensión del empleador en las PILA pagadas durante el bimestre."""
        return self.pension.pagada

    @property
    def pension_anterior(self):
        """Excedente de aportes a pensión de bimestres anteriores que aún no se ha descontado."""
        return self.pension.anterior

    @property
    def componente_nacional(self):
        """Parte del anticipo que admite el descuento de pensión (el anticipo menos el ICA consolidado)."""
        return self.pension.limite

    @property
    def aportes_pension(self):
        """Aportes a pensión que se restan del anticipo (art. 903 par. 4 E.T.): los descontados en los 2593 pagados
        del bimestre o, si aún no se paga, los que la PILA permite descontar."""
        return self.pension.tomado

    @property
    def anticipo_neto(self):
        """Anticipo SIMPLE a pagar, después del descuento de pensión."""
        return self.anticipo_simple - self.aportes_pension

    @property
    def total(self):
        return self.anticipo_neto + self.iva_a_pagar

    @property
    def pagado(self):
        return sum((p.total for p in self.pagos), CERO)


def recibo_2593(session, anio, bim) -> Recibo2593:
    from . import calendario
    inicio, fin = rango_bimestre(anio, bim)
    ingresos, t, anticipo = _anticipo_simple(session, anio, bim)
    pagos = session.query(PagoImpuesto).filter_by(formulario="2593", anio=anio, bimestre=bim).all()
    venc = next(iter(calendario.fechas_2593(session).get((anio, bim), ())), None)
    return Recibo2593(anio, bim, inicio, fin, ingresos, t, anticipo, resumen_iva_bimestre(session, anio, bim),
                      pagos, venc.fecha if venc else None, descuentos_pension(session, anio, bim)[-1])


@dataclass
class DeclaracionSimple:
    anio: int
    ingresos: Decimal
    ingresos_uvt: Decimal
    tarifa: Decimal
    impuesto: Decimal
    ingresos_medios_electronicos: Decimal
    descuento_medios_electronicos: Decimal
    anticipos: Decimal
    supera_limite: bool
    descuento_pension: Decimal = CERO  # aportes a pensión descontados en los recibos 2593 del año
    saldo_favor_anterior: Decimal = CERO  # saldo a favor de la declaración del año anterior, imputado en esta

    @property
    def impuesto_neto(self):
        return max(self.impuesto - self.descuento_medios_electronicos - self.descuento_pension, CERO)

    @property
    def saldo(self):
        """Positivo: saldo a pagar. Negativo: saldo a favor."""
        return self.impuesto_neto - self.anticipos - self.saldo_favor_anterior

    @property
    def formulario(self):
        """Renglones del formulario redondeados a miles (art. 577 E.T.), solo para presentar. Los derivados (impuesto
        neto, saldo) se calculan con los renglones ya redondeados, como lo hace el formulario de la DIAN: el saldo
        que se copia es la resta de lo que se copió arriba."""
        r = {k: redondeo_dian(getattr(self, k)) for k in
             ("impuesto", "descuento_medios_electronicos", "descuento_pension", "anticipos", "saldo_favor_anterior")}
        r["impuesto_neto"] = max(r["impuesto"] - r["descuento_medios_electronicos"] - r["descuento_pension"], CERO)
        r["saldo"] = r["impuesto_neto"] - r["anticipos"] - r["saldo_favor_anterior"]
        return r

    @property
    def saldo_favor_imputado(self):
        """Parte del saldo a favor del año anterior que se usa en esta declaración (el resto sigue a favor)."""
        return min(self.saldo_favor_anterior, max(self.impuesto_neto - self.anticipos, CERO))


def _simple_liquidado(session, anio):
    """El impuesto SIMPLE del año se causó en el programa (asiento simple:<año>): solo entonces su saldo a favor está
    en la 135595 y se imputa en la declaración siguiente. En el primer año de uso o con una base migrada, el año
    anterior solo tiene saldos iniciales o el 2593 del bimestre 6 pagado en enero, y recalcularlo daría un saldo a
    favor que no existe."""
    return session.query(Asiento.id).filter_by(origen=f"simple:{anio}").first() is not None


def _iva_liquidado(session, anio):
    """El año tiene movimientos de IVA propios en el programa (facturas o gastos), no solo saldos iniciales o pagos
    2593: solo entonces su F300 se puede recalcular y su saldo a favor imputarse en el del año siguiente."""
    inicio, fin = date(anio, 1, 1), date(anio, 12, 31)
    return (session.query(DocumentoVenta.id).filter(DocumentoVenta.fecha.between(inicio, fin),
                                                    DocumentoVenta.anulada.is_(False)).first() is not None
            or session.query(Gasto.id).filter(Gasto.fecha.between(inicio, fin)).first() is not None)


def _anio_cerrado(session, anio):
    return session.query(Asiento.id).filter_by(origen=f"cierre:{anio}").first() is not None


def _guardar_f260(session, dec):
    """Guarda las cifras del F260 con que se causó el año: si después se cierra, son las que se conservan."""
    datos = {k: (str(v) if isinstance(v, Decimal) else v) for k, v in asdict(dec).items()}
    contab.set_config(session, f"simple_f260_{dec.anio}", json.dumps(datos))


def f260_causado(session, anio) -> DeclaracionSimple | None:
    """El F260 de un año cerrado con su impuesto causado, con las cifras guardadas al causarlo.

    Un año cerrado no cambia: si una versión posterior del programa calcula distinto los ingresos (p. ej. el reparto
    de los abonos en base caja), recalcularlo cambiaría de forma retroactiva lo declarado y el saldo a favor que pasa
    al año siguiente. None si el año está abierto, no se causó o se causó con una versión que no guardaba las cifras."""
    if not (_anio_cerrado(session, anio) and _simple_liquidado(session, anio)):
        return None
    try:
        datos = json.loads(contab.config(session, f"simple_f260_{anio}") or "null")
        if not isinstance(datos, dict):
            return None
        return DeclaracionSimple(**{k: (Decimal(v) if isinstance(v, str) else v) for k, v in datos.items()})
    except (ValueError, TypeError, ArithmeticError):
        return None


def impuesto_causado(session, anio) -> Decimal | None:
    """Impuesto SIMPLE neto que quedó en la contabilidad del año: el gasto (540505) de los 2593 pagados en el año más
    el ajuste de la causación anual (asiento simple:<año>), que es lo que causar_simple_anual lleva al gasto. None si
    el año no se ha causado."""
    if not _simple_liquidado(session, anio):
        return None
    valor = (session.query(func.coalesce(func.sum(Movimiento.debito - Movimiento.credito), 0)).join(Asiento)
             .filter(Movimiento.cuenta == contab.CTA_GASTO_SIMPLE,
                     Asiento.fecha.between(date(anio, 1, 1), date(anio, 12, 31)),
                     (Asiento.origen == f"simple:{anio}") | Asiento.origen.like("impuesto:%"))
             .scalar())
    return contab.redondear(Decimal(valor or 0))


def declaracion_simple(session, anio) -> DeclaracionSimple:
    causado = f260_causado(session, anio)
    if causado is not None:
        return causado
    inicio, fin = date(anio, 1, 1), date(anio, 12, 31)
    ingresos = ingresos_brutos(session, inicio, fin)
    t = tarifa(ingresos, anio, parametros.simple_tabla_anual(anio), session)
    impuesto = redondeo_dian(max(ingresos, CERO) * t)
    # Ingresos recibidos por tarjetas y medios electrónicos (art. 912 E.T.), sin IVA.
    electronicos = _ingreso_percibido(
        session, [ap for rec in _recaudos_con_documentos(session, inicio, fin, solo_electronicos=True) for ap in rec.aplicaciones],
        _cruces_del_periodo(session, inicio, fin, solo_electronicos=True))
    descuento = redondeo_dian(electronicos * contab.d(cfg.SIMPLE_DESCUENTO_MEDIOS_ELECTRONICOS))
    descuento = min(descuento, impuesto)
    recibos = session.query(PagoImpuesto).filter_by(formulario="2593", anio=anio).all()
    anticipos = sum((p.valor_simple for p in recibos), CERO)
    pension = sum((p.aportes_pension or CERO for p in recibos), CERO)
    anterior = CERO
    if _simple_liquidado(session, anio - 1):
        previa = declaracion_simple(session, anio - 1)
        neto = previa.impuesto_neto
        if _anio_cerrado(session, anio - 1) and f260_causado(session, anio - 1) is None:
            # Año cerrado con una versión que no guardaba el F260: el saldo a favor que quedó en la 135595 sale del
            # impuesto causado en la contabilidad, no de recalcularlo con el criterio actual.
            neto = impuesto_causado(session, anio - 1)
        anterior = max(previa.anticipos + previa.saldo_favor_anterior - neto, CERO)
    return DeclaracionSimple(anio, ingresos, contab.redondear(ingresos / uvt(anio, session)), t, impuesto,
                             contab.redondear(electronicos), descuento, anticipos,
                             ingresos >= uvt(anio, session) * parametros.simple_limite(anio), pension, anterior)


def causar_simple_anual(session, anio):
    """Registra el gasto del impuesto SIMPLE del año contra los anticipos y el saldo por pagar.

    Solo se cruzan los anticipos pagados hasta el 31 de diciembre; el del bimestre 6 (que se paga
    en enero) y el saldo de la declaración quedan como pasivo al cierre. El saldo a favor del año anterior
    que se imputa en la declaración se cruza contra la 135595, donde quedó.
    """
    if session.query(Asiento).filter_by(origen=f"cierre:{anio}").first() is not None:
        raise contab.ErrorContable(f"El año {anio} ya está cerrado. Reábralo antes de recalcular el impuesto.")
    dec = declaracion_simple(session, anio)
    pagados_en_el_anio = sum((p.valor_simple for p in session.query(PagoImpuesto)
                              .filter(PagoImpuesto.formulario == "2593", PagoImpuesto.anio == anio,
                                      PagoImpuesto.fecha <= date(anio, 12, 31))), CERO)
    # Los pagos del 2593 ya se llevaron al gasto (desde la versión 1.6); los registrados antes quedaron como
    # anticipo (135595). Se mide lo ya reconocido como gasto y solo se causa la diferencia.
    ya_gasto = sum((l.debito - l.credito for l in session.query(Movimiento).join(Asiento)
                    .filter(Movimiento.cuenta == contab.CTA_GASTO_SIMPLE, Asiento.origen.like("impuesto:%"),
                            Asiento.fecha.between(date(anio, 1, 1), date(anio, 12, 31)))), CERO)
    en_anticipos = max(pagados_en_el_anio - ya_gasto, CERO)
    falta = dec.impuesto_neto - ya_gasto
    if falta >= 0:
        contra_anticipos = min(en_anticipos, falta)
        imputado = min(dec.saldo_favor_imputado, falta - contra_anticipos)
        lineas = [(contab.CTA_GASTO_SIMPLE, falta, 0, None, None),
                  (contab.CTA_ANTICIPO_SIMPLE, 0, contra_anticipos, None, None),
                  (contab.CTA_ANTICIPO_SIMPLE, 0, imputado, None, "Saldo a favor del año anterior imputado"),
                  (contab.CTA_SIMPLE_POR_PAGAR, 0, falta - contra_anticipos - imputado, None,
                   "Saldo a pagar con la declaración")]
    else:  # los anticipos superaron el impuesto del año: el exceso queda como saldo a favor
        lineas = [(contab.CTA_ANTICIPO_SIMPLE, -falta, 0, None, "Saldo a favor del SIMPLE"),
                  (contab.CTA_GASTO_SIMPLE, 0, -falta, None, None)]
    contab.guardar_asiento(
        session, origen=f"simple:{anio}", tipo="AJ", fecha=date(anio, 12, 31),
        descripcion=f"Impuesto unificado SIMPLE año gravable {anio}", tercero_id=None, forzar=True, lineas=lineas)
    _guardar_f260(session, dec)
    # Los 2593 del año pagados después del 31 de diciembre (bimestre 6) se reparten de nuevo entre el pasivo que
    # acaba de quedar y el saldo a favor (135595); antes de esta causación habían quedado como anticipo.
    contab.recontabilizar_2593_despues_del_anio(session, anio)
    return dec


@dataclass
class DeclaracionIVA:
    anio: int
    resumen: ResumenIVA
    pagos_bimestrales: Decimal
    saldo_favor_anterior: Decimal = CERO  # saldo a favor del F300 del año anterior, imputado en este

    @property
    def saldo(self):
        """Positivo: saldo a pagar con la declaración anual. Negativo: saldo a favor."""
        return redondeo_dian(self.resumen.neto) - self.pagos_bimestrales - self.saldo_favor_anterior

    @property
    def formulario(self):
        """Renglones del F300 redondeados a miles, solo para presentar; los totales y saldos se calculan con los
        renglones ya redondeados (ver DeclaracionSimple.formulario)."""
        res = self.resumen
        r = {k: redondeo_dian(getattr(res, k)) for k in ("iva_generado", "iva_devoluciones", "iva_descontable", "reteiva")}
        r["pagos_bimestrales"] = redondeo_dian(self.pagos_bimestrales)
        r["saldo_favor_anterior"] = redondeo_dian(self.saldo_favor_anterior)
        r["iva_generado_neto"] = r["iva_generado"] - r["iva_devoluciones"]
        r["neto"] = r["iva_generado_neto"] - r["iva_descontable"] - r["reteiva"]
        r["saldo"] = r["neto"] - r["pagos_bimestrales"] - r["saldo_favor_anterior"]
        return r


def declaracion_iva(session, anio) -> DeclaracionIVA:
    r = resumen_iva(session, date(anio, 1, 1), date(anio, 12, 31))
    pagos = sum((p.valor_iva for p in session.query(PagoImpuesto).filter_by(formulario="2593", anio=anio)), CERO)
    # Con el arrastre entre bimestres configurado, el 2593 de enero-febrero ya descontó este mismo saldo y pagó menos:
    # imputarlo también aquí deja el F300 igual a lo que muestran los recibos (no se cuenta dos veces).
    anterior = (max(-declaracion_iva(session, anio - 1).saldo, CERO)
                if _iva_liquidado(session, anio - 1) else CERO)
    return DeclaracionIVA(anio, r, pagos, anterior)
