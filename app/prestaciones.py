"""Prestaciones sociales: cesantías, intereses sobre cesantías, prima y vacaciones de cada empleado.

Se calculan con las nóminas registradas y la ficha, en años de 360 días (cada mes, 30):
- cesantías = (salario + subsidio de transporte) × días ÷ 360, con el último salario si no cambió en los tres últimos
  meses y, si cambió, con el promedio del año;
- intereses = cesantías × días × 12 % ÷ 360;
- prima = (salario promedio del semestre + subsidio de transporte) × días del semestre ÷ 360;
- vacaciones = salario × días ÷ 720, sin el subsidio.
El subsidio entra con su valor mensual completo, aunque algún mes se haya pagado por menos días. Con salario integral solo
hay vacaciones. Son valores de referencia: al registrar un pago se puede escribir otro.

El gasto queda en el año en que se causa: lo pagado en el mismo año va directo al gasto y el cierre del año deja lo que
falte como cuenta por pagar (asiento `prestaciones:<año>`), que cancelan los pagos de ese año hechos en los siguientes.
"""
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy.orm import selectinload

from . import calendario, contab, nomina
from .formato import pesos
from .models import CERO, CONCEPTOS_NOMINA, Asiento, Empleado, LineaNomina, NominaEmpleado, PagoPrestacion, fin_de_mes

CONCEPTOS = {"cesantias": "Cesantías", "intereses_cesantias": "Intereses sobre cesantías", "prima": "Prima de servicios",
             "vacaciones": "Vacaciones"}
MESES = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")


def dias_360(desde, hasta):
    """Días entre dos fechas, ambas incluidas, con meses de 30 días."""
    if hasta < desde:
        return 0
    fin = 30 if (hasta + timedelta(days=1)).day == 1 else hasta.day
    return (hasta.year - desde.year) * 360 + (hasta.month - desde.month) * 30 + fin - min(desde.day, 30) + 1


def fecha_limite(concepto, anio, semestre=None):
    """Estos plazos no se corren: si el último día no es hábil, se paga el hábil anterior."""
    if concepto == "vacaciones":
        return None
    return calendario.habil_anterior({"cesantias": date(anio + 1, 2, 14), "intereses_cesantias": date(anio + 1, 1, 31),
                                      "prima": date(anio, 6, 30) if semestre == 1 else date(anio, 12, 20)}[concepto])


@dataclass
class Renglon:
    """Una prestación de un empleado en un año (la prima, por semestre)."""
    empleado: Empleado
    concepto: str
    anio: int
    dias: int
    causado: Decimal
    formula: str
    semestre: int | None = None
    desde: date | None = None
    hasta: date | None = None
    pagado: Decimal = CERO           # pagos, líneas de la nómina y vacaciones disfrutadas
    pagado_en_el_anio: Decimal = CERO  # de lo anterior, lo que ya es gasto del mismo año
    limite: date | None = None
    notas: list = field(default_factory=list)

    @property
    def nombre(self):
        return CONCEPTOS[self.concepto] + (f", {self.semestre}.º semestre" if self.semestre else "")

    @property
    def pendiente(self):
        return max(self.causado - self.pagado, CERO)


# ------------------------------------------------------------------ cálculo

def _salarios(e, nominas, desde, hasta):
    """[(periodo, salario de 30 días, días, ¿con nómina?)] de cada mes. Sin nómina se usa el salario de la ficha; un mes
    sin salario (licencia no remunerada) no cuenta."""
    res, mes = [], desde.replace(day=1)
    while mes <= hasta:
        periodo = f"{mes:%Y-%m}"
        fin, n = fin_de_mes(periodo), nominas.get(periodo)
        if n is None:
            if e.salario:
                res.append((periodo, e.salario, dias_360(max(mes, desde), min(fin, hasta)), False))
        elif n.salario > 0 and n.dias:
            dias = min(n.dias, 30)
            res.append((periodo, n.salario * 30 / dias, dias, True))
        mes = fin + timedelta(days=1)
    return res


def _salario_base(salarios, promediar=False):
    """(salario mensual, cómo se obtuvo). El último si no varió en los tres últimos meses; si varió, o si se pide, el
    promedio."""
    ultimos = [v for _, v, _, _ in salarios[-3:]]
    ultimo = contab.redondear(ultimos[-1], "1")
    valores = [v for _, v, _, _ in salarios] if promediar else ultimos
    if max(valores) - min(valores) <= nomina.TOLERANCIA:
        return ultimo, "salario mensual"
    total = sum((v * d_ for _, v, d_, _ in salarios), CERO) / sum(d_ for _, _, d_, _ in salarios)
    return contab.redondear(total, "1"), "promedio del semestre" if promediar else "promedio del año, porque el salario cambió"


def _auxilio(session, e, salario, anio):
    tope = 2 * nomina.smmlv(session, anio) + nomina.TOLERANCIA
    return nomina.auxilio_transporte(session, anio) if e.con_auxilio and salario <= tope else CERO


def anio_de_linea(n, concepto, e):
    """Año al que corresponde una prestación pagada con la nómina de un mes: las cesantías y sus intereses que van en
    enero o febrero son del año anterior, salvo que el empleado haya ingresado o se haya retirado en ese mismo año."""
    anio, mes = int(n.periodo[:4]), int(n.periodo[5:7])
    propio = any(f is not None and f.year == anio for f in (e.fecha_ingreso, e.fecha_retiro))
    return anio - 1 if concepto in ("cesantias", "intereses_cesantias") and mes <= 2 and not propio else anio


def _pagado(e, nominas, pagos, concepto, anio, semestre=None):
    """(total pagado, pagado dentro del año): pagos registrados y líneas de la nómina. La prima de una nómina de julio
    es la del primer semestre."""
    valores = [(p.fecha.year, p.valor) for p in pagos
               if p.concepto == concepto and p.anio == anio and semestre in (None, p.semestre)]
    for n in nominas.values():
        for l in n.lineas:
            if (l.concepto == concepto and anio_de_linea(n, concepto, e) == anio
                    and semestre in (None, 1 if int(n.periodo[5:7]) <= 7 else 2)):
                valores.append((int(n.periodo[:4]), l.valor))
    return sum((v for _, v in valores), CERO), sum((v for a, v in valores if a <= anio), CERO)


def _vacaciones_disfrutadas(session, nominas, anio):
    """Días de vacaciones ya disfrutados en el año: su pago está dentro del salario del mes."""
    return sum(nomina.dias_de_vacaciones(session, n) for n in nominas.values() if n.periodo[:4] == str(anio))


def calcular(session, e, anio, corte):
    """(renglones, por qué no se pudo calcular) de un empleado, causados hasta `corte`. La prima de un semestre en curso
    se muestra completa, que es como se paga."""
    if e.fecha_ingreso is None:
        return [], "falta la fecha de ingreso"
    if not e.activo and e.fecha_retiro is None:
        return [], "está retirado y falta la fecha de retiro"
    inicio, limite = max(date(anio, 1, 1), e.fecha_ingreso), min(e.fecha_retiro or date.max, date(anio, 12, 31))
    fin = min(limite, corte)
    if fin < inicio:
        return [], None
    nominas = {n.periodo: n for n in session.query(NominaEmpleado).options(selectinload(NominaEmpleado.lineas))
               .filter_by(empleado_id=e.id)}
    pagos = session.query(PagoPrestacion).filter_by(empleado_id=e.id).all()
    salarios = _salarios(e, nominas, inicio, fin)
    if not salarios:
        return [], "falta el salario mensual"
    res = []

    def agregar(concepto, dias, causado, formula, notas, semestre=None, desde=inicio, hasta=fin):
        total, en_el_anio = _pagado(e, nominas, pagos, concepto, anio, semestre)
        res.append(Renglon(e, concepto, anio, dias, contab.redondear(causado, "1"), formula, semestre, desde, hasta, total,
                           en_el_anio, fecha_limite(concepto, anio, semestre), notas))

    def faltantes(lista):
        sin = [MESES[int(p[5:7]) - 1] for p, _, _, registrada in lista if not registrada]
        return [f"Sin nómina en {', '.join(sin)}: se usó el salario de la ficha."] if sin else []

    dias = dias_360(inicio, fin)
    salario, origen = _salario_base(salarios)
    if not e.salario_integral:
        auxilio = _auxilio(session, e, salario, anio)
        base = salario + auxilio
        texto = f"{pesos(salario)} ({origen})" + (f" + {pesos(auxilio)} de subsidio de transporte" if auxilio else "")
        cesantias = contab.redondear(base * dias / 360, "1")
        agregar("cesantias", dias, cesantias, f"({texto}) × {dias} días ÷ 360" if auxilio else f"{texto} × {dias} días ÷ 360",
                faltantes(salarios))
        agregar("intereses_cesantias", dias, cesantias * dias * 12 / 36000,
                f"{pesos(cesantias)} de cesantías × {dias} días × 12 % ÷ 360", [])
        for semestre, (d1, d2) in enumerate(((date(anio, 1, 1), date(anio, 6, 30)), (date(anio, 7, 1), date(anio, 12, 31))), 1):
            desde, hasta = max(d1, inicio), min(d2, limite)
            if hasta < desde or desde > corte:
                continue
            lista = _salarios(e, nominas, desde, hasta if hasta <= corte else max(corte, desde))
            if not lista:
                continue
            s_prima, origen_p = _salario_base(lista, promediar=True)
            aux_prima, d_prima = _auxilio(session, e, s_prima, anio), dias_360(desde, hasta)
            texto = f"{pesos(s_prima)} ({origen_p})" + (f" + {pesos(aux_prima)} de subsidio de transporte" if aux_prima else "")
            notas = faltantes(lista)
            if hasta > corte:
                notas.append("Es el valor del semestre completo; si se retira antes, le corresponde menos.")
            agregar("prima", d_prima, (s_prima + aux_prima) * d_prima / 360,
                    f"({texto}) × {d_prima} días ÷ 360" if aux_prima else f"{texto} × {d_prima} días ÷ 360",
                    notas, semestre, desde, hasta)
    agregar("vacaciones", dias, salario * dias / 720, f"{pesos(salario)} ({origen}) × {dias} días ÷ 720", [])
    disfrutados = _vacaciones_disfrutadas(session, nominas, anio)
    if disfrutados:
        valor, v = contab.redondear(salario * disfrutados / 30, "1"), res[-1]
        v.pagado += valor
        v.pagado_en_el_anio += valor
        v.notas.append(f"Descuenta {disfrutados} día(s) de vacaciones disfrutadas en el año ({pesos(valor)}), que se pagaron "
                       "con el salario del mes.")
    return res, None


def _empleados(session, anio):
    """Los activos y los que se retiraron en el año o después, o que tienen nómina en él."""
    con_nomina = {i for (i,) in session.query(NominaEmpleado.empleado_id).filter(NominaEmpleado.periodo.like(f"{anio}-%"))}
    lista = [e for e in session.query(Empleado).options(selectinload(Empleado.tercero))
             if e.activo or e.id in con_nomina or (e.fecha_retiro and e.fecha_retiro.year >= anio)]
    return sorted(lista, key=lambda e: e.nombre)


def resumen(session, anio, corte):
    """[(empleado, renglones, por qué no se calculó)] de un año."""
    return [(e, *calcular(session, e, anio, corte)) for e in _empleados(session, anio)]


def causadas(session, anio):
    return session.query(Asiento.id).filter_by(origen=f"prestaciones:{anio}").first() is not None


def anterior_sin_causar(session, hoy):
    """¿Lo que quedó por pagar del año anterior hay que calcularlo, porque todavía no está en la contabilidad? Pasado
    febrero, solo si ese año se llevó en el programa (tiene nóminas) y no se cerró sin causarlas."""
    anio = hoy.year - 1
    if causadas(session, anio):
        return False
    return hoy.month <= 2 or not contab.anio_cerrado(session, anio) and session.query(NominaEmpleado.id).filter(
        NominaEmpleado.periodo.like(f"{anio}-%")).first() is not None


def por_pagar(session, hoy):
    """Prestaciones con fecha límite que faltan por pagar: la prima del año en curso y lo que quedó del año anterior. Para
    avisos y propuestas de conciliación."""
    res = []
    for anio in (hoy.year - 1, hoy.year):
        if anio < hoy.year and not causadas(session, anio) and not anterior_sin_causar(session, hoy):
            continue  # un año viejo que nunca se llevó en el programa no es una deuda
        for _, renglones, _ in resumen(session, anio, min(hoy, date(anio, 12, 31))):
            res += [r for r in renglones if r.pendiente and r.limite and (anio < hoy.year or r.concepto == "prima")]
    return sorted(res, key=lambda r: r.limite)


def fechas_pagadas(session, vencimientos, hoy):
    """Las fechas laborales del calendario cuyas prestaciones ya están pagadas del todo en el programa. Si a algún
    empleado le falta un dato y no se pudo calcular, la fecha se sigue avisando."""
    conceptos = {calendario.INTERESES: "intereses_cesantias", calendario.CESANTIAS: "cesantias", calendario.PRIMA: "prima"}
    pagadas, anios = [], {}
    for v in vencimientos:
        m, concepto = re.search(r"\d{4}$", v.periodo or ""), conceptos.get(v.obligacion)
        if v.cumplido or not m or not concepto:
            continue
        anio = int(m[0])
        if anio not in anios:
            anios[anio] = resumen(session, anio, min(hoy, date(anio, 12, 31)))
        semestre = (1 if v.periodo.startswith("Primer") else 2) if concepto == "prima" else None
        renglones = [r for _, lista, _ in anios[anio] for r in lista if (r.concepto, r.semestre) == (concepto, semestre)]
        if renglones and not any(r.pendiente for r in renglones) and not any(motivo for _, _, motivo in anios[anio]):
            pagadas.append(v)
    return pagadas


# ------------------------------------------------------------------ causación del año y pagos

def causacion(session, anio):
    """(líneas del asiento, total por causar, avisos): lo que el año deja por pagar de cada prestación, es decir, lo
    causado menos lo que se pagó en el mismo año. En las vacaciones, si se disfrutaron o pagaron más días de los del año,
    la diferencia rebaja lo que venía por pagar de años anteriores."""
    lineas, total, avisos, fin = [], CERO, [], date(anio, 12, 31)
    for e, renglones, motivo in resumen(session, anio, fin):
        if motivo:
            avisos.append(f"{e.nombre}: {motivo}")
        for concepto, nombre in CONCEPTOS.items():
            valor = sum((r.causado - r.pagado_en_el_anio for r in renglones if r.concepto == concepto), CERO)
            if valor < 0:
                valor = CERO if concepto != "vacaciones" else -min(-valor, max(contab.saldo_prestacion(
                    session, concepto, e.tercero_id, fin), CERO))
            detalle = f"{nombre} {anio} {e.nombre}"[:120]
            lineas += [(CONCEPTOS_NOMINA[concepto][1], max(valor, CERO), max(-valor, CERO), e.tercero_id, detalle),
                       (contab.PASIVO_PRESTACIONES[concepto], max(-valor, CERO), max(valor, CERO), e.tercero_id, detalle)]
            total += valor
    return lineas, total, avisos


def causar_anual(session, anio, omitir=False):
    """Deja por pagar al 31 de diciembre las prestaciones del año que no se han pagado. Se puede repetir: rehace el mismo
    asiento. `omitir`: el usuario prefirió no causarlas en ese año. Devuelve (total, avisos)."""
    if contab.anio_cerrado(session, anio):
        raise contab.ErrorContable(f"El año {anio} ya está cerrado. Reábralo antes de causar las prestaciones.")
    lineas, total, avisos = ([], CERO, []) if omitir else causacion(session, anio)
    fin = date(anio, 12, 31)
    contab.guardar_asiento(session, origen=f"prestaciones:{anio}", tipo="NM", fecha=fin, tercero_id=None, forzar=True,
                           descripcion=f"Prestaciones sociales por pagar de {anio}", lineas=lineas)
    session.flush()
    recontabilizar(session, fin + timedelta(days=1))
    return total, avisos


def recontabilizar(session, desde, empleado_id=None):
    """Vuelve a repartir, en orden de fecha, los pagos de prestaciones desde un día entre lo que estaba por pagar y el
    gasto. Hace falta cuando cambia lo causado o se agrega o quita un pago anterior a otros. No toca años cerrados, y la
    fecha de bloqueo queda donde estaba: estos asientos no entran en ninguna declaración."""
    q = session.query(PagoPrestacion).filter(PagoPrestacion.fecha >= desde)
    qn = (session.query(NominaEmpleado).filter(NominaEmpleado.periodo >= f"{desde:%Y-%m}")
          .filter(NominaEmpleado.lineas.any(LineaNomina.concepto.in_(CONCEPTOS))))
    if empleado_id is not None:
        q, qn = q.filter_by(empleado_id=empleado_id), qn.filter_by(empleado_id=empleado_id)
    documentos = [(p.fecha, 0, p.id, f"pagoprestacion:{p.id}", contab.contabilizar_pago_prestacion, p) for p in q]
    documentos += [(n.fecha, 1, n.id, f"nomina:{n.id}", contab.contabilizar_nomina, n) for n in qn]
    documentos = sorted((x for x in documentos if not contab.anio_cerrado(session, x[0].year)), key=lambda x: x[:3])
    with contab.bloqueo_movido(session, [x[0] for x in documentos], True):
        for i, (_, _, _, _, contabilizar, documento) in enumerate(documentos):
            contabilizar(session, documento, sin=[x[3] for x in documentos[i + 1:]])


def registrar_pago(session, p):
    """Contabiliza un pago nuevo y vuelve a repartir los posteriores del mismo empleado."""
    session.add(p)
    session.flush()
    contab.contabilizar_pago_prestacion(session, p)
    recontabilizar(session, p.fecha, p.empleado_id)


def eliminar_pago(session, p):
    from . import bancos
    fecha, empleado_id = p.fecha, p.empleado_id
    contab.borrar_asientos(session, f"pagoprestacion:{p.id}")
    bancos.liberar(session, "pagoprestacion", p.id)
    session.delete(p)
    session.flush()
    recontabilizar(session, fecha, empleado_id)
