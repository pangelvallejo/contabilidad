"""Libros, estados financieros, asientos manuales y PUC."""
import unicodedata
from datetime import date

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from .. import contab, exportar, reportes
from ..db import Session
from ..formato import entrada, pesos
from ..models import CERO, Asiento, Cuenta, Tercero
from . import POR_PAGINA, XLSX, a_pesos, descargar, documento_origen, explicar, fecha_arg, paginar, para_firma, periodo

bp = Blueprint("contabilidad", __name__, url_prefix="/contabilidad")


def _cuentas_movimiento(s):
    return s.query(Cuenta).filter_by(movimiento=True, activa=True).order_by(Cuenta.codigo).all()


def _simple(texto):
    """Texto sin tildes, mayúsculas ni espacios de más, para comparar nombres."""
    t = unicodedata.normalize("NFKD", texto or "")
    return " ".join("".join(c for c in t if not unicodedata.combining(c)).casefold().split())


def _cuenta_escrita(s, texto):
    """Cuenta de una línea del asiento manual: el campo con lista admite «11200501», «11200501 Bancolombia» o el
    nombre de la cuenta. El nombre exacto manda; si no lo hay, se acepta una parte del nombre que corresponda a una
    sola cuenta de movimiento."""
    texto = (texto or "").strip()
    if not texto:
        return ""
    primera = texto.split()[0]
    if primera.isdecimal():
        return primera
    buscado = _simple(texto)
    cuentas = _cuentas_movimiento(s)
    halladas = ([c for c in cuentas if _simple(c.nombre) == buscado]
                or [c for c in cuentas if buscado in _simple(c.nombre)])
    if len(halladas) > 1:
        opciones = ", ".join(f"{c.codigo} {c.nombre}" for c in halladas[:4])
        raise contab.ErrorContable(f"«{texto}» corresponde a varias cuentas: escriba el código de la que quiere usar "
                                   f"({opciones}{'…' if len(halladas) > 4 else ''}).")
    return halladas[0].codigo if halladas else texto


def _rotulo_tercero(t):
    """Texto único de un tercero en la lista del asiento: dos personas pueden llamarse igual, el NIT no se repite."""
    return f"{t.nombre} · {t.nit_completo}"


def _tercero_escrito(s, tid, texto, linea):
    """Tercero de una línea: el elegido en la lista (tid) o, si solo llegó el texto, el que le corresponde."""
    if tid.isdecimal():
        if s.get(Tercero, int(tid)) is None:
            raise contab.ErrorContable(f"El tercero de la línea {linea} ya no existe; elíjalo de nuevo.")
        return int(tid)
    texto = (texto or "").strip()
    if not texto:
        return None
    terceros, buscado = s.query(Tercero).all(), _simple(texto)
    halladas = ([t for t in terceros if buscado in (_simple(_rotulo_tercero(t)), t.nit, t.nit_completo)]
                or [t for t in terceros if _simple(t.nombre) == buscado])
    if len(halladas) > 1:
        raise contab.ErrorContable(f"En la línea {linea} hay más de un tercero llamado «{texto}»: elija en la lista el que "
                                   f"corresponde por su NIT ({', '.join(t.nit_completo for t in halladas[:4])}).")
    if not halladas:
        raise contab.ErrorContable(f"El tercero «{texto}» de la línea {linea} no existe: elíjalo de la lista o deje el "
                                   "campo vacío.")
    return halladas[0].id


def _lineas_escritas():
    """Las líneas del asiento tal como se escribieron, para volver a mostrarlas si no se pudo guardar."""
    campos = {k: request.form.getlist(k) for k in ("cuenta", "tercero", "tercero_txt", "detalle", "debito", "credito")}
    n = max((len(v) for v in campos.values()), default=0)
    return [{k: (v[i] if i < len(v) else "").strip() for k, v in campos.items()} for i in range(n)]


def _formulario_asiento(s, a, escritas):
    """Contenido del formulario: lo escrito si hubo un error, o el asiento guardado."""
    nombres = {c.codigo: c.nombre for c in _cuentas_movimiento(s)}
    if escritas is not None:
        rotulos = {str(t.id): _rotulo_tercero(t) for t in s.query(Tercero)}
        for l in escritas:
            l["tercero_txt"] = l["tercero_txt"] or rotulos.get(l["tercero"], "")
        lineas = escritas
        fecha, descripcion = request.form.get("fecha", ""), request.form.get("descripcion", "")
    else:
        lineas = [{"cuenta": m.cuenta, "tercero": m.tercero_id or "", "detalle": m.descripcion or "",
                   "tercero_txt": _rotulo_tercero(m.tercero) if m.tercero else "",
                   "debito": entrada(m.debito) if m.debito else "", "credito": entrada(m.credito) if m.credito else ""}
                  for m in (a.lineas if a else [])]
        fecha, descripcion = (a.fecha if a else date.today()).isoformat(), a.descripcion if a else ""
    for l in lineas:
        l["nombre"] = nombres.get(l["cuenta"], "")
    return {"fecha": fecha, "descripcion": descripcion, "lineas": lineas}


@bp.route("/diario")
def diario():
    s = Session()
    desde, hasta = periodo()
    tipo = request.args.get("tipo") or None
    consulta = reportes.consulta_diario(s, desde, hasta, tipo)
    if request.args.get("xlsx"):
        asientos = consulta.all()
        filas = [[a.fecha, f"{a.tipo}-{a.numero}", a.descripcion, m.cuenta, m.cuenta_rel.nombre,
                  m.tercero.nit if m.tercero else "", m.tercero.nombre if m.tercero else "", m.debito, m.credito]
                 for a in asientos for m in a.lineas]
        enc = ["Fecha", "Comprobante", "Descripción", "Cuenta", "Nombre cuenta", "NIT", "Tercero", "Débito", "Crédito"]
        return descargar(exportar.excel({"Libro diario": (enc, filas)}), f"libro_diario_{desde}_{hasta}.xlsx", XLSX)
    asientos, pagina, paginas = paginar(consulta)  # pagina en SQL: no carga todo el periodo para mostrar 100
    total_asientos = consulta.order_by(None).count() if paginas > 1 else len(asientos)
    return render_template("contabilidad/diario.html", asientos=asientos, desde=desde, hasta=hasta, tipo=tipo,
                           pagina=pagina, paginas=paginas, total_asientos=total_asientos,
                           primero=(pagina - 1) * POR_PAGINA + 1, tipos=contab.TIPOS_ASIENTO)


@bp.route("/mayor")
def mayor():
    s = Session()
    desde, hasta = periodo()
    cuenta = (request.args.get("cuenta") or "11").strip() or "11"
    if not cuenta.isdecimal():
        # El campo con lista de cuentas admite texto libre: «11200501 Bancolombia» o parte del nombre
        primera = cuenta.split()[0]
        hallada = None if primera.isdecimal() else (s.query(Cuenta).filter(Cuenta.nombre.ilike(f"%{cuenta}%"))
                                                    .order_by(Cuenta.codigo).first())
        cuenta = primera if primera.isdecimal() else (hallada.codigo if hallada else cuenta)
    tercero_id = request.args.get("tercero", type=int)
    c, inicial, filas, final = reportes.libro_mayor(s, cuenta, desde, hasta, tercero_id)
    if request.args.get("xlsx"):
        datos = [[m.asiento.fecha, f"{m.asiento.tipo}-{m.asiento.numero}", m.cuenta, m.asiento.descripcion,
                  m.tercero.nombre if m.tercero else "", m.debito, m.credito, saldo] for m, saldo in filas]
        enc = ["Fecha", "Comprobante", "Cuenta", "Descripción", "Tercero", "Débito", "Crédito", "Saldo"]
        return descargar(exportar.excel({"Mayor": (enc, datos)}), f"mayor_{cuenta}.xlsx", XLSX)
    return render_template("contabilidad/mayor.html", cuenta=c, codigo=cuenta, inicial=inicial, filas=filas,
                           final=final, desde=desde, hasta=hasta, cuentas=s.query(Cuenta).order_by(Cuenta.codigo).all(),
                           terceros=s.query(Tercero).order_by(Tercero.nombre).all(), tercero_id=tercero_id)


@bp.route("/balance-prueba")
def balance_prueba():
    s = Session()
    desde, hasta = periodo()
    nivel = request.args.get("nivel", type=int) or 8
    filas, tot_d, tot_c = reportes.balance_de_prueba(s, desde, hasta, nivel)
    if request.args.get("xlsx"):
        datos = [[f.cuenta.codigo, f.cuenta.nombre, f.saldo_inicial, f.debitos, f.creditos, f.saldo_final]
                 for f in filas]
        enc = ["Cuenta", "Nombre", "Saldo inicial", "Débitos", "Créditos", "Saldo final"]
        return descargar(exportar.excel({"Balance de prueba": (enc, datos)}), f"balance_prueba_{hasta}.xlsx", XLSX)
    if request.args.get("pdf"):
        cols = [("Cuenta", 20, "L"), ("Nombre", 59, "L"), ("Saldo inicial", 29, "R"), ("Débitos", 29, "R"),
                ("Créditos", 29, "R"), ("Saldo final", 29, "R")]
        datos = [{"celdas": [f.cuenta.codigo, f.cuenta.nombre, f.saldo_inicial, f.debitos, f.creditos, f.saldo_final],
                  "estilo": "grupo" if f.nivel <= 2 else ""} for f in filas]
        datos.append({"celdas": ["", "Sumas iguales", "", tot_d, tot_c, ""], "estilo": "total"})
        pdf = exportar.informe_pdf(exportar._empresa_dict(s), "Balance de prueba",
                                   f"Del {desde:%d/%m/%Y} al {hasta:%d/%m/%Y}", cols, datos, firmas=para_firma(s))
        return descargar(pdf, f"balance_prueba_{hasta}.pdf", "application/pdf")
    return render_template("contabilidad/balance_prueba.html", filas=filas, tot_d=tot_d, tot_c=tot_c, desde=desde,
                           hasta=hasta, nivel=nivel)


@bp.route("/resultados")
def resultados():
    s = Session()
    desde, hasta = periodo(hasta_hoy=True)
    er = reportes.estado_resultados(s, desde, hasta)
    if request.args.get("pdf"):
        filas = _filas_resultados(er)
        pdf = exportar.informe_pdf(exportar._empresa_dict(s), "Estado de resultados",
                                   f"Del {desde:%d/%m/%Y} al {hasta:%d/%m/%Y}", [("Concepto", 140, "L"), ("Valor", 45, "R")],
                                   filas, firmas=para_firma(s, [(desde, hasta)]))
        return descargar(pdf, f"estado_resultados_{hasta}.pdf", "application/pdf")
    return render_template("contabilidad/resultados.html", er=er, desde=desde, hasta=hasta,
                           por_causar=reportes.personal_por_causar(s, hasta))


def _filas_resultados(er):
    filas = [{"celdas": ["Ingresos operacionales", er["ingresos_op"]], "estilo": "grupo"}]
    filas += [[f"   {c.codigo} {c.nombre}", v] for c, v in er["det_ingresos_op"]]
    filas.append({"celdas": ["(−) Gastos operacionales de administración", er["gastos_admin"]], "estilo": "grupo"})
    filas += [[f"   {c.codigo} {c.nombre}", v] for c, v in er["det_gastos_admin"]]
    if er["gastos_ventas"]:
        filas.append({"celdas": ["(−) Gastos operacionales de ventas", er["gastos_ventas"]], "estilo": "grupo"})
        filas += [[f"   {c.codigo} {c.nombre}", v] for c, v in er["det_gastos_ventas"]]
    filas.append({"celdas": ["Utilidad operacional", er["utilidad_operacional"]], "estilo": "total"})
    if er["ingresos_no_op"]:
        filas.append({"celdas": ["(+) Ingresos no operacionales", er["ingresos_no_op"]], "estilo": "grupo"})
    if er["gastos_no_op"]:
        filas.append({"celdas": ["(−) Gastos no operacionales", er["gastos_no_op"]], "estilo": "grupo"})
    filas.append({"celdas": ["Utilidad antes de impuestos", er["antes_impuestos"]], "estilo": "total"})
    filas.append(["(−) Impuesto unificado SIMPLE", er["impuesto"]])
    filas.append({"celdas": ["Utilidad neta", er["utilidad_neta"]], "estilo": "total"})
    return filas


def _filas_balance(bg):
    filas = [{"celdas": ["ACTIVO", bg["activo"]], "estilo": "grupo"}]
    filas += [[f"   {c.codigo} {c.nombre}", v] for c, v in bg["det_activo"]]
    filas.append({"celdas": ["PASIVO", bg["pasivo"]], "estilo": "grupo"})
    filas += [[f"   {c.codigo} {c.nombre}", v] for c, v in bg["det_pasivo"]]
    filas.append({"celdas": ["PATRIMONIO", bg["total_patrimonio"]], "estilo": "grupo"})
    filas += [[f"   {c.codigo} {c.nombre}", v] for c, v in bg["det_patrimonio"]]
    if bg["anteriores"]:
        filas.append(["   Resultados de ejercicios anteriores", bg["anteriores"]])
    filas.append(["   Resultado del ejercicio", bg["resultado"]])
    filas.append({"celdas": ["Total pasivo y patrimonio", bg["pasivo"] + bg["total_patrimonio"]], "estilo": "total"})
    return filas


@bp.route("/balance")
def balance():
    s = Session()
    corte = fecha_arg("corte", date.today())
    bg = reportes.balance_general(s, corte)
    if request.args.get("pdf"):
        pdf = exportar.informe_pdf(exportar._empresa_dict(s), "Estado de situación financiera",
                                   f"Al {corte:%d/%m/%Y}", [("Concepto", 140, "L"), ("Valor", 45, "R")],
                                   _filas_balance(bg), firmas=para_firma(s, [(None, corte)], bg["cuadre"]))
        return descargar(pdf, f"balance_general_{corte}.pdf", "application/pdf")
    return render_template("contabilidad/balance.html", bg=bg, corte=corte)


@bp.route("/paquete")
def paquete():
    """Un solo Excel con todos los libros del periodo, para el contador o revisor."""
    s = Session()
    desde, hasta = periodo()
    from sqlalchemy.orm import selectinload
    from ..models import AplicacionRecaudo, DocumentoVenta, Gasto, OtroIngreso, Recaudo
    from .. import cartera, impuestos
    asientos = reportes.libro_diario(s, desde, hasta)
    bp_filas, td, tc = reportes.balance_de_prueba(s, desde, hasta)
    er = reportes.estado_resultados(s, desde, hasta)
    bg = reportes.balance_general(s, hasta)
    ventas = (s.query(DocumentoVenta).options(selectinload(DocumentoVenta.cliente))
              .filter(DocumentoVenta.fecha.between(desde, hasta)).order_by(DocumentoVenta.fecha).all())
    gastos = (s.query(Gasto).options(selectinload(Gasto.proveedor), selectinload(Gasto.categoria))
              .filter(Gasto.fecha.between(desde, hasta)).order_by(Gasto.fecha).all())
    recaudos = (s.query(Recaudo).options(selectinload(Recaudo.cliente), selectinload(Recaudo.banco),
                                         selectinload(Recaudo.aplicaciones).selectinload(AplicacionRecaudo.documento))
                .filter(Recaudo.fecha.between(desde, hasta)).order_by(Recaudo.fecha).all())
    otros = (s.query(OtroIngreso).options(selectinload(OtroIngreso.banco), selectinload(OtroIngreso.tercero),
                                          selectinload(OtroIngreso.cuenta_rel))
             .filter(OtroIngreso.fecha.between(desde, hasta)).order_by(OtroIngreso.fecha).all())
    from ..models import CertificacionParticipacion, ContratoParticipacion
    certs = (s.query(CertificacionParticipacion)
             .options(selectinload(CertificacionParticipacion.pagos),
                      selectinload(CertificacionParticipacion.contrato).selectinload(ContratoParticipacion.gestor))
             .filter(CertificacionParticipacion.fecha.between(desde, hasta)).order_by(CertificacionParticipacion.fecha).all())
    from ..models import CONCEPTOS_NOMINA, DESCUENTOS_NOMINA, Empleado, LineaPila, NominaEmpleado, PlanillaPila
    from ..pila import NOMBRES_SUBSISTEMA
    entre = (f"{desde.year}-{desde.month:02d}", f"{hasta.year}-{hasta.month:02d}")
    nominas = [n for n in (s.query(NominaEmpleado)
                           .options(selectinload(NominaEmpleado.lineas), selectinload(NominaEmpleado.descuentos),
                                    selectinload(NominaEmpleado.pago_banco),
                                    selectinload(NominaEmpleado.planilla),
                                    selectinload(NominaEmpleado.empleado).selectinload(Empleado.tercero))
                           .filter(NominaEmpleado.periodo.between(*entre)).order_by(NominaEmpleado.periodo, NominaEmpleado.id))
               if desde <= n.fecha <= hasta]
    # Planillas pagadas en el periodo o de un mes trabajado del periodo (la de diciembre se paga en enero)
    planillas = (s.query(PlanillaPila).options(selectinload(PlanillaPila.lineas).selectinload(LineaPila.tercero),
                                               selectinload(PlanillaPila.banco))
                 .filter(PlanillaPila.fecha.between(desde, hasta) | PlanillaPila.periodo_pension.between(*entre))
                 .order_by(PlanillaPila.fecha, PlanillaPila.id).all())
    iva = impuestos.resumen_iva(s, desde, hasta)
    cart, _ = cartera.cartera_por_edades(s, hasta)
    hojas = {
        "Estado de resultados": (["Concepto", "Valor"],
                                 [(f["celdas"] if isinstance(f, dict) else f) for f in _filas_resultados(er)]),
        "Balance general": (["Concepto", "Valor"],
                            [(f["celdas"] if isinstance(f, dict) else f) for f in _filas_balance(bg)]),
        "Balance de prueba": (["Cuenta", "Nombre", "Saldo inicial", "Débitos", "Créditos", "Saldo final"],
                              [[f.cuenta.codigo, f.cuenta.nombre, f.saldo_inicial, f.debitos, f.creditos, f.saldo_final]
                               for f in bp_filas]),
        "Libro diario": (["Fecha", "Comprobante", "Descripción", "Cuenta", "Nombre cuenta", "NIT", "Tercero",
                          "Débito", "Crédito"],
                         [[a.fecha, f"{a.tipo}-{a.numero}", a.descripcion, m.cuenta, m.cuenta_rel.nombre,
                           m.tercero.nit if m.tercero else "", m.tercero.nombre if m.tercero else "", m.debito, m.credito]
                          for a in asientos for m in a.lineas]),
        # Las anuladas se listan (consecutivo completo) pero en cero, como en los estados del mismo libro
        "Ventas": (["Tipo", "Número", "Fecha", "Cliente", "NIT", "Base", "IVA", "Total", "ReteIVA", "CUFE", "Estado"],
                   [[d.tipo, d.numero, d.fecha, d.cliente.nombre, d.cliente.nit]
                    + ([0, 0, 0, 0] if d.anulada else [d.signo * d.ingreso, d.signo * d.iva, d.signo * d.total,
                                                       d.reteiva_valor if d.reteiva_aplica else 0])
                    + [d.cufe or "", "Anulada" if d.anulada else "Vigente"] for d in ventas]),
        "Gastos": (["Fecha", "Número", "Proveedor", "NIT", "Categoría", "Cuenta", "Base", "IVA", "IVA descontable",
                    "Total", "CUFE"],
                   [[g.fecha, g.numero or "", g.proveedor.nombre if g.proveedor else "",
                     g.proveedor.nit if g.proveedor else "", g.categoria.nombre, g.categoria.cuenta,
                     g.signo * g.subtotal, g.signo * g.iva, g.signo * g.iva_desc_valor, g.signo * g.total, g.cufe or ""]
                    for g in gastos]),
        "Recaudos": (["Fecha", "Cliente", "Banco", "Valor", "Aplicado a"],
                     [[r.fecha, r.cliente.nombre, r.banco.nombre, r.valor,
                       ", ".join(f"{a.documento.numero} ({pesos(a.valor)})" for a in r.aplicaciones)] for r in recaudos]),
        "Otros ingresos": (["Fecha", "Concepto", "Cuenta", "Banco", "Tercero", "NIT", "Valor", "Descuentos banco"],
                           [[o.fecha, o.concepto, f"{o.cuenta} {o.cuenta_rel.nombre}", o.banco.nombre,
                             o.tercero.nombre if o.tercero else "", o.tercero.nit if o.tercero else "", o.valor,
                             o.descuentos] for o in otros]),
        "Cuentas en participación": (
            ["Fecha", "Contrato", "Socio gestor", "NIT", "Periodo desde", "Periodo hasta", "Ingreso reconocido",
             "Cobrado", "Por cobrar", "Referencia"],
            [[c.fecha, c.contrato.nombre, c.contrato.gestor.nombre, c.contrato.gestor.nit, c.periodo_desde or "",
              c.periodo_hasta or "", c.valor, cob, c.valor - cob, c.referencia or ""]
             for c in certs for cob in [sum((p.valor for p in c.pagos if p.fecha <= hasta), CERO)]]),  # al corte
        "Nómina": (["Mes trabajado", "Empleado", "Documento", "Días", "Salario"]
                   + [c[0] for c in CONCEPTOS_NOMINA.values()]
                   + ["Total devengado", "Salud del trabajador", "Pensión del trabajador"]
                   + [c[0] for c in DESCUENTOS_NOMINA.values()]
                   + ["Neto a pagar", "Fecha de pago", "Banco", "Pagado", "Planilla PILA"],
                   [[n.periodo, n.empleado.nombre, n.empleado.documento, n.dias, n.salario]
                    + [sum((l.valor for l in n.lineas if l.concepto == c), CERO) for c in CONCEPTOS_NOMINA]
                    + [n.devengado, n.salud, n.pension]
                    + [sum((x.valor for x in n.descuentos if x.concepto == c), CERO) for c in DESCUENTOS_NOMINA]
                    + [n.neto, n.pago_fecha or "",
                       n.pago_banco.nombre if n.pago_fecha and n.pago_banco else "", n.pago_valor or CERO,
                       n.planilla.numero if n.planilla else ""] for n in nominas]),
        "Seguridad social (PILA)": (
            ["Fecha de pago", "Planilla", "Mes trabajado", "Periodo salud", "Subsistema", "Administradora", "NIT",
             "A cargo del empleador", "A cargo del trabajador", "Intereses de mora", "Total", "Banco"],
            [[p.fecha, p.numero, p.periodo_pension, p.periodo_salud, NOMBRES_SUBSISTEMA.get(l.subsistema, l.subsistema),
              l.nombre, l.tercero.nit if l.tercero else "", l.empleador, l.trabajador, l.mora, l.total, p.banco.nombre]
             for p in planillas for l in p.lineas]),
        "IVA": (["Concepto", "Valor"],
                [["Ingresos gravados", iva.ingresos_gravados], ["Ingresos sin IVA", iva.ingresos_no_gravados],
                 ["IVA generado", iva.iva_generado_neto],
                 ["IVA descontable", iva.iva_descontable], ["ReteIVA", iva.reteiva], ["Neto", iva.neto]]),
        "Cartera": (["Cliente", "NIT", "Total por cobrar"], [[f["cliente"].nombre, f["cliente"].nit, f["total"]] for f in cart]),
    }
    return descargar(exportar.excel(hojas), f"paquete_contable_{desde}_{hasta}.xlsx", XLSX)


@bp.route("/ventas-clientes")
def ventas_clientes():
    """Ingresos por cliente y por mes, con comparación contra el año anterior."""
    from collections import defaultdict
    from ..models import DocumentoVenta
    s = Session()
    from . import anio_arg
    anio = anio_arg()
    por_cliente = defaultdict(lambda: [CERO] * 12)
    totales_mes = [CERO] * 12
    anterior = defaultdict(lambda: CERO)
    for d in s.query(DocumentoVenta).filter(DocumentoVenta.anulada.is_(False),
                                            DocumentoVenta.fecha.between(date(anio - 1, 1, 1), date(anio, 12, 31))):
        v = d.signo * d.ingreso
        if d.fecha.year == anio:
            por_cliente[d.cliente][d.fecha.month - 1] += v
            totales_mes[d.fecha.month - 1] += v
        else:
            anterior[d.cliente] += v
    filas = sorted(((c, meses, sum(meses, CERO), anterior.get(c, CERO)) for c, meses in por_cliente.items()),
                   key=lambda x: -x[2])
    for c in anterior:
        if c not in por_cliente:
            filas.append((c, [CERO] * 12, CERO, anterior[c]))
    total = sum(totales_mes, CERO)
    total_anterior = sum(anterior.values(), CERO)
    if request.args.get("xlsx"):
        enc = ["Cliente", "NIT"] + [f"{m:02d}" for m in range(1, 13)] + [f"Total {anio}", f"Total {anio - 1}"]
        datos = [[c.nombre, c.nit] + meses + [t, ant] for c, meses, t, ant in filas]
        return descargar(exportar.excel({"Ventas por cliente": (enc, datos)}), f"ventas_clientes_{anio}.xlsx", XLSX)
    return render_template("contabilidad/ventas_clientes.html", filas=filas, totales_mes=totales_mes, total=total,
                           total_anterior=total_anterior, anio=anio)


@bp.route("/asiento/nuevo", methods=["GET", "POST"])
@bp.route("/asiento/<int:id>", methods=["GET", "POST"])
def asiento(id=None):
    s = Session()
    a = s.get(Asiento, id) if id else None
    if id and a is None:
        abort(404)
    escritas = None
    if request.method == "POST":
        if a is not None and not a.manual:
            flash("Este asiento es automático: modifique el documento que lo origina.", "error")
            return redirect(url_for("contabilidad.asiento", id=id))
        if request.form.get("accion") == "eliminar" and a is not None:
            try:
                contab.verificar_periodo(s, a.fecha)
                from .. import bancos
                bancos.liberar(s, "asiento", a.id)
                s.delete(a)
                s.commit()
                flash("Asiento eliminado.", "ok")
                return redirect(url_for("contabilidad.diario"))
            except contab.ErrorContable as e:
                s.rollback()
                flash(str(e), "error")
                return redirect(url_for("contabilidad.asiento", id=id))
        try:
            escritas = _lineas_escritas()
            if request.form.get("fecha") and fecha_arg("fecha") is None:
                raise contab.ErrorContable("La fecha no es válida; use el selector de fecha.")
            lineas = []
            for i, l in enumerate(escritas, 1):
                cta = _cuenta_escrita(s, l["cuenta"])
                if not cta:
                    if l["debito"] or l["credito"]:
                        raise contab.ErrorContable(f"La línea {i} tiene un valor pero no tiene cuenta.")
                    continue
                try:
                    debito, credito = a_pesos(l["debito"]), a_pesos(l["credito"])
                except ValueError as e:
                    raise contab.ErrorContable(f"Monto no válido en la línea {i}. {e}") from e
                if debito < 0 or credito < 0:
                    raise contab.ErrorContable(f"Los valores de la línea {i} no pueden ser negativos.")
                lineas.append((cta, debito, credito, _tercero_escrito(s, l["tercero"], l["tercero_txt"], i), l["detalle"]))
            if len(lineas) < 2:
                raise contab.ErrorContable("Agregue al menos dos líneas.")
            if sum((l[1] for l in lineas), CERO) == 0:
                raise contab.ErrorContable("Indique al menos un valor distinto de cero.")
            validas = {c.codigo for c in _cuentas_movimiento(s)}
            for cta, *_ in lineas:
                if cta not in validas:
                    raise contab.ErrorContable(f"La cuenta {cta} no existe o no recibe movimientos.")
            huella_antes = None
            if a is not None:
                from .. import bancos
                huella_antes = bancos.huella_asiento(a.fecha, [(l.cuenta, l.debito, l.credito) for l in a.lineas])
            nuevo = contab.guardar_asiento(s, origen=None, tipo="AJ", fecha=fecha_arg("fecha", date.today()),
                                           descripcion=request.form.get("descripcion") or "Asiento manual",
                                           tercero_id=None, lineas=lineas, asiento=a)
            if nuevo is None:
                raise contab.ErrorContable("El asiento no tiene movimientos.")
            if huella_antes is not None:
                # Ya guardado (sin confirmar): debe seguir coincidiendo con la línea del extracto conciliada
                bancos.exigir_sin_conciliar(s, "asiento", a.id, huella_antes,
                                            bancos.huella_asiento(fecha_arg("fecha", date.today()), lineas),
                                            fecha_antes=huella_antes[0])
            s.commit()
            flash("Asiento guardado.", "ok")
            return redirect(url_for("contabilidad.asiento", id=nuevo.id))
        except Exception as e:  # noqa: BLE001
            s.rollback()
            flash(f"No se pudo guardar: {explicar(e)}", "error")
            a = s.get(Asiento, id) if id else None
    if a is not None and not a.manual:
        return render_template("contabilidad/asiento.html", a=a, origen=documento_origen(s, a.origen))
    return render_template("contabilidad/asiento.html", a=a, cuentas=_cuentas_movimiento(s),
                           v=_formulario_asiento(s, a, escritas), rotulo=_rotulo_tercero,
                           terceros=s.query(Tercero).order_by(Tercero.nombre, Tercero.nit).all())


def _uso_automatico(s, codigo):
    """Por qué los asientos automáticos registran en esta cuenta (o None). Si se le crearan subcuentas dejaría de
    ser de movimiento, pero bancos, categorías y causaciones seguirían apuntando a ella."""
    from .. import planeacion
    from ..models import CONCEPTOS_NOMINA, Banco, CategoriaGasto, OtroIngreso
    banco = s.query(Banco).filter_by(cuenta=codigo).first()
    if banco is not None:
        return f"es la cuenta del banco «{banco.nombre}»"
    cat = s.query(CategoriaGasto).filter_by(cuenta=codigo).first()
    if cat is not None:
        return f"la usa la categoría de gasto «{cat.nombre}»"
    fijas = {v for k, v in vars(contab).items() if k.startswith("CTA_") and isinstance(v, str)}
    # Las de la nómina y la PILA están en diccionarios por subsistema o concepto (contab.CUENTAS_PILA y similares)
    fijas |= {x for v in vars(contab).values() if isinstance(v, dict) for x in v.values()
              if isinstance(x, str) and x.isdecimal()}
    fijas |= {c[1] for c in CONCEPTOS_NOMINA.values()} | {"237006", "237010"}
    fijas |= {reportes.CTA_RESULTADOS_ANTERIORES, "371005", "421005"}
    fijas |= set(planeacion.CTA_DEPRECIACION_GASTO.values()) | set(planeacion.CTA_DEPRECIACION_ACUM.values())
    if codigo in fijas or s.query(OtroIngreso.id).filter_by(cuenta=codigo).first() is not None:
        return "la usa el programa en sus asientos automáticos"
    return None


@bp.route("/puc", methods=["GET", "POST"])
def puc():
    s = Session()
    if request.method == "POST":
        codigo = request.form.get("codigo", "").strip()
        nombre = request.form.get("nombre", "").strip()
        if not (codigo.isascii() and codigo.isdecimal()) or len(codigo) not in (6, 8, 10) or not nombre:
            flash("El código debe tener 6, 8 o 10 dígitos y la cuenta debe tener nombre.", "error")
        elif s.get(Cuenta, codigo):
            cta = s.get(Cuenta, codigo)
            cta.nombre = nombre
            cta.activa = request.form.get("activa") != "0"
            s.commit()
            flash("Cuenta actualizada.", "ok")
        else:
            padre = next((s.get(Cuenta, codigo[:n]) for n in (8, 6, 4) if n < len(codigo) and s.get(Cuenta, codigo[:n])),
                         None)
            if padre is None:
                flash("No existe la cuenta padre en el PUC.", "error")
            else:
                if padre.movimiento:
                    from ..models import Movimiento
                    if s.query(Movimiento).filter_by(cuenta=padre.codigo).first():
                        flash(f"La cuenta {padre.codigo} ya tiene movimientos; no se le pueden crear subcuentas.",
                              "error")
                        return redirect(url_for("contabilidad.puc"))
                    uso = _uso_automatico(s, padre.codigo)
                    if uso:
                        flash(f"La cuenta {padre.codigo} {uso}: si se le crean subcuentas deja de recibir "
                              "movimientos y los asientos automáticos quedarían en una cuenta que no se puede usar. "
                              "Cree la cuenta al mismo nivel (otra subcuenta de la cuenta mayor).", "error")
                        return redirect(url_for("contabilidad.puc"))
                    padre.movimiento = False
                s.add(Cuenta(codigo=codigo, nombre=nombre, naturaleza=padre.naturaleza, movimiento=True))
                s.commit()
                flash("Cuenta creada.", "ok")
        return redirect(url_for("contabilidad.puc"))
    return render_template("contabilidad/puc.html", cuentas=s.query(Cuenta).order_by(Cuenta.codigo).all())
