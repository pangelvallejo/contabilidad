"""Nómina por empleado: salario tomado de la PILA, pagos adicionales (subsidio de transporte, vacaciones, prima,
cesantías, intereses de cesantías, bonificaciones), pago desde el banco y prestaciones sociales del año."""
import re
from datetime import date, timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from markupsafe import Markup
from sqlalchemy import func
from sqlalchemy.orm import selectinload

from .. import archivos, bancos, contab, exportar, nomina, parametros, prestaciones
from ..db import Session
from ..models import (CERO, CONCEPTOS_NOMINA, DESCUENTOS_NOMINA, Banco, DescuentoNomina, Empleado, LineaNomina,
                      LineaPila, NominaEmpleado, PagoPrestacion, PlanillaPila, Tercero, fin_de_mes)
from . import anio_arg, descargar, destino_seguro, dinero, entero_requerido, explicar, fecha_arg

bp = Blueprint("nomina", __name__, url_prefix="/nomina")
MESES = ["Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre",
         "Noviembre", "Diciembre"]
AVISO_CESANTIAS = ("Las cesantías se consignan en el fondo que eligió el trabajador. Pagárselas "
                   "directamente solo procede al terminar el contrato o en los casos autorizados; la Ley 2466 de 2025 "
                   "reconoce ese pago si usted prueba que fue voluntario y para un fin autorizado. Guarde el soporte.")


def nombre_periodo(periodo):
    return f"{MESES[int(periodo[5:7]) - 1]} {periodo[:4]}"


def salario_valido(activo=True):
    """Salario mensual del formulario de un empleado."""
    valor = dinero("salario")
    if valor < 0 or (activo and valor == 0):
        raise ValueError("El salario mensual debe ser mayor que cero.")
    return valor


def _periodo_valido(periodo):
    if not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", periodo or ""):
        abort(404)
    return periodo


def _exigir_valores_del_anio(s, periodo):
    """Con el salario mínimo o el subsidio de otro año la nómina quedaría mal calculada sin que nadie lo note."""
    anio = int(periodo[:4])
    origen = nomina.valores_provisionales(s, anio)
    if origen and not request.form.get("usar_provisionales"):
        raise ValueError(f"El salario mínimo y el subsidio de transporte de {anio} no están confirmados. Regístrelos en "
                         f"«Preparar {anio}» o marque la casilla para usar los de {origen}.")


@bp.route("/")
def lista():
    s = Session()
    anio = anio_arg()
    nominas = (s.query(NominaEmpleado).options(selectinload(NominaEmpleado.lineas))
               .filter(NominaEmpleado.periodo.like(f"{anio}-%")).all())
    meses = {}
    for n in nominas:
        m = meses.setdefault(n.periodo, {"periodo": n.periodo, "nombre": nombre_periodo(n.periodo), "empleados": 0,
                                         "salario": CERO, "adicionales": CERO, "deducciones": CERO, "neto": CERO,
                                         "pagado": CERO, "sin_pagar": 0, "negativos": 0, "sin_pila": 0, "saldo": CERO})
        m["empleados"] += 1
        m["salario"] += n.salario
        m["adicionales"] += n.adicionales
        m["deducciones"] += n.deducciones
        m["neto"] += n.neto
        m["pagado"] += n.pago_valor or CERO
        if not n.pago_fecha:  # en cero (licencia no remunerada todo el mes) no hay nada que pagar
            m["sin_pagar"] += n.neto > 0
            m["negativos"] += n.neto < 0
        if n.pago_fecha:  # pagada por un valor distinto del neto (por ejemplo, un pago adicional agregado después)
            m["saldo"] += n.neto - n.pago_valor
        m["sin_pila"] += 0 if n.planilla_id else 1
    filas = sorted(meses.values(), key=lambda m: m["periodo"], reverse=True)
    tot = {k: sum((m[k] for m in filas), CERO) for k in ("salario", "adicionales", "deducciones", "neto", "pagado")}
    hoy, avisos = date.today(), {}
    for r in prestaciones.por_pagar(s, hoy):  # un aviso por prestación, no uno por empleado
        if (r.limite - hoy).days <= 45:
            avisos.setdefault((r.nombre, r.anio, r.limite), []).append(r)
    # El mes que pide el tablero o, si no, el que sigue a la última nómina registrada
    ultima = s.query(func.max(NominaEmpleado.periodo)).scalar()
    siguiente = f"{fin_de_mes(ultima) + timedelta(days=1):%Y-%m}" if ultima else ""
    tope = f"{hoy:%Y-%m}" if hoy.year == anio else f"{anio}-12"
    sugerido = min(max(siguiente, f"{anio}-01"), tope) if siguiente or hoy.year != anio else tope
    if re.fullmatch(rf"{anio}-(0[1-9]|1[0-2])", request.args.get("mes", "")):
        sugerido = request.args["mes"]
    return render_template("nomina/lista.html", anio=anio, filas=filas, tot=tot,
                           empleados=s.query(Empleado).filter_by(activo=True).count(),
                           auxilio=nomina.auxilio_transporte(s, anio), smmlv=nomina.smmlv(s, anio),
                           provisional=nomina.valores_provisionales(s, anio), normas=parametros.normas_de_nomina(s, anio),
                           por_pagar=[(k, [r.empleado.nombre for r in lista], sum((r.pendiente for r in lista), CERO))
                                      for k, lista in avisos.items()],
                           periodo_sugerido=sugerido)


@bp.route("/valores", methods=["POST"])
def valores():
    """Salario mínimo y subsidio de transporte de un año (cuando el decreto cambia o para un año nuevo)."""
    s = Session()
    try:
        anio = entero_requerido("anio", "Indique el año.")
        if not 2000 <= anio <= 2100:
            raise ValueError("Año no válido.")
        for clave in ("smmlv", "auxilio_transporte"):
            valor = dinero(clave)
            if valor <= 0:
                raise ValueError("Los valores deben ser mayores que cero.")
            contab.set_config(s, f"{clave}_{anio}", str(valor))
        s.commit()
        flash(f"Valores de {anio} guardados.", "ok")
    except Exception as e:  # noqa: BLE001
        s.rollback()
        flash(f"No se pudo guardar: {explicar(e)}", "error")
        anio = date.today().year
    return redirect(url_for("nomina.lista", anio=anio))


def _bajo_el_minimo(s, periodo):
    """Nombres de los empleados con nómina del mes y salario menor que el mínimo confirmado de ese año."""
    from .ajustes import empleados_bajo_el_minimo
    con_nomina = {i for (i,) in s.query(NominaEmpleado.empleado_id).filter_by(periodo=periodo)}
    return [e.nombre for e, _ in empleados_bajo_el_minimo(s, int(periodo[:4])) if e.id in con_nomina]


@bp.route("/nuevo", methods=["POST"])
def nuevo_mes():
    """Nómina de un mes que aún no tiene PILA (se paga antes de la planilla): salario base de los empleados activos y
    descuentos estimados de salud y pensión. Cuando llegue la PILA de ese mes, sus valores reemplazan los estimados."""
    s = Session()
    periodo = _periodo_valido(request.form.get("periodo", ""))
    try:
        _exigir_valores_del_anio(s, periodo)
    except ValueError as e:
        s.rollback()
        flash(f"No se creó la nómina. {e}", "error")
        return redirect(url_for("nomina.lista", anio=periodo[:4]))
    try:
        creadas, sin_salario, sin_ingresar = 0, [], []
        with contab.bloqueo_movido(s, [fin_de_mes(periodo)], bool(request.form.get("mover_bloqueo"))):
            for e in s.query(Empleado).filter_by(activo=True):
                if s.query(NominaEmpleado).filter_by(empleado_id=e.id, periodo=periodo).first():
                    continue
                if e.salario <= 0:
                    sin_salario.append(e.nombre)
                elif nomina.crear_a_mano(s, e, periodo) is None:
                    sin_ingresar.append(e.nombre)
                else:
                    creadas += 1
        s.commit()
        flash(f"Nómina de {nombre_periodo(periodo)}: {creadas} empleado(s) con su salario base y descuentos "
              "estimados; al registrar la PILA de ese mes se ajustan a lo liquidado.", "ok")
        if sin_salario:
            flash(f"Sin salario mensual en su ficha, no se incluyeron: {', '.join(sin_salario)}.", "adv")
        bajos = _bajo_el_minimo(s, periodo)
        if creadas and bajos:
            flash(Markup('El salario de {} está por debajo del mínimo de {}. Si trabaja la jornada completa, <a href="/configuracion/'
                         'anio/{}">actualícelo</a> y ajuste esta nómina.').format(", ".join(bajos), periodo[:4], periodo[:4]), "adv")
        if sin_ingresar:
            flash(f"Aún no habían ingresado en ese mes: {', '.join(sin_ingresar)}.", "info")
    except Exception as e:  # noqa: BLE001
        s.rollback()
        flash(f"No se pudo crear la nómina: {explicar(e)}", "error")
    return redirect(url_for("nomina.mes", periodo=periodo))


@bp.route("/<periodo>", methods=["GET", "POST"])
def mes(periodo):
    s = Session()
    periodo = _periodo_valido(periodo)
    if request.method == "POST":
        accion = request.form.get("accion", "")
        try:
            n = s.get(NominaEmpleado, request.form.get("nomina_id", type=int) or 0)
            if n is not None and n.periodo != periodo:
                abort(400)
            fechas = [fin_de_mes(periodo), fecha_arg("fecha")]
            if n is not None and n.pago_fecha:
                fechas.append(n.pago_fecha)
            with contab.bloqueo_movido(s, fechas, bool(request.form.get("mover_bloqueo"))):
                msg = _accion(s, periodo, accion, n)
            s.commit()
            if msg:
                flash(msg, "ok")
        except Exception as e:  # noqa: BLE001
            s.rollback()
            flash(f"No se pudo guardar: {explicar(e)}", "error")
        return redirect(url_for("nomina.mes", periodo=periodo))
    nominas = (s.query(NominaEmpleado).options(selectinload(NominaEmpleado.lineas), selectinload(NominaEmpleado.empleado))
               .filter_by(periodo=periodo).all())
    nominas.sort(key=lambda n: n.empleado.nombre)
    anio = int(periodo[:4])
    tope = contab.periodo_bloqueado_hasta(s)
    con_nomina = {n.empleado_id for n in nominas}
    return render_template(
        "nomina/mes.html", periodo=periodo, nombre=nombre_periodo(periodo), nominas=nominas,
        conceptos={k: v for k, v in CONCEPTOS_NOMINA.items() if k != "auxilio_transporte"}, aviso_cesantias=AVISO_CESANTIAS,
        falta_auxilio={n.id: nomina.falta_auxilio(s, n) for n in nominas},
        vacaciones={n.id: nomina.dias_de_vacaciones(s, n) for n in nominas},
        tipos_descuento=DESCUENTOS_NOMINA, avisos={n.id: nomina.avisos_de(s, n) for n in nominas},
        salario_pila={n.id: nomina.salario_segun_pila(s, n) for n in nominas},
        retencion={n.id: nomina.requiere_retencion(s, n) for n in nominas}, fecha_mes=fin_de_mes(periodo),
        planillas=s.query(PlanillaPila).filter_by(periodo_pension=periodo).order_by(PlanillaPila.fecha).all(),
        provisional=nomina.valores_provisionales(s, anio),
        auxilios={n.id: nomina.valor_auxilio(s, n) for n in nominas},
        derecho={n.id: nomina.tiene_derecho_auxilio(s, n) for n in nominas},
        auxilio_anio=nomina.auxilio_transporte(s, anio), smmlv=nomina.smmlv(s, anio),
        bancos=s.query(Banco).filter_by(activo=True).order_by(Banco.id).all(), hoy=date.today(),
        bloqueado=bool(tope) and fin_de_mes(periodo) <= tope, tope=tope,
        otros_empleados=[e for e in s.query(Empleado).filter_by(activo=True) if e.id not in con_nomina],
        tot={k: sum((getattr(n, k) for n in nominas), CERO)
             for k in ("salario", "adicionales", "deducciones", "neto")},
        pagado=sum((n.pago_valor or CERO for n in nominas), CERO))


def _accion(s, periodo, accion, n):
    from ..formato import pesos
    if accion == "auxilio":
        if n is None:
            raise ValueError("Empleado no válido.")
        if any(l.concepto == "auxilio_transporte" for l in n.lineas):
            raise ValueError("Ese empleado ya tiene el subsidio de transporte del mes.")
        valor = nomina.valor_auxilio(s, n)
        n.lineas.append(LineaNomina(concepto="auxilio_transporte", valor=valor,
                                    descripcion=nomina.texto_auxilio(n.dias_auxilio)))
        n.sin_auxilio = False
        s.flush()
        contab.contabilizar_nomina(s, n)
        return f"Subsidio de transporte de {pesos(valor)} agregado a {n.empleado.nombre}."
    if accion == "agregar":
        if n is None:
            raise ValueError("Empleado no válido.")
        concepto = request.form.get("concepto", "")
        if concepto not in CONCEPTOS_NOMINA:
            raise ValueError("Seleccione el concepto del pago.")
        valor = dinero("valor")
        if valor <= 0:
            raise ValueError("El valor del pago debe ser mayor que cero.")
        n.lineas.append(LineaNomina(concepto=concepto, valor=valor,
                                    descripcion=(request.form.get("descripcion", "").strip()[:160] or None)))
        s.flush()
        contab.contabilizar_nomina(s, n)
        if concepto in prestaciones.CONCEPTOS:
            prestaciones.recontabilizar(s, n.fecha, n.empleado_id)
        if concepto == "cesantias":
            flash(AVISO_CESANTIAS, "adv")
        return f"{CONCEPTOS_NOMINA[concepto][0]} de {pesos(valor)} agregado a {n.empleado.nombre}."
    if accion == "quitar_linea":
        l = s.get(LineaNomina, request.form.get("linea_id", type=int) or 0)
        if l is None or n is None or l.nomina_id != n.id:
            raise ValueError("El pago no existe.")
        if l.concepto == "auxilio_transporte":
            n.sin_auxilio = True  # no se vuelve a proponer en este mes
        n.lineas.remove(l)
        s.delete(l)
        s.flush()
        contab.contabilizar_nomina(s, n)
        if l.concepto in prestaciones.CONCEPTOS:
            prestaciones.recontabilizar(s, n.fecha, n.empleado_id)
        return "Pago adicional eliminado."
    if accion == "descontar":
        if n is None:
            raise ValueError("Empleado no válido.")
        concepto = request.form.get("concepto", "")
        if concepto not in DESCUENTOS_NOMINA:
            raise ValueError("Seleccione el tipo de descuento.")
        valor = dinero("valor")
        if valor <= 0:
            raise ValueError("El valor del descuento debe ser mayor que cero.")
        if valor > n.neto:
            raise ValueError(f"El descuento es mayor que el neto a pagar ({pesos(n.neto)}).")
        n.descuentos.append(DescuentoNomina(concepto=concepto, valor=valor,
                                            descripcion=(request.form.get("descripcion", "").strip()[:160] or None)))
        s.flush()
        contab.contabilizar_nomina(s, n)
        return f"{DESCUENTOS_NOMINA[concepto][0]}: {pesos(valor)} descontados a {n.empleado.nombre}."
    if accion == "quitar_descuento":
        x = s.get(DescuentoNomina, request.form.get("descuento_id", type=int) or 0)
        if x is None or n is None or x.nomina_id != n.id:
            raise ValueError("El descuento no existe.")
        n.descuentos.remove(x)
        s.flush()
        contab.contabilizar_nomina(s, n)
        return "Descuento eliminado."
    if accion == "recalcular":
        if n is None:
            raise ValueError("Empleado no válido.")
        nomina.recalcular(s, n)
        return f"Nómina de {n.empleado.nombre} calculada de nuevo con la PILA del mes."
    if accion == "salario_base":
        valor = nomina.salario_segun_pila(s, n) if n is not None else None
        if valor is None:
            raise ValueError("El salario de la ficha ya es el de la PILA.")
        n.empleado.salario = valor
        s.flush()
        return f"El salario mensual de {n.empleado.nombre} quedó en {pesos(valor)}."
    if accion == "editar":
        if n is None:
            raise ValueError("Empleado no válido.")
        dias_antes, antes = n.dias_auxilio, (n.dias, n.salario, n.salud, n.pension)
        n.salario, n.salud, n.pension = dinero("salario"), dinero("salud"), dinero("pension")
        n.dias = entero_requerido("dias", "Indique los días trabajados.")
        if not 0 < n.dias <= 31 or n.salario < 0 or n.salud < 0 or n.pension < 0:
            raise ValueError("Revise los días y los valores.")
        if request.form.get("dias_sin_auxilio") is not None:
            sin, vacaciones = (request.form.get(k, type=int) or 0 for k in ("dias_sin_auxilio", "dias_vacaciones"))
            if not (0 <= sin <= n.dias and 0 <= vacaciones <= n.dias):
                raise ValueError("Los días sin subsidio y los de vacaciones no pueden ser más que los días del mes.")
            n.dias_sin_auxilio = sin
            if vacaciones != nomina.dias_de_vacaciones(s, n):
                n.dias_vacaciones = vacaciones
        if n.planilla_id and antes != (n.dias, n.salario, n.salud, n.pension):
            n.ajustada = True  # otra planilla del mismo mes sumará su diferencia sin borrar este ajuste
        nomina.ajustar_auxilio(s, n, dias_antes)
        s.flush()
        contab.contabilizar_nomina(s, n)
        return f"Nómina de {n.empleado.nombre} actualizada."
    if accion in ("pagar", "pagar_todos"):
        banco_id = entero_requerido("banco_id", "Seleccione el banco desde el que pagó.")
        if s.get(Banco, banco_id) is None:
            raise ValueError("Seleccione el banco desde el que pagó.")
        fecha = fecha_arg("fecha")
        if fecha is None:
            raise ValueError("Indique la fecha del pago.")
        del_mes = s.query(NominaEmpleado).filter_by(periodo=periodo).all()
        pendientes = [x for x in del_mes if not x.pago_fecha]
        # En cero (licencia no remunerada todo el mes) no hay nada que pagar
        objetivo = [n] if accion == "pagar" else [x for x in pendientes if x.neto > 0]
        negativos = [x.empleado.nombre for x in pendientes if x.neto < 0] if accion == "pagar_todos" else []
        aviso = f"{', '.join(negativos)}: neto negativo; revise los descuentos." if negativos else ""
        if accion == "pagar" and n is None:
            raise ValueError("Empleado no válido.")
        if not objetivo and pendientes:
            raise ValueError(f"No queda nada por pagar en el mes. {aviso}".strip())
        if not objetivo:
            distintos = [x.empleado.nombre for x in del_mes if x.pago_valor != x.neto]
            raise ValueError("Todos los empleados ya tienen un pago registrado." + (
                f" El de {', '.join(distintos)} es distinto del neto: corríjalo en «Pago y ajustes»." if distintos else ""))
        for x in objetivo:
            valor = dinero("valor") if accion == "pagar" and request.form.get("valor") else x.neto
            if valor <= 0:
                raise ValueError(f"El neto a pagar de {x.empleado.nombre} no es positivo.")
            antes = (x.pago_valor, x.pago_banco_id, x.pago_fecha)
            x.pago_fecha, x.pago_banco_id, x.pago_valor = fecha, banco_id, valor
            s.flush()
            bancos.exigir_sin_conciliar(s, "pagonomina", x.id, antes, (valor, banco_id, fecha), fecha_antes=antes[2])
            contab.contabilizar_pago_nomina(s, x)
        if aviso:
            flash(f"No se registró el pago de {aviso}", "adv")
        return f"Pago registrado a {len(objetivo)} empleado(s)."
    if accion == "anular_pago":
        if n is None or not n.pago_fecha:
            raise ValueError("Ese pago no existe.")
        bancos.liberar(s, "pagonomina", n.id)
        n.pago_fecha = n.pago_banco_id = n.pago_valor = None
        s.flush()
        contab.contabilizar_pago_nomina(s, n)
        return f"Se quitó el pago de {n.empleado.nombre}."
    if accion == "agregar_empleado":
        e = s.get(Empleado, request.form.get("empleado_id", type=int) or 0)
        if e is None:
            raise ValueError("Seleccione el empleado.")
        if s.query(NominaEmpleado).filter_by(empleado_id=e.id, periodo=periodo).first():
            raise ValueError("Ese empleado ya está en la nómina del mes.")
        _exigir_valores_del_anio(s, periodo)
        if nomina.crear_a_mano(s, e, periodo) is None:
            raise ValueError(f"{e.nombre} ingresó el {e.fecha_ingreso:%d/%m/%Y}, después de ese mes.")
        return f"{e.nombre} agregado a la nómina del mes."
    if accion == "eliminar":
        if n is None:
            raise ValueError("Empleado no válido.")
        if n.pago_fecha:
            raise ValueError("Quite primero el pago registrado.")
        if n.planilla_id:
            raise ValueError("Esta nómina sale de una PILA registrada; elimine la planilla si ya no corresponde.")
        fecha, empleado_id = n.fecha, n.empleado_id
        contab.borrar_asientos(s, f"nomina:{n.id}")
        s.delete(n)
        s.flush()
        prestaciones.recontabilizar(s, fecha, empleado_id)
        return "Nómina del empleado eliminada."
    raise ValueError("Acción no reconocida.")


@bp.route("/<periodo>/desprendible/<int:id>")
def desprendible(periodo, id):
    s = Session()
    n = s.get(NominaEmpleado, id)
    if n is None or n.periodo != _periodo_valido(periodo):
        abort(404)
    pdf = exportar.desprendible_pdf(exportar._empresa_dict(s), n, nombre_periodo(periodo))
    return descargar(pdf, f"Desprendible_{periodo}_{n.empleado.documento}.pdf", "application/pdf")


# ------------------------------------------------------------------ prestaciones sociales

@bp.route("/prestaciones")
def prestaciones_anio():
    s = Session()
    anio, hoy = anio_arg(), date.today()
    corte = min(hoy, date(anio, 12, 31))
    empleados = prestaciones.resumen(s, anio, corte) if anio <= hoy.year else []
    pagos = (s.query(PagoPrestacion).options(selectinload(PagoPrestacion.empleado).selectinload(Empleado.tercero),
                                             selectinload(PagoPrestacion.banco), selectinload(PagoPrestacion.fondo))
             .filter_by(anio=anio).order_by(PagoPrestacion.fecha.desc(), PagoPrestacion.id.desc()).all())
    renglones = [r for _, lista, _ in empleados for r in lista]
    return render_template("nomina/prestaciones.html", anio=anio, corte=corte, empleados=empleados, pagos=pagos,
                           tot={k: sum((getattr(r, k) for r in renglones), CERO) for k in ("causado", "pagado", "pendiente")},
                           proximo=min((r.limite for r in renglones if r.limite and r.pendiente), default=None),
                           provisional=nomina.valores_provisionales(s, anio),
                           conciliados={i for t, i in bancos._ya_conciliados(s) if t == "pagoprestacion"},
                           tope=contab.periodo_bloqueado_hasta(s), cerrado=contab.anio_cerrado(s, anio))


@bp.route("/prestaciones/pago", methods=["GET", "POST"])
def pago_prestacion():
    s = Session()
    v = request.form if request.method == "POST" else request.args
    e = s.get(Empleado, v.get("empleado_id", type=int) or 0) or abort(404)
    concepto, anio = v.get("concepto", ""), v.get("anio", type=int) or 0
    semestre = v.get("semestre", type=int) if concepto == "prima" else None
    if (concepto not in prestaciones.CONCEPTOS or not 2000 <= anio <= 2100
            or (concepto == "prima") != (semestre in (1, 2))):
        abort(404)
    hoy = date.today()
    renglon = next((r for r in prestaciones.calcular(s, e, anio, min(hoy, date(anio, 12, 31)))[0]
                    if (r.concepto, r.semestre) == (concepto, semestre)), None)
    if request.method == "POST":
        try:
            p = PagoPrestacion(empleado=e, concepto=concepto, anio=anio, semestre=semestre)
            _llenar_pago_prestacion(s, p)
            with contab.bloqueo_movido(s, [p.fecha], bool(request.form.get("mover_bloqueo"))):
                prestaciones.registrar_pago(s, p)
            s.commit()
            flash(f"Pago registrado: {p.nombre}, {e.nombre}.", "ok")
            return redirect(url_for("nomina.prestaciones_anio", anio=anio))
        except Exception as ex:  # noqa: BLE001
            s.rollback()
            flash(f"No se pudo guardar: {explicar(ex)}", "error")
            e = s.get(Empleado, e.id)
    anterior = (s.query(PagoPrestacion).filter(PagoPrestacion.empleado_id == e.id, PagoPrestacion.fondo_id.isnot(None))
                .order_by(PagoPrestacion.fecha.desc()).first())
    de_pension = {i for (i,) in s.query(LineaPila.tercero_id).filter_by(subsistema="pension")}
    fondos = sorted(s.query(Tercero).filter(Tercero.es_proveedor.is_(True) | Tercero.id.in_(de_pension)),
                    key=lambda t: (t.id not in de_pension, t.nombre))
    return render_template("nomina/pago_prestacion.html", e=e, r=renglon, concepto=concepto, anio=anio, semestre=semestre,
                           nombre=prestaciones.CONCEPTOS[concepto], v=request.form if request.method == "POST" else {},
                           fondos=fondos, fondo_id=anterior.fondo_id if anterior else None, aviso_cesantias=AVISO_CESANTIAS,
                           bancos=s.query(Banco).filter_by(activo=True).order_by(Banco.id).all(),
                           tope=contab.periodo_bloqueado_hasta(s))


def _llenar_pago_prestacion(s, p):
    p.fecha, p.valor = fecha_arg("fecha"), dinero("valor")
    if p.fecha is None:
        raise ValueError("Indique la fecha del pago.")
    if p.fecha.year < p.anio:
        raise ValueError(f"La fecha del pago es anterior a {p.anio}, el año al que corresponde la prestación.")
    if p.valor <= 0:
        raise ValueError("El valor del pago debe ser mayor que cero.")
    p.banco = s.get(Banco, request.form.get("banco_id", type=int) or 0)
    if p.banco is None:
        raise ValueError("Seleccione el banco desde el que pagó.")
    soporte = request.files.get("soporte")
    if p.concepto == "cesantias" and request.form.get("destino") == "directo":
        p.motivo = request.form.get("motivo", "").strip()[:200]
        if not p.motivo or soporte is None or not soporte.filename:
            raise ValueError("Para registrar cesantías pagadas directamente al trabajador escriba el motivo y adjunte el "
                             "soporte.")
    elif p.concepto == "cesantias":
        fondo = request.form.get("fondo_id", "")
        if fondo == "nuevo":
            nit, _, dv = re.sub(r"[^\d-]", "", request.form.get("nuevo_nit", "")).partition("-")
            nombre = request.form.get("nuevo_nombre", "").strip().upper()[:200]
            if not nit or not nombre:
                raise ValueError("Escriba el NIT y el nombre del fondo de cesantías.")
            p.fondo = s.query(Tercero).filter_by(nit=nit).one_or_none()
            if p.fondo is None:
                p.fondo = Tercero(nit=nit, dv=dv[:1] or None, nombre=nombre, tipo_doc="31", es_proveedor=True)
        else:
            p.fondo = s.get(Tercero, int(fondo)) if fondo.isdecimal() else None
        if p.fondo is None:
            raise ValueError("Elija el fondo donde consignó las cesantías.")
    p.soporte_archivo = archivos.guardar_upload("nomina", soporte)


@bp.route("/prestaciones/<int:id>/eliminar", methods=["POST"])
def eliminar_pago_prestacion(id):
    s = Session()
    p = s.get(PagoPrestacion, id) or abort(404)
    anio = p.anio
    try:
        with contab.bloqueo_movido(s, [p.fecha], bool(request.form.get("mover_bloqueo"))):
            prestaciones.eliminar_pago(s, p)
        s.commit()
        flash("Pago eliminado.", "ok")
    except Exception as e:  # noqa: BLE001
        s.rollback()
        flash(f"No se pudo eliminar: {explicar(e)}", "error")
    return redirect(url_for("nomina.prestaciones_anio", anio=anio))


# ------------------------------------------------------------------ empleados

@bp.route("/empleados", methods=["GET", "POST"])
def empleados():
    s = Session()
    if request.method == "POST":
        try:
            tipo_doc = request.form.get("tipo_doc", "13")
            # Los pasaportes y otros documentos extranjeros llevan letras
            documento = re.sub(r"\D" if tipo_doc == "13" else r"[^A-Z0-9]", "",
                               request.form.get("documento", "").upper())
            nombre = request.form.get("nombre", "").strip().upper()
            if not documento or not nombre:
                raise ValueError("Indique el documento y el nombre del empleado.")
            existente = (s.query(Empleado).join(Empleado.tercero).filter(Tercero.nit == documento)).first()
            if existente is not None:
                flash(f"El documento {documento} ya es de {existente.nombre}; cambie sus datos en esta ficha.", "info")
                return redirect(url_for("nomina.empleado", id=existente.id))
            salario = salario_valido()
            e = nomina.empleado_por_documento(s, documento, nombre, tipo_doc)
            e.salario, e.salario_integral = salario, bool(request.form.get("salario_integral"))
            e.cargo = request.form.get("cargo", "").strip()[:80] or None
            e.fecha_ingreso = fecha_arg("fecha_ingreso")
            s.commit()
            flash(f"Empleado {e.nombre} registrado.", "ok")
        except Exception as ex:  # noqa: BLE001
            s.rollback()
            flash(f"No se pudo guardar: {explicar(ex)}", "error")
        return redirect(url_for("nomina.empleados"))
    lista = (s.query(Empleado).options(selectinload(Empleado.tercero)).all())
    lista.sort(key=lambda e: (not e.activo, e.nombre))
    ultimos = {}
    for n in s.query(NominaEmpleado).order_by(NominaEmpleado.periodo):
        ultimos[n.empleado_id] = n.periodo
    return render_template("nomina/empleados.html", empleados=lista, ultimos=ultimos, nombre_periodo=nombre_periodo)


@bp.route("/empleados/<int:id>", methods=["GET", "POST"])
def empleado(id):
    s = Session()
    e, volver = s.get(Empleado, id) or abort(404), destino_seguro(request.args.get("volver"), "")
    if request.method == "POST":
        try:
            integral_antes = bool(e.salario_integral)
            e.tercero.nombre = request.form.get("nombre", e.tercero.nombre).strip().upper() or e.tercero.nombre
            e.activo = request.form.get("activo") is not None
            e.salario, e.salario_integral = salario_valido(e.activo), bool(request.form.get("salario_integral"))
            e.cargo = request.form.get("cargo", "").strip()[:80] or None
            e.fecha_ingreso, e.fecha_retiro = fecha_arg("fecha_ingreso"), fecha_arg("fecha_retiro")
            if e.fecha_ingreso and e.fecha_retiro and e.fecha_retiro < e.fecha_ingreso:
                raise ValueError("La fecha de retiro es anterior a la de ingreso.")
            e.con_auxilio = request.form.get("con_auxilio") is not None
            e.participa_actividad = request.form.get("participa_actividad") is not None
            s.commit()
            flash("Empleado actualizado.", "ok")
            guardado = True
            if e.salario_integral != integral_antes:
                flash("Cambió la marca de salario integral: en los meses que ya tienen PILA use «Volver a calcular con la "
                      "PILA» para aplicarla.", "info")
        except Exception as ex:  # noqa: BLE001
            s.rollback()
            flash(f"No se pudo guardar: {explicar(ex)}", "error")
            guardado = False
        return redirect(volver if guardado and volver else url_for("nomina.empleado", id=id, volver=volver or None))
    historial = (s.query(NominaEmpleado).options(selectinload(NominaEmpleado.lineas))
                 .filter_by(empleado_id=e.id).order_by(NominaEmpleado.periodo.desc()).all())
    return render_template("nomina/empleado.html", e=e, volver=volver, historial=historial, nombre_periodo=nombre_periodo,
                           tot={k: sum((getattr(n, k) for n in historial), CERO)
                                for k in ("salario", "adicionales", "deducciones", "neto")})
