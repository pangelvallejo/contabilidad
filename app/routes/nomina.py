"""Nómina por empleado: salario tomado de la PILA, pagos adicionales (subsidio de transporte, vacaciones, prima,
cesantías, intereses de cesantías, bonificaciones) y pago desde el banco."""
import re
from datetime import date

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from sqlalchemy.orm import selectinload

from .. import bancos, contab, nomina
from ..db import Session
from ..models import (CERO, CONCEPTOS_NOMINA, DESCUENTOS_NOMINA, Banco, DescuentoNomina, Empleado, LineaNomina,
                      NominaEmpleado, PlanillaPila, Tercero, fin_de_mes)
from . import anio_arg, dinero, entero_requerido, explicar, fecha_arg

bp = Blueprint("nomina", __name__, url_prefix="/nomina")
MESES = ["Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre",
         "Noviembre", "Diciembre"]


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
    hoy = date.today()
    return render_template("nomina/lista.html", anio=anio, filas=filas, tot=tot,
                           empleados=s.query(Empleado).filter_by(activo=True).count(),
                           auxilio=nomina.auxilio_transporte(s, anio), smmlv=nomina.smmlv(s, anio),
                           provisional=nomina.valores_provisionales(s, anio),
                           periodo_sugerido=f"{hoy.year}-{hoy.month:02d}")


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


@bp.route("/nuevo", methods=["POST"])
def nuevo_mes():
    """Nómina de un mes que aún no tiene PILA (se paga antes de la planilla): salario base de los empleados activos y
    descuentos estimados del 4 % y 4 %. Cuando llegue la PILA de ese mes, sus valores reemplazan los estimados."""
    s = Session()
    periodo = _periodo_valido(request.form.get("periodo", ""))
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
        conceptos={k: v for k, v in CONCEPTOS_NOMINA.items() if k != "auxilio_transporte"},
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
                                    descripcion=nomina.texto_auxilio(n.dias)))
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
        return f"{CONCEPTOS_NOMINA[concepto][0]} de {pesos(valor)} agregado a {n.empleado.nombre}."
    if accion == "quitar_linea":
        l = s.get(LineaNomina, request.form.get("linea_id", type=int) or 0)
        if l is None or n is None or l.nomina_id != n.id:
            raise ValueError("El pago no existe.")
        n.lineas.remove(l)
        s.delete(l)
        s.flush()
        contab.contabilizar_nomina(s, n)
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
        dias_antes, antes = n.dias, (n.dias, n.salario, n.salud, n.pension)
        n.salario, n.salud, n.pension = dinero("salario"), dinero("salud"), dinero("pension")
        n.dias = entero_requerido("dias", "Indique los días trabajados.")
        if not 0 < n.dias <= 31 or n.salario < 0 or n.salud < 0 or n.pension < 0:
            raise ValueError("Revise los días y los valores.")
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
        contab.borrar_asientos(s, f"nomina:{n.id}")
        s.delete(n)
        return "Nómina del empleado eliminada."
    raise ValueError("Acción no reconocida.")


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
    e = s.get(Empleado, id) or abort(404)
    if request.method == "POST":
        try:
            integral_antes = bool(e.salario_integral)
            e.tercero.nombre = request.form.get("nombre", e.tercero.nombre).strip().upper() or e.tercero.nombre
            e.activo = request.form.get("activo") is not None
            e.salario, e.salario_integral = salario_valido(e.activo), bool(request.form.get("salario_integral"))
            e.cargo = request.form.get("cargo", "").strip()[:80] or None
            e.fecha_ingreso = fecha_arg("fecha_ingreso")
            s.commit()
            flash("Empleado actualizado.", "ok")
            if e.salario_integral != integral_antes:
                flash("Cambió la marca de salario integral: en los meses que ya tienen PILA use «Volver a calcular con la "
                      "PILA» para aplicarla.", "info")
        except Exception as ex:  # noqa: BLE001
            s.rollback()
            flash(f"No se pudo guardar: {explicar(ex)}", "error")
        return redirect(url_for("nomina.empleado", id=id))
    historial = (s.query(NominaEmpleado).options(selectinload(NominaEmpleado.lineas))
                 .filter_by(empleado_id=e.id).order_by(NominaEmpleado.periodo.desc()).all())
    return render_template("nomina/empleado.html", e=e, historial=historial, nombre_periodo=nombre_periodo,
                           tot={k: sum((getattr(n, k) for n in historial), CERO)
                                for k in ("salario", "adicionales", "deducciones", "neto")})
