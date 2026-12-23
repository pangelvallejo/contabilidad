"""IVA, SIMPLE (2593, F260), IVA anual (F300), calendario y exógena."""
from datetime import date

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from .. import (archivos, bancos, bandeja, calendario as plazos, contab, exogena, exportar, impuestos, municipios, parametros,
                prestaciones)
from ..config import BIMESTRES
from ..db import Session
from ..formato import plural
from ..models import CERO, Asiento, Banco, CertificacionParticipacion, PagoImpuesto, Tercero, Vencimiento
from . import XLSX, anio_arg, avisar_por_resolver, check, descargar, destino_seguro, dinero, entero_requerido, explicar, fecha_arg

bp = Blueprint("impuestos", __name__, url_prefix="/impuestos")


def _vencimientos_2593(s, anio):
    """Vencimiento del recibo 2593 de cada bimestre según el calendario tributario (None si no está)."""
    fechas = plazos.fechas_2593(s)
    return {b: fechas[anio, b][0].fecha if (anio, b) in fechas else None for b in BIMESTRES}


@bp.route("/iva")
def iva():
    s = Session()
    anio = anio_arg()
    filas = [(b, impuestos.nombre_bimestre(b), impuestos.resumen_iva_bimestre(s, anio, b)) for b in BIMESTRES]
    anual = impuestos.declaracion_iva(s, anio)
    # Fecha del último pago con IVA de cada bimestre, para el estado de la fila
    ultimo_pago = {}
    for p in s.query(PagoImpuesto).filter(PagoImpuesto.formulario == "2593", PagoImpuesto.anio == anio,
                                          PagoImpuesto.valor_iva > 0):
        ultimo_pago[p.bimestre] = max(p.fecha, ultimo_pago.get(p.bimestre, p.fecha))
    return render_template("impuestos/iva.html", filas=filas, anio=anio, anual=anual,
                           vencimientos=_vencimientos_2593(s, anio), ultimo_pago=ultimo_pago)


@bp.route("/iva/<int:anio>/<int:bim>")
def iva_detalle(anio, bim):
    if bim not in BIMESTRES or not 2000 <= anio <= 2100:
        abort(404)
    s = Session()
    r = impuestos.resumen_iva_bimestre(s, anio, bim)
    if request.args.get("xlsx"):
        hojas = {
            "IVA generado": (["Tipo", "Número", "Fecha", "Cliente", "NIT", "Base", "IVA"],
                             [[v.tipo, v.numero, v.fecha, v.cliente.nombre, v.cliente.nit, v.signo * v.ingreso,
                               v.signo * v.iva] for v in r.ventas]),
            "IVA descontable": (["Fecha", "Número", "Proveedor", "NIT", "Categoría", "Base", "IVA", "Descontable"],
                                [[g.fecha, g.numero or "", g.proveedor.nombre if g.proveedor else "",
                                  g.proveedor.nit if g.proveedor else "", g.categoria.nombre, g.signo * g.subtotal,
                                  g.signo * g.iva, g.signo * g.iva_desc_valor] for g in r.gastos]),
            "ReteIVA": (["Factura", "Fecha retención", "Cliente", "NIT", "Valor", "Certificado"],
                        [[v.numero, v.reteiva_fecha or v.fecha, v.cliente.nombre, v.cliente.nit, v.reteiva_valor,
                          "Sí" if v.cert_recibido else "No"] if v.tipo != "NC" else
                         [v.numero, v.fecha_reversion, v.cliente.nombre, v.cliente.nit, -v.reteiva_reversada,
                          "Reversión por nota crédito"] for v in r.retenciones]),
        }
        return descargar(exportar.excel(hojas), f"iva_{anio}_bimestre{bim}.xlsx", XLSX)
    return render_template("impuestos/iva_detalle.html", r=r, anio=anio, bim=bim,
                           nombre=impuestos.nombre_bimestre(bim))


def _asientos_de_pagos(s, pagos):
    """{id del pago: id de su asiento}, para enlazarlo desde la lista de pagos registrados."""
    asientos = {}
    if pagos:
        for a_id, origen in (s.query(Asiento.id, Asiento.origen)
                             .filter(Asiento.origen.in_([f"impuesto:{p.id}" for p in pagos])).order_by(Asiento.id)):
            asientos.setdefault(int(origen.split(":")[1]), a_id)
    return asientos


def _pagos_declaracion(s, formulario, anio):
    """Pagos del F260 o del F300 de un año, por fecha."""
    return (s.query(PagoImpuesto).filter_by(formulario=formulario, anio=anio)
            .order_by(PagoImpuesto.fecha, PagoImpuesto.id).all())


def _por_pagar(dec, pagos):
    """Valor sugerido para el pago: el saldo del formulario (en miles, como se presenta) menos lo ya pagado."""
    return max(dec.formulario["saldo"] - sum((p.total for p in pagos), contab.CERO), contab.CERO)


@bp.route("/simple")
def simple():
    s = Session()
    anio = anio_arg()
    recibos = [impuestos.recibo_2593(s, anio, b) for b in BIMESTRES]
    pagos = sorted((p for r in recibos for p in r.pagos), key=lambda p: (p.bimestre, p.fecha, p.id))
    retenciones = {}  # {bimestre: retención en la fuente que trasladaron los gestores}
    for f, valor in (s.query(CertificacionParticipacion.fecha, CertificacionParticipacion.retencion)
                     .filter(CertificacionParticipacion.fecha.between(date(anio, 1, 1), date(anio, 12, 31)),
                             CertificacionParticipacion.retencion > 0)):
        b = impuestos.bimestre_de(f)
        retenciones[b] = retenciones.get(b, CERO) + valor
    return render_template("impuestos/simple.html", retenciones=sorted(retenciones.items()), recibos=recibos, anio=anio, nombres=impuestos.nombre_bimestre,
                           pagos=pagos, asientos=_asientos_de_pagos(s, pagos),
                           bancos=s.query(Banco).filter_by(activo=True).all(),
                           tabla=parametros.simple_tabla_bimestral(anio), uvt=impuestos.uvt(anio, s),
                           uvt_de=parametros.uvt_provisional(s, anio),
                           base=contab.config(s, "simple_base", "causacion"))


@bp.route("/pago", methods=["POST"])
def registrar_pago():
    s = Session()
    try:
        p = PagoImpuesto(formulario=request.form.get("formulario", "2593"),
                         anio=entero_requerido("anio", "Indique el año del pago."),
                         bimestre=request.form.get("bimestre", type=int), fecha=fecha_arg("fecha", date.today()),
                         valor_simple=dinero("valor_simple"), valor_iva=dinero("valor_iva"),
                         banco_id=entero_requerido("banco_id", "Seleccione el banco con el que pagó."),
                         numero_formulario=request.form.get("numero_formulario") or None)
        if p.total <= 0 or p.valor_simple < 0 or p.valor_iva < 0:
            raise ValueError("Los valores pagados deben ser positivos.")
        if p.formulario not in ("2593", "260", "300") or (p.formulario == "2593" and p.bimestre not in BIMESTRES):
            raise ValueError("Formulario o bimestre no válido.")
        if p.formulario == "2593":
            # Los aportes a pensión descontados en el recibo (art. 903 par. 4 E.T.) reducen el impuesto del F260;
            # el ICA consolidado y los ingresos declarados son informativos (el ICA ya va en el anticipo pagado).
            for campo in ("aportes_pension", "componente_ica", "ingresos_declarados"):
                if request.form.get(campo, "").strip():
                    valor = dinero(campo)
                    if valor < 0:
                        raise ValueError("Los aportes a pensión, el ICA y los ingresos declarados no pueden ser negativos.")
                    setattr(p, campo, valor)
        p.archivo = archivos.guardar_upload("impuestos", request.files.get("archivo"))
        s.add(p)
        s.flush()
        s.refresh(p)
        contab.contabilizar_pago_impuesto(s, p)
        if p.formulario == "2593" and p.fecha.year > p.anio:
            # Un 2593 de enero con fecha anterior a otro ya registrado: todos se reparten de nuevo en orden de fecha
            contab.recontabilizar_2593_despues_del_anio(s, p.anio)
        if p.formulario == "2593":
            plazos.cumplir_2593(s, p.anio, p.bimestre)
            # Al pagar el recibo, el bimestre queda declarado: se bloquea para evitar cambios accidentales.
            fin = impuestos.rango_bimestre(p.anio, p.bimestre)[1] if p.bimestre else None
            tope = contab.periodo_bloqueado_hasta(s)
            if fin and (tope is None or fin > tope):
                contab.set_config(s, "periodo_bloqueado_hasta", fin.isoformat())
                flash(f"Contabilidad bloqueada hasta el {fin:%d/%m/%Y}. Se puede cambiar en Configuración.", "info")
        s.commit()
        flash("Pago registrado y contabilizado.", "ok")
    except Exception as e:  # noqa: BLE001
        s.rollback()
        flash(f"No se pudo registrar el pago: {explicar(e)}", "error")
    return redirect(destino_seguro(request.form.get("volver"), url_for("impuestos.simple")))


@bp.route("/pago/<int:id>/eliminar", methods=["POST"])
def eliminar_pago(id):
    s = Session()
    p = s.get(PagoImpuesto, id) or abort(404)
    try:
        llevaba_reteiva = p.formulario == "2593" and bool(p.bimestre) and contab.pago_lleva_reteiva(s, p)
        bancos.liberar(s, "impuesto", p.id)
        contab.borrar_asientos(s, f"impuesto:{p.id}")
        anio, bimestre, formulario, despues = p.anio, p.bimestre, p.formulario, p.fecha.year > p.anio
        s.delete(p)
        s.flush()
        if formulario == "2593" and bimestre:
            if llevaba_reteiva:
                contab.recontabilizar_pagos_bimestre(s, anio, bimestre)  # el siguiente pago asume la reteIVA
            if despues:
                # Los demás 2593 del año pagados en enero se reparten de nuevo entre el pasivo y el saldo a favor
                contab.recontabilizar_2593_despues_del_anio(s, anio)
            if not s.query(PagoImpuesto).filter_by(formulario="2593", anio=anio, bimestre=bimestre).first():
                plazos.cumplir_2593(s, anio, bimestre, False)  # vuelve a aparecer como pendiente en el calendario
                tope = contab.periodo_bloqueado_hasta(s)
                if tope and tope == impuestos.rango_bimestre(anio, bimestre)[1]:
                    flash(f"La contabilidad sigue bloqueada hasta el {tope:%d/%m/%Y}; si el bimestre no está declarado, "
                          "cambie la fecha de bloqueo en Configuración.", "info")
        s.commit()
        flash("Pago eliminado.", "ok")
    except Exception as e:  # noqa: BLE001
        s.rollback()
        flash(f"No se pudo eliminar: {explicar(e)}", "error")
    return redirect(destino_seguro(request.form.get("volver"), url_for("impuestos.simple")))


@bp.route("/f260", methods=["GET", "POST"])
def f260():
    s = Session()
    anio = anio_arg()
    if request.method == "POST":
        try:
            impuestos.causar_simple_anual(s, anio)
            s.commit()
            flash(f"Impuesto SIMPLE {anio} causado en la contabilidad (asiento al 31 de diciembre).", "ok")
        except Exception as e:  # noqa: BLE001
            s.rollback()
            flash(f"No se pudo causar: {explicar(e)}", "error")
        return redirect(url_for("impuestos.f260", anio=anio))
    dec = impuestos.declaracion_simple(s, anio)
    pagos = _pagos_declaracion(s, "260", anio)
    # Año cerrado: se muestran las cifras guardadas al causar. Si no las hay (causado con una versión anterior) o el
    # año sigue abierto, se avisa cuando el recálculo no coincide con el impuesto que quedó en la contabilidad.
    congelado = impuestos.f260_causado(s, anio) is not None
    impuesto_causado = impuestos.impuesto_causado(s, anio)
    causado = None if congelado else impuesto_causado
    return render_template("impuestos/f260.html", dec=dec, anio=anio, tabla=parametros.simple_tabla_anual(anio),
                           uvt_de=None if congelado else parametros.uvt_provisional(s, anio),
                           congelado=congelado, causado=causado, cerrado=impuestos._anio_cerrado(s, anio),
                           impuesto_causado=impuesto_causado,
                           uvt=impuestos.uvt(anio, s), pagos=pagos, asientos=_asientos_de_pagos(s, pagos),
                           por_pagar=_por_pagar(dec, pagos), bancos=s.query(Banco).filter_by(activo=True).all())


@bp.route("/f300")
def f300():
    s = Session()
    anio = anio_arg()
    dec = impuestos.declaracion_iva(s, anio)
    pagos = _pagos_declaracion(s, "300", anio)
    bimestres = [(b, impuestos.nombre_bimestre(b), impuestos.resumen_iva_bimestre(s, anio, b)) for b in BIMESTRES]
    return render_template("impuestos/f300.html", dec=dec, anio=anio, pagos=pagos, bimestres=bimestres,
                           asientos=_asientos_de_pagos(s, pagos), por_pagar=_por_pagar(dec, pagos),
                           saldo_exacto=dec.resumen.neto - dec.pagos_bimestrales - dec.saldo_favor_anterior,
                           bancos=s.query(Banco).filter_by(activo=True).all())


@bp.route("/calendario", methods=["GET", "POST"])
def calendario():
    s = Session()
    if request.method == "POST":
        if request.form.get("accion") == "agregar":
            if not request.form.get("obligacion", "").strip() or fecha_arg("fecha") is None:
                flash("Indique la obligación y una fecha válida.", "error")
                return redirect(url_for("impuestos.calendario"))
            s.add(Vencimiento(obligacion=request.form["obligacion"].strip(), periodo=request.form.get("periodo"),
                              fecha=fecha_arg("fecha"), notas=request.form.get("notas") or None, estado="usuario"))
        elif request.form.get("accion") == "dia_civico":
            contab.set_config(s, "dia_civico_dian", "si" if check("dia_civico") else "no")
            s.flush()
            plazos.recalcular(s)
        else:
            eliminar, confirmar = request.form.get("eliminar", type=int), request.form.get("confirmar", type=int)
            for v in s.query(Vencimiento).all():
                if v.id == eliminar:
                    s.delete(v)
                elif f"fecha_{v.id}" in request.form:  # al eliminar una fila se guardan también las demás editadas
                    fecha = fecha_arg(f"fecha_{v.id}", v.fecha)
                    if fecha != v.fecha:
                        v.fecha = fecha
                        plazos.fijar_estado(v, "usuario")
                    v.cumplido = check(f"cumplido_{v.id}")
                    if v.id == confirmar:
                        plazos.fijar_estado(v, "oficial")
        s.commit()
        flash("Calendario actualizado.", "ok")
        return redirect(url_for("impuestos.calendario"))
    vencimientos = plazos.aplicables(s, s.query(Vencimiento).order_by(Vencimiento.fecha).all())
    nit, hoy = contab.config(s, "empresa_nit", ""), date.today()
    return render_template("impuestos/calendario.html", nit=nit, pagadas=prestaciones.fechas_pagadas(s, vencimientos, hoy),
                           impuestos=[v for v in vencimientos if plazos.grupo(v) == "impuestos"],
                           otros=[v for v in vencimientos if plazos.grupo(v) != "impuestos"],
                           dia_civico=contab.config(s, "dia_civico_dian", "si") == "si",
                           pila=[plazos.fecha_pila(nit, hoy.year + (hoy.month + i > 12), (hoy.month + i - 1) % 12 + 1)
                                 for i in range(12)] if nit and plazos.hay_empleados(s, hoy) else [],
                           pagos_2593=_pagos_2593_calendario(s, vencimientos))


def _pagos_2593_calendario(s, vencimientos):
    """{id del vencimiento: (total, pagado)} de los recibos 2593 del calendario, con la misma liquidación de la
    pantalla Recibos 2593: así la casilla «cumplido» no muestra como pagado un recibo con un pago parcial."""
    salida, cache = {}, {}
    for v in vencimientos:
        clave = plazos.recibo_de(v)
        if clave is None:
            continue
        if clave not in cache:
            r = impuestos.recibo_2593(s, *clave)
            cache[clave] = (r.total, r.pagado)
        salida[v.id] = cache[clave]
    return salida


@bp.route("/exogena", methods=["GET", "POST"])
def exogena_vista():
    s = Session()
    anio = anio_arg()
    if request.method == "POST":  # costos del contrato que el gestor le informó a la firma
        try:
            for gestor, antes in exogena.costos_participe(s, anio):
                texto = request.form.get(f"costos_{gestor.id}", "").strip()
                valor = dinero(f"costos_{gestor.id}") if texto else None
                if valor is not None and valor < 0:
                    raise ValueError("los costos no pueden ser negativos.")
                if valor != antes:
                    contab.set_config(s, exogena.clave_costos(anio, gestor.id), "" if valor is None else str(valor))
            s.commit()
            flash("Costos del contrato guardados. No cambian la contabilidad.", "ok")
        except Exception as e:  # noqa: BLE001
            s.rollback()
            flash(f"No se guardó nada: {explicar(e)}", "error")
        return redirect(url_for("impuestos.exogena_vista", anio=anio) + "#costos")
    hojas, incompletos = exogena.generar(s, anio)
    if request.args.get("xlsx"):
        if exogena.HOJA_2276 in hojas:
            hojas[exogena.HOJA_2276] += ([exogena.TITULO_2276, exogena.NOTA_2276],)
        return descargar(exportar.excel(hojas), f"exogena_{anio}.xlsx", XLSX)
    tope, resultado = exogena.obligacion(s, anio)
    return render_template("impuestos/exogena.html", hojas=hojas, incompletos=incompletos, anio=anio, tope=tope,
                           resultado=resultado, costos=exogena.costos_participe(s, anio),
                           titulos={exogena.HOJA_2276: (exogena.TITULO_2276, exogena.NOTA_2276)},
                           por_completar=sum(1 for t, _ in incompletos if t.id))


@bp.route("/exogena/terceros", methods=["GET", "POST"])
def exogena_terceros():
    """Todos los terceros con datos por completar en una tabla y un solo Guardar. Solo se escriben los que cambiaron."""
    s = Session()
    anio = anio_arg()
    if request.method == "POST":
        cambiados, errores = 0, []
        for t in s.query(Tercero).order_by(Tercero.nombre):
            if f"direccion_{t.id}" not in request.form:
                continue
            nuevos = {"direccion": request.form[f"direccion_{t.id}"].strip()[:200] or None}
            if request.form.get(f"tipo_{t.id}") in exogena.TIPOS_DOCUMENTO:
                nuevos["tipo_doc"] = request.form[f"tipo_{t.id}"]
            texto = request.form.get(f"municipio_{t.id}")
            if texto is not None and texto.strip() != municipios.rotulo(t.cod_municipio):
                try:
                    nuevos["cod_municipio"] = municipios.leer(texto) or None
                except ValueError as e:
                    errores.append(f"{t.nombre}: {e}")
            cambios = {k: v for k, v in nuevos.items() if v != (getattr(t, k) or None)}
            for campo, valor in cambios.items():
                setattr(t, campo, valor)
            cambiados += bool(cambios)
        if errores:
            s.rollback()
            flash("No se guardó nada. " + ". ".join(errores) + ".", "error")
        else:
            s.commit()
            flash(f"{plural(cambiados, 'tercero actualizado', 'terceros actualizados')}." if cambiados else "No había cambios.",
                  "ok" if cambiados else "info")
            return redirect(url_for("impuestos.exogena_terceros", anio=anio))
    del_anio = {t.id for t, _ in exogena.generar(s, anio)[1] if t.id}
    con_faltantes = [(t, falta) for t in s.query(Tercero).order_by(Tercero.nombre) if (falta := exogena.faltantes(t))]
    grupos = [("Con movimientos en " + str(anio), [x for x in con_faltantes if x[0].id in del_anio]),
              ("Los demás", [x for x in con_faltantes if x[0].id not in del_anio])]
    return render_template("impuestos/exogena_terceros.html", anio=anio, grupos=[g for g in grupos if g[1]],
                           total=len(con_faltantes), municipios=municipios, tipos=exogena.TIPOS_DOCUMENTO, form=request.form)


# ------------------------------------------------------------------ Formulario 2593 en PDF

def _marcar_bimestre_pagado(s, p):
    """Cumple el vencimiento del calendario y bloquea el bimestre declarado. Devuelve la nueva fecha de bloqueo."""
    plazos.cumplir_2593(s, p.anio, p.bimestre)
    fin = impuestos.rango_bimestre(p.anio, p.bimestre)[1]
    tope = contab.periodo_bloqueado_hasta(s)
    if tope is None or fin > tope:
        contab.set_config(s, "periodo_bloqueado_hasta", fin.isoformat())
        return fin
    return None


def _leer_guardado(relativa):
    """Vuelve a leer un 2593 ya guardado en la carpeta de adjuntos (no se confía en cifras enviadas por el formulario)."""
    from .. import recibos_dian
    if not relativa.startswith("impuestos/") or not relativa.lower().endswith(".pdf"):
        raise ValueError("Archivo no válido.")
    ruta = archivos.ruta_absoluta(relativa)
    if not ruta.is_file():
        raise ValueError("El archivo adjunto ya no está; vuelva a adjuntarlo.")
    return recibos_dian.leer_2593(ruta.read_bytes())


def _ingreso_registrado(s, anio, bimestre):
    """Ingresos del bimestre ya registrados, en la misma base con la que se declara el 2593.

    Por causación: lo facturado y certificado en el bimestre. Por caja: lo recaudado en el bimestre (como lo
    declara el 2593, con las certificaciones reconocidas desde un 2593 en su fecha) más las demás certificaciones de
    cuentas en participación del bimestre que el gestor aún no ha pagado, para no proponer de nuevo un ingreso ya
    reconocido. Comparar por causación cuando se declara por caja
    tomaba como faltante la cartera de bimestres anteriores recaudada en este."""
    from ..models import CertificacionParticipacion
    inicio, fin = impuestos.rango_bimestre(anio, bimestre)
    if contab.config(s, "simple_base", "causacion") != "caja":
        return impuestos.ingresos_brutos(s, inicio, fin, base="causacion")
    total = impuestos.ingresos_brutos(s, inicio, fin, base="caja")
    for c in s.query(CertificacionParticipacion).filter(CertificacionParticipacion.fecha.between(inicio, fin),
                                                         CertificacionParticipacion.declarada_2593.isnot(True)):
        total += c.valor - sum((p.valor for p in c.pagos if p.fecha <= fin), contab.CERO)
    return total


def _certificaciones_sin_pagar(s, anio, bimestre):
    """Certificaciones de cuentas en participación del bimestre que _ingreso_registrado cuenta como ya registradas en
    base caja: no reconocidas desde un 2593, con saldo por cobrar y sin pagos del gestor fuera del bimestre."""
    from ..models import CertificacionParticipacion
    inicio, fin = impuestos.rango_bimestre(anio, bimestre)
    certs = (s.query(CertificacionParticipacion)
             .filter(CertificacionParticipacion.fecha.between(inicio, fin),
                     CertificacionParticipacion.declarada_2593.isnot(True))
             .order_by(CertificacionParticipacion.fecha, CertificacionParticipacion.id).all())
    return [(c, c.saldo) for c in certs if c.saldo > 0 and all(inicio <= p.fecha <= fin for p in c.pagos)]


def _marcar_certificaciones_declaradas(s, r):
    """En base caja, al registrar un 2593 las certificaciones del bimestre aún sin pagar que cubre lo declarado quedan
    como declaradas en el bimestre (declarada_2593): al leer el formulario no se propuso reconocerlas porque ya
    estaban registradas, y sin la marca solo contarían cuando pague el gestor, en otro bimestre o en otro año.
    Lo declarado se aproxima a miles: se admite esa diferencia. Si el 2593 declaró solo lo recaudado, no se marcan."""
    if contab.config(s, "simple_base", "causacion") != "caja":
        return 0
    inicio, fin = impuestos.rango_bimestre(r.anio, r.bimestre)
    margen = r.ingresos - impuestos.ingresos_brutos(s, inicio, fin, base="caja") + impuestos.MIL / 2
    marcadas = 0
    for c, pendiente in _certificaciones_sin_pagar(s, r.anio, r.bimestre):
        if pendiente <= margen:
            c.declarada_2593 = True
            margen -= pendiente
            marcadas += 1
    return marcadas


def _propuesta(s, r, archivo):
    """Lo que se registraría con un 2593: pago, gasto por impuesto e ingreso por reconocer."""
    from ..models import CertificacionParticipacion
    inicio, fin = impuestos.rango_bimestre(r.anio, r.bimestre)
    pagos = s.query(PagoImpuesto).filter_by(formulario="2593", anio=r.anio, bimestre=r.bimestre).all()
    mismo = next((p for p in pagos if p.numero_formulario == r.numero), None)
    igual = next((p for p in pagos if p.total == r.total and not p.numero_formulario), None)
    registrado = _ingreso_registrado(s, r.anio, r.bimestre)
    cert = s.query(CertificacionParticipacion).filter_by(referencia=f"Formulario 2593 {r.numero}").first()
    nit = (contab.config(s, "empresa_nit", "") or "").split("-")[0].replace(".", "").strip()
    avisos = list(r.advertencias)
    if nit and r.nit[:-1] != nit and r.nit != nit:
        avisos.append(f"El NIT del formulario ({r.nit[:-1]}-{r.nit[-1]}) no es el de la empresa.")
    if mismo:
        estado = "registrado"
    elif igual:
        estado = "completar"
        avisos.append("Ya hay un pago de este bimestre por el mismo valor, sin formulario: se le adjunta este.")
    elif pagos:
        estado = "otro"
        avisos.append(f"Ya hay {len(pagos)} pago(s) de este bimestre por otro valor; revise antes de registrar.")
    else:
        estado = "nuevo"
    por_reconocer = max(r.ingresos - registrado, contab.CERO) if not cert else contab.CERO
    caja = contab.config(s, "simple_base", "causacion") == "caja"
    if caja and estado != "registrado" and _certificaciones_sin_pagar(s, r.anio, r.bimestre):
        avisos.append("Lo ya registrado incluye certificaciones de cuentas en participación del bimestre que el socio "
                      "gestor aún no ha pagado. Si este 2593 las declaró, al registrarlo quedan como ingreso de este "
                      "bimestre y su pago posterior no se vuelve a sumar a los ingresos del SIMPLE.")
    if caja and por_reconocer > 0:
        avisos.append("En base caja la diferencia también puede ser un recaudo de cartera aún no registrado: "
                      "verifíquelo antes de reconocerla como ingreso de cuentas en participación. Si la reconoce, "
                      "cuenta como ingreso de este bimestre (como se declaró) y el pago posterior del socio gestor "
                      "no se vuelve a sumar a los ingresos del SIMPLE.")
    return {"r": r, "archivo": archivo, "estado": estado, "avisos": avisos, "registrado": registrado, "caja": caja,
            "por_reconocer": por_reconocer,
            "certificado": cert is not None, "nombre": impuestos.nombre_bimestre(r.bimestre),
            "fecha": r.fecha_pago or (fin if r.total == 0 else None)}


@bp.route("/recibos", methods=["GET", "POST"])
def recibos():
    """Adjuntar uno o varios Formularios 2593 en PDF: registra el pago, el gasto por impuesto y, si se pide,
    el ingreso de cuentas en participación del bimestre."""
    from sqlalchemy.orm import selectinload
    from .. import recibos_dian
    from ..models import CertificacionParticipacion, ContratoParticipacion
    # Los PDF se leen antes de abrir la transacción: mientras dure, nadie más podría escribir en la base
    registrar = request.method == "POST" and request.form.get("accion") == "registrar"
    leidos, nuevos, errores = [], [], []
    if registrar:
        try:
            for i in [i for i in request.form.getlist("fila") if i.isdecimal()]:
                archivo = request.form.get(f"archivo_{i}", "")
                leidos.append((i, _leer_guardado(archivo), archivo))
        except ValueError as e:
            flash(f"No se registró nada: {e}", "error")
            return redirect(url_for("impuestos.recibos"))
        leidos.sort(key=lambda x: (x[1].anio, x[1].bimestre))
    elif request.method == "POST":  # adjuntar
        for f in request.files.getlist("pdf"):
            if not f or not f.filename:
                continue
            contenido = f.read()
            try:
                r = recibos_dian.leer_2593(contenido)
            except ValueError as e:
                errores.append(f"{f.filename}: {e}")
                continue
            if not any(x.numero == r.numero for x, _ in nuevos):
                nuevos.append((r, archivos.guardar("impuestos", f"2593_{r.anio}_bim{r.bimestre}_{r.numero}.pdf", contenido)))
        if not nuevos and not errores:
            errores.append("Seleccione uno o varios PDF del Formulario 2593.")
    elif request.args.getlist("doc"):  # formularios de la bandeja de Adjuntar
        for archivo in bandeja.archivos_de(Session(), request.args.getlist("doc", type=int), "2593"):
            try:
                nuevos.append((_leer_guardado(archivo), archivo))
            except ValueError as e:
                errores.append(str(e))
    s = Session()
    contratos = (s.query(ContratoParticipacion).options(selectinload(ContratoParticipacion.gestor))
                 .filter_by(activo=True).order_by(ContratoParticipacion.nombre).all())
    bancos_activos = s.query(Banco).filter_by(activo=True).order_by(Banco.id).all()
    if registrar:
        try:
            banco_id = entero_requerido("banco_id", "Seleccione el banco desde el que pagó.")
            if s.get(Banco, banco_id) is None:
                raise ValueError("Seleccione el banco desde el que pagó.")
            # Bimestres ya bloqueados: solo con permiso expreso se corre la fecha de bloqueo (y luego se restituye)
            tope_original = contab.periodo_bloqueado_hasta(s)
            fechas = [impuestos.rango_bimestre(r.anio, r.bimestre)[1] for i, r, _ in leidos if request.form.get(f"reconocer_{i}")]
            fechas += [f for i, _, _ in leidos if request.form.get(f"pagar_{i}") and (f := fecha_arg(f"fecha_{i}"))]
            if tope_original and fechas and min(fechas) <= tope_original:
                if not request.form.get("mover_bloqueo"):
                    raise ValueError(f"La contabilidad está bloqueada hasta el {tope_original:%d/%m/%Y}. Marque «Permitir "
                                     "registrar en bimestres bloqueados» o cambie la fecha en Configuración.")
                primero = min(min(fechas), min(impuestos.rango_bimestre(r.anio, r.bimestre)[0] for _, r, _ in leidos))
                contab.set_config(s, "periodo_bloqueado_hasta", date.fromordinal(primero.toordinal() - 1).isoformat())
            # 1. Ingresos de cuentas en participación (antes de los pagos, que bloquean el bimestre)
            contrato = None
            reconocer = [(i, r) for i, r, _ in leidos if request.form.get(f"reconocer_{i}")]
            if reconocer:
                cid = request.form.get("contrato_id", "")
                if cid == "nuevo":
                    nit = request.form.get("gestor_nit", "").replace(".", "").split("-")[0].strip()
                    nombre = request.form.get("gestor_nombre", "").strip()
                    if not nit.isdecimal() or not nombre:
                        raise ValueError("Para crear el contrato indique el NIT (sin DV) y la razón social del socio gestor.")
                    gestor = s.query(Tercero).filter_by(nit=nit).one_or_none()
                    if gestor is None:
                        gestor = Tercero(nit=nit, nombre=nombre, tipo_doc="31", es_cliente=True)
                        s.add(gestor)
                        s.flush()
                    contrato = ContratoParticipacion(nombre=f"Cuentas en participación {nombre}"[:160], gestor=gestor)
                    s.add(contrato)
                    s.flush()
                else:
                    contrato = s.get(ContratoParticipacion, int(cid)) if cid.isdecimal() else None
                    if contrato is None:
                        raise ValueError("Seleccione el contrato de cuentas en participación del socio gestor.")
                from ..contab import d
                for i, r in reconocer:
                    inicio, fin = impuestos.rango_bimestre(r.anio, r.bimestre)
                    referencia = f"Formulario 2593 {r.numero}"
                    if s.query(CertificacionParticipacion).filter_by(referencia=referencia).first():
                        continue
                    valor = dinero(f"ingreso_{i}")
                    if valor <= 0:
                        continue
                    pendiente = r.ingresos - _ingreso_registrado(s, r.anio, r.bimestre)
                    if valor > pendiente:
                        from ..formato import pesos
                        raise ValueError(f"El ingreso a reconocer del bimestre {r.bimestre} de {r.anio} supera lo declarado "
                                         f"que aún no está en la contabilidad ({pesos(max(pendiente, contab.CERO))}).")
                    c = CertificacionParticipacion(contrato=contrato, fecha=fin, periodo_desde=inicio, periodo_hasta=fin,
                                                   valor=valor, referencia=referencia, declarada_2593=True,
                                                   notas=f"Ingresos declarados en el 2593: {r.ingresos:,.0f}".replace(",", "."))
                    s.add(c)
                    s.flush()
                    contab.contabilizar_certificacion_participacion(s, c)
            # 2. Pagos y gasto por impuesto
            hechos, bloqueo, de_bandeja = 0, None, False
            for i, r, archivo in leidos:
                if not request.form.get(f"pagar_{i}"):
                    continue
                fecha = fecha_arg(f"fecha_{i}")
                if fecha is None:
                    raise ValueError(f"Indique la fecha de pago del bimestre {r.bimestre} de {r.anio}.")
                pagos = s.query(PagoImpuesto).filter_by(formulario="2593", anio=r.anio, bimestre=r.bimestre).all()
                de_bandeja = bandeja.resolver(s, "2593", r.numero) is not None or de_bandeja
                if any(p.numero_formulario == r.numero for p in pagos):
                    continue  # ya registrado
                p = next((p for p in pagos if p.total == r.total and not p.numero_formulario), None)
                if p is None:
                    p = PagoImpuesto(formulario="2593", anio=r.anio, bimestre=r.bimestre, fecha=fecha, banco_id=banco_id)
                    s.add(p)
                # Un pago que ya existía (quizá conciliado con el extracto) conserva su banco y su fecha
                p.valor_simple, p.valor_iva = r.componente_ica + r.simple_a_pagar, r.iva_a_pagar
                p.numero_formulario, p.archivo, p.recibo_490 = r.numero, archivo, r.recibo_490
                p.ingresos_declarados, p.componente_ica, p.aportes_pension = r.ingresos, r.componente_ica, r.aportes_pension
                s.flush()
                s.refresh(p)
                if p.total > 0:
                    contab.contabilizar_pago_impuesto(s, p)
                if p.fecha.year > p.anio:  # bimestre 6 pagado en enero: los del año se reparten en orden de fecha
                    contab.recontabilizar_2593_despues_del_anio(s, p.anio)
                _marcar_certificaciones_declaradas(s, r)
                bloqueo = _marcar_bimestre_pagado(s, p) or bloqueo
                hechos += 1
            actual = contab.periodo_bloqueado_hasta(s)
            if tope_original and (actual is None or actual < tope_original):
                contab.set_config(s, "periodo_bloqueado_hasta", tope_original.isoformat())
                bloqueo = tope_original
            s.commit()
            partes = []
            if reconocer:
                partes.append(f"{plural(len(reconocer), 'ingreso')} de cuentas en participación "
                              f"{'reconocido' if len(reconocer) == 1 else 'reconocidos'}")
            partes.append(f"{plural(hechos, 'pago')} del 2593 {'registrado' if hechos == 1 else 'registrados'} con su gasto por impuesto")
            flash(". ".join(partes) + ".", "ok")
            if bloqueo:
                flash(f"Contabilidad bloqueada hasta el {bloqueo:%d/%m/%Y}. Se puede cambiar en Configuración.", "info")
            avisar_por_resolver(s, de_bandeja)
            anio = leidos[0][1].anio if leidos else date.today().year
            return redirect(url_for("impuestos.simple", anio=anio))
        except Exception as e:  # noqa: BLE001
            s.rollback()
            flash(f"No se registró nada: {explicar(e)}", "error")
            return redirect(url_for("impuestos.recibos"))
    propuestas = []
    for r, archivo in nuevos:
        x = _propuesta(s, r, archivo)
        if any((y["r"].anio, y["r"].bimestre) == (r.anio, r.bimestre) for y in propuestas):
            # Otro 2593 del mismo bimestre (por ejemplo, una corrección): no se marca por defecto
            x["avisos"].append("Hay otro formulario del mismo bimestre en esta carga; marque solo el que corresponde.")
            x["por_reconocer"] = contab.CERO
            if x["estado"] in ("nuevo", "completar"):
                x["estado"] = "otro"
        propuestas.append(x)
    propuestas.sort(key=lambda x: (x["r"].anio, x["r"].bimestre))
    tope = contab.periodo_bloqueado_hasta(s)
    return render_template("impuestos/recibos.html", propuestas=propuestas, errores=errores, contratos=contratos,
                           bancos=bancos_activos, tope=tope, nombres=impuestos.nombre_bimestre,
                           bloqueado=bool(tope) and any(
                               impuestos.rango_bimestre(x["r"].anio, x["r"].bimestre)[1] <= tope
                               or (x["fecha"] and x["fecha"] <= tope) for x in propuestas),
                           pagos=(s.query(PagoImpuesto).filter(PagoImpuesto.formulario == "2593",
                                                               PagoImpuesto.archivo.isnot(None))
                                  .order_by(PagoImpuesto.anio.desc(), PagoImpuesto.bimestre.desc()).limit(24).all()))
