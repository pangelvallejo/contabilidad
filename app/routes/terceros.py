"""Clientes y proveedores."""
from datetime import date

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from sqlalchemy import or_

from ..db import Session
from ..exogena import faltantes
from ..models import CERO, Asunto, DocumentoVenta, Recaudo, Tercero
from . import check, destino_seguro

bp = Blueprint("terceros", __name__)


@bp.route("/terceros")
def lista():
    s = Session()
    q = s.query(Tercero)
    tipo = request.args.get("tipo")
    if tipo == "clientes":
        q = q.filter(Tercero.es_cliente.is_(True))
    elif tipo == "proveedores":
        q = q.filter(Tercero.es_proveedor.is_(True))
    buscar = request.args.get("q", "").strip()
    if buscar:
        q = q.filter(or_(Tercero.nombre.ilike(f"%{buscar}%"), Tercero.nit.like(f"%{buscar}%")))
    terceros = q.order_by(Tercero.nombre).all()
    return render_template("terceros/lista.html", terceros=terceros, tipo=tipo, buscar=buscar, faltantes=faltantes)


@bp.route("/terceros/nuevo", methods=["GET", "POST"])
@bp.route("/terceros/<int:id>", methods=["GET", "POST"])
def editar(id=None):
    s = Session()
    t = s.get(Tercero, id) if id else Tercero(es_cliente=request.args.get("tipo") == "cliente",
                                              es_proveedor=request.args.get("tipo") == "proveedor",
                                              tipo_doc="31", plazo_dias=30, pais="169")
    if id and t is None:
        abort(404)
    if request.method == "POST":
        if not request.form.get("nit", "").strip() or not request.form.get("nombre", "").strip():
            flash("NIT/cédula y nombre son obligatorios.", "error")
            return render_template("terceros/form.html", t=t)
        for campo in ("tipo_doc", "nit", "dv", "nombre", "primer_apellido", "segundo_apellido", "primer_nombre",
                      "otros_nombres", "email", "telefono", "direccion", "ciudad", "cod_municipio", "pais", "notas"):
            setattr(t, campo, (request.form.get(campo) or "").strip() or None)
        t.pais = t.pais or "169"
        t.tipo_doc = t.tipo_doc or "31"
        t.es_cliente = check("es_cliente")
        t.es_proveedor = check("es_proveedor")
        t.aplica_reteiva = check("aplica_reteiva")
        try:
            from ..contab import d
            valor = d(request.form.get("retainer_mensual") or 0)
            t.retainer_mensual = valor if valor > 0 else None
        except Exception:  # noqa: BLE001 — InvalidOperation o ValueError
            s.rollback()
            flash(f"El valor de honorarios mensuales '{request.form.get('retainer_mensual', '')}' no es un número válido "
                  "(use 1.234.567,89).", "error")
            return render_template("terceros/form.html", t=t)
        try:
            t.plazo_dias = max(0, int(request.form.get("plazo_dias") or 0))
        except ValueError:
            t.plazo_dias = 30
        with s.no_autoflush:
            otro = s.query(Tercero).filter(Tercero.nit == t.nit, Tercero.id != (t.id or 0)).first()
        if otro:
            flash(f"Ya existe un tercero con ese número: {otro.nombre}.", "error")
            s.rollback()
            return render_template("terceros/form.html", t=t)
        s.add(t)
        s.commit()
        flash("Tercero guardado.", "ok")
        return redirect(destino_seguro(request.args.get("volver"), url_for("terceros.lista")))
    return render_template("terceros/form.html", t=t, resumen=_resumen_cliente(s, t) if t.id and t.es_cliente else None)


def _resumen_cliente(s, t):
    """Cifras de la ficha de un cliente: facturado en el año, saldo por cobrar, último pago y asuntos abiertos."""
    from .. import cartera
    anio = date.today().year
    docs = (s.query(DocumentoVenta).filter(DocumentoVenta.cliente_id == t.id, DocumentoVenta.anulada.is_(False),
                                           DocumentoVenta.fecha.between(date(anio, 1, 1), date(anio, 12, 31))).all())
    abiertos = cartera.documentos_abiertos(s, t.id)
    ultimo = (s.query(Recaudo).filter(Recaudo.cliente_id == t.id)
              .order_by(Recaudo.fecha.desc(), Recaudo.id.desc()).first())
    return {"anio": anio, "facturado": sum((d.signo * d.ingreso for d in docs), CERO),
            "n_facturas": sum(1 for d in docs if d.tipo != "NC"),
            "saldo": sum((saldo for _, saldo in abiertos), CERO), "n_abiertas": len(abiertos),
            "ultimo_pago": ultimo,
            "asuntos": s.query(Asunto).filter_by(cliente_id=t.id, estado="abierto").count()}
