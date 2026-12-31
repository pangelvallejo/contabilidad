"""Seguridad social: registro de la Planilla Integrada de Liquidación de Aportes (PILA) adjuntando su PDF."""
import json
from datetime import date

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from sqlalchemy.orm import selectinload

from .. import archivos, bancos, bandeja, contab, impuestos, nomina, pila
from ..config import BIMESTRES
from ..db import Session
from ..models import CERO, Asiento, Banco, Empleado, LineaPila, NominaEmpleado, PagoImpuesto, PlanillaPila, fin_de_mes
from . import anio_arg, avisar_por_resolver, entero_requerido, explicar, fecha_arg

bp = Blueprint("pila", __name__, url_prefix="/pila")


def _leer_guardado(relativa):
    """Vuelve a leer una planilla ya guardada en la carpeta de adjuntos (no se confía en cifras del formulario)."""
    if not relativa.startswith("pila/") or not relativa.lower().endswith(".pdf"):
        raise ValueError("Archivo no válido.")
    ruta = archivos.ruta_absoluta(relativa)
    if not ruta.is_file():
        raise ValueError("El archivo adjunto ya no está; vuelva a adjuntarlo.")
    return pila.leer_pila(ruta.read_bytes())


def _bimestres(s, anio):
    """Aportes a pensión a cargo del empleador pagados en cada bimestre (por fecha de pago) frente al descuento que se
    tomó en el recibo 2593. Art. 903, parágrafo 4, E.T.: el descuento no cubre el componente ICA y el exceso se toma en
    los recibos siguientes, así que el saldo se arrastra entre los bimestres del año. Lo que sobró del año anterior
    solo se avisa (impuestos.excedente_pension_anterior)."""
    filas, arrastre, excluidos = [], CERO, impuestos.no_participan(s)
    for b in BIMESTRES:
        inicio, fin = impuestos.rango_bimestre(anio, b)
        planillas = (s.query(PlanillaPila).options(selectinload(PlanillaPila.lineas))
                     .filter(PlanillaPila.fecha.between(inicio, fin)).all())
        recibos = s.query(PagoImpuesto).filter_by(formulario="2593", anio=anio, bimestre=b).all()
        pagado = sum((impuestos.pension_descontable(p, excluidos) for p in planillas), CERO)
        tomado = sum((r.aportes_pension or CERO for r in recibos), CERO)
        # Componente nacional del bimestre antes del descuento: lo pagado de SIMPLE sin el ICA, más lo descontado
        nacional = sum((max(r.valor_simple - (r.componente_ica or CERO), CERO) for r in recibos), CERO) + tomado
        disponible = arrastre + pagado
        saldo = max(disponible - tomado, CERO)
        filas.append({"anio": anio, "bimestre": b, "nombre": impuestos.nombre_bimestre(b), "planillas": len(planillas),
                      "anterior": arrastre, "pagado": pagado, "tomado": tomado, "diferencia": pagado - tomado,
                      "recibos": len(recibos), "nacional": nacional, "saldo": saldo,
                      # lo que ese recibo admitía y no se tomó, y lo tomado por encima de lo pagado
                      "sin_tomar": max(min(disponible, nacional) - tomado, CERO) if recibos else CERO,
                      "de_mas": max(tomado - disponible, CERO)})
        arrastre = saldo
    return filas


def _propuesta(s, p, archivo, leidas=()):
    nomina.repartir_pila(s, p, leidas)
    existente = s.query(PlanillaPila).filter_by(numero=p.numero).first()
    nit_empresa = (contab.config(s, "empresa_nit", "") or "").split("-")[0].replace(".", "").strip()
    falta = nomina.falta_el_minimo(s, p)
    avisos = [*p.advertencias, *([falta] if falta else p.avisos_salud)]
    ajena = p.tipo == "I"
    if not p.nit_aportante:
        avisos.append("No se pudo leer el NIT del aportante; verifique en el PDF que la planilla es de la empresa.")
    elif nit_empresa and p.nit_aportante.split("-")[0] != nit_empresa:
        ajena = True
        avisos.append(f"El aportante ({p.doc_aportante} {p.nit_aportante}) no es la empresa: si la planilla es de un "
                      "socio o de otra sociedad, no la registre.")
    if p.periodo_pension[:4] and contab.anio_cerrado(s, int(p.periodo_pension[:4])):
        avisos.append(f"El año {p.periodo_pension[:4]} ya está cerrado: los aportes del empleador quedarán como gasto "
                      "en la fecha del pago y la nómina de ese mes no se tocará.")
    otras = [] if existente else s.query(PlanillaPila).filter_by(periodo_pension=p.periodo_pension).all()
    if otras:
        avisos.append(f"Ya hay otra planilla de pensión {p.periodo_pension} ({', '.join(o.numero for o in otras)}): "
                      "lo de esta se suma a la nómina de ese mes.")
    return {"p": p, "archivo": archivo, "existente": existente, "avisos": avisos, "fecha": p.fecha_pago,
            "marcada": bool(p.fecha_pago) and not ajena, "subsistemas": p.por_subsistema()}


def _fechas_registro(s, periodo_pension, fecha, eliminada=None):
    """Fechas donde quedan los asientos de una planilla: el pago y, si su año sigue abierto, el mes trabajado. También
    las de otras planillas que se vuelven a contabilizar al registrarla o al eliminarla."""
    causacion = fin_de_mes(periodo_pension)
    otras = [p.fecha for p in nomina.planillas_que_se_mueven(s, periodo_pension, eliminada)]
    return [fecha, *otras] + ([] if contab.anio_cerrado(s, causacion.year) else [causacion])


def _guardar_planilla(s, p, archivo, fecha, banco_id):
    pl = PlanillaPila(numero=p.numero, periodo_salud=p.periodo_salud, periodo_pension=p.periodo_pension, fecha=fecha,
                      banco_id=banco_id, total=p.total, total_nomina=p.total_nomina, empleados=p.empleados,
                      exonerado=p.exonerado, archivo=archivo, tipo=p.tipo, detalle_cuadra=p.detalle_cuadra,
                      detalle=json.dumps([c.registro() for c in p.cotizantes], ensure_ascii=False))
    for l in p.lineas:
        pl.lineas.append(LineaPila(subsistema=l.subsistema, codigo=l.codigo, nombre=l.nombre[:120],
                                   tercero_id=nomina.tercero_administradora(s, l.nit, l.nombre, l.subsistema),
                                   cotizacion=l.cotizacion, empleador=l.empleador, trabajador=l.trabajador,
                                   mora=l.mora, voluntario=l.voluntario_afiliado + l.voluntario_aportante, total=l.total,
                                   afiliados=l.afiliados))
    s.add(pl)
    s.flush()
    s.refresh(pl)
    contab.contabilizar_pila(s, pl)
    return pl


def _registrar(anio):
    # Los PDF se leen antes de abrir la transacción: mientras dure, nadie más podría escribir en la base
    elegidas, fallas = [], []
    for i in [x for x in request.form.getlist("fila") if x.isdecimal() and request.form.get(f"registrar_{x}")]:
        archivo = request.form.get(f"archivo_{i}", "")
        try:
            elegidas.append((_leer_guardado(archivo), archivo, fecha_arg(f"fecha_{i}")))
        except ValueError as e:
            fallas.append(str(e))
    s = Session()
    try:
        banco_id = entero_requerido("banco_id", "Seleccione el banco desde el que pagó.")
        if s.get(Banco, banco_id) is None:
            raise ValueError("Seleccione el banco desde el que pagó.")
        if not elegidas and not fallas:
            raise ValueError("Marque «registrar» en las planillas que quiere contabilizar.")
        mover = bool(request.form.get("mover_bloqueo"))
        hechas, nominas, avisos, creados, anios, de_bandeja = [], 0, [], set(), set(), False
        for p, archivo, fecha in sorted(elegidas, key=lambda x: pila.orden_de_registro(x[0])):
            if s.query(PlanillaPila).filter_by(numero=p.numero).first():
                de_bandeja = bandeja.resolver(s, "pila", p.numero) is not None or de_bandeja
                continue  # ya registrada
            propios = []
            try:
                if fecha is None:
                    raise ValueError("indique la fecha de pago.")
                nomina.repartir_pila(s, p)
                if falta := nomina.falta_el_minimo(s, p):
                    raise ValueError(falta)
                propios += p.avisos_salud
                # Cada planilla en su propio punto de restauración: si una no se puede registrar, las demás sí
                with contab.bloqueo_movido(s, _fechas_registro(s, p.periodo_pension, fecha), mover), s.begin_nested():
                    nomina.pasar_a_su_mes(s, p.periodo_pension, propios, creados)
                    nuevas = nomina.desde_pila(s, _guardar_planilla(s, p, archivo, fecha, banco_id), propios, creados)
                    resuelto = bandeja.resolver(s, "pila", p.numero)
            except Exception as e:  # noqa: BLE001
                fallas.append(f"Planilla {p.numero}: {explicar(e)}")
                continue
            de_bandeja = resuelto is not None or de_bandeja
            hechas.append(fecha.year)
            anios.add(int(p.periodo_pension[:4]))
            nominas += len(nuevas)
            avisos += propios
        if not hechas:
            if fallas:
                raise ValueError(" ".join(fallas))
            s.commit()
            flash("Las planillas marcadas ya estaban registradas.", "info")
            avisar_por_resolver(s, de_bandeja)
            return redirect(url_for("pila.lista", anio=anio))
        avisos += [f"El salario mínimo y el subsidio de transporte de {a} no están confirmados: regístrelos en "
                   f"Configuración, «Valores de {a}»." for a in sorted(anios) if nomina.valores_provisionales(s, a)]
        s.commit()
    except Exception as e:  # noqa: BLE001
        s.rollback()
        flash(f"No se registró nada: {explicar(e)}", "error")
        return redirect(url_for("pila.lista", anio=anio))
    flash(f"{len(hechas)} planilla(s) registrada(s) y {nominas} nómina(s) de empleado: los aportes del empleador son "
          "gasto del mes trabajado y el pago cancela lo que se debía a cada administradora, con lo descontado al "
          "trabajador. La mora va a gasto financiero.", "ok")
    for falla in fallas:
        flash(f"No se registró: {falla}", "error")
    for aviso in dict.fromkeys(avisos):
        flash(aviso, "adv")
    avisar_por_resolver(s, de_bandeja)
    return redirect(url_for("pila.lista", anio=hechas[-1]))


@bp.route("/", methods=["GET", "POST"])
def lista():
    anio = anio_arg()
    if request.method == "POST" and request.form.get("accion") == "registrar":
        return _registrar(anio)
    leidas, errores = [], []
    if request.method == "POST":  # adjuntar y leer: antes de consultar la base, para no retenerla mientras se lee
        for f in request.files.getlist("pdf"):
            if not f or not f.filename:
                continue
            contenido = f.read()
            try:
                p = pila.leer_pila(contenido)
                if any(x.numero == p.numero for x, _ in leidas):
                    continue
                leidas.append((p, archivos.guardar("pila", f"PILA_{p.periodo_salud}_{p.numero}.pdf", contenido)))
            except ValueError as e:
                errores.append(f"{f.filename}: {e}")
            except Exception as e:  # noqa: BLE001 — un archivo con problemas no impide leer los demás
                errores.append(f"{f.filename}: no se pudo leer ({type(e).__name__}).")
        if not leidas and not errores:
            errores.append("Seleccione uno o varios PDF de la planilla PILA.")
    elif request.args.getlist("doc"):  # planillas de la bandeja de Adjuntar
        for archivo in bandeja.archivos_de(Session(), request.args.getlist("doc", type=int), "pila"):
            try:
                leidas.append((_leer_guardado(archivo), archivo))
            except ValueError as e:
                errores.append(str(e))
    s = Session()
    leidas.sort(key=lambda x: pila.orden_de_registro(x[0]))
    propuestas = [_propuesta(s, p, a, [x for x, _ in leidas[:i]]) for i, (p, a) in enumerate(leidas)]
    planillas = (s.query(PlanillaPila).options(selectinload(PlanillaPila.lineas))
                 .filter(PlanillaPila.fecha.between(date(anio, 1, 1), date(anio, 12, 31)))
                 .order_by(PlanillaPila.fecha.desc()).all())
    tot = {k: sum((getattr(p, k) for p in planillas), CERO) for k in ("total", "empleador", "trabajador", "mora")}
    tope = contab.periodo_bloqueado_hasta(s)
    bloqueado = bool(tope) and any(min(_fechas_registro(s, x["p"].periodo_pension, x["fecha"] or date.today())) <= tope
                                   for x in propuestas)
    return render_template("pila/lista.html", anio=anio, planillas=planillas, tot=tot, propuestas=propuestas,
                           errores=errores, bancos=s.query(Banco).filter_by(activo=True).order_by(Banco.id).all(),
                           bimestres=_bimestres(s, anio),
                           excluidos=s.query(Empleado).filter(Empleado.participa_actividad.is_(False)).all(),
                           sin_separar=sum(p.detalle_cuadra is False for p in planillas), anio_previo=impuestos.excedente_pension_anterior(s, anio), nombres=pila.NOMBRES_SUBSISTEMA, tope=tope,
                           bloqueado=bloqueado)


@bp.route("/<int:id>")
def detalle(id):
    s = Session()
    p = s.get(PlanillaPila, id) or abort(404)
    asientos = {k: s.query(Asiento).filter_by(origen=f"{k}:{p.id}").first() for k in ("pila", "pilacausa")}
    tope = contab.periodo_bloqueado_hasta(s)
    return render_template("pila/detalle.html", p=p, asiento=asientos["pila"], causacion=asientos["pilacausa"],
                           nombres=pila.NOMBRES_SUBSISTEMA, cuentas=contab.CUENTAS_PILA,
                           pasivo=contab.cuenta_pasivo_pila, tope=tope,
                           bloqueado=bool(tope) and min(_fechas_registro(s, p.periodo_pension, p.fecha, p)) <= tope,
                           con_nomina=s.query(NominaEmpleado).filter_by(periodo=p.periodo_pension).count())


@bp.route("/<int:id>/eliminar", methods=["POST"])
def eliminar(id):
    s = Session()
    p = s.get(PlanillaPila, id) or abort(404)
    anio = p.fecha.year
    try:
        with contab.bloqueo_movido(s, _fechas_registro(s, p.periodo_pension, p.fecha, p),
                                   bool(request.form.get("mover_bloqueo"))):
            bancos.liberar(s, "pila", p.id)
            conservadas, borradas = nomina.quitar_pila(s, p)
            contab.borrar_asientos(s, f"pila:{p.id}")
            contab.borrar_asientos(s, f"pilacausa:{p.id}")
            s.delete(p)
            s.flush()
        s.commit()
        flash("Planilla eliminada con sus asientos; si estaba conciliada, la línea del extracto volvió a pendiente."
              + (f" También se quitaron {borradas} nómina(s) del mes que habían salido de ella." if borradas else ""),
              "ok")
        if conservadas:
            flash(f"Se conservaron {len(conservadas)} nómina(s) del mes porque se habían creado a mano o ya tienen "
                  "pagos o pagos adicionales; revíselas en Nómina.", "info")
    except Exception as e:  # noqa: BLE001
        s.rollback()
        flash(f"No se pudo eliminar: {explicar(e)}", "error")
        return redirect(url_for("pila.detalle", id=id))
    return redirect(url_for("pila.lista", anio=anio))
