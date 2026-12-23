"""Búsqueda global e historial de cambios."""
from flask import Blueprint, render_template, request
from sqlalchemy import or_
from sqlalchemy.orm import selectinload

from ..contab import d
from ..db import Session
from ..models import (Bitacora, DocumentoVenta, Empleado, Gasto, LineaPila, NominaEmpleado, PlanillaPila, Recaudo,
                      Tercero)
from . import paginar

bp = Blueprint("buscar", __name__)


@bp.route("/buscar")
def buscar():
    s = Session()
    q = request.args.get("q", "").strip()
    res = {"ventas": [], "gastos": [], "terceros": [], "recaudos": [], "planillas": [], "empleados": [], "nominas": []}
    if q:
        like = f"%{q}%"
        valor = None
        try:
            valor = d(q)
        except Exception:  # noqa: BLE001
            pass
        f_ventas = [DocumentoVenta.numero.ilike(like), DocumentoVenta.cufe.ilike(like),
                    DocumentoVenta.notas.ilike(like), Tercero.nombre.ilike(like), Tercero.nit.like(like)]
        f_gastos = [Gasto.numero.ilike(like), Gasto.descripcion.ilike(like), Gasto.cufe.ilike(like),
                    Tercero.nombre.ilike(like), Tercero.nit.like(like)]
        f_rec = [Recaudo.referencia.ilike(like), Tercero.nombre.ilike(like)]
        if valor is not None and valor.is_finite() and valor > 0:
            f_ventas += [DocumentoVenta.total == valor, DocumentoVenta.ingreso == valor]
            f_gastos += [Gasto.total == valor, Gasto.subtotal == valor]
            f_rec += [Recaudo.valor == valor]
        else:
            valor = None
        res["ventas"] = (s.query(DocumentoVenta).join(Tercero, DocumentoVenta.cliente_id == Tercero.id)
                         .filter(or_(*f_ventas)).order_by(DocumentoVenta.fecha.desc()).limit(50).all())
        res["gastos"] = (s.query(Gasto).outerjoin(Tercero, Gasto.proveedor_id == Tercero.id)
                         .filter(or_(*f_gastos)).order_by(Gasto.fecha.desc()).limit(50).all())
        res["recaudos"] = (s.query(Recaudo).join(Tercero, Recaudo.cliente_id == Tercero.id)
                           .filter(or_(*f_rec)).order_by(Recaudo.fecha.desc()).limit(50).all())
        res["terceros"] = (s.query(Tercero).filter(or_(Tercero.nombre.ilike(like), Tercero.nit.like(like),
                                                        Tercero.email.ilike(like)))
                           .order_by(Tercero.nombre).limit(50).all())
        _personal(s, res, like, valor)
    from .. import cartera
    saldos = cartera.saldos_en_lote(s, res["ventas"]) if res["ventas"] else {}
    estados = {doc.id: cartera.estado_documento(s, doc, saldo=saldos[doc.id]) for doc in res["ventas"]}
    return render_template("buscar.html", q=q, saldos=saldos, estados=estados, **res)


def _personal(s, res, like, valor):
    """Planillas PILA (número, mes, administradora o valor), empleados (nombre, documento, cargo) y nóminas (empleado,
    mes o un valor: salario, devengado, neto o lo pagado, como sale en el extracto del banco)."""
    f_pila = [PlanillaPila.numero.like(like), PlanillaPila.periodo_pension.like(like), PlanillaPila.periodo_salud.like(like),
              PlanillaPila.lineas.any(LineaPila.nombre.ilike(like))]
    if valor is not None:
        f_pila += [PlanillaPila.total == valor, PlanillaPila.lineas.any(LineaPila.total == valor)]
    res["planillas"] = (s.query(PlanillaPila).filter(or_(*f_pila)).order_by(PlanillaPila.fecha.desc()).limit(50).all())
    persona = or_(Tercero.nombre.ilike(like), Tercero.nit.like(like), Empleado.cargo.ilike(like))
    res["empleados"] = s.query(Empleado).join(Empleado.tercero).filter(persona).order_by(Tercero.nombre).limit(50).all()
    q = (s.query(NominaEmpleado).join(NominaEmpleado.empleado).join(Empleado.tercero)
         .options(selectinload(NominaEmpleado.lineas), selectinload(NominaEmpleado.empleado).selectinload(Empleado.tercero))
         .order_by(NominaEmpleado.periodo.desc(), Tercero.nombre))
    nominas = q.filter(or_(persona, NominaEmpleado.periodo.like(like))).limit(50).all()
    if valor is not None:  # el neto y el devengado se calculan con los pagos adicionales: no son columnas
        vistas = {n.id for n in nominas}
        nominas += [n for n in q if n.id not in vistas and valor in (n.salario, n.devengado, n.neto, n.pago_valor)]
    res["nominas"] = nominas[:50]


@bp.route("/historial")
def historial():
    s = Session()
    q = s.query(Bitacora).order_by(Bitacora.fecha.desc(), Bitacora.id.desc())
    entidad = request.args.get("entidad")
    if entidad:
        q = q.filter(Bitacora.entidad == entidad)
    filas, pagina, paginas = paginar(q)
    entidades = [e[0] for e in s.query(Bitacora.entidad).distinct().order_by(Bitacora.entidad)]
    return render_template("historial.html", filas=filas, pagina=pagina, paginas=paginas, entidad=entidad,
                           entidades=entidades)
