"""Seguridad social: registro de la Planilla Integrada de Liquidación de Aportes (PILA) adjuntando su PDF."""
import json
from datetime import date

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from sqlalchemy.orm import selectinload

from .. import archivos, bancos, contab, impuestos, nomina, pila
from ..config import BIMESTRES
from ..db import Session
from ..models import CERO, Banco, LineaPila, PagoImpuesto, PlanillaPila, Tercero
from . import anio_arg, entero_requerido, explicar, fecha_arg

bp = Blueprint("pila", __name__, url_prefix="/pila")


def _leer_guardado(relativa):
    """Vuelve a leer una planilla ya guardada en la carpeta de adjuntos (no se confía en cifras del formulario)."""
    if not relativa.startswith("pila/") or not relativa.lower().endswith(".pdf"):
        raise ValueError("Archivo no válido.")
    ruta = archivos.ruta_absoluta(relativa)
    if not ruta.is_file():
        raise ValueError("El archivo adjunto ya no está; vuelva a adjuntarlo.")
    return pila.leer_pila(ruta.read_bytes())


def _tercero(s, nit_con_dv, nombre):
    """La administradora (EPS, AFP, ARL, caja) como tercero, para la exógena; se crea si no existe."""
    if not nit_con_dv:
        return None
    nit, _, dv = nit_con_dv.partition("-")
    t = s.query(Tercero).filter_by(nit=nit).one_or_none()
    if t is None:
        t = Tercero(nit=nit, dv=dv or None, nombre=nombre[:200], tipo_doc="31", es_proveedor=True)
        s.add(t)
        s.flush()
    return t.id


def _bimestres(s, anio):
    """Aportes a pensión a cargo del empleador pagados en cada bimestre (por fecha de pago) frente al descuento que se
    tomó en el recibo 2593 (casilla 45). Art. 903, parágrafo 4, E.T.: el descuento no cubre el componente ICA."""
    filas = []
    for b in BIMESTRES:
        inicio, fin = impuestos.rango_bimestre(anio, b)
        planillas = (s.query(PlanillaPila).options(selectinload(PlanillaPila.lineas))
                     .filter(PlanillaPila.fecha.between(inicio, fin)).all())
        pagado = sum((p.pension_empleador for p in planillas), CERO)
        tomado = sum((p.aportes_pension or CERO for p in s.query(PagoImpuesto)
                      .filter_by(formulario="2593", anio=anio, bimestre=b)), CERO)
        filas.append({"bimestre": b, "nombre": impuestos.nombre_bimestre(b), "planillas": len(planillas),
                      "pagado": pagado, "tomado": tomado, "diferencia": pagado - tomado})
    return filas


def _propuesta(s, p, archivo):
    existente = s.query(PlanillaPila).filter_by(numero=p.numero).first()
    nit_empresa = (contab.config(s, "empresa_nit", "") or "").split("-")[0].replace(".", "").strip()
    avisos = list(p.advertencias)
    if nit_empresa and p.nit_aportante and p.nit_aportante.split("-")[0] != nit_empresa:
        avisos.append(f"El NIT del aportante ({p.nit_aportante}) no es el de la empresa.")
    return {"p": p, "archivo": archivo, "existente": existente, "avisos": avisos,
            "fecha": p.fecha_pago, "subsistemas": p.por_subsistema()}


@bp.route("/", methods=["GET", "POST"])
def lista():
    s = Session()
    anio = anio_arg()
    bancos_activos = s.query(Banco).filter_by(activo=True).order_by(Banco.id).all()
    if request.method == "POST" and request.form.get("accion") == "registrar":
        try:
            banco_id = entero_requerido("banco_id", "Seleccione el banco desde el que pagó.")
            if s.get(Banco, banco_id) is None:
                raise ValueError("Seleccione el banco desde el que pagó.")
            hechas, nominas, anio_ultimo = 0, 0, anio
            leidas = []
            for i in [x for x in request.form.getlist("fila") if x.isdecimal()]:
                if not request.form.get(f"registrar_{i}"):
                    continue
                archivo = request.form.get(f"archivo_{i}", "")
                p = _leer_guardado(archivo)
                if s.query(PlanillaPila).filter_by(numero=p.numero).first():
                    continue  # ya registrada
                fecha = fecha_arg(f"fecha_{i}")
                if fecha is None:
                    raise ValueError(f"Indique la fecha de pago de la planilla {p.numero}.")
                leidas.append((p, archivo, fecha))
            # La planilla se registra en su fecha de pago y la nómina al cierre del mes trabajado (periodo de pensión)
            import calendar
            fechas = [f for _, _, f in leidas] + [date(int(p.periodo_pension[:4]), int(p.periodo_pension[5:]),
                                                       calendar.monthrange(int(p.periodo_pension[:4]),
                                                                           int(p.periodo_pension[5:]))[1])
                                                  for p, _, _ in leidas]
            bloqueo = contab.bloqueo_movido(s, fechas, bool(request.form.get("mover_bloqueo")))
            bloqueo.__enter__()
            for p, archivo, fecha in leidas:
                pl = PlanillaPila(numero=p.numero, periodo_salud=p.periodo_salud, periodo_pension=p.periodo_pension,
                                  fecha=fecha, banco_id=banco_id, total=p.total, total_nomina=p.total_nomina,
                                  empleados=p.empleados, exonerado=p.exonerado, archivo=archivo,
                                  detalle=json.dumps([{"documento": c.documento, "nombre": c.nombre, "ibc": str(c.ibc),
                                                       "dias": c.dias, "pension": str(c.pension), "salud": str(c.salud),
                                                       "arl": str(c.arl), "ccf": str(c.ccf)} for c in p.cotizantes],
                                                     ensure_ascii=False))
                for l in p.lineas:
                    pl.lineas.append(LineaPila(subsistema=l.subsistema, codigo=l.codigo, nombre=l.nombre[:120],
                                               tercero_id=_tercero(s, l.nit, l.nombre), cotizacion=l.cotizacion,
                                               empleador=l.empleador, trabajador=l.trabajador, mora=l.mora,
                                               total=l.total, afiliados=l.afiliados))
                s.add(pl)
                s.flush()
                s.refresh(pl)
                contab.contabilizar_pila(s, pl)
                nominas += len(nomina.desde_pila(s, pl, p.cotizantes))
                hechas += 1
                anio_ultimo = fecha.year
            bloqueo.__exit__(None, None, None)
            s.commit()
            flash(f"{hechas} planilla(s) registrada(s) y {nominas} nómina(s) de empleado: salario, aportes del "
                  "empleador como gasto de personal, salud y pensión del trabajador como retenciones de nómina y la "
                  "mora como gasto financiero.", "ok")
            return redirect(url_for("pila.lista", anio=anio_ultimo))
        except Exception as e:  # noqa: BLE001
            s.rollback()
            flash(f"No se registró nada: {explicar(e)}", "error")
            return redirect(url_for("pila.lista", anio=anio))
    propuestas, errores = [], []
    if request.method == "POST":  # adjuntar y leer
        for f in request.files.getlist("pdf"):
            if not f or not f.filename:
                continue
            contenido = f.read()
            try:
                p = pila.leer_pila(contenido)
            except ValueError as e:
                errores.append(f"{f.filename}: {e}")
                continue
            if any(x["p"].numero == p.numero for x in propuestas):
                continue
            nombre = f"PILA_{p.periodo_salud}_{p.numero}.pdf"
            propuestas.append(_propuesta(s, p, archivos.guardar("pila", nombre, contenido)))
        if not propuestas and not errores:
            errores.append("Seleccione uno o varios PDF de la planilla PILA.")
        propuestas.sort(key=lambda x: x["p"].periodo_salud)
    planillas = (s.query(PlanillaPila).options(selectinload(PlanillaPila.lineas))
                 .filter(PlanillaPila.fecha.between(date(anio, 1, 1), date(anio, 12, 31)))
                 .order_by(PlanillaPila.fecha.desc()).all())
    tot = {k: sum((getattr(p, k) for p in planillas), CERO) for k in ("total", "empleador", "trabajador", "mora")}
    tope = contab.periodo_bloqueado_hasta(s)
    bloqueado = bool(tope) and any((x["fecha"] or date.today()) <= tope or
                                   x["p"].periodo_pension <= f"{tope.year}-{tope.month:02d}" for x in propuestas)
    return render_template("pila/lista.html", anio=anio, planillas=planillas, tot=tot, propuestas=propuestas,
                           errores=errores, bancos=bancos_activos, bimestres=_bimestres(s, anio),
                           nombres=pila.NOMBRES_SUBSISTEMA, hoy=date.today(), tope=tope, bloqueado=bloqueado)


@bp.route("/<int:id>")
def detalle(id):
    s = Session()
    p = s.get(PlanillaPila, id) or abort(404)
    from ..models import Asiento
    asiento = s.query(Asiento).filter_by(origen=f"pila:{p.id}").first()
    return render_template("pila/detalle.html", p=p, asiento=asiento, nombres=pila.NOMBRES_SUBSISTEMA,
                           cuentas=contab.CUENTAS_PILA)


@bp.route("/<int:id>/eliminar", methods=["POST"])
def eliminar(id):
    s = Session()
    p = s.get(PlanillaPila, id) or abort(404)
    anio = p.fecha.year
    try:
        bancos.liberar(s, "pila", p.id)
        conservadas = nomina.quitar_pila(s, p)
        contab.borrar_asientos(s, f"pila:{p.id}")
        s.delete(p)
        s.commit()
        flash("Planilla eliminada con su asiento; si estaba conciliada, la línea del extracto volvió a pendiente.", "ok")
        if conservadas:
            flash(f"Se conservaron {len(conservadas)} nómina(s) del mes porque ya tienen pagos o pagos adicionales; "
                  "revíselas en Nómina.", "info")
    except Exception as e:  # noqa: BLE001
        s.rollback()
        flash(f"No se pudo eliminar: {explicar(e)}", "error")
        return redirect(url_for("pila.detalle", id=id))
    return redirect(url_for("pila.lista", anio=anio))
