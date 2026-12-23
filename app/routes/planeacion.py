"""Flujo de caja, proyección de impuestos, depreciaciones y cierre."""
from datetime import date

from flask import Blueprint, flash, redirect, render_template, request, url_for

from .. import impuestos, nomina, parametros, planeacion, prestaciones
from ..db import Session
from ..formato import pesos
from . import anio_arg, explicar

bp = Blueprint("planeacion", __name__)


@bp.route("/flujo-caja")
def flujo_caja():
    s = Session()
    meses = min(max(request.args.get("meses", type=int) or 6, 1), 24)
    filas, promedio = planeacion.flujo_de_caja(s, meses)
    return render_template("planeacion/flujo_caja.html", filas=filas, promedio=promedio, meses=meses,
                           proyeccion=impuestos.proyeccion_anual(s, date.today().year),
                           anio=date.today().year, uvt_de=parametros.uvt_provisional(s, date.today().year))


@bp.route("/contabilidad/depreciaciones", methods=["GET", "POST"])
def depreciaciones():
    s = Session()
    if request.method == "POST":
        n, omitidos = planeacion.causar_depreciaciones(s, forzar=True)
        flash(f"{n} asiento(s) de depreciación creados." if n else "No había depreciaciones pendientes.", "ok")
        if omitidos:
            flash(f"{omitidos} cuota(s) quedaron sin causar porque caen en un periodo bloqueado o en un año ya "
                  "cerrado.", "advertencia")
        return redirect(url_for("planeacion.depreciaciones"))
    return render_template("planeacion/depreciaciones.html", filas=planeacion.resumen_activos(s))


@bp.route("/contabilidad/cierre", methods=["GET", "POST"])
def cierre():
    s = Session()
    anio = anio_arg() if request.args.get("anio") else date.today().year - 1
    if request.method == "POST":
        try:
            anio = int(request.form.get("anio", ""))
            if not 2000 <= anio <= 2100:
                raise ValueError
            if request.form.get("accion") != "reabrir" and anio > date.today().year:
                flash(f"El año {anio} todavía no ha empezado: no se puede cerrar.", "error")
                return redirect(url_for("planeacion.cierre"))
            if request.form.get("accion") != "reabrir" and anio == date.today().year:
                flash(f"El año {anio} todavía no ha terminado: el cierre bloquea la contabilidad hasta el 31 de "
                      "diciembre. Si fue un error, use «Reabrir».", "info")
        except ValueError:
            flash("Año no válido.", "error")
            return redirect(url_for("planeacion.cierre"))
        try:
            if request.form.get("accion") == "reabrir":
                planeacion.reabrir_anio(s, anio)
                flash(f"Año {anio} reabierto. Recuerde ajustar la fecha de bloqueo en Configuración.", "ok")
            elif planeacion.anio_cerrado(s, anio):
                flash(f"El año {anio} ya estaba cerrado; no hay nada que hacer.", "info")
            else:
                planeacion.causar_depreciaciones(s, date(anio, 12, 31), forzar=True)
                _, sin_calcular = prestaciones.causar_anual(s, anio, omitir=bool(request.form.get("sin_prestaciones")))
                impuestos.causar_simple_anual(s, anio)
                resultado = planeacion.cerrar_anio(s, anio)
                flash(f"Año {anio} cerrado. Resultado del ejercicio: {pesos(resultado)}. Contabilidad bloqueada "
                      f"hasta el 31/12/{anio}.", "ok")
                if sin_calcular:
                    flash("El año se cerró sin causar las prestaciones de: " + "; ".join(sin_calcular) + ". Si le faltan, "
                          "complete la ficha, reabra el año y ciérrelo de nuevo.", "adv")
        except Exception as e:  # noqa: BLE001
            s.rollback()
            flash(f"No se pudo completar: {explicar(e)}", "error")
        return redirect(url_for("planeacion.cierre", anio=anio))
    from .. import reportes
    from ..models import Asiento
    er = reportes.estado_resultados(s, date(anio, 1, 1), date(anio, 12, 31))
    hay_movimientos = s.query(Asiento.id).filter(Asiento.fecha.between(date(anio, 1, 1), date(anio, 12, 31))).first()
    cerrado = planeacion.anio_cerrado(s, anio)
    _, prestaciones_anio, sin_calcular = ([], 0, []) if cerrado else prestaciones.causacion(s, anio)
    return render_template("planeacion/cierre.html", anio=anio, cerrado=cerrado, er=er,
                           prestaciones=prestaciones_anio, sin_calcular=sin_calcular,
                           valores_de=nomina.valores_provisionales(s, anio),
                           dec=impuestos.declaracion_simple(s, anio), hay_movimientos=hay_movimientos is not None,
                           uvt_de=None if cerrado else parametros.uvt_provisional(s, anio))
