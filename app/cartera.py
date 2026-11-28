"""Saldos de facturas, aplicación de recaudos y cartera por edades."""
from datetime import date
from decimal import Decimal

from sqlalchemy import func

from . import contab
from .models import CERO, AplicacionRecaudo, CruceAnticipo, DocumentoVenta, Recaudo

EDADES = [("Por vencer", None, 0), ("1-30", 1, 30), ("31-60", 31, 60), ("61-90", 61, 90), ("+90", 91, None)]


def saldo_documento(session, doc, al: date | None = None) -> Decimal:
    """Saldo por cobrar de una factura/ND: total − reteIVA − notas crédito − abonos − anticipos cruzados.

    Cada NC descuenta su total menos la parte de la reteIVA que reversa (esa retención ya no se descuenta)."""
    if doc.anulada or doc.tipo == "NC":
        return CERO
    saldo = doc.total
    if doc.reteiva_aplica and (al is None or (doc.reteiva_fecha or doc.fecha) <= al):
        saldo -= doc.reteiva_valor
    q = session.query(DocumentoVenta).filter_by(referencia_id=doc.id, tipo="NC", anulada=False)
    for nc in q:
        if al is None or nc.fecha <= al:
            saldo -= nc.total - (nc.reteiva_reversada or CERO)
    for ap in doc.aplicaciones:
        if al is None or ap.recaudo.fecha <= al:
            saldo -= ap.valor
    for c in doc.cruces:
        if al is None or c.fecha <= al:
            saldo -= c.valor
    return saldo


def reteiva_neta(session, doc, al: date | None = None) -> Decimal:
    """ReteIVA de la factura practicada hasta `al`, menos la que reversaron sus notas crédito hasta esa fecha."""
    if doc.anulada or doc.tipo == "NC" or not doc.reteiva_aplica:
        return CERO
    rete = doc.reteiva_valor if (al is None or (doc.reteiva_fecha or doc.fecha) <= al) else CERO
    q = session.query(DocumentoVenta).filter_by(referencia_id=doc.id, tipo="NC", anulada=False)
    return rete - sum((nc.reteiva_reversada or CERO for nc in q if al is None or nc.fecha <= al), CERO)


def reteiva_reversada_por_factura(session, ids) -> dict:
    """{id de factura: reteIVA reversada por sus notas crédito}."""
    if not ids:
        return {}
    q = (session.query(DocumentoVenta.referencia_id, func.sum(DocumentoVenta.reteiva_reversada))
         .filter(DocumentoVenta.referencia_id.in_(list(ids)), DocumentoVenta.tipo == "NC",
                 DocumentoVenta.anulada.is_(False)).group_by(DocumentoVenta.referencia_id))
    return {k: Decimal(str(v or 0)) for k, v in q}


def repartir_reversion_reteiva(session, factura):
    """Reparte entre las NC vigentes de la factura la reversión de su reteIVA, en proporción al IVA que anula cada
    una (en orden de fecha): una NC que anula todo el IVA reversa toda la retención. Al anularse la operación no hay
    IVA sobre el cual retener, y la reversión queda en la fecha de la NC (no reescribe el periodo de la factura).
    Recontabiliza las NC cuyo valor cambió."""
    session.flush()
    notas = (session.query(DocumentoVenta).filter_by(referencia_id=factura.id, tipo="NC", anulada=False)
             .order_by(DocumentoVenta.fecha, DocumentoVenta.id).all())
    rete = factura.reteiva_valor if (factura.reteiva_aplica and not factura.anulada and factura.tipo != "NC") else CERO
    iva_anulado, reversado = CERO, CERO
    for nc in notas:
        iva_anulado += nc.iva
        if rete <= 0 or factura.iva <= 0:
            objetivo = CERO
        elif iva_anulado >= factura.iva:
            objetivo = rete
        else:
            objetivo = min(contab.redondear(rete * iva_anulado / factura.iva, "1"), rete)
        valor = objetivo - reversado
        reversado = objetivo
        if (nc.reteiva_reversada or CERO) != valor:
            nc.reteiva_reversada = valor
        contab.contabilizar_venta(session, nc)
    return notas


def saldos_en_lote(session, docs, al: date | None = None) -> dict:
    """Saldo de muchos documentos con dos consultas agrupadas (evita una consulta por factura en los listados)."""
    ids = [doc.id for doc in docs]
    if not ids:
        return {}
    q_nc = (session.query(DocumentoVenta.referencia_id,
                          func.sum(DocumentoVenta.total - func.coalesce(DocumentoVenta.reteiva_reversada, 0)))
            .filter(DocumentoVenta.referencia_id.in_(ids), DocumentoVenta.tipo == "NC",
                    DocumentoVenta.anulada.is_(False)))
    q_ab = (session.query(AplicacionRecaudo.documento_id, func.sum(AplicacionRecaudo.valor)).join(Recaudo)
            .filter(AplicacionRecaudo.documento_id.in_(ids)))
    q_cr = (session.query(CruceAnticipo.documento_id, func.sum(CruceAnticipo.valor))
            .filter(CruceAnticipo.documento_id.in_(ids)))
    if al is not None:
        q_nc = q_nc.filter(DocumentoVenta.fecha <= al)
        q_ab = q_ab.filter(Recaudo.fecha <= al)
        q_cr = q_cr.filter(CruceAnticipo.fecha <= al)
    notas = {k: Decimal(str(v)) for k, v in q_nc.group_by(DocumentoVenta.referencia_id)}
    abonos = {k: Decimal(str(v)) for k, v in q_ab.group_by(AplicacionRecaudo.documento_id)}
    for k, v in q_cr.group_by(CruceAnticipo.documento_id):
        abonos[k] = abonos.get(k, CERO) + Decimal(str(v))
    res = {}
    for doc in docs:
        if doc.anulada or doc.tipo == "NC":
            res[doc.id] = CERO
            continue
        saldo = doc.total
        if doc.reteiva_aplica and (al is None or (doc.reteiva_fecha or doc.fecha) <= al):
            saldo -= doc.reteiva_valor
        res[doc.id] = saldo - notas.get(doc.id, CERO) - abonos.get(doc.id, CERO)
    return res


def estado_documento(session, doc, hoy=None, saldo=None):
    hoy = hoy or date.today()
    if doc.anulada:
        return "Anulada"
    if doc.tipo == "NC":
        return "Nota crédito"
    if saldo is None:
        saldo = saldo_documento(session, doc)
    if saldo <= 0:
        return "Pagada"
    abonado = doc.total - (doc.reteiva_valor if doc.reteiva_aplica else 0) - saldo
    if doc.vencimiento and doc.vencimiento < hoy:
        return "Vencida"
    return "Abonada" if abonado > 0 else "Pendiente"


def documentos_abiertos(session, cliente_id=None, al=None):
    q = session.query(DocumentoVenta).filter(DocumentoVenta.tipo != "NC", DocumentoVenta.anulada.is_(False))
    if cliente_id:
        q = q.filter(DocumentoVenta.cliente_id == cliente_id)
    if al:
        q = q.filter(DocumentoVenta.fecha <= al)
    docs = q.order_by(DocumentoVenta.fecha, DocumentoVenta.id).all()
    saldos = saldos_en_lote(session, docs, al)
    return [(doc, saldos[doc.id]) for doc in docs if saldos[doc.id] > 0]


def anticipos_cliente(session, cliente_id):
    return sum((r.sin_aplicar for r in session.query(Recaudo).filter_by(cliente_id=cliente_id)), CERO)


def anticipos_disponibles(session, cliente_id, hasta: date | None = None):
    """Recaudos del cliente con anticipo todavía sin cruzar, del más antiguo al más nuevo."""
    q = session.query(Recaudo).filter(Recaudo.cliente_id == cliente_id)
    if hasta is not None:
        q = q.filter(Recaudo.fecha <= hasta)
    return [r for r in q.order_by(Recaudo.fecha, Recaudo.id) if r.sin_aplicar > 0]


def cruzar_anticipo(session, rec: Recaudo, doc: DocumentoVenta, valor: Decimal, fecha: date, notas=None):
    """Aplica parte del anticipo de un recaudo a una factura con un documento propio fechado en el cruce
    (Dr 280505 / Cr 130505 con el cliente como tercero), sin tocar el asiento del recaudo."""
    from .formato import pesos
    if rec is None or doc is None:
        raise ValueError("Elija el anticipo y la factura.")
    if rec.cliente_id != doc.cliente_id:
        raise ValueError("El anticipo y la factura deben ser del mismo cliente.")
    if doc.tipo == "NC" or doc.anulada:
        raise ValueError("El anticipo solo se cruza con facturas o notas débito vigentes.")
    if fecha is None:
        raise ValueError("Indique la fecha del cruce.")
    if fecha < rec.fecha:
        raise ValueError(f"La fecha del cruce no puede ser anterior al recaudo ({rec.fecha:%d/%m/%Y}).")
    if fecha < doc.fecha:
        raise ValueError(f"La fecha del cruce no puede ser anterior a la factura ({doc.fecha:%d/%m/%Y}).")
    if valor is None or valor <= 0:
        raise ValueError("El valor a cruzar debe ser mayor que cero.")
    if valor > rec.sin_aplicar:
        raise ValueError(f"El valor ({pesos(valor)}) supera el anticipo disponible de ese recaudo "
                         f"({pesos(rec.sin_aplicar)}).")
    saldo = saldo_documento(session, doc)
    if valor > saldo:
        raise ValueError(f"El valor ({pesos(valor)}) supera el saldo de {doc.numero} ({pesos(saldo)}).")
    c = CruceAnticipo(fecha=fecha, recaudo=rec, documento=doc, valor=valor, notas=notas)
    session.add(c)
    session.flush()
    contab.contabilizar_cruce_anticipo(session, c)
    return c


def cartera_por_edades(session, al: date | None = None):
    """Devuelve filas por cliente con saldos por rango de días vencidos."""
    al = al or date.today()
    clientes = {}
    for doc, saldo in documentos_abiertos(session, al=al):
        fila = clientes.setdefault(doc.cliente_id, {"cliente": doc.cliente, "total": CERO,
                                                    **{e[0]: CERO for e in EDADES}})
        venc = doc.vencimiento or doc.fecha
        dias = (al - venc).days
        for nombre, desde, hasta in EDADES:
            if desde is None and dias <= 0 or desde is not None and dias >= desde and (hasta is None or dias <= hasta):
                fila[nombre] += saldo
                break
        fila["total"] += saldo
    filas = sorted(clientes.values(), key=lambda f: -f["total"])
    totales = {"total": sum((f["total"] for f in filas), CERO)}
    for e in EDADES:
        totales[e[0]] = sum((f[e[0]] for f in filas), CERO)
    return filas, totales


def aplicar_automatico(session, cliente_id, valor: Decimal, hasta: date | None = None):
    """Sugiere cómo repartir un pago entre las facturas abiertas, de la más antigua a la más nueva. Con `hasta`
    (fecha del pago) no ofrece facturas posteriores: ese dinero queda como anticipo y se cruza en su momento."""
    sugerencia = []
    restante = valor
    for doc, saldo in documentos_abiertos(session, cliente_id):
        if hasta is not None and doc.fecha > hasta:
            continue
        if restante <= 0:
            break
        v = min(saldo, restante)
        sugerencia.append((doc, saldo, v))
        restante -= v
    return sugerencia, restante


def registrar_aplicaciones(rec: Recaudo, valores: dict):
    """valores: {documento: valor}. Reemplaza las aplicaciones del recaudo."""
    rec.aplicaciones.clear()
    for doc, v in valores.items():
        if v and v > 0:
            rec.aplicaciones.append(AplicacionRecaudo(documento=doc, valor=v))
