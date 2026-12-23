"""Extractos bancarios y conciliación."""
from datetime import date

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from sqlalchemy import func
from sqlalchemy.orm import selectinload

from .. import archivos, bancos, cartera, contab, reportes
from ..db import Session
from ..models import (CERO, Banco, CategoriaGasto, Cuenta, Gasto, MovimientoBanco, OtroIngreso, PagoGasto, Recaudo,
                      Tercero)
from . import check, documento_origen, entero_requerido, explicar, fecha_arg, paginar

bp = Blueprint("bancos", __name__, url_prefix="/bancos")


def _banco(s):
    bid = request.values.get("banco", type=int)
    b = s.get(Banco, bid) if bid else (s.query(Banco).filter_by(activo=True).order_by(Banco.id).first()
                                       or s.query(Banco).order_by(Banco.id).first())
    if b is None:
        abort(404)
    return b


def _bancos_para_elegir(s, actual=None):
    """Bancos activos más el que ya tiene el documento (aunque esté inactivo), para no cambiarlo sin querer."""
    q = s.query(Banco).filter((Banco.activo.is_(True)) | (Banco.id == (actual or 0)))
    return q.order_by(Banco.id).all()


def _volver_a_conciliacion(banco_id):
    """De vuelta a la conciliación tal como estaba: pestaña de estado, página y fecha de corte que se eligieron."""
    corte = fecha_arg("volver_corte")
    pagina = request.form.get("volver_pagina", type=int) or 1
    return redirect(url_for("bancos.conciliacion", banco=banco_id, estado=request.form.get("volver_estado") or "pendiente",
                            pagina=pagina if pagina > 1 else None, corte=corte.isoformat() if corte else None))


@bp.route("/conciliacion", methods=["GET", "POST"])
def conciliacion():
    s = Session()
    banco = _banco(s)
    if request.method == "POST":
        archivo = request.files.get("extracto")
        if archivo is None or not archivo.filename:
            flash("Seleccione el archivo del extracto (CSV o Excel).", "error")
        else:
            try:
                nuevas, repetidas, omitidas = bancos.importar_extracto(s, banco, archivo.filename, archivo.read())
                auto = bancos.conciliar_automatico(s, banco.id)
                flash(f"{nuevas} movimiento(s) importado(s), {repetidas} ya existían. {auto} conciliado(s) "
                      "automáticamente.", "ok")
                if omitidas:
                    flash(f"{omitidas} fila(s) del archivo se omitieron (sin fecha o valor, o líneas de saldo).", "info")
            except Exception as e:  # noqa: BLE001
                s.rollback()
                flash(f"No se pudo importar el extracto: {explicar(e)}", "error")
        return _volver_a_conciliacion(banco.id)
    estado = request.args.get("estado", "pendiente")
    q = s.query(MovimientoBanco).filter_by(banco_id=banco.id)
    if estado != "todos":
        q = q.filter(MovimientoBanco.estado == estado)
    movs, pagina, paginas = paginar(q.order_by(MovimientoBanco.fecha.desc(), MovimientoBanco.id.desc()))
    usados = bancos._ya_conciliados(s)
    sugerencias = {m.id: bancos.candidatos(s, m, usados=usados) for m in movs if m.estado == "pendiente"}
    categorias = {m.id: bancos.sugerir_categoria_bancaria(m.descripcion) for m in movs if m.estado == "pendiente"}
    corte = fecha_arg("corte", date.today())
    pendientes = s.query(MovimientoBanco).filter_by(banco_id=banco.id, estado="pendiente").count()
    # Contador de cada pestaña de banco y si el banco ya tiene algún extracto importado (para el estado vacío)
    pendientes_por_banco = dict(s.query(MovimientoBanco.banco_id, func.count(MovimientoBanco.id))
                                .filter(MovimientoBanco.estado == "pendiente").group_by(MovimientoBanco.banco_id).all())
    con_extracto = s.query(MovimientoBanco.id).filter_by(banco_id=banco.id).first() is not None
    from .participacion import pendientes as participacion_pendientes
    return render_template(
        "bancos/conciliacion.html", banco=banco, movs=movs, sugerencias=sugerencias, categorias_sug=categorias,
        estado=estado, bancos=_bancos_para_elegir(s, banco.id), pendientes=pendientes, pagina=pagina, paginas=paginas,
        pendientes_por_banco=pendientes_por_banco, con_extracto=con_extracto,
        saldo_libros=reportes.saldo_cuenta(s, banco.cuenta, corte), saldo_extracto=bancos.saldo_extracto(s, banco.id, corte),
        corte=corte, categorias=s.query(CategoriaGasto).filter_by(activa=True).order_by(CategoriaGasto.nombre).all(),
        clientes=s.query(Tercero).filter_by(es_cliente=True).order_by(Tercero.nombre).all(),
        proveedores=s.query(Tercero).filter_by(es_proveedor=True).order_by(Tercero.nombre).all(),
        certificaciones=participacion_pendientes(s), corte_elegido=fecha_arg("corte"),
        origenes={m.id: documento_origen(s, m.origen_tipo, m.origen_id) for m in movs if m.estado == "conciliado"})


@bp.route("/movimiento/<int:id>", methods=["POST"])
def accion(id):
    """Acciones sobre una línea del extracto: vincular, crear gasto, crear recaudo, ignorar, deshacer."""
    s = Session()
    mov = s.get(MovimientoBanco, id) or abort(404)
    accion = request.form.get("accion")
    try:
        if accion == "pendiente":
            bancos.deshacer(s, mov)
            s.commit()
            flash("Movimiento devuelto a pendiente.", "ok")
            return _volver_a_conciliacion(mov.banco_id)
        if mov.estado != "pendiente":
            raise ValueError("La línea ya fue conciliada o ignorada; use 'Deshacer' primero.")
        if accion == "vincular":
            tipo, _, oid = request.form.get("origen", "").partition(":")
            if tipo not in bancos.TIPOS_ORIGEN or not oid.isdecimal() or not bancos.origen_existe(s, tipo, int(oid)):
                raise ValueError("Seleccione un movimiento válido para vincular.")
            if (tipo, int(oid)) in bancos._ya_conciliados(s):
                raise ValueError("Ese movimiento ya está vinculado a otra línea del extracto.")
            if (tipo, int(oid)) not in {(c[0], c[1]) for c in bancos.candidatos(s, mov, dias=3660)}:
                raise ValueError("Ese documento no coincide con la línea del extracto (valor, sentido o banco distinto).")
            mov.origen_tipo, mov.origen_id, mov.estado, mov.creado_aqui = tipo, int(oid), "conciliado", False
            flash("Movimiento vinculado.", "ok")
        elif accion == "ignorar":
            mov.estado = "ignorado"
            flash("Movimiento ignorado.", "ok")
        elif accion == "gasto":
            categoria = s.get(CategoriaGasto, request.form.get("categoria_id", type=int) or 0)
            if categoria is None:
                raise ValueError("Seleccione una categoría.")
            g = Gasto(tipo_soporte=request.form.get("tipo_soporte", "RE"), fecha=mov.fecha,
                      proveedor_id=request.form.get("proveedor_id", type=int) or None, categoria=categoria,
                      descripcion=mov.descripcion, subtotal=-mov.valor, iva=CERO, iva_descontable=False,
                      total=-mov.valor, forma_pago="contado", cuenta_pago=mov.banco.cuenta, origen="banco",
                      numero=mov.referencia)
            if g.tipo_soporte not in ("RE", "FE", "DS", "OT"):
                raise ValueError("Tipo de soporte no válido.")
            if mov.valor >= 0:
                raise ValueError("Solo las salidas de dinero se registran como gasto.")
            s.add(g)
            s.flush()
            s.refresh(g)
            contab.contabilizar_gasto(s, g)
            mov.origen_tipo, mov.origen_id, mov.estado, mov.creado_aqui = "gasto", g.id, "conciliado", True
            flash(f"Gasto registrado en {categoria.nombre} y conciliado.", "ok")
        elif accion == "pago_proveedor":
            g = s.get(Gasto, request.form.get("gasto_id", type=int) or 0)
            if g is None:
                raise ValueError("Elija el proveedor y luego la factura que se pagó con este movimiento.")
            if mov.valor >= 0:
                raise ValueError("Solo las salidas de dinero se registran como pago a proveedor.")
            if -mov.valor > g.saldo:
                raise ValueError("El valor supera el saldo de la factura del proveedor.")
            p = PagoGasto(fecha=mov.fecha, cuenta_pago=mov.banco.cuenta, valor=-mov.valor)
            s.add(p)
            g.pagos.append(p)
            s.flush()
            contab.contabilizar_pago_gasto(s, p)
            mov.origen_tipo, mov.origen_id, mov.estado, mov.creado_aqui = "pagogasto", p.id, "conciliado", True
            from ..formato import pesos
            flash(f"Pago aplicado a {g.numero or 'la factura'}; saldo pendiente {pesos(g.saldo)}.", "ok")
        elif accion == "recaudo":
            if mov.valor <= 0:
                raise ValueError("Solo las entradas de dinero se registran como recaudo.")
            cliente_id = entero_requerido("cliente_id", "Seleccione el cliente que hizo el pago.")
            if s.get(Tercero, cliente_id) is None:
                raise ValueError("Seleccione el cliente que hizo el pago.")
            rec = Recaudo(fecha=mov.fecha, cliente_id=cliente_id, banco_id=mov.banco_id, valor=mov.valor,
                          medio_electronico=check("medio_electronico"), referencia=(mov.referencia or mov.descripcion)[:80],
                          notas="Conciliación bancaria")
            s.add(rec)
            sugerencia, _ = cartera.aplicar_automatico(s, cliente_id, mov.valor, hasta=mov.fecha)
            cartera.registrar_aplicaciones(rec, {doc: v for doc, _, v in sugerencia})
            s.flush()
            contab.contabilizar_recaudo(s, rec)
            mov.origen_tipo, mov.origen_id, mov.estado, mov.creado_aqui = "recaudo", rec.id, "conciliado", True
            flash("Recaudo registrado y aplicado a las facturas más antiguas." if rec.aplicaciones
                  else "Recaudo registrado como anticipo (el cliente no tiene facturas pendientes).", "ok")
        elif accion == "participacion":
            from ..models import CertificacionParticipacion, PagoParticipacion
            if mov.valor <= 0:
                raise ValueError("Solo las entradas de dinero se registran como pago del socio gestor.")
            c = s.get(CertificacionParticipacion, request.form.get("certificacion_id", type=int) or 0)
            if c is None:
                raise ValueError("Elija la certificación de cuentas en participación que paga esta transferencia.")
            if mov.valor > c.saldo:
                raise ValueError("La transferencia supera el saldo por cobrar de esa certificación.")
            p = PagoParticipacion(fecha=mov.fecha, banco_id=mov.banco_id, valor=mov.valor,
                                  referencia=(mov.referencia or mov.descripcion or "")[:80] or None)
            c.pagos.append(p)
            s.flush()
            s.refresh(p)
            contab.contabilizar_pago_participacion(s, p)
            mov.origen_tipo, mov.origen_id, mov.estado, mov.creado_aqui = "pagoparticipacion", p.id, "conciliado", True
            from ..formato import pesos
            flash(f"Pago de {c.contrato.gestor.nombre} aplicado a la certificación; por cobrar {pesos(c.saldo)}.", "ok")
        elif accion == "ingreso":
            # Rendimientos, reintegros u otros ingresos sin factura: asiento banco contra la cuenta elegida
            cuenta = request.form.get("cuenta", "421005")
            if mov.valor <= 0:
                raise ValueError("Solo las entradas de dinero se registran como ingreso.")
            cta = s.get(Cuenta, cuenta)
            if cta is None or not cta.movimiento or not cta.activa or cta.codigo[0] not in "234":
                raise ValueError("Cuenta no válida.")
            if cta.codigo.startswith("4"):
                if cta.codigo[:4] in ("4135", "4155", "4175"):
                    raise ValueError("Los honorarios se registran con la factura emitida; use intereses, reintegros o diversos.")
                oi = OtroIngreso(fecha=mov.fecha, banco_id=mov.banco_id, cuenta=cuenta, valor=mov.valor,
                                 descuentos=CERO, concepto=(mov.descripcion or cta.nombre)[:160],
                                 referencia=(mov.referencia or "")[:80] or None, notas="Conciliación bancaria")
                s.add(oi)
                s.flush()
                s.refresh(oi)
                contab.contabilizar_otro_ingreso(s, oi)
                mov.origen_tipo, mov.origen_id, mov.estado, mov.creado_aqui = "otroingreso", oi.id, "conciliado", True
                flash(f"Ingreso registrado en {cta.nombre}. Puede completar el tercero en Ingresos sin factura.", "ok")
            else:
                a = contab.guardar_asiento(s, origen=None, tipo="AJ", fecha=mov.fecha,
                                           descripcion=f"Banco: {mov.descripcion}"[:250], tercero_id=None,
                                           lineas=[(mov.banco.cuenta, mov.valor, 0, None, None), (cuenta, 0, mov.valor, None, None)])
                mov.origen_tipo, mov.origen_id, mov.estado, mov.creado_aqui = "asiento", a.id, "conciliado", True
                flash("Movimiento registrado.", "ok")
        else:
            raise ValueError("Acción no reconocida.")
        s.commit()
    except Exception as e:  # noqa: BLE001
        s.rollback()
        flash(f"No se pudo aplicar: {explicar(e)}", "error")
    return _volver_a_conciliacion(mov.banco_id)


@bp.route("/facturas-proveedor")
def facturas_proveedor():
    """Facturas a crédito abiertas de un proveedor (para el selector de pagos)."""
    s = Session()
    pid = request.args.get("proveedor", type=int)
    from ..formato import pesos
    res = [{"id": g.id, "texto": f"{g.numero or ''} {g.fecha:%d/%m} saldo {pesos(g.saldo)}"}
           for g in s.query(Gasto).options(selectinload(Gasto.pagos), selectinload(Gasto.notas_credito))
           .filter_by(proveedor_id=pid, forma_pago="credito") if g.saldo > 0]
    return {"facturas": res}


# ------------------------------------------------------------------ saldos y otros ingresos

def _cuentas_ingreso(s, actual=None):
    """Cuentas de ingreso activas más la que ya tiene el ingreso que se edita (aunque se haya desactivado)."""
    return (s.query(Cuenta).filter(Cuenta.movimiento.is_(True), Cuenta.codigo.like("4%"),
                                   (Cuenta.activa.is_(True)) | (Cuenta.codigo == (actual or "")),
                                   ~Cuenta.codigo.like("4135%"), ~Cuenta.codigo.like("4155%"),
                                   ~Cuenta.codigo.like("4175%")).order_by(Cuenta.codigo).all())


@bp.route("/")
def inicio():
    """Saldo de cada banco, lo pendiente por conciliar y los últimos ingresos sin factura."""
    s = Session()
    corte = fecha_arg("corte", date.today())
    filas, total = bancos.saldos_bancos(s, corte)
    anio = corte.year
    ingresos = (s.query(OtroIngreso).filter(OtroIngreso.fecha.between(date(anio, 1, 1), corte))
                .order_by(OtroIngreso.fecha.desc(), OtroIngreso.id.desc()).all())
    por_cuenta = {}
    for oi in ingresos:
        por_cuenta[oi.cuenta_rel.nombre] = por_cuenta.get(oi.cuenta_rel.nombre, CERO) + oi.valor
    return render_template("bancos/inicio.html", filas=filas, total=total, corte=corte, ingresos=ingresos[:10],
                           n_ingresos=len(ingresos),
                           total_ingresos=sum((oi.valor for oi in ingresos), CERO), por_cuenta=sorted(por_cuenta.items()),
                           caja=reportes.saldo_cuenta(s, contab.CTA_CAJA, corte))


@bp.route("/movimientos")
def movimientos():
    """Movimientos contables de un banco con saldo acumulado (libro auxiliar de la cuenta)."""
    s = Session()
    banco = _banco(s)
    hoy = date.today()
    desde = fecha_arg("desde", hoy.replace(day=1))
    hasta = fecha_arg("hasta", hoy)
    _, inicial, filas, final = reportes.libro_mayor(s, banco.cuenta, desde, hasta)
    if request.args.get("xlsx"):
        from .. import exportar
        from . import XLSX, descargar
        enc = ["Fecha", "Comprobante", "Descripción", "Tercero", "Entradas", "Salidas", "Saldo"]
        datos = [[m.asiento.fecha, f"{m.asiento.tipo}-{m.asiento.numero}", m.descripcion or m.asiento.descripcion,
                  m.tercero.nombre if m.tercero else "", m.debito, m.credito, saldo] for m, saldo in filas]
        return descargar(exportar.excel({f"{banco.nombre[:25]}": (enc, [[desde, "", "Saldo inicial", "", 0, 0, inicial]]
                                                                   + datos)}),
                         f"banco_{banco.nombre}_{desde}_{hasta}.xlsx", XLSX)
    return render_template("bancos/movimientos.html", banco=banco, desde=desde, hasta=hasta, inicial=inicial,
                           filas=filas, final=final, bancos=_bancos_para_elegir(s, banco.id),
                           entradas=sum((m.debito for m, _ in filas), CERO), salidas=sum((m.credito for m, _ in filas), CERO))


@bp.route("/ingresos")
def otros_ingresos():
    s = Session()
    from . import anio_arg, paginar_lista
    anio = anio_arg()
    q = s.query(OtroIngreso).filter(OtroIngreso.fecha.between(date(anio, 1, 1), date(anio, 12, 31)))
    banco_id = request.args.get("banco", type=int)
    if banco_id:
        q = q.filter(OtroIngreso.banco_id == banco_id)
    todos = q.order_by(OtroIngreso.fecha.desc(), OtroIngreso.id.desc()).all()
    if request.args.get("xlsx"):
        from .. import exportar
        from . import XLSX, descargar
        enc = ["Fecha", "Banco", "Concepto", "Cuenta", "Tercero", "NIT", "Valor bruto", "Descuentos", "Neto al banco",
               "Referencia"]
        datos = [[o.fecha, o.banco.nombre, o.concepto, f"{o.cuenta} {o.cuenta_rel.nombre}",
                  o.tercero.nombre if o.tercero else "", o.tercero.nit if o.tercero else "", o.valor, o.descuentos,
                  o.neto, o.referencia or ""] for o in todos]
        return descargar(exportar.excel({"Otros ingresos": (enc, datos)}), f"otros_ingresos_{anio}.xlsx", XLSX)
    pagina, num, paginas = paginar_lista(todos)
    return render_template("bancos/ingresos.html", ingresos=pagina, pagina=num, paginas=paginas, anio=anio,
                           total=sum((o.valor for o in todos), CERO), total_neto=sum((o.neto for o in todos), CERO),
                           total_descuentos=sum((o.descuentos or CERO for o in todos), CERO),
                           sin_tercero=sum(1 for o in todos if o.tercero_id is None),
                           bancos=s.query(Banco).order_by(Banco.id).all(), banco_id=banco_id)


def _tercero_desde_form(s):
    tid = request.form.get("tercero_id", "")
    if tid == "nuevo":
        nit = request.form.get("nuevo_nit", "").strip()
        nombre = request.form.get("nuevo_nombre", "").strip()
        if not nit or not nombre:
            raise ValueError("Para crear el tercero indique NIT y nombre.")
        t = s.query(Tercero).filter_by(nit=nit).one_or_none()
        if t is None:
            t = Tercero(nit=nit, nombre=nombre, tipo_doc="31")
            s.add(t)
            s.flush()
        return t.id
    return int(tid) if tid.isdecimal() else None


def _llenar_otro_ingreso(s, oi):
    from . import dinero
    oi.fecha = fecha_arg("fecha", date.today())
    oi.banco_id = entero_requerido("banco_id", "Seleccione el banco donde entró el dinero.")
    if s.get(Banco, oi.banco_id) is None:
        raise ValueError("Seleccione el banco donde entró el dinero.")
    oi.cuenta = request.form.get("cuenta", "421005")
    cta = s.get(Cuenta, oi.cuenta)
    if cta is None or not cta.movimiento or not cta.codigo.startswith("4"):
        raise ValueError("La cuenta de ingreso no es válida.")
    if cta.codigo[:4] in ("4135", "4155", "4175"):
        raise ValueError("Los honorarios se registran con factura en Ventas; aquí van intereses, reintegros y otros ingresos.")
    if request.form.get("fecha") and fecha_arg("fecha") is None:
        raise ValueError("La fecha no es válida; use el selector de fecha.")
    oi.concepto = request.form.get("concepto", "").strip() or cta.nombre
    oi.valor = dinero("valor")
    oi.descuentos = dinero("descuentos")
    if oi.valor <= 0:
        raise ValueError("El valor del ingreso debe ser mayor que cero.")
    if oi.descuentos < 0 or oi.descuentos >= oi.valor:
        raise ValueError("Los descuentos del banco deben ser menores que el ingreso.")
    oi.tercero_id = _tercero_desde_form(s)
    oi.referencia = request.form.get("referencia", "").strip() or None
    oi.notas = request.form.get("notas", "").strip() or None


@bp.route("/ingresos/nuevo", methods=["GET", "POST"])
@bp.route("/ingresos/<int:id>", methods=["GET", "POST"])
def otro_ingreso(id=None):
    s = Session()
    oi = s.get(OtroIngreso, id) if id else None
    if id and oi is None:
        abort(404)
    if request.method == "POST":
        try:
            if request.form.get("accion") == "borrar":
                if oi is None:
                    raise ValueError("El ingreso no existe.")
                bancos.liberar(s, "otroingreso", oi.id)
                contab.borrar_asientos(s, f"otroingreso:{oi.id}")
                s.delete(oi)
                s.commit()
                flash("Ingreso eliminado.", "ok")
                return redirect(url_for("bancos.otros_ingresos"))
            nuevo = oi is None
            oi = oi or OtroIngreso()
            anterior = (oi.banco_id, oi.neto, oi.fecha) if not nuevo else None
            _llenar_otro_ingreso(s, oi)
            bancos.exigir_sin_conciliar(s, "otroingreso", oi.id, anterior, (oi.banco_id, oi.neto, oi.fecha),
                                        fecha_antes=anterior[2] if anterior else None)
            s.add(oi)
            s.flush()
            s.refresh(oi)
            contab.contabilizar_otro_ingreso(s, oi)
            soporte = archivos.guardar_upload("otros_ingresos", request.files.get("soporte"))
            if soporte:
                oi.soporte_archivo = soporte
            s.commit()
            from ..formato import pesos
            flash(("Ingreso registrado" if nuevo else "Ingreso actualizado") + f": {oi.concepto}, {pesos(oi.valor)}.", "ok")
            return redirect(url_for("bancos.otros_ingresos", anio=oi.fecha.year))
        except Exception as e:  # noqa: BLE001
            s.rollback()
            flash(f"No se pudo guardar: {explicar(e)}", "error")
            oi = s.get(OtroIngreso, id) if id else None
    return render_template("bancos/ingreso_form.html", oi=oi, form=request.form,
                           bancos=_bancos_para_elegir(s, oi.banco_id if oi else None),
                           cuentas=_cuentas_ingreso(s, oi.cuenta if oi else None),
                           terceros=s.query(Tercero).order_by(Tercero.nombre).all(),
                           hoy=date.today())
