"""IVA bimestral, recibo 2593, declaración anual SIMPLE (F260) e IVA anual (F300)."""
import calendar
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import func
from sqlalchemy.orm import selectinload

from . import config as cfg
from . import contab
from .models import CERO, Asiento, AplicacionRecaudo, DocumentoVenta, Gasto, Movimiento, PagoImpuesto, Recaudo

MIL = Decimal("1000")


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
    """UVT del año: la configurada por el usuario (clave uvt_<año>) o la fija en config.py."""
    if session is not None:
        valor = contab.config(session, f"uvt_{anio}")
        if valor:
            return contab.d(valor)
    return Decimal(cfg.UVT.get(anio) or cfg.UVT[max(cfg.UVT)])


def tarifa(ingresos: Decimal, anio: int, tabla, session=None) -> Decimal:
    """Art. 908 E.T.: cada tramo va desde el límite anterior (inclusive) hasta el siguiente (exclusive)."""
    en_uvt = ingresos / uvt(anio, session)
    for hasta, t in tabla:
        if en_uvt < hasta:
            return Decimal(str(t))
    return Decimal(str(tabla[-1][1]))


# ------------------------------------------------------------------------- IVA

@dataclass
class ResumenIVA:
    inicio: date
    fin: date
    ventas: list = field(default_factory=list)
    gastos: list = field(default_factory=list)
    retenciones: list = field(default_factory=list)
    ingresos_gravados: Decimal = CERO
    iva_generado: Decimal = CERO
    iva_devoluciones: Decimal = CERO
    compras_base: Decimal = CERO
    iva_descontable: Decimal = CERO
    iva_no_descontable: Decimal = CERO
    reteiva: Decimal = CERO
    pagado: Decimal = CERO
    saldo_favor_anterior: Decimal = CERO  # solo si se configuró arrastrar el saldo a favor entre bimestres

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
        if v.tipo == "NC":
            r.iva_devoluciones += v.iva
            r.ingresos_gravados -= v.ingreso
        else:
            r.iva_generado += v.iva
            r.ingresos_gravados += v.ingreso
    r.gastos = session.query(Gasto).filter(Gasto.fecha.between(inicio, fin)).order_by(Gasto.fecha).all()
    for g in r.gastos:
        r.compras_base += g.signo * g.subtotal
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

    @property
    def confiable(self):
        return self.dias >= 30  # con menos de un mes de datos la extrapolación no dice nada

    @property
    def simple_pendiente(self):
        return max(self.simple_proyectado - self.anticipos_pagados, CERO)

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
    t = tarifa(proyectados, anio, cfg.SIMPLE_TARIFA_ANUAL, session)
    anticipos = sum((p.valor_simple for p in session.query(PagoImpuesto).filter_by(formulario="2593", anio=anio)), CERO)
    iva = resumen_iva(session, inicio, corte)
    return ProyeccionAnual(anio, corte, ingresos, proyectados, t, redondeo_dian(max(proyectados, CERO) * t), anticipos,
                           iva.neto, contab.redondear(iva.neto * factor, "1"),
                           proyectados >= uvt(anio, session) * cfg.SIMPLE_LIMITE_UVT, dias)


# ---------------------------------------------------------------------- SIMPLE

def _recaudos_con_documentos(session, inicio, fin, solo_electronicos=False):
    """Recaudos del periodo con sus aplicaciones y facturas ya cargadas (tres consultas en vez de dos por recaudo)."""
    q = (session.query(Recaudo).filter(Recaudo.fecha.between(inicio, fin))
         .options(selectinload(Recaudo.aplicaciones).selectinload(AplicacionRecaudo.documento)))
    if solo_electronicos:
        q = q.filter(Recaudo.medio_electronico.is_(True))
    return q.all()


def _cruces_del_periodo(session, inicio, fin, solo_electronicos=False):
    """Anticipos de clientes cruzados con facturas en el periodo: el ingreso se percibe en la fecha del cruce."""
    from .models import CruceAnticipo
    q = (session.query(CruceAnticipo).filter(CruceAnticipo.fecha.between(inicio, fin))
         .options(selectinload(CruceAnticipo.documento), selectinload(CruceAnticipo.recaudo)))
    if solo_electronicos:
        q = q.join(Recaudo).filter(Recaudo.medio_electronico.is_(True))
    return q.all()


def _ingreso_de_abono(doc, valor):
    """Parte de un abono a la factura que corresponde a ingreso (sin IVA), en proporción a lo cobrable."""
    cobrable = doc.total - (doc.reteiva_valor if doc.reteiva_aplica else CERO)
    return valor * doc.ingreso / cobrable if cobrable > 0 else CERO


def ingresos_brutos(session, inicio: date, fin: date, base: str | None = None) -> Decimal:
    """Ingresos brutos (ordinarios y extraordinarios) del periodo, netos de notas crédito."""
    base = base or contab.config(session, "simple_base", "causacion")
    if base == "caja":
        total = CERO
        for rec in _recaudos_con_documentos(session, inicio, fin):
            for ap in rec.aplicaciones:
                total += _ingreso_de_abono(ap.documento, ap.valor)
        # anticipos cruzados en el periodo: cuentan en la fecha del cruce, nunca en el periodo del recaudo
        for c in _cruces_del_periodo(session, inicio, fin):
            total += _ingreso_de_abono(c.documento, c.valor)
        # cuentas en participación: lo que el socio gestor transfirió en el periodo (no lleva IVA)
        from .models import PagoParticipacion
        total += sum((p.valor for p in session.query(PagoParticipacion)
                      .filter(PagoParticipacion.fecha.between(inicio, fin))), CERO)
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

    @property
    def iva_a_pagar(self):
        return self.iva.a_pagar

    @property
    def total(self):
        return self.anticipo_simple + self.iva_a_pagar

    @property
    def pagado(self):
        return sum((p.total for p in self.pagos), CERO)


def recibo_2593(session, anio, bim) -> Recibo2593:
    from .models import Vencimiento
    inicio, fin = rango_bimestre(anio, bim)
    ingresos = ingresos_brutos(session, inicio, fin)
    t = tarifa(ingresos, anio, cfg.SIMPLE_TARIFA_BIMESTRAL, session)
    anticipo = redondeo_dian(max(ingresos, CERO) * t)
    pagos = session.query(PagoImpuesto).filter_by(formulario="2593", anio=anio, bimestre=bim).all()
    venc = (session.query(Vencimiento).filter(Vencimiento.obligacion.like("Recibo 2593%"),
                                              Vencimiento.periodo.like(f"Bimestre {bim} %{anio}")).first())
    return Recibo2593(anio, bim, inicio, fin, ingresos, t, anticipo, resumen_iva_bimestre(session, anio, bim),
                      pagos, venc.fecha if venc else None)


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

    @property
    def impuesto_neto(self):
        return max(self.impuesto - self.descuento_medios_electronicos - self.descuento_pension, CERO)

    @property
    def saldo(self):
        """Positivo: saldo a pagar. Negativo: saldo a favor."""
        return self.impuesto_neto - self.anticipos


def declaracion_simple(session, anio) -> DeclaracionSimple:
    inicio, fin = date(anio, 1, 1), date(anio, 12, 31)
    ingresos = ingresos_brutos(session, inicio, fin)
    t = tarifa(ingresos, anio, cfg.SIMPLE_TARIFA_ANUAL, session)
    impuesto = redondeo_dian(max(ingresos, CERO) * t)
    # Ingresos recibidos por tarjetas y medios electrónicos (art. 912 E.T.), sin IVA.
    electronicos = CERO
    for rec in _recaudos_con_documentos(session, inicio, fin, solo_electronicos=True):
        for ap in rec.aplicaciones:
            electronicos += _ingreso_de_abono(ap.documento, ap.valor)
    for c in _cruces_del_periodo(session, inicio, fin, solo_electronicos=True):
        electronicos += _ingreso_de_abono(c.documento, c.valor)
    descuento = redondeo_dian(electronicos * contab.d(cfg.SIMPLE_DESCUENTO_MEDIOS_ELECTRONICOS))
    descuento = min(descuento, impuesto)
    recibos = session.query(PagoImpuesto).filter_by(formulario="2593", anio=anio).all()
    anticipos = sum((p.valor_simple for p in recibos), CERO)
    pension = sum((p.aportes_pension or CERO for p in recibos), CERO)
    return DeclaracionSimple(anio, ingresos, contab.redondear(ingresos / uvt(anio, session)), t, impuesto,
                             contab.redondear(electronicos), descuento, anticipos,
                             ingresos >= uvt(anio, session) * cfg.SIMPLE_LIMITE_UVT, pension)


def causar_simple_anual(session, anio):
    """Registra el gasto del impuesto SIMPLE del año contra los anticipos y el saldo por pagar.

    Solo se cruzan los anticipos pagados hasta el 31 de diciembre; el del bimestre 6 (que se paga
    en enero) y el saldo de la declaración quedan como pasivo al cierre.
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
        lineas = [(contab.CTA_GASTO_SIMPLE, falta, 0, None, None),
                  (contab.CTA_ANTICIPO_SIMPLE, 0, contra_anticipos, None, None),
                  (contab.CTA_SIMPLE_POR_PAGAR, 0, falta - contra_anticipos, None, "Saldo a pagar con la declaración")]
    else:  # los anticipos superaron el impuesto del año: el exceso queda como saldo a favor
        lineas = [(contab.CTA_ANTICIPO_SIMPLE, -falta, 0, None, "Saldo a favor del SIMPLE"),
                  (contab.CTA_GASTO_SIMPLE, 0, -falta, None, None)]
    contab.guardar_asiento(
        session, origen=f"simple:{anio}", tipo="AJ", fecha=date(anio, 12, 31),
        descripcion=f"Impuesto unificado SIMPLE año gravable {anio}", tercero_id=None, forzar=True, lineas=lineas)
    return dec


@dataclass
class DeclaracionIVA:
    anio: int
    resumen: ResumenIVA
    pagos_bimestrales: Decimal

    @property
    def saldo(self):
        """Positivo: saldo a pagar con la declaración anual. Negativo: saldo a favor."""
        return redondeo_dian(self.resumen.neto) - self.pagos_bimestrales


def declaracion_iva(session, anio) -> DeclaracionIVA:
    r = resumen_iva(session, date(anio, 1, 1), date(anio, 12, 31))
    pagos = sum((p.valor_iva for p in session.query(PagoImpuesto).filter_by(formulario="2593", anio=anio)), CERO)
    return DeclaracionIVA(anio, r, pagos)
