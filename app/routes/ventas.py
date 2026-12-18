"""Facturas de venta, recaudos, cartera y certificados de reteIVA."""
from datetime import date, timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from .. import archivos, bancos, cartera, contab, exportar, importacion
from ..config import TARIFA_IVA, TARIFA_RETEIVA
from ..db import Session
from .. import formato
from ..formato import pesos
from ..models import CERO, Asiento, Asunto, Banco, CruceAnticipo, DocumentoVenta, LineaVenta, Recaudo, Tercero
from . import XLSX, anio_arg, check, descargar, dinero, entero_requerido, explicar, fecha_arg, paginar, paginar_lista

bp = Blueprint("ventas", __name__)


def _clientes(s):
    return s.query(Tercero).filter_by(es_cliente=True).order_by(Tercero.nombre).all()


@bp.route("/ventas")
def lista():
    s = Session()
    anio = anio_arg()
    q = s.query(DocumentoVenta).filter(DocumentoVenta.fecha.between(date(anio, 1, 1), date(anio, 12, 31)))
    cliente_id = request.args.get("cliente", type=int)
    if cliente_id:
        q = q.filter(DocumentoVenta.cliente_id == cliente_id)
    asunto_id = request.args.get("asunto", type=int)
    if asunto_id:
        q = q.filter(DocumentoVenta.asunto_id == asunto_id)
    docs = q.order_by(DocumentoVenta.fecha.desc(), DocumentoVenta.id.desc()).all()
    saldos = cartera.saldos_en_lote(s, docs)
    filas = [(doc, saldos[doc.id], cartera.estado_documento(s, doc, saldo=saldos[doc.id])) for doc in docs]
    estado = request.args.get("estado")
    if estado:
        filas = [f for f in filas if f[2] == estado]
    if request.args.get("xlsx"):
        enc = ["Tipo", "Número", "Fecha", "Vence", "Cliente", "NIT", "Base", "IVA", "Total", "ReteIVA",
               "Certificado", "Saldo", "Estado", "CUFE"]
        datos = [[d.tipo, d.numero, d.fecha, d.vencimiento, d.cliente.nombre, d.cliente.nit, d.signo * d.ingreso,
                  d.signo * d.iva, d.signo * d.total, d.reteiva_valor if d.reteiva_aplica else 0,
                  "Sí" if d.cert_recibido else ("Pendiente" if d.reteiva_aplica else ""), sal, est, d.cufe or ""]
                 for d, sal, est in filas]
        return descargar(exportar.excel({"Ventas": (enc, datos)}), f"ventas_{anio}.xlsx", XLSX)
    totales = {
        "base": sum((d.signo * d.ingreso for d, _, e in filas if e != "Anulada"), CERO),
        "iva": sum((d.signo * d.iva for d, _, e in filas if e != "Anulada"), CERO),
        "total": sum((d.signo * d.total for d, _, e in filas if e != "Anulada"), CERO),
        "reteiva": sum((d.reteiva_valor for d, _, e in filas if d.reteiva_aplica and e != "Anulada"), CERO),
        "saldo": sum((sal for _, sal, _ in filas), CERO),
    }
    filas, pagina, paginas = paginar_lista(filas)
    return render_template("ventas/lista.html", filas=filas, totales=totales, anio=anio, clientes=_clientes(s),
                           cliente_id=cliente_id, estado=estado, pagina=pagina, paginas=paginas)


@bp.route("/ventas/importar", methods=["GET", "POST"])
def importar():
    resultados = None
    if request.method == "POST":
        s = Session()
        resultados = []
        forzar = request.form.get("forzar") or None
        if forzar not in (None, "venta", "gasto"):
            forzar = None
        for f in request.files.getlist("archivos"):
            if f.filename:
                resultados += importacion.importar_archivo(s, f.filename, f.read(), forzar=forzar)
    return render_template("importar.html", resultados=resultados, destino="ventas",
                           titulo="Importar facturas emitidas")


@bp.route("/ventas/nueva", methods=["GET", "POST"])
def nueva():
    s = Session()
    if request.method == "POST":
        try:
            cliente = s.get(Tercero, entero_requerido("cliente_id", "Seleccione el cliente."))
            if cliente is None:
                raise ValueError("Seleccione el cliente.")
            if fecha_arg("fecha") is None:
                raise ValueError("Indique la fecha del documento.")
            base = dinero("base")
            iva = dinero("iva")
            if request.form.get("tipo", "FV") not in ("FV", "NC", "ND"):
                raise ValueError("Tipo de documento no válido.")
            if base < 0 or iva < 0:
                raise ValueError("Los valores no pueden ser negativos.")
            numero = request.form.get("numero", "").strip()
            if not numero:
                raise ValueError("Indique el número del documento.")
            if s.query(DocumentoVenta).filter_by(numero=numero, cliente_id=cliente.id).first():
                raise ValueError(f"Ya existe el documento {numero} para este cliente.")
            doc = DocumentoVenta(tipo=request.form.get("tipo", "FV"), numero=numero,
                                 cufe=request.form.get("cufe", "").strip() or None,
                                 fecha=fecha_arg("fecha"), cliente=cliente, subtotal=base, base_gravada=base,
                                 iva=iva, total=base + iva, notas=request.form.get("notas") or None)
            doc.vencimiento = fecha_arg("vencimiento") or doc.fecha + timedelta(days=cliente.plazo_dias or 0)
            doc.asunto_id = _asunto_valido(s, cliente.id)
            if doc.tipo == "NC":
                if not request.form.get("referencia_id"):
                    raise ValueError("Una nota crédito debe indicar la factura que afecta.")
                doc.referencia_id = int(request.form["referencia_id"])
                ref = s.get(DocumentoVenta, doc.referencia_id)
                if ref is None or ref.cliente_id != cliente.id:
                    raise ValueError("La factura afectada debe ser del mismo cliente.")
                if ref.anulada or ref.tipo == "NC":
                    raise ValueError("La nota crédito debe afectar una factura vigente.")
                saldo_previo = cartera.saldo_documento(s, ref)  # para el mensaje: el saldo antes de esta NC
                doc.asunto_id = doc.asunto_id or ref.asunto_id
            doc.lineas.append(LineaVenta(descripcion=request.form.get("descripcion") or "Honorarios", base=base,
                                         iva_pct=contab.d(TARIFA_IVA * 100) if iva else 0, iva=iva))
            if doc.tipo != "NC" and cliente.aplica_reteiva and iva > 0:
                doc.reteiva_aplica = True
                doc.reteiva_valor = contab.redondear(iva * contab.d(TARIFA_RETEIVA), "1")
                doc.reteiva_fecha = doc.fecha
            contab.verificar_periodo(s, doc.fecha)  # también para documentos en cero, que no generan asiento
            s.add(doc)
            s.flush()
            contab.contabilizar_venta(s, doc)
            if doc.tipo == "NC":
                # La NC reversa la parte proporcional de la reteIVA de la factura (que ya no se descuenta del
                # saldo), así que puede anularla completa; lo que no puede es dejarla con saldo negativo.
                cartera.repartir_reversion_reteiva(s, ref, desde=(doc.fecha, doc.id))
                saldo = cartera.saldo_documento(s, ref)
                if saldo < 0:
                    raise ValueError(f"La nota crédito ({pesos(doc.total)}) supera el saldo pendiente de la factura "
                                     f"{ref.numero} ({pesos(saldo_previo)}).")
            doc.pdf_archivo = archivos.guardar_upload("ventas", request.files.get("pdf"))  # al final: si algo falla no queda un PDF huérfano
            s.commit()
            flash(f"{doc.numero} registrada.", "ok")
            return redirect(url_for("ventas.detalle", id=doc.id))
        except Exception as e:  # noqa: BLE001
            s.rollback()
            flash(f"No se pudo registrar: {explicar(e)}", "error")
    facturas = s.query(DocumentoVenta).filter_by(tipo="FV").order_by(DocumentoVenta.fecha.desc()).all()
    return render_template("ventas/nueva.html", clientes=_clientes(s), facturas=facturas, tarifa_iva=TARIFA_IVA,
                           form=request.form, asuntos=s.query(Asunto).filter_by(estado="abierto").order_by(Asunto.nombre).all())


@bp.route("/ventas/<int:id>", methods=["GET", "POST"])
def detalle(id):
    s = Session()
    doc = s.get(DocumentoVenta, id) or _404()
    if request.method == "POST":
        accion = request.form.get("accion")
        notas_asociadas = s.query(DocumentoVenta).filter_by(referencia_id=doc.id).count()
        if accion == "eliminar":
            if doc.aplicaciones or doc.cruces:
                flash("No se puede eliminar: tiene recaudos o anticipos aplicados. Elimínelos primero.", "error")
                return redirect(url_for("ventas.detalle", id=id))
            if notas_asociadas:
                flash("No se puede eliminar: tiene notas crédito asociadas. Elimine primero las notas.", "error")
                return redirect(url_for("ventas.detalle", id=id))
            try:
                ref = doc.referencia if doc.tipo == "NC" else None
                desde = (doc.fecha, doc.id)
                retirada = [doc.fecha_reversion] if ref and doc.reteiva_reversada and not doc.anulada else []
                contab.borrar_asientos(s, f"venta:{doc.id}")
                s.delete(doc)
                if ref is not None:
                    # Las NC posteriores pueden reversar otra parte; las anteriores pendientes no impiden borrar.
                    # El 2593 ya pagado del bimestre de esta NC deja de reclasificar su reversión.
                    cartera.repartir_reversion_reteiva(s, ref, desde=desde, fechas_retiradas=retirada)
                s.commit()
                flash("Documento eliminado.", "ok")
                return redirect(url_for("ventas.lista"))
            except Exception as e:  # noqa: BLE001
                s.rollback()
                flash(f"No se pudo eliminar: {explicar(e)}", "error")
                return redirect(url_for("ventas.detalle", id=id))
        try:
            _actualizar_venta(s, doc, notas_asociadas)
        except Exception as e:  # noqa: BLE001
            s.rollback()
            flash(f"No se pudo guardar: {explicar(e)}", "error")
        return redirect(url_for("ventas.detalle", id=id))
    notas = s.query(DocumentoVenta).filter_by(referencia_id=doc.id).all()
    asientos = s.query(Asiento).filter_by(origen=f"venta:{doc.id}").all()
    asuntos = s.query(Asunto).filter_by(cliente_id=doc.cliente_id).order_by(Asunto.estado, Asunto.nombre).all()
    saldo = cartera.saldo_documento(s, doc)
    anticipos = cartera.anticipos_disponibles(s, doc.cliente_id) if saldo > 0 and doc.tipo != "NC" else []
    return render_template("ventas/detalle.html", doc=doc, saldo=saldo, asuntos=asuntos, anticipos=anticipos,
                           fecha_cruce=max([doc.fecha] + [r.fecha for r in anticipos[:1]]),
                           estado=cartera.estado_documento(s, doc), notas=notas, asientos=asientos,
                           reteiva_sugerida=contab.redondear(doc.iva * contab.d(TARIFA_RETEIVA), "1"),
                           bancos=s.query(Banco).filter_by(activo=True).all())


def _asunto_valido(s, cliente_id):
    aid = request.form.get("asunto_id", type=int) or None
    if aid:
        a = s.get(Asunto, aid)
        if a is None or a.cliente_id != cliente_id:
            raise ValueError("El asunto debe ser del mismo cliente de la factura.")
    return aid


def _actualizar_venta(s, doc, notas_asociadas):
    antes = (doc.reteiva_aplica, doc.reteiva_valor, doc.reteiva_fecha, doc.anulada)
    # Bimestre de la reversión de una NC antes del cambio: si se anula (o se quita la anulación) su 2593 ya pagado
    # debe recontabilizarse aunque la NC no esté entre las que cambian
    fecha_reversion = doc.fecha_reversion if doc.tipo == "NC" and doc.reteiva_reversada else None
    doc.vencimiento = fecha_arg("vencimiento", doc.vencimiento)
    if "asunto_id" in request.form:
        doc.asunto_id = _asunto_valido(s, doc.cliente_id)
    doc.reteiva_aplica = check("reteiva_aplica")
    doc.reteiva_valor = dinero("reteiva_valor") if doc.reteiva_aplica else CERO
    if doc.reteiva_valor < 0 or doc.reteiva_valor > doc.iva:
        raise ValueError("La reteIVA debe estar entre 0 y el IVA de la factura.")
    doc.reteiva_fecha = fecha_arg("reteiva_fecha", doc.fecha) if doc.reteiva_aplica else None
    doc.cert_recibido = check("cert_recibido")
    if check("anulada") and not doc.anulada and (doc.aplicaciones or doc.cruces or notas_asociadas):
        raise ValueError("No se puede anular: tiene recaudos, anticipos o notas crédito asociados. Elimínelos primero.")
    doc.anulada = check("anulada")
    doc.notas = request.form.get("notas") or None
    cert = archivos.guardar_upload("certificados", request.files.get("cert_archivo"))
    if cert:
        doc.cert_archivo, doc.cert_recibido = cert, True
    pdf = archivos.guardar_upload("ventas", request.files.get("pdf"))
    if pdf:
        doc.pdf_archivo = pdf
    if check("recordar_reteiva"):
        doc.cliente.aplica_reteiva = doc.reteiva_aplica
    contab.contabilizar_venta(s, doc)
    # La reversión de reteIVA de las NC depende de la reteIVA de la factura y de qué NC siguen vigentes: se recalcula
    # solo si cambió alguno de esos datos (guardar el certificado no toca las NC ni su periodo).
    factura = doc.referencia if doc.tipo == "NC" else (doc if notas_asociadas else None)
    if factura is not None:
        if doc.tipo == "NC" and doc.anulada != antes[3]:
            # Como al registrar o eliminar una NC: las anteriores que quedaron pendientes en un periodo bloqueado o
            # en un año cerrado no impiden anularla (ni quitarle la anulación)
            cartera.repartir_reversion_reteiva(s, factura, desde=(doc.fecha, doc.id),
                                               fechas_retiradas=[fecha_reversion])
        elif (doc.reteiva_aplica, doc.reteiva_valor, doc.reteiva_fecha, doc.anulada) != antes:
            cartera.repartir_reversion_reteiva(s, factura)
        elif cartera.reversion_pendiente(s, factura):
            # NC de una versión anterior sin la reversión: se completa si su periodo ya no está bloqueado
            try:
                with s.begin_nested():
                    cartera.repartir_reversion_reteiva(s, factura)
            except contab.ErrorContable:
                pass  # sigue pendiente; el inicio lo avisa
    s.commit()
    flash("Cambios guardados.", "ok")


def _404():
    abort(404)


# ------------------------------------------------------------------ recaudos

@bp.route("/ventas/<int:id>/pagar", methods=["POST"])
def pago_rapido(id):
    """Registra en un clic el pago total de la factura (saldo de hoy) desde el banco elegido."""
    s = Session()
    doc = s.get(DocumentoVenta, id) or _404()
    try:
        saldo = cartera.saldo_documento(s, doc)
        if saldo <= 0:
            raise ValueError("La factura no tiene saldo pendiente.")
        if fecha_arg("fecha", date.today()) < doc.fecha:
            raise ValueError("La fecha del pago es anterior a la factura. Regístrelo en Recaudos sin aplicarlo "
                             "(queda como anticipo) y crúcelo después desde la factura.")
        rec = Recaudo(fecha=fecha_arg("fecha", date.today()), cliente_id=doc.cliente_id,
                      banco_id=entero_requerido("banco_id", "Seleccione el banco donde se recibió el pago."), valor=saldo,
                      medio_electronico=check("medio_electronico"), referencia=f"Pago {doc.numero}")
        s.add(rec)
        cartera.registrar_aplicaciones(rec, {doc: saldo})
        s.flush()
        contab.contabilizar_recaudo(s, rec)
        s.commit()
        flash(f"Pago de {pesos(saldo)} registrado.", "ok")
    except Exception as e:  # noqa: BLE001
        s.rollback()
        flash(f"No se pudo registrar el pago: {explicar(e)}", "error")
    return redirect(url_for("ventas.detalle", id=id))


@bp.route("/recaudos")
def recaudos():
    s = Session()
    anio = anio_arg()
    q = s.query(Recaudo).filter(Recaudo.fecha.between(date(anio, 1, 1), date(anio, 12, 31)))
    total = sum((r.valor for r in q), CERO)
    recs, pagina, paginas = paginar(q.order_by(Recaudo.fecha.desc(), Recaudo.id.desc()))
    return render_template("ventas/recaudos.html", recaudos=recs, anio=anio, total=total, pagina=pagina,
                           paginas=paginas)


def _abiertos_para(s, cliente_id, rec=None, hasta=None):
    """Facturas abiertas del cliente; si se edita un recaudo, sus propias aplicaciones vuelven a contar como saldo.

    Con `hasta` (fecha del recaudo) no ofrece facturas posteriores: el dinero recibido antes de la factura es un
    anticipo y se cruza desde la factura con fecha propia. Se conservan las aplicaciones que el recaudo ya tenía."""
    propias = {a.documento_id: a.valor for a in rec.aplicaciones} if rec else {}
    filas = []
    q = s.query(DocumentoVenta).filter(DocumentoVenta.cliente_id == cliente_id, DocumentoVenta.tipo != "NC",
                                       DocumentoVenta.anulada.is_(False)).order_by(DocumentoVenta.fecha, DocumentoVenta.id)
    for doc in q:
        if hasta is not None and doc.fecha > hasta and doc.id not in propias:
            continue
        saldo = cartera.saldo_documento(s, doc) + propias.get(doc.id, CERO)
        if saldo > 0:
            filas.append((doc, saldo))
    return filas


def _guardar_recaudo(s, rec, cliente_id):
    # Cambiar a qué facturas se aplica el dinero o el indicador de medio electrónico no altera el asiento, pero sí la
    # cartera y el descuento del F260 del periodo: cuenta como modificación del periodo bloqueado.
    antes = ({(a.documento_id, a.valor) for a in rec.aplicaciones}, rec.medio_electronico, rec.fecha) if rec.id else None
    conciliado_antes = (rec.banco_id, rec.valor, rec.fecha)
    rec.fecha = fecha_arg("fecha", date.today())
    if not cliente_id or s.get(Tercero, cliente_id) is None:
        raise ValueError("Seleccione el cliente.")
    rec.cliente_id = cliente_id
    rec.banco_id = entero_requerido("banco_id", "Seleccione el banco donde se recibió el dinero.")
    rec.valor = dinero("valor")
    rec.medio_electronico = check("medio_electronico")
    rec.referencia = request.form.get("referencia") or None
    rec.notas = request.form.get("notas") or None
    if rec.valor <= 0:
        raise ValueError("El valor recibido debe ser mayor que cero.")
    bancos.exigir_sin_conciliar(s, "recaudo", rec.id, conciliado_antes, (rec.banco_id, rec.valor, rec.fecha),
                                fecha_antes=conciliado_antes[2])
    soporte = archivos.guardar_upload("recaudos", request.files.get("soporte"))
    if soporte:
        rec.soporte_archivo = soporte
    abiertos = _abiertos_para(s, cliente_id, rec if rec.id else None, hasta=rec.fecha)
    ofrecidas = {doc.id for doc, _ in abiertos}
    for clave in request.form:
        if not (clave.startswith("aplicar_") and clave[8:].isdigit()) or int(clave[8:]) in ofrecidas:
            continue
        posterior = s.get(DocumentoVenta, int(clave[8:]))
        if posterior is not None and posterior.cliente_id == cliente_id and posterior.fecha > rec.fecha \
                and dinero(clave) > 0:
            raise ValueError(f"La factura {posterior.numero} ({posterior.fecha:%d/%m/%Y}) es posterior al recaudo: "
                             "guarde el recaudo sin aplicarla y cruce el anticipo desde la factura.")
    if rec.cruces and rec.fecha > min(c.fecha for c in rec.cruces):
        raise ValueError("El recaudo no puede quedar con fecha posterior a los cruces de su anticipo.")
    s.add(rec)
    valores = {}
    for doc, saldo in abiertos:
        v = dinero(f"aplicar_{doc.id}")
        if v > saldo:
            raise ValueError(f"El abono a {doc.numero} supera su saldo.")
        valores[doc] = v
    cartera.registrar_aplicaciones(rec, valores)
    if rec.aplicado + rec.cruzado > rec.valor:
        raise ValueError("Lo aplicado a facturas (incluidos los anticipos ya cruzados) supera el valor recibido.")
    if antes is not None:
        ahora = ({(a.documento.id if a.documento is not None else a.documento_id, a.valor) for a in rec.aplicaciones},
                 rec.medio_electronico, rec.fecha)
        if ahora != antes:
            contab.verificar_periodo(s, antes[2])
    s.flush()
    contab.contabilizar_recaudo(s, rec)
    s.commit()


@bp.route("/recaudos/nuevo", methods=["GET", "POST"])
@bp.route("/recaudos/<int:id>", methods=["GET", "POST"])
def nuevo_recaudo(id=None):
    s = Session()
    rec = s.get(Recaudo, id) if id else None
    if id and rec is None:
        _404()
    cliente_id = rec.cliente_id if rec else request.values.get("cliente_id", type=int)
    if request.method == "POST" and request.form.get("guardar"):
        try:
            _guardar_recaudo(s, rec or Recaudo(), cliente_id)
            rec = rec or s.query(Recaudo).order_by(Recaudo.id.desc()).first()
            flash("Recaudo guardado." + (f" Quedó un anticipo sin aplicar de {pesos(rec.sin_aplicar)}."
                                         if rec.sin_aplicar > 0 else ""), "ok")
            return redirect(url_for("ventas.recaudos"))
        except Exception as e:  # noqa: BLE001
            s.rollback()
            flash(f"No se pudo guardar: {explicar(e)}", "error")
            rec = s.get(Recaudo, id) if id else None
    form = request.form
    if rec and not form:
        form = {"fecha": rec.fecha.isoformat(), "banco_id": str(rec.banco_id), "valor": formato.entrada(rec.valor),
                "referencia": rec.referencia or "", "notas": rec.notas or "",
                "medio_electronico": "on" if rec.medio_electronico else "",
                **{f"aplicar_{a.documento_id}": formato.entrada(a.valor) for a in rec.aplicaciones}}
    abiertos = (_abiertos_para(s, cliente_id, rec, hasta=fecha_arg("fecha") or (rec.fecha if rec else None))
                if cliente_id else [])
    return render_template("ventas/recaudo_nuevo.html", clientes=_clientes(s), cliente_id=cliente_id, rec=rec,
                           abiertos=abiertos, bancos=s.query(Banco).filter_by(activo=True).all(), form=form,
                           con_saldo=[] if cliente_id else _clientes_con_saldo(s))


def _clientes_con_saldo(s):
    """Clientes con facturas abiertas (para elegir a quién registrarle el pago): facturas, saldo y vencido."""
    hoy = date.today()
    por_cliente = {}
    for doc, saldo in cartera.documentos_abiertos(s):
        f = por_cliente.setdefault(doc.cliente_id, {"cliente": doc.cliente, "facturas": 0, "saldo": CERO,
                                                    "vencido": CERO})
        f["facturas"] += 1
        f["saldo"] += saldo
        if doc.vencimiento and doc.vencimiento < hoy:
            f["vencido"] += saldo
    return sorted(por_cliente.values(), key=lambda f: (-f["vencido"], -f["saldo"]))


@bp.route("/recaudos/<int:id>/pdf")
def recibo_caja(id):
    s = Session()
    rec = s.get(Recaudo, id) or _404()
    pdf = exportar.recibo_de_caja_pdf(exportar._empresa_dict(s), rec)
    return descargar(pdf, f"recibo_caja_{rec.id}.pdf", "application/pdf")


@bp.route("/recaudos/<int:id>/eliminar", methods=["POST"])
def eliminar_recaudo(id):
    s = Session()
    rec = s.get(Recaudo, id) or _404()
    try:
        if rec.cruces:
            raise ValueError("su anticipo tiene cruces de anticipo con facturas. Elimine primero esos cruces desde "
                             "cada factura.")
        bancos.liberar(s, "recaudo", rec.id)
        contab.borrar_asientos(s, f"recaudo:{rec.id}")
        s.delete(rec)
        s.commit()
        flash("Recaudo eliminado.", "ok")
    except Exception as e:  # noqa: BLE001
        s.rollback()
        flash(f"No se pudo eliminar: {explicar(e)}", "error")
    return redirect(url_for("ventas.recaudos"))


@bp.route("/ventas/<int:id>/anticipo", methods=["POST"])
def cruzar_anticipo(id):
    """Aplica a la factura un anticipo del cliente, con documento y asiento propios fechados en el cruce."""
    s = Session()
    doc = s.get(DocumentoVenta, id) or _404()
    try:
        rec = s.get(Recaudo, entero_requerido("recaudo_id", "Elija el anticipo que se cruza."))
        if rec is None:
            raise ValueError("Elija el anticipo que se cruza.")
        c = cartera.cruzar_anticipo(s, rec, doc, dinero("valor"), fecha_arg("fecha"),
                                    notas=request.form.get("notas") or None)
        s.commit()
        flash(f"Anticipo cruzado: {pesos(c.valor)} del recaudo del {rec.fecha:%d/%m/%Y}, con fecha "
              f"{c.fecha:%d/%m/%Y}.", "ok")
    except Exception as e:  # noqa: BLE001
        s.rollback()
        flash(f"No se pudo cruzar el anticipo: {explicar(e)}", "error")
    return redirect(url_for("ventas.detalle", id=id))


@bp.route("/cruces/<int:id>/eliminar", methods=["POST"])
def eliminar_cruce(id):
    s = Session()
    c = s.get(CruceAnticipo, id) or _404()
    doc_id = c.documento_id
    try:
        contab.borrar_asientos(s, f"cruce:{c.id}")
        s.delete(c)
        s.commit()
        flash("Cruce de anticipo eliminado: el valor vuelve a quedar como anticipo del cliente.", "ok")
    except Exception as e:  # noqa: BLE001
        s.rollback()
        flash(f"No se pudo eliminar: {explicar(e)}", "error")
    return redirect(url_for("ventas.detalle", id=doc_id))


# ------------------------------------------------------------------ cartera

@bp.route("/cartera")
def cartera_edades():
    s = Session()
    corte = fecha_arg("corte", date.today())
    filas, totales = cartera.cartera_por_edades(s, corte)
    # Primero lo más viejo: saldo a +90 días, luego 61-90, y por último el total, de mayor a menor
    filas.sort(key=lambda f: (-f["+90"], -f["61-90"], -f["total"]))
    if request.args.get("xlsx"):
        enc = ["Cliente", "NIT"] + [e[0] for e in cartera.EDADES] + ["Total"]
        datos = [[f["cliente"].nombre, f["cliente"].nit] + [f[e[0]] for e in cartera.EDADES] + [f["total"]]
                 for f in filas]
        return descargar(exportar.excel({"Cartera": (enc, datos)}), f"cartera_{corte}.xlsx", XLSX)
    from .. import correo
    return render_template("ventas/cartera.html", filas=filas, totales=totales, edades=cartera.EDADES, corte=corte,
                           correo_activo=correo.configuracion(s)["activo"])


def _estado_cuenta(s, cliente, corte):
    filas = []
    for doc, saldo in cartera.documentos_abiertos(s, cliente.id, al=corte):
        rete = cartera.reteiva_neta(s, doc, al=corte)  # solo la practicada hasta el corte, neta de la reversada
        # Las notas crédito van aparte de los abonos: el cliente no pagó lo que la NC anuló
        notas = sum((nc.total for nc in s.query(DocumentoVenta).filter_by(referencia_id=doc.id, tipo="NC",
                                                                           anulada=False) if nc.fecha <= corte), CERO)
        filas.append({"numero": doc.numero, "fecha": doc.fecha, "vencimiento": doc.vencimiento, "total": doc.total,
                      "reteiva": rete, "notas": notas, "abonos": doc.total - rete - notas - saldo, "saldo": saldo,
                      "dias": (corte - (doc.vencimiento or doc.fecha)).days, "doc": doc})
    return filas, sum((f["saldo"] for f in filas), CERO)


@bp.route("/cartera/<int:cliente_id>")
def estado_cuenta(cliente_id):
    s = Session()
    cliente = s.get(Tercero, cliente_id) or _404()
    corte = fecha_arg("corte", date.today())
    filas, total = _estado_cuenta(s, cliente, corte)
    anticipo = cartera.anticipos_cliente(s, cliente_id)
    if request.args.get("pdf"):
        emp = {k: contab.config(s, f"empresa_{k}", "") for k in ("nombre", "direccion", "ciudad", "email",
                                                                   "telefono")}
        emp["nit"] = f"{contab.config(s, 'empresa_nit', '')}-{contab.config(s, 'empresa_dv', '')}"
        pdf = exportar.estado_de_cuenta_pdf(emp, cliente, filas, total, corte)
        nombre = f"estado_cuenta_{archivos.nombre_seguro(cliente.nombre)}_{corte}.pdf"
        return descargar(pdf, nombre, "application/pdf")
    from urllib.parse import quote
    emp = contab.config(s, "empresa_nombre", "")
    cuerpo = (f"Estimados señores {cliente.nombre}:\n\nAdjunto el estado de cuenta de {emp} con corte al "
              f"{corte:%d/%m/%Y}. El saldo pendiente es de {pesos(total)}.\n\n"
              + "\n".join(f"- {f['numero']} del {f['fecha']:%d/%m/%Y}: {pesos(f['saldo'])}" for f in filas)
              + "\n\nSi ya realizó el pago, agradezco enviarnos el soporte. Si nos practicó retención de IVA, "
                "le agradezco remitir el certificado.\n\nCordialmente,\n" + emp)
    mailto = (f"mailto:{cliente.email or ''}?subject={quote(f'Estado de cuenta {emp} al {corte:%d/%m/%Y}')}"
              f"&body={quote(cuerpo)}")
    from .. import correo
    return render_template("ventas/estado_cuenta.html", cliente=cliente, filas=filas, total=total, corte=corte,
                           anticipo=anticipo, mailto=mailto, correo_activo=correo.configuracion(s)["activo"])


def _cuerpo_estado_cuenta(s, cliente, filas, total, corte):
    emp = contab.config(s, "empresa_nombre", "")
    return (f"Estimados señores {cliente.nombre}:\n\nAdjunto el estado de cuenta de {emp} con corte al "
            f"{corte:%d/%m/%Y}. El saldo pendiente es de {pesos(total)}.\n\n"
            + "\n".join(f"- {f['numero']} del {f['fecha']:%d/%m/%Y}: {pesos(f['saldo'])}"
                        + (f" (vencida hace {f['dias']} días)" if f['dias'] > 0 else "") for f in filas)
            + "\n\nSi ya realizó el pago, agradezco enviarnos el soporte. Si nos practicó retención de IVA, "
              "le agradezco remitir el certificado.\n\nCordialmente,\n" + emp)


def _enviar_estado_cuenta(s, cliente, corte):
    from .. import correo
    filas, total = _estado_cuenta(s, cliente, corte)
    if not filas:
        raise ValueError(f"{cliente.nombre} no tiene saldo pendiente.")
    if not cliente.email:
        raise ValueError(f"{cliente.nombre} no tiene correo registrado.")
    emp = contab.config(s, "empresa_nombre", "")
    pdf = exportar.estado_de_cuenta_pdf(exportar._empresa_dict(s), cliente, filas, total, corte)
    correo.enviar(s, cliente.email, f"Estado de cuenta {emp} al {corte:%d/%m/%Y}",
                  _cuerpo_estado_cuenta(s, cliente, filas, total, corte),
                  [(f"estado_cuenta_{corte}.pdf", pdf, "application/pdf")])
    return total


@bp.route("/cartera/<int:cliente_id>/enviar", methods=["POST"])
def enviar_estado_cuenta(cliente_id):
    s = Session()
    cliente = s.get(Tercero, cliente_id) or _404()
    corte = fecha_arg("corte", date.today())
    try:
        _enviar_estado_cuenta(s, cliente, corte)
        flash(f"Estado de cuenta enviado a {cliente.email}.", "ok")
    except Exception as e:  # noqa: BLE001
        flash(f"No se pudo enviar: {explicar(e)}", "error")
    return redirect(url_for("ventas.estado_cuenta", cliente_id=cliente_id, corte=corte.isoformat()))


@bp.route("/cartera/recordatorios", methods=["POST"])
def recordatorios():
    """Envía el estado de cuenta a todos los clientes con facturas vencidas que tengan correo."""
    s = Session()
    corte = fecha_arg("corte", date.today())
    enviados, sin_correo, errores = [], [], []
    vistos = set()
    for doc, _ in cartera.documentos_abiertos(s, al=corte):
        if doc.cliente_id in vistos or not doc.vencimiento or doc.vencimiento >= corte:
            continue
        vistos.add(doc.cliente_id)
        if not doc.cliente.email:
            sin_correo.append(doc.cliente.nombre)
            continue
        try:
            _enviar_estado_cuenta(s, doc.cliente, corte)
            enviados.append(doc.cliente.nombre)
        except Exception as e:  # noqa: BLE001
            errores.append(f"{doc.cliente.nombre}: {explicar(e)}")
    if enviados:
        flash(f"Recordatorio enviado a: {', '.join(enviados)}.", "ok")
    if sin_correo:
        flash(f"Sin correo registrado (no se envió): {', '.join(sin_correo)}.", "advertencia")
    for e in errores:
        flash(e, "error")
    if not (enviados or sin_correo or errores):
        flash("No hay clientes con facturas vencidas.", "info")
    return redirect(url_for("ventas.cartera_edades", corte=corte.isoformat()))


@bp.route("/certificados")
def certificados():
    s = Session()
    docs = (s.query(DocumentoVenta).filter(DocumentoVenta.reteiva_aplica.is_(True), DocumentoVenta.anulada.is_(False),
                                           DocumentoVenta.tipo != "NC")
            .order_by(DocumentoVenta.cert_recibido, DocumentoVenta.fecha).all())
    # La reteIVA que reversaron las notas crédito no se certifica: una factura anulada por completo sale de la lista
    reversada = cartera.reteiva_reversada_por_factura(s, [d.id for d in docs])
    netas = {d.id: d.reteiva_valor - reversada.get(d.id, CERO) for d in docs}
    docs = [d for d in docs if netas[d.id] > 0]
    pendientes = [d for d in docs if not d.cert_recibido]
    from ..impuestos import nombre_bimestre
    bimestres = {d.id: f"{nombre_bimestre(((d.reteiva_fecha or d.fecha).month + 1) // 2)} "
                       f"{(d.reteiva_fecha or d.fecha).year}" for d in docs}
    return render_template("ventas/certificados.html", docs=docs, netas=netas, bimestres=bimestres,
                           total=sum((netas[d.id] for d in docs), CERO),
                           total_pendiente=sum((netas[d.id] for d in pendientes), CERO),
                           n_pendientes=len(pendientes))
