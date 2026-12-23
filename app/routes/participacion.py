"""Cuentas en participación: ingresos certificados por el socio gestor, reconocidos sin factura de venta.

En el contrato de cuentas en participación (arts. 507 a 514 del Código de Comercio) el socio gestor factura al
cliente a su nombre y certifica a cada partícipe la parte de los ingresos que le corresponde. El partícipe reconoce
ese ingreso con la certificación (art. 18 del Estatuto Tributario), sin emitir factura y sin generar IVA (el IVA lo
factura y lo declara el gestor), pero el ingreso sí hace parte de los ingresos brutos del régimen SIMPLE.
"""
import re
from datetime import date

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from sqlalchemy.orm import selectinload

from .. import archivos, bancos, bandeja, certificaciones, contab, exportar, impuestos
from ..contab import d
from ..db import Session
from ..formato import entrada, pesos
from ..models import (CERO, Banco, CertificacionParticipacion, ContratoParticipacion, DocumentoPendiente, MovimientoBanco,
                      PagoImpuesto, PagoParticipacion, Tercero)
from . import a_pesos, anio_arg, avisar_por_resolver, descargar, destino_seguro, dinero, entero_requerido, explicar, fecha_arg

bp = Blueprint("participacion", __name__, url_prefix="/participacion")

CIEN = d("100")
FIRMAS = {"firma_representante": 120, "firma_representante_doc": 40, "firma_contador": 120, "firma_contador_tp": 40}


def _porcentaje(nombre):
    texto = request.form.get(nombre, "").replace("%", "").strip()
    if not texto:
        return None
    try:
        from decimal import Decimal
        p = Decimal(texto.replace(" ", "").replace(",", "."))  # un porcentaje nunca lleva separador de miles
        if not p.is_finite():
            raise ValueError(texto)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"El porcentaje '{texto}' no es un número válido (por ejemplo 30 o 33,33).") from e
    if p <= 0 or p > CIEN:
        raise ValueError("El porcentaje de participación debe ser mayor que 0 y máximo 100.")
    return p.quantize(d("0.0001"))


def _fecha_obligatoria(nombre, mensaje):
    f = fecha_arg(nombre)
    if f is None:
        raise ValueError(mensaje)
    return f


def _fecha_opcional(nombre):
    if request.form.get(nombre) and fecha_arg(nombre) is None:
        raise ValueError("Una de las fechas no es válida; use el selector de fecha.")
    return fecha_arg(nombre)


def _conciliado(s, pago_id):
    return s.query(MovimientoBanco).filter_by(origen_tipo="pagoparticipacion", origen_id=pago_id,
                                              estado="conciliado").first() is not None


def resumen(s, desde, hasta, contrato_id=None):
    """Totales del periodo: reconocido (certificado), cobrado (transferido) y saldo por cobrar a la fecha final.
    Con `contrato_id`, solo los de ese contrato (los mismos que muestra la tabla filtrada)."""
    def certificaciones():
        q = s.query(CertificacionParticipacion).options(selectinload(CertificacionParticipacion.pagos))
        if contrato_id:
            q = q.filter(CertificacionParticipacion.contrato_id == contrato_id)
        return q
    certs = certificaciones().filter(CertificacionParticipacion.fecha.between(desde, hasta)).all()
    reconocido = sum((c.valor for c in certs), CERO)
    q_pagos = s.query(PagoParticipacion).filter(PagoParticipacion.fecha.between(desde, hasta))
    if contrato_id:
        q_pagos = q_pagos.join(CertificacionParticipacion).filter(CertificacionParticipacion.contrato_id == contrato_id)
    cobrado = sum((p.valor for p in q_pagos), CERO)
    por_cobrar = sum((c.valor - sum((p.valor for p in c.pagos if p.fecha <= hasta), CERO)
                      for c in certificaciones().filter(CertificacionParticipacion.fecha <= hasta)), CERO)
    return {"reconocido": reconocido, "cobrado": cobrado, "por_cobrar": por_cobrar}


def pendientes(s):
    """Certificaciones con saldo por cobrar al gestor, de la más antigua a la más reciente."""
    return [c for c in s.query(CertificacionParticipacion)
            .options(selectinload(CertificacionParticipacion.pagos),
                     selectinload(CertificacionParticipacion.contrato).selectinload(ContratoParticipacion.gestor))
            .order_by(CertificacionParticipacion.fecha, CertificacionParticipacion.id) if c.saldo > 0]


# ------------------------------------------------------------------ listado

@bp.route("/")
def lista():
    s = Session()
    anio = anio_arg()
    desde, hasta = date(anio, 1, 1), date(anio, 12, 31)
    contrato_id = request.args.get("contrato", type=int)
    q = (s.query(CertificacionParticipacion)
         .options(selectinload(CertificacionParticipacion.pagos),
                  selectinload(CertificacionParticipacion.contrato).selectinload(ContratoParticipacion.gestor))
         .filter(CertificacionParticipacion.fecha.between(desde, hasta)))
    if contrato_id:
        q = q.filter(CertificacionParticipacion.contrato_id == contrato_id)
    certs = q.order_by(CertificacionParticipacion.fecha.desc(), CertificacionParticipacion.id.desc()).all()
    # Cobrado y por cobrar al 31/12 del año mostrado, con el mismo corte de los indicadores (y del paquete): un pago
    # del gestor en enero no deja «cobrada» una certificación que al cierre del año estaba por cobrar.
    cobrado = {c.id: sum((p.valor for p in c.pagos if p.fecha <= hasta), CERO) for c in certs}
    saldo = {c.id: c.valor - cobrado[c.id] for c in certs}
    if request.args.get("xlsx"):
        from .. import exportar
        from . import XLSX, descargar
        enc = ["Fecha", "Contrato", "Socio gestor", "NIT", "Periodo desde", "Periodo hasta", "Ingresos del contrato",
               "% participación", "Ingreso reconocido", f"Cobrado al 31/12/{anio}", f"Por cobrar al 31/12/{anio}",
               "Referencia", "Fecha de emisión"]
        datos = [[c.fecha, c.contrato.nombre, c.contrato.gestor.nombre, c.contrato.gestor.nit, c.periodo_desde or "",
                  c.periodo_hasta or "", c.ingresos_contrato if c.ingresos_contrato is not None else "",
                  c.porcentaje if c.porcentaje is not None else "", c.valor, cobrado[c.id], saldo[c.id],
                  c.referencia or "", c.fecha_emision or ""]
                 for c in certs]
        return descargar(exportar.excel({"Cuentas en participación": (enc, datos)}),
                         f"cuentas_participacion_{anio}.xlsx", XLSX)
    contratos = (s.query(ContratoParticipacion).options(selectinload(ContratoParticipacion.gestor))
                 .order_by(ContratoParticipacion.activo.desc(), ContratoParticipacion.nombre).all())
    return render_template("participacion/lista.html", anio=anio, certs=certs, contratos=contratos,
                           contrato_id=contrato_id, tot=resumen(s, desde, hasta, contrato_id),
                           cobrado=cobrado, saldo=saldo,
                           # Las que faltan, de cualquier año; las marcadas sin ingresos, solo las del año mostrado
                           sin_certificar=[p for p in certificaciones.sin_certificar(s, date.today())
                                           if not p.sin_ingresos or p.anio == anio],
                           en_otro_bimestre=[(c, *(certificaciones.nombre_bimestre(*b) for b in certificaciones.bimestre_distinto(c)),
                                              any(contab.anio_cerrado(s, f.year) for f in (c.fecha, c.periodo_hasta)),
                                              bool(certificaciones.declarados(s, [c.fecha, c.periodo_hasta])))
                                             for c in certificaciones.en_otro_bimestre(s)],
                           otro_bimestre={c.id: certificaciones.nombre_bimestre(*x[0]) for c in certs
                                          if (x := certificaciones.bimestre_distinto(c))},
                           total_valor=sum((c.valor for c in certs), CERO),
                           total_cobrado=sum(cobrado.values(), CERO), total_saldo=sum(saldo.values(), CERO))


@bp.route("/sin-ingresos", methods=["POST"])
def sin_ingresos():
    """El gestor no tuvo ingresos que certificar en el bimestre: deja de pedirse. Se puede deshacer."""
    s = Session()
    k = s.get(ContratoParticipacion, request.form.get("contrato", type=int) or 0)
    anio, bimestre = request.form.get("anio", type=int) or 0, request.form.get("bimestre", type=int)
    if k is None or bimestre not in range(1, 7) or not 2000 <= anio <= date.today().year:
        abort(404)
    marcar = request.form.get("accion") != "deshacer"
    certificaciones.marcar_sin_ingresos(s, k.id, anio, bimestre, marcar)
    s.commit()
    nombre = certificaciones.nombre_bimestre(anio, bimestre)
    flash(f"{k.nombre}: {nombre} quedó sin ingresos." if marcar else f"{k.nombre}: {nombre} vuelve a estar por certificar.", "ok")
    return redirect(url_for("participacion.lista", anio=request.form.get("volver", type=int) or anio))


# ------------------------------------------------------------------ contratos

def _gestor_desde_form(s):
    tid = request.form.get("gestor_id", "")
    if tid == "nuevo":
        nit = request.form.get("nuevo_nit", "").strip()
        nombre = request.form.get("nuevo_nombre", "").strip()
        if not nit or not nombre:
            raise ValueError("Para crear el socio gestor indique NIT y razón social.")
        t = s.query(Tercero).filter_by(nit=nit).one_or_none()
        if t is None:
            t = Tercero(nit=nit, nombre=nombre, tipo_doc="31", es_cliente=True)
            s.add(t)
            s.flush()
        return t.id
    if not tid.isdecimal() or s.get(Tercero, int(tid)) is None:
        raise ValueError("Seleccione el socio gestor (quien factura al cliente y le certifica su participación).")
    return int(tid)


@bp.route("/contrato/nuevo", methods=["GET", "POST"])
@bp.route("/contrato/<int:id>", methods=["GET", "POST"])
def contrato(id=None):
    s = Session()
    c = s.get(ContratoParticipacion, id) if id else None
    if id and c is None:
        abort(404)
    volver = destino_seguro(request.values.get("volver"), url_for("participacion.lista"))
    if request.method == "POST":
        try:
            if request.form.get("accion") == "borrar":
                if c is None:
                    raise ValueError("El contrato no existe.")
                if c.certificaciones:
                    raise ValueError("El contrato tiene certificaciones registradas; elimínelas primero o márquelo "
                                     "como inactivo.")
                certificaciones.olvidar_contrato(s, c.id)
                s.delete(c)
                s.commit()
                flash("Contrato eliminado.", "ok")
                return redirect(url_for("participacion.lista"))
            nuevo = c is None
            c = c or ContratoParticipacion()
            nombre = request.form.get("nombre", "").strip()
            if not nombre:
                raise ValueError("Escriba un nombre para identificar el contrato.")
            gestor_id = _gestor_desde_form(s)
            if not nuevo and c.certificaciones and gestor_id != c.gestor_id:
                raise ValueError("El contrato ya tiene certificaciones contabilizadas a nombre del socio gestor actual; "
                                 "no se puede cambiar el gestor. Cree un contrato nuevo.")
            c.nombre, c.gestor_id = nombre[:160], gestor_id
            c.porcentaje = _porcentaje("porcentaje")
            c.fecha_inicio = _fecha_opcional("fecha_inicio")
            c.activo = request.form.get("activo") is not None if not nuevo else True
            for campo, largo in FIRMAS.items():
                setattr(c, campo, request.form.get(campo, "").strip()[:largo] or None)
            c.notas = request.form.get("notas", "").strip() or None
            s.add(c)
            s.flush()
            soporte = archivos.guardar_upload("participacion", request.files.get("soporte"))
            if soporte:
                c.soporte_archivo = soporte
            s.commit()
            flash("Contrato registrado." if nuevo else "Contrato actualizado.", "ok")
            return redirect(volver)
        except Exception as e:  # noqa: BLE001
            s.rollback()
            flash(f"No se pudo guardar: {explicar(e)}", "error")
            c = s.get(ContratoParticipacion, id) if id else None
    return render_template("participacion/contrato.html", c=c, form=request.form, volver=volver,
                           terceros=s.query(Tercero).order_by(Tercero.nombre).all())


# ------------------------------------------------------------------ certificación del gestor para periodos pasados

def _guardar_datos(certificados):
    """Los datos del contrato que solo salen en la certificación (ingresos, porcentaje, costos y gastos). No cambian el
    ingreso reconocido ni la contabilidad, así que se pueden completar en bimestres declarados y en años cerrados."""
    cambios = 0
    for c in (f.cert for x in certificados for f in x.filas if f.cert):
        nombre = f"{c.contrato.nombre}, {certificaciones.periodo_de(c)[0]:%d/%m/%Y}"
        for campo in ("ingresos_contrato", "costos_contrato", "gastos_contrato", "porcentaje"):
            clave = f"{'pct' if campo == 'porcentaje' else campo}_{c.id}"
            # Solo lo que se cambió en esa pantalla: si estaba vieja, no pisa lo guardado después en otra
            if clave not in request.form or request.form[clave].strip() == request.form.get(f"antes_{clave}"):
                continue
            try:
                v = _porcentaje(clave) if campo == "porcentaje" else dinero(clave) if request.form[clave].strip() else None
                if v is not None and v < 0:
                    raise ValueError("los valores no pueden ser negativos.")
                if campo == "ingresos_contrato" and v is not None and v < c.valor:
                    raise ValueError(f"los ingresos del contrato no pueden ser menores que su parte ({pesos(c.valor)}).")
            except ValueError as e:
                raise ValueError(f"{nombre}: {e}") from e
            if v != getattr(c, campo):
                setattr(c, campo, v)
                cambios += 1
    return cambios


def _del_periodo(s):
    """(año, bimestre o None, certificados) de lo pedido en la dirección."""
    anio, bimestre = anio_arg(), request.args.get("bimestre", type=int)
    if bimestre not in range(1, 7):
        bimestre = None
    desde, hasta = impuestos.rango_bimestre(anio, bimestre) if bimestre else (date(anio, 1, 1), date(anio, 12, 31))
    return anio, bimestre, certificaciones.certificados(s, desde, hasta, date.today())


def _elegidos(certificados, que):
    """Los que pide `que`: «pdf» (todos los gestores), «pdf-<contrato>» o «periodos-<contrato>» (uno por periodo)."""
    modo, _, contrato_id = que.partition("-")
    res = [x for x in certificados if x.filas and (not contrato_id or str(x.contrato.id) == contrato_id)]
    if modo not in ("pdf", "periodos") or not res:
        raise ValueError("No hay ingresos registrados para certificar en ese periodo.")
    return [y for x in res for y in x.por_periodo] if modo == "periodos" else res


@bp.route("/certificaciones", methods=["GET", "POST"])
def certificados():
    """La certificación del art. 18 de cada gestor, de un año o de un bimestre, con lo que ya está registrado."""
    s = Session()
    anio, bimestre, lista_ = _del_periodo(s)
    aqui = {"anio": anio, "bimestre": bimestre}
    if request.method == "POST":
        accion = request.form.get("accion", "guardar")
        modo, _, cual = accion.partition("-")
        try:
            cambios = _guardar_datos(lista_)
            if modo in ("sin", "con"):  # marcar un bimestre sin ingresos, o deshacerlo
                contrato_id, _, b = cual.partition("-")
                x = next((x for x in lista_ if str(x.contrato.id) == contrato_id), None)
                posibles = [] if x is None else [p.bimestre for p in x.faltan if p.marcable] if modo == "sin" else \
                    [f.bimestre for f in x.filas if f.cert is None]
                if b not in map(str, posibles):
                    raise ValueError("Ese bimestre ya no está pendiente.")
                certificaciones.marcar_sin_ingresos(s, x.contrato.id, anio, int(b), modo == "sin")
            elif modo in ("pdf", "periodos"):
                if any(f.no_cuadra for x in _elegidos(lista_, accion) for f in x.filas):
                    flash("Hay periodos en los que los ingresos del contrato por el porcentaje no dan su parte. Revíselos antes de "
                          "pasar el documento a firma.", "adv")
                aqui["descargar"] = accion
            s.commit()
            if modo == "firmas":
                return redirect(url_for("participacion.contrato", id=int(cual),
                                        volver=url_for("participacion.certificados", **aqui)) + "#firmas")
            if modo == "guardar":
                flash("Datos guardados." if cambios else "No había cambios por guardar.", "ok" if cambios else "info")
            # Se vuelve a la pantalla y la descarga empieza desde allí: así muestra lo guardado y sus avisos
            return redirect(url_for("participacion.certificados", **aqui))
        except Exception as e:  # noqa: BLE001
            s.rollback()
            flash(f"No se pudo: {explicar(e)}", "error")
            lista_ = _del_periodo(s)[2]
    return render_template("participacion/certificados.html", anio=anio, bimestre=bimestre, certificados=lista_, form=request.form,
                           bimestres=[certificaciones.nombre_bimestre(anio, b) for b in range(1, 7)])


@bp.route("/certificaciones/pdf")
def certificados_pdf():
    s = Session()
    anio, bimestre, lista_ = _del_periodo(s)
    que = request.args.get("que", "pdf")
    try:
        elegidos = _elegidos(lista_, que)
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("participacion.certificados", anio=anio, bimestre=bimestre))
    nombre = ["Certificacion"]
    if que == "pdf":
        nombre.append("gestores")
    else:
        k = elegidos[0].contrato
        nombre.append(k.gestor.nombre)
        if s.query(ContratoParticipacion).filter_by(gestor_id=k.gestor_id).count() > 1:
            nombre.append(k.nombre)
    nombre += [str(anio)] + ([f"bimestre_{bimestre}"] if bimestre else []) + (["por_periodo"] if que.startswith("periodos") else [])
    return descargar(exportar.certificaciones_gestor_pdf(exportar._empresa_dict(s), elegidos),
                     "_".join(re.sub(r"\W+", "_", n).strip("_") for n in nombre) + ".pdf", "application/pdf")


# ------------------------------------------------------------------ certificaciones y pagos

def _llenar_certificacion(s, c):
    contrato_id = entero_requerido("contrato_id", "Seleccione el contrato de cuentas en participación.")
    contrato = s.get(ContratoParticipacion, contrato_id)
    if contrato is None:
        raise ValueError("Seleccione el contrato de cuentas en participación.")
    if c.id and c.pagos and contrato_id != c.contrato_id and contrato.gestor_id != c.contrato.gestor_id:
        raise ValueError("La certificación ya tiene pagos del socio gestor; no se puede pasar a un contrato de otro gestor.")
    c.contrato_id = contrato_id
    c.contrato = contrato
    antes = (c.fecha, c.periodo_desde, c.periodo_hasta) if c.id else None
    c.periodo_desde = _fecha_opcional("periodo_desde")
    c.periodo_hasta = _fecha_opcional("periodo_hasta")
    if not (c.periodo_desde and c.periodo_hasta) and (antes is None or antes[1] and antes[2]):
        raise ValueError("Indique el periodo certificado (desde y hasta): el ingreso se reconoce en ese bimestre.")
    if c.periodo_desde and c.periodo_hasta and c.periodo_desde > c.periodo_hasta:
        raise ValueError("El periodo certificado está al revés: la fecha inicial es posterior a la final.")
    c.fecha = _fecha_opcional("fecha") or c.periodo_hasta or _fecha_obligatoria(
        "fecha", "Indique la fecha en que se reconoce el ingreso.")
    c.fecha_emision = _fecha_opcional("fecha_emision")
    base = dinero("ingresos_contrato") if request.form.get("ingresos_contrato", "").strip() else None
    if base is not None and base < 0:
        raise ValueError("Los ingresos del contrato no pueden ser negativos.")
    c.ingresos_contrato = base
    c.costos_contrato, c.gastos_contrato = (
        dinero(campo) if request.form.get(campo, "").strip() else None for campo in ("costos_contrato", "gastos_contrato"))
    if min(c.costos_contrato or CERO, c.gastos_contrato or CERO) < 0:
        raise ValueError("Los costos y los gastos del contrato no pueden ser negativos.")
    c.porcentaje = _porcentaje("porcentaje")
    c.valor = dinero("valor")
    if c.valor <= 0:
        raise ValueError("El ingreso certificado a su favor debe ser mayor que cero.")
    if base is not None and c.valor > base:
        raise ValueError("El ingreso certificado a su favor no puede ser mayor que los ingresos del contrato en el periodo.")
    if c.id and c.valor < c.cobrado:
        raise ValueError("El valor certificado no puede ser menor que lo que el socio gestor ya le pagó "
                         f"({c.cobrado:,.0f}).".replace(",", "."))
    c.retencion = dinero("retencion") if request.form.get("retencion", "").strip() else None
    if c.retencion is not None and not CERO <= c.retencion <= c.valor:
        raise ValueError("La retención trasladada no puede ser negativa ni mayor que el ingreso certificado a su favor.")
    c.referencia = request.form.get("referencia", "").strip()[:80] or None
    c.notas = request.form.get("notas", "").strip() or None
    if (c.fecha, c.periodo_desde, c.periodo_hasta) != antes and c.periodo_desde and c.periodo_hasta:
        _confirmar_bimestre(c)


def _confirmar_bimestre(c):
    """El ingreso va en el bimestre certificado. Un periodo de varios bimestres o una fecha por fuera del periodo solo se
    aceptan con la casilla expresa."""
    if request.form.get("reconocer_en_fecha") or (c.id is None and request.form.get("accion") == "por_bimestre"):
        return
    varios = certificaciones.bimestres(c.periodo_desde, c.periodo_hasta)
    if len(varios) > 1:
        raise ValueError(f"El periodo abarca {len(varios)} bimestres: registre una certificación por bimestre o marque la "
                         "casilla para reconocer todo el ingreso en el bimestre de la fecha.")
    if not c.periodo_desde <= c.fecha <= c.periodo_hasta:
        raise ValueError(f"La fecha en que se reconoce el ingreso ({c.fecha:%d/%m/%Y}) está por fuera del periodo certificado. "
                         "Use el último día del periodo o marque la casilla para reconocerlo en esa fecha.")


def _partes(c):
    """Una certificación por cada bimestre del periodo de `c`, con el valor escrito para cada uno."""
    tramos = certificaciones.bimestres(c.periodo_desde, c.periodo_hasta)
    valores = [a_pesos(v or "0") for v in request.form.getlist("parte_valor")]
    if len(valores) != len(tramos) or min(valores) < 0:
        raise ValueError("Cambió el periodo: revise el valor de cada bimestre y vuelva a registrar.")
    if sum(valores) != c.valor:
        raise ValueError("Los valores de los bimestres no suman el ingreso certificado a su favor.")

    def proporcion(total, valor):
        return None if total is None else contab.redondear(total * valor / c.valor)
    contrato, c.contrato = c.contrato, None  # `c` solo sirvió de molde: no se guarda
    return [CertificacionParticipacion(
        contrato_id=contrato.id, contrato=contrato, fecha=hasta, fecha_emision=c.fecha_emision, periodo_desde=desde,
        periodo_hasta=hasta, ingresos_contrato=proporcion(c.ingresos_contrato, v),
        costos_contrato=proporcion(c.costos_contrato, v), gastos_contrato=proporcion(c.gastos_contrato, v),
        porcentaje=c.porcentaje, valor=v,
        retencion=proporcion(c.retencion, v), referencia=c.referencia, notas=c.notas)
        for (desde, hasta), v in zip(tramos, valores) if v]


def _partes_propuestas():
    """Para el formulario que no se pudo guardar: el valor de cada bimestre, si el periodo abarca varios."""
    desde, hasta = fecha_arg("periodo_desde"), fecha_arg("periodo_hasta")
    try:
        partes = certificaciones.repartir(desde, hasta, dinero("valor")) if desde and hasta and desde <= hasta else []
    except ValueError:
        return []
    escritos = request.form.getlist("parte_valor")
    if len(escritos) != len(partes):
        escritos = [entrada(v) for _, _, v in partes]
    return [(certificaciones.nombre_bimestre(*certificaciones.bimestre_de(d_)), v) for (d_, _, _), v in zip(partes, escritos)] \
        if len(partes) > 1 else []


@bp.route("/certificacion/<int:id>/pasar", methods=["POST"])
def pasar(id):
    """Pasa al bimestre certificado una certificación que se reconoció en otro."""
    s = Session()
    c = s.get(CertificacionParticipacion, id)
    if c is None:
        abort(404)
    try:
        avisos = certificaciones.pasar_al_certificado(s, c, bool(request.form.get("mover_bloqueo")))
        s.commit()
        nombre = certificaciones.nombre_bimestre(*certificaciones.bimestre_de(c.fecha))
        flash(f"El ingreso ya estaba en {nombre}: no se cambió nada." if avisos is None else f"El ingreso pasó a {nombre}.",
              "info" if avisos is None else "ok")
        for a in avisos or []:
            flash(a, "info")
    except Exception as e:  # noqa: BLE001
        s.rollback()
        flash(f"No se pasó: {explicar(e)}", "error")
    return redirect(url_for("participacion.lista", anio=request.form.get("volver", type=int) or c.fecha.year))


@bp.route("/certificacion/<int:id>/soporte")
def soporte(id):
    """Borrador en PDF de la certificación, para que el socio gestor lo revise y lo firme."""
    s = Session()
    c = s.get(CertificacionParticipacion, id)
    if c is None:
        abort(404)
    pdf = exportar.certificaciones_gestor_pdf(exportar._empresa_dict(s), [certificaciones.certificado_de(c)])
    return descargar(pdf, f"Certificacion_gestor_{certificaciones.periodo_de(c)[1]:%Y-%m}.pdf", "application/pdf")


def _elegido():
    """(nombre, contenido) del archivo elegido en el formulario, o None."""
    f = request.files.get("soporte")
    if not f or not f.filename:
        return None
    f.stream.seek(0)
    contenido = f.read()
    f.stream.seek(0)
    return (f.filename, contenido) if contenido else None


def _conservar(s, c, adjunta):
    """El formulario vuelve con un error y el navegador olvida el archivo elegido: queda en la bandeja y el formulario lo
    trae puesto. Devuelve (documento, ¿hay que elegirlo otra vez?)."""
    elegido = _elegido()
    if adjunta is not None:
        adjunta = s.get(DocumentoPendiente, adjunta.id)
    if elegido is None:
        return adjunta, False
    if c is not None and c.soporte_archivo:  # ya tiene uno: reemplazarlo es decisión de quien vuelve a elegirlo
        return None, True
    try:
        nuevo = bandeja.guardar(s, "certificacion", elegido[0], elegido[1], "por_confirmar",
                                "Escriba los valores certificados para reconocer el ingreso.")
        nuevo.estado = "pendiente"
        s.commit()
        return nuevo, False
    except Exception:  # noqa: BLE001 — por ejemplo, un tipo de archivo que no se admite
        s.rollback()
        return None, True


@bp.route("/certificacion/nueva", methods=["GET", "POST"])
@bp.route("/certificacion/<int:id>", methods=["GET", "POST"])
def certificacion(id=None):
    s = Session()
    c = s.get(CertificacionParticipacion, id) if id else None
    if id and c is None:
        abort(404)
    # Certificación recibida en Adjuntar: el formulario abre con su archivo ya adjunto
    # (también el de un ingreso ya reconocido con el 2593, que espera ese documento)
    adjunta = s.get(DocumentoPendiente, request.values.get("doc", type=int) or 0) if c is None or not c.soporte_archivo else None
    # Una escaneada no se reconoce («otro»): el usuario dice en Adjuntar que es una certificación
    if adjunta is not None and (adjunta.tipo not in ("certificacion", "otro") or not adjunta.archivo or adjunta.estado != "pendiente"):
        adjunta = None
    partes, elegir_de_nuevo = [], False
    if request.method == "POST":
        accion = request.form.get("accion", "guardar")
        try:
            if accion == "borrar":
                if c is None:
                    raise ValueError("La certificación no existe.")
                if c.pagos:
                    raise ValueError("La certificación tiene pagos registrados; elimínelos primero.")
                with certificaciones.cambio_de_bimestre(s, [c.fecha], bool(request.form.get("mover_bloqueo"))):
                    contab.borrar_asientos(s, f"participacion:{c.id}")
                    s.delete(c)
                s.commit()
                flash("Certificación eliminada con su asiento contable.", "ok")
                return redirect(url_for("participacion.lista"))
            if accion == "pago":
                if c is None:
                    raise ValueError("Guarde primero la certificación.")
                banco_id = entero_requerido("banco_id", "Seleccione el banco donde entró la transferencia.")
                if s.get(Banco, banco_id) is None:
                    raise ValueError("Seleccione el banco donde entró la transferencia.")
                valor = dinero("pago_valor")
                if valor <= 0:
                    raise ValueError("El valor del pago debe ser mayor que cero.")
                if valor > c.saldo:
                    raise ValueError(f"El pago supera el saldo por cobrar de la certificación ({pesos(c.saldo)}).")
                p = PagoParticipacion(fecha=_fecha_obligatoria("pago_fecha", "Indique la fecha del pago."),
                                      banco_id=banco_id, valor=valor,
                                      referencia=request.form.get("pago_referencia", "").strip()[:80] or None)
                c.pagos.append(p)
                s.flush()
                s.refresh(p)
                contab.contabilizar_pago_participacion(s, p)
                s.commit()
                flash(f"Pago registrado: {pesos(valor)}. Saldo por cobrar {pesos(c.saldo)}.", "ok")
                return redirect(url_for("participacion.certificacion", id=c.id))
            if accion == "borrar_pago":
                p = s.get(PagoParticipacion, request.form.get("pago_id", type=int) or 0)
                if p is None or c is None or p.certificacion_id != c.id:
                    raise ValueError("El pago no existe.")
                bancos.liberar(s, "pagoparticipacion", p.id)
                contab.borrar_asientos(s, f"pagoparticipacion:{p.id}")
                c.pagos.remove(p)
                s.delete(p)
                s.commit()
                flash("Pago eliminado; si estaba conciliado, la línea del extracto volvió a pendiente.", "ok")
                return redirect(url_for("participacion.certificacion", id=c.id))
            nuevo = c is None
            c = c or CertificacionParticipacion()
            gestor_antes = c.contrato.gestor_id if not nuevo else None
            contable_antes = (c.fecha, c.valor, gestor_antes)
            # Las fechas se leen antes de cambiar nada: con ellas se compara el anticipo de cada bimestre
            fechas = [c.fecha, fecha_arg("fecha") or fecha_arg("periodo_hasta")]
            por_bimestre = nuevo and accion == "por_bimestre"
            if por_bimestre and (desde := fecha_arg("periodo_desde")) and (hasta := fecha_arg("periodo_hasta")):
                fechas = [h for _, h in certificaciones.bimestres(desde, hasta)]
            with certificaciones.cambio_de_bimestre(s, fechas, bool(request.form.get("mover_bloqueo"))) as cambio:
                _llenar_certificacion(s, c)
                cambio.contable = nuevo or contable_antes != (c.fecha, c.valor, c.contrato.gestor_id)
                registradas = _partes(c) if por_bimestre else [c]
                s.add_all(registradas)
                s.flush()
                for x in registradas:
                    s.refresh(x)
                    contab.contabilizar_certificacion_participacion(s, x)
                if gestor_antes is not None and gestor_antes != c.contrato.gestor_id:
                    for p in c.pagos:  # los pagos se contabilizan a nombre del gestor del contrato
                        contab.contabilizar_pago_participacion(s, p)
            elegido = _elegido()
            soporte = archivos.guardar_upload("participacion", request.files.get("soporte"))
            de_bandeja = adjunta is not None or bool(elegido) and \
                bandeja.resolver(s, "certificacion", huella=bandeja.huella_de(elegido[1])) is not None
            if not soporte and adjunta is not None:
                soporte, adjunta.estado = adjunta.archivo, "resuelto"
            for x in registradas if soporte else ():
                x.soporte_archivo = soporte
            s.commit()
            for x in registradas:
                nombre = certificaciones.nombre_bimestre(*certificaciones.bimestre_de(x.fecha))
                flash(("Ingreso reconocido" if nuevo else "Certificación actualizada")
                      + f": {pesos(x.valor)} de {x.contrato.nombre} en {nombre}, sin IVA.", "ok")
            for a in cambio.avisos:
                flash(a, "info")
            avisar_por_resolver(s, de_bandeja)
            if len(registradas) > 1:
                return redirect(url_for("participacion.lista", anio=registradas[-1].fecha.year))
            return redirect(url_for("participacion.certificacion", id=registradas[0].id) if nuevo
                            else url_for("participacion.lista", anio=c.fecha.year))
        except Exception as e:  # noqa: BLE001
            s.rollback()
            flash(f"No se pudo guardar: {explicar(e)}", "error")
            c = s.get(CertificacionParticipacion, id) if id else None
            if c is None:
                partes = _partes_propuestas()
            if accion in ("guardar", "por_bimestre"):
                adjunta, elegir_de_nuevo = _conservar(s, c, adjunta)
    contratos = (s.query(ContratoParticipacion).options(selectinload(ContratoParticipacion.gestor))
                 .filter((ContratoParticipacion.activo.is_(True))
                         # También el inactivo que se pide desde sus certificaciones: si no, quedaría elegido otro
                         | (ContratoParticipacion.id == (c.contrato_id if c else request.args.get("contrato", 0, type=int))))
                 .order_by(ContratoParticipacion.nombre).all())
    if not contratos and c is None:
        flash("Primero registre el contrato de cuentas en participación con el socio gestor.", "info")
        return redirect(url_for("participacion.contrato"))
    propuestos = {} if c else {k.id: certificaciones.periodo_siguiente(s, k, date.today()) for k in contratos}
    sugerido, pedido = request.args.get("contrato", type=int), re.fullmatch(r"(20\d\d)-([1-6])", request.args.get("periodo", ""))
    if pedido and sugerido in propuestos:
        propuestos[sugerido] = impuestos.rango_bimestre(int(pedido[1]), int(pedido[2]))
    conciliados = {p.id for p in c.pagos if _conciliado(s, p.id)} if c else set()
    tope = contab.periodo_bloqueado_hasta(s)
    # Para avisar en el formulario mientras se escriben las fechas: bimestres con el 2593 pagado y con el ingreso ya reconocido
    pagados = [f"{a}-{b}" for a, b in s.query(PagoImpuesto.anio, PagoImpuesto.bimestre).filter_by(formulario="2593").distinct()]
    reconocidas = {"%d-%d" % certificaciones.bimestre_de(x.fecha): {"id": x.id, "valor": pesos(x.valor)}
                   for x in s.query(CertificacionParticipacion).filter(CertificacionParticipacion.referencia.like("Formulario 2593 %"),
                                                                       CertificacionParticipacion.id != (c.id if c else 0))}
    # Las demás ya registradas, para no reconocer dos veces el mismo periodo
    otras = [{"id": x.id, "contrato": x.contrato_id, "desde": (x.periodo_desde or impuestos.rango_bimestre(
                  *certificaciones.bimestre_de(x.fecha))[0]).isoformat(), "hasta": (x.periodo_hasta or x.fecha).isoformat(),
              "nombre": certificaciones.nombre_bimestre(*certificaciones.bimestre_de(x.periodo_hasta or x.fecha)), "valor": pesos(x.valor),
              "soporte": bool(x.soporte_archivo)}
             for x in s.query(CertificacionParticipacion).order_by(CertificacionParticipacion.fecha.desc())] if c is None else []
    return render_template("participacion/certificacion.html", c=c, form=request.form, contratos=contratos,
                           elegir_de_nuevo=elegir_de_nuevo,
                           bancos=s.query(Banco).filter((Banco.activo.is_(True))).order_by(Banco.id).all(),
                           contrato_sugerido=sugerido, conciliados=conciliados,
                           propuestos=propuestos, avisos=certificaciones.avisos(s, c) if c else [],
                           adjunta=adjunta, partes=partes, caja=contab.config(s, "simple_base", "causacion") == "caja",
                           bimestre=certificaciones.nombre_bimestre(*certificaciones.bimestre_de(c.fecha)) if c else "",
                           declarados={"tope": tope.isoformat() if tope else "", "pagados": pagados, "reconocidas": reconocidas,
                                       "otras": otras},
                           hoy=date.today())
