"""Tablero principal."""
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from flask import Blueprint, render_template, request
from sqlalchemy import func

from .. import (calendario, cartera, certificaciones, contab, duplicados, impuestos, informes, nomina, parametros,
                planeacion, prestaciones, reportes)
from ..formato import plural
from ..db import Session
from ..models import (CERO, Asiento, Banco, CertificacionParticipacion, DocumentoPendiente, DocumentoVenta, Gasto, Movimiento,
                      MovimientoBanco, NominaEmpleado, OtroIngreso, PagoImpuesto, PagoParticipacion, PlanillaPila, Recaudo,
                      Tercero, Vencimiento, fin_de_mes)

bp = Blueprint("inicio", __name__)


# ------------------------------------------------------------------ lista del mes

ORDEN = ("vencido", "falta", "espera", "hecho")  # de lo más urgente a lo que ya está
NO_APLICA = "no aplica"


@dataclass
class Punto:
    """Una tarea del mes. Cada parte (un banco, un contrato…) es (estado, texto, enlace); la tarea toma el estado de la
    parte más urgente. «espera»: todavía no toca."""
    clave: str
    nombre: str
    partes: list = field(default_factory=list)

    @property
    def estado(self):
        return min((p[0] for p in self.partes), key=ORDEN.index, default=NO_APLICA)

    @property
    def visibles(self):
        """Lo que falta o, si está hecho, un solo texto."""
        return [p for p in self.partes if p[0] != "hecho"] or self.partes[:1]


@dataclass
class ListaMes:
    anio: int
    mes: int
    puntos: list
    cubre: set        # avisos de «Pendientes» que ya se ven aquí
    anterior: str | None = None
    siguiente: str | None = None

    @property
    def nombre(self):
        return f"{calendario.MESES[self.mes - 1].capitalize()} {self.anio}"

    @property
    def aplican(self):
        return [p for p in self.puntos if p.estado != NO_APLICA]

    @property
    def por_hacer(self):
        return sum(p.estado in ("vencido", "falta") for p in self.puntos)

    @property
    def visible(self):  # una empresa recién creada todavía no tiene nada que revisar en el mes
        return any(p.clave != "documentos" or p.estado != "hecho" for p in self.aplican)


def _corta(f):
    return f"{f.day} {prestaciones.MESES[f.month - 1]}"


def mes_del_tablero(hoy):
    """Hasta el día 20 todavía se está cerrando el mes anterior."""
    f = hoy if hoy.day > 20 else hoy.replace(day=1) - timedelta(days=1)
    return f.year, f.month


def _extractos(s, inicio, fin, hoy):
    """(puntos de extracto y de conciliación) del mes. Un banco que nunca se ha usado no cuenta."""
    extracto, conciliacion = Punto("extracto", "Extractos"), Punto("conciliacion", "Conciliación")
    bancos = s.query(Banco).filter_by(activo=True).order_by(Banco.id).all()
    for b in bancos:
        del_mes = s.query(MovimientoBanco).filter(MovimientoBanco.banco_id == b.id, MovimientoBanco.fecha.between(inicio, fin))
        ultima, importado = del_mes.with_entities(func.max(MovimientoBanco.fecha), func.max(MovimientoBanco.importado)).one()
        en_libros = (s.query(Movimiento.id).join(Asiento)
                     .filter(Movimiento.cuenta == b.cuenta, Asiento.fecha.between(inicio, fin)).first())
        posterior = s.query(func.max(MovimientoBanco.fecha)).filter(MovimientoBanco.banco_id == b.id).scalar()
        if posterior is None and not en_libros:
            continue
        # Completo: trae movimientos hasta el último día o después, o se importó cuando el mes ya había terminado. Un mes
        # sin ningún movimiento, ni en el extracto ni en los libros, está completo si ya hay extracto de después.
        completo = (posterior and posterior >= fin or importado and importado.date() > fin) if ultima else \
            (posterior and posterior > fin and not en_libros)
        enlace, prefijo = f"/bancos/conciliacion?banco={b.id}", f"{b.nombre}: " if len(bancos) > 1 else ""
        if completo:
            extracto.partes.append(("hecho", f"al {_corta(fin)}", enlace))
        else:
            hasta = f"hasta el {_corta(ultima)}" if ultima else "sin importar" if fin < hoy else "al cerrar el mes"
            extracto.partes.append(("falta" if fin < hoy else "espera", prefijo + hasta, enlace))
        por_conciliar = del_mes.filter(MovimientoBanco.estado == "pendiente").count()
        if por_conciliar:
            conciliacion.partes.append(("falta", prefijo + plural(por_conciliar, "línea"), enlace))
        elif completo or ultima:
            conciliacion.partes.append(("hecho", "al día", enlace))
    if extracto.partes and not conciliacion.partes:
        conciliacion.partes.append(("espera", "con el extracto", extracto.partes[0][2]))
    return extracto, conciliacion


def _personal(s, periodo, inicio, fin, hoy):
    """(puntos de PILA y de nómina) de un mes trabajado. No aplican sin empleados ni antes de la primera nómina."""
    pila, punto = Punto("pila", "PILA"), Punto("nomina", "Nómina")
    empleados = calendario.empleados_en(s, fin, inicio)
    primeras = [s.query(func.min(c)).scalar() for c in (NominaEmpleado.periodo, PlanillaPila.periodo_pension)]
    if not empleados or periodo < min((p for p in primeras if p), default=periodo):
        return pila, punto
    pagada = s.query(func.max(PlanillaPila.fecha)).filter(PlanillaPila.periodo_pension == periodo).scalar()
    nit = contab.config(s, "empresa_nit", "")
    if pagada:
        pila.partes.append(("hecho", f"pagada el {_corta(pagada)}", "/pila/"))
    else:
        enlace = "/adjuntar" if s.query(DocumentoPendiente).filter_by(estado="pendiente", tipo="pila").first() else "/pila/"
        pago = fin + timedelta(days=1)
        limite = calendario.fecha_pila(nit, pago.year, pago.month) if re.search(r"\d", nit) else None
        if limite and limite < hoy:
            pila.partes.append(("vencido", f"venció el {_corta(limite)}", enlace))
        else:
            pila.partes.append(("falta" if fin < hoy else "espera", f"vence el {_corta(limite)}" if limite else "sin registrar",
                                enlace))
    nominas = s.query(NominaEmpleado).filter_by(periodo=periodo).all()
    enlace, abierto = f"/nomina/{periodo}" if nominas else f"/nomina/?anio={fin.year}&mes={periodo}", \
        "falta" if fin < hoy else "espera"
    sin_nomina = len([e for e in empleados if e.id not in {n.empleado_id for n in nominas}])
    sin_pagar = sum(n.neto > (n.pago_valor or CERO) for n in nominas)
    sin_auxilio = sum(nomina.falta_auxilio(s, n) for n in nominas)
    if sin_nomina:
        punto.partes.append((abierto, f"falta la de {plural(sin_nomina, 'empleado')}" if nominas else
                             "sin registrar" if fin < hoy else "al cerrar el mes", enlace))
    if sin_auxilio:
        punto.partes.append(("falta", f"{plural(sin_auxilio, 'empleado')} sin subsidio de transporte", enlace))
    if sin_pagar:
        punto.partes.append((abierto, plural(sin_pagar, "sin pagar", "sin pagar"), enlace))
    if not punto.partes:
        punto.partes.append(("hecho", "pagada", enlace))
    return pila, punto


def lista_del_mes(s, anio, mes, hoy=None):
    """Qué está hecho y qué falta de un mes, solo con lo registrado."""
    hoy = hoy or date.today()
    periodo = f"{anio}-{mes:02d}"
    inicio, fin = date(anio, mes, 1), fin_de_mes(periodo)
    bimestre, cubre = impuestos.bimestre_de(fin), set()
    extracto, conciliacion = _extractos(s, inicio, fin, hoy)
    pila, punto_nomina = _personal(s, periodo, inicio, fin, hoy)
    if pila.partes:
        cubre.add(f"pila:{periodo}")
    certificacion = Punto("certificacion", "Participación")
    if mes % 2 == 0:
        contratos = certificaciones.del_bimestre(s, anio, bimestre)
        for k, falta in contratos:
            nombre = f"{k.nombre}: " if len(contratos) > 1 else ""
            if falta is None:
                certificacion.partes.append(("hecho", "registrada", f"/participacion/?anio={anio}"))
            elif falta.sin_ingresos:
                certificacion.partes.append(("hecho", "sin ingresos", f"/participacion/?anio={anio}"))
            elif fin >= hoy:
                certificacion.partes.append(("espera", nombre + "al cerrar el bimestre", falta.enlace))
            else:
                certificacion.partes.append(("falta", nombre + "sin registrar", "/participacion/#por-certificar"))
        cubre.add(f"certificacion:{anio}-{bimestre}")
    # Los documentos por resolver son de cualquier fecha: en el mes del tablero, y en los siguientes, cuentan todos
    por_revisar, por_resolver = s.query(Gasto).filter(Gasto.revisado.is_(False)), \
        s.query(DocumentoPendiente).filter_by(estado="pendiente")
    if (anio, mes) >= mes_del_tablero(hoy):
        cubre.add("documentos")
    else:
        por_revisar = por_revisar.filter(Gasto.fecha <= fin)
        por_resolver = por_resolver.filter(DocumentoPendiente.creado <= datetime.combine(fin, time.max))
    documentos = Punto("documentos", "Documentos")
    if n := por_resolver.count():
        documentos.partes.append(("falta", f"{n} por resolver", "/adjuntar"))
    if n := por_revisar.count():
        documentos.partes.append(("falta", f"{n} por revisar", "/gastos/revisar"))
    if not documentos.partes:
        documentos.partes.append(("hecho", "al día", "/adjuntar"))
    recibo = Punto("2593", "Recibo 2593")
    for (a, b), fechas in sorted(calendario.fechas_2593(s).items()):
        v = fechas[0]
        if not inicio <= v.fecha <= fin:
            continue
        cubre |= {f"vencimiento:{x.id}" for x in fechas}
        enlace = f"/impuestos/simple?anio={a}"
        pago = s.query(func.max(PagoImpuesto.fecha)).filter_by(formulario="2593", anio=a, bimestre=b).scalar()
        if pago or v.cumplido:
            recibo.partes.append(("hecho", f"pagado el {_corta(pago)}" if pago else "cumplido", enlace))
        elif v.fecha < hoy:
            recibo.partes.append(("vencido", f"venció el {_corta(v.fecha)}", enlace))
        else:
            recibo.partes.append(("falta", f"vence el {_corta(v.fecha)}", enlace))
    previo, primero = inicio - timedelta(days=1), s.query(func.min(Asiento.fecha)).scalar()
    return ListaMes(anio, mes, [extracto, conciliacion, pila, punto_nomina, certificacion, documentos, recibo], cubre,
                    anterior=f"{previo:%Y-%m}" if primero and primero <= previo else None,
                    siguiente=f"{fin + timedelta(days=1):%Y-%m}" if fin < hoy else None)


def _mes_pedido(hoy):
    m = re.fullmatch(r"(20\d\d)-(0[1-9]|1[0-2])", request.args.get("mes", ""))
    pedido = (int(m[1]), int(m[2])) if m else mes_del_tablero(hoy)
    return pedido if pedido <= (hoy.year, hoy.month) else mes_del_tablero(hoy)


# ------------------------------------------------------------------ pendientes

def alertas(s, hoy, cubre=()):
    """Avisos del tablero. `cubre`: los que ya muestra la lista del mes, que no se repiten."""
    res = []
    vencidas = [(doc, saldo) for doc, saldo in cartera.documentos_abiertos(s)
                if doc.vencimiento and doc.vencimiento < hoy]
    if vencidas:
        total = sum((x[1] for x in vencidas), CERO)
        res.append(("critico", plural(len(vencidas), "factura vencida por cobrar", "facturas vencidas por cobrar"), total, "/cartera"))
    sin_cert = (s.query(DocumentoVenta).filter(DocumentoVenta.reteiva_aplica.is_(True),
                                               DocumentoVenta.cert_recibido.is_(False), DocumentoVenta.tipo != "NC",
                                               DocumentoVenta.anulada.is_(False)).all())
    reversada = cartera.reteiva_reversada_por_factura(s, [v.id for v in sin_cert])  # reteIVA anulada por NC
    netas = [n for n in (v.reteiva_valor - reversada.get(v.id, CERO) for v in sin_cert) if n > 0]
    if netas:
        res.append(("advertencia", plural(len(netas), "certificado de reteIVA pendiente", "certificados de reteIVA pendientes"),
                    sum(netas, CERO), "/certificados"))
    # Notas crédito de versiones anteriores que no se pudieron completar (periodo bloqueado o año cerrado)
    sin_reversion = cartera.notas_sin_reversion(s)
    if sin_reversion:
        primera = sin_reversion[0][0]
        res.append(("advertencia", f"{len(sin_reversion)} factura(s) con nota(s) crédito sin reversar la reteIVA "
                    "en un periodo bloqueado: desbloquéelo y guarde de nuevo la factura",
                    sum((d for _, d in sin_reversion), CERO), f"/ventas/{primera.id}"))
    # NC de proveedor de la 1.6.0 a crédito sobre facturas de contado: la 2205 no coincide con las cuentas por pagar
    nc_mal = informes.notas_credito_proveedor_mal_a_credito(s)
    if nc_mal:
        res.append(("advertencia", f"{len(nc_mal)} nota(s) crédito de proveedor registrada(s) por pagar sobre facturas "
                    "de contado o ya pagadas: márquelas como pagadas con el banco del reintegro",
                    sum((nc.total for nc in nc_mal), CERO), "/gastos/revisar"))
    por_resolver = s.query(DocumentoPendiente).filter_by(estado="pendiente").count()
    if por_resolver and "documentos" not in cubre:
        res.append(("advertencia", plural(por_resolver, "documento recibido por resolver", "documentos recibidos por resolver"),
                    None, "/adjuntar"))
    repetidos = duplicados.pares_repetidos(s)
    if repetidos:
        res.append(("info", plural(len(repetidos), "gasto que puede estar repetido", "gastos que pueden estar repetidos"),
                    sum((g.total for _, g in repetidos), CERO), "/gastos/duplicados"))
    por_revisar = s.query(Gasto).filter(Gasto.revisado.is_(False)).count()
    if por_revisar and "documentos" not in cubre:
        res.append(("advertencia", f"{por_revisar} gasto(s) importado(s) para revisar la categoría", None,
                    "/gastos/revisar"))
    sin_soporte = s.query(Gasto).filter(Gasto.soporte_archivo.is_(None), Gasto.xml_archivo.is_(None)).count()
    if sin_soporte:
        res.append(("info", plural(sin_soporte, "gasto sin soporte adjunto", "gastos sin soporte adjunto"), None,
                    "/gastos?sin_soporte=1&anio=todos"))
    # Gastos mensuales recurrentes que no se han registrado este mes
    inicio_mes = hoy.replace(day=1)
    recurrentes = (s.query(Gasto).filter(Gasto.recurrente.is_(True), Gasto.fecha < inicio_mes)
                   .order_by(Gasto.fecha.desc()).all())
    vistos, faltan = set(), []
    for g in recurrentes:
        clave = (g.proveedor_id, g.categoria_id)
        if clave in vistos:
            continue
        vistos.add(clave)
        existe = (s.query(Gasto).filter(Gasto.fecha >= inicio_mes, Gasto.proveedor_id == g.proveedor_id,
                                        Gasto.categoria_id == g.categoria_id).first())
        if existe is None:
            faltan.append(g)
    for g in faltan:
        nombre = g.proveedor.nombre if g.proveedor else g.categoria.nombre
        res.append(("info", f"Gasto mensual sin registrar: {nombre} ({g.categoria.nombre})", g.total,
                    f"/gastos/nuevo?copiar={g.id}"))
    # Clientes con honorarios mensuales a los que no se les ha facturado este mes
    for t in s.query(Tercero).filter(Tercero.retainer_mensual.isnot(None), Tercero.retainer_mensual > 0):
        facturado = (s.query(DocumentoVenta).filter(DocumentoVenta.cliente_id == t.id, DocumentoVenta.tipo == "FV",
                                                    DocumentoVenta.anulada.is_(False),
                                                    DocumentoVenta.fecha >= inicio_mes).first())
        if facturado is None:
            res.append(("info", f"Honorarios mensuales sin facturar este mes: {t.nombre}", t.retainer_mensual,
                        f"/ventas?cliente={t.id}"))
    from .participacion import pendientes as participacion_pendientes
    por_cobrar = [c for c in participacion_pendientes(s) if c.fecha <= hoy - timedelta(days=30)]
    if por_cobrar:
        res.append(("advertencia", plural(len(por_cobrar), "ingreso")
                    + " de cuentas en participación sin pago del gestor hace más de 30 días", sum((c.saldo for c in por_cobrar), CERO), "/participacion/"))
    faltan_certificaciones = [p for p in certificaciones.faltantes(s, hoy) if f"certificacion:{p.anio}-{p.bimestre}" not in cubre]
    if len(faltan_certificaciones) == 1:
        p = faltan_certificaciones[0]
        res.append(("advertencia", f"Falta registrar el ingreso en participación de {p.nombre}: {p.contrato.nombre}", None, "/participacion/#por-certificar"))
    elif faltan_certificaciones:
        res.append(("advertencia", f"Falta registrar el ingreso en participación de {len(faltan_certificaciones)} bimestres", None,
                    "/participacion/#por-certificar"))
    vencimientos = calendario.aplicables(s, s.query(Vencimiento).filter(
        Vencimiento.cumplido.is_(False), Vencimiento.fecha <= hoy + timedelta(days=30)).order_by(Vencimiento.fecha))
    pagadas = prestaciones.fechas_pagadas(s, vencimientos, hoy)
    repetidas = {v.id for lista in calendario.fechas_2593(s).values() for v in lista[1:]}
    for v in vencimientos:
        if v in pagadas or v.id in repetidas or f"vencimiento:{v.id}" in cubre:
            continue
        recibo = calendario.recibo_de(v)
        nivel = "critico" if v.fecha < hoy else "advertencia"
        texto = "Vencido" if v.fecha < hoy else f"Vence el {v.fecha:%d/%m/%Y}"
        res.append((nivel, f"{texto}: {v.obligacion} — {v.periodo}", None,
                    "/nomina/prestaciones?anio=" + v.periodo[-4:] if calendario.grupo(v) == "laboral" else
                    f"/impuestos/simple?anio={recibo[0]}" if recibo else "/impuestos/calendario"))
    # Prestaciones vencidas cuya fecha no está en el calendario (el de 2026 no trae las laborales)
    vencidas = {(r.nombre, r.anio, r.limite) for r in prestaciones.por_pagar(s, hoy) if r.limite < hoy
                and contab.config(s, f"calendario_generado_{r.limite.year}") != "si"}
    for nombre, anio, limite in sorted(vencidas, key=lambda x: x[2]):
        res.append(("critico", f"{nombre} de {anio} sin registrar: venció el {limite:%d/%m/%Y}", None,
                    f"/nomina/prestaciones?anio={anio}"))
    pila = calendario.pila_por_pagar(s, hoy)
    if pila and f"pila:{hoy.replace(day=1) - timedelta(days=1):%Y-%m}" not in cubre:
        limite, trabajado = pila
        res.append(("critico" if limite < hoy else "advertencia", f"PILA de {trabajado}: "
                    + ("venció" if limite < hoy else "vence") + f" el {limite:%d/%m/%Y} y no se ha registrado", None,
                    "/adjuntar" if s.query(DocumentoPendiente).filter_by(estado="pendiente", tipo="pila").first() else "/pila/"))
    # Valores del año sin confirmar o distintos de la norma: los del año en curso y, desde diciembre, los del siguiente.
    # Los salarios bajo el mínimo, solo de diciembre a febrero: el resto del año puede ser jornada parcial
    from .ajustes import empleados_bajo_el_minimo
    con_empleados = calendario.hay_empleados(s, date.max)
    for anio in [hoy.year] + [hoy.year + 1] * (hoy.month == 12):
        faltan = [parametros.NOMBRES[c] for c in parametros.pendientes(s, anio) if c == "uvt" or con_empleados]
        if faltan:
            res.append(("advertencia", f"Valores de {anio} sin confirmar: {', '.join(faltan)}", None, f"/configuracion/anio/{anio}"))
        if otros := [parametros.NOMBRES[c] for c in parametros.distintos_de_la_norma(s, anio)]:
            res.append(("advertencia", f"Valores de {anio} distintos de los de la norma: {', '.join(otros)}", None,
                        f"/configuracion/anio/{anio}"))
        if (hoy.month == 12 and anio > hoy.year or hoy.month <= 2) and (bajo := empleados_bajo_el_minimo(s, anio, hoy)):
            res.append(("advertencia", plural(len(bajo), "empleado") + f" con salario inferior al mínimo de {anio}", None,
                        f"/configuracion/anio/{anio}"))
    return res


def _mes_anterior_sin_cerrar(s, lista, hoy):
    """Desde el día 21 el tablero muestra el mes en curso: lo que quedó del anterior se recuerda en «Pendientes»."""
    if (lista.anio, lista.mes) != (hoy.year, hoy.month) or not lista.anterior:
        return []
    anterior = lista_del_mes(s, *map(int, lista.anterior.split("-")), hoy)
    faltan = [p for p in anterior.puntos if p.clave != "documentos" and p.estado in ("vencido", "falta")]
    # La PILA, la certificación y el recibo tienen su propio aviso
    if not any(p.clave in ("extracto", "conciliacion", "nomina") for p in faltan):
        return []
    return [("advertencia", f"{calendario.MESES[anterior.mes - 1].capitalize()} de {anterior.anio}: "
             + plural(len(faltan), "punto") + " por hacer", None, f"/?mes={lista.anterior}")]


@bp.route("/")
def tablero():
    s = Session()
    hoy = date.today()
    inicio_mes = hoy.replace(day=1)
    inicio_anio = date(hoy.year, 1, 1)
    bim = impuestos.bimestre_de(hoy)
    # Ingresos y gastos toman el mes en curso completo, como el gráfico: la nómina ya registrada queda con fecha del
    # último día y sin ella el indicador y la barra del mismo mes no coincidían. Los saldos y recaudos van a hoy.
    fin_mes = fin_de_mes(f"{hoy:%Y-%m}")

    ventas_mes = impuestos.resumen_iva(s, inicio_mes, fin_mes)
    ventas_anio = impuestos.resumen_iva(s, inicio_anio, fin_mes)
    recaudado_mes = sum((r.valor for r in s.query(Recaudo).filter(Recaudo.fecha.between(inicio_mes, hoy))), CERO)
    recaudado_mes += sum((p.valor for p in s.query(PagoParticipacion).filter(PagoParticipacion.fecha.between(inicio_mes, hoy))),
                         CERO)

    def participacion(desde):
        return sum((c.valor for c in s.query(CertificacionParticipacion)
                    .filter(CertificacionParticipacion.fecha.between(desde, fin_mes))), CERO)
    part_mes, part_anio = participacion(inicio_mes), participacion(inicio_anio)

    def otros_ingresos(desde):  # intereses y reintegros sin factura: también son ingresos (ER y SIMPLE)
        return sum((o.valor for o in s.query(OtroIngreso).filter(OtroIngreso.fecha.between(desde, fin_mes))), CERO)
    otros_mes, otros_anio = otros_ingresos(inicio_mes), otros_ingresos(inicio_anio)
    filas_cartera, tot_cartera = cartera.cartera_por_edades(s, hoy)
    # El recibo por presentar: el del bimestre anterior mientras no se haya pagado; después, el que está en curso
    previo = (hoy.year, bim - 1) if bim > 1 else (hoy.year - 1, 6)
    recibo = next((r for r, _ in planeacion.recibos_pendientes(s, hoy) if (r.anio, r.bimestre) == previo and r.total > 0), None) \
        or impuestos.recibo_2593(s, hoy.year, bim)
    serie = reportes.serie_mensual(s, hoy.year)
    por_categoria = reportes.gastos_por_categoria(s, inicio_anio, fin_mes)
    if len(por_categoria) > 8:  # las menores van juntas, para que la lista sume el total del año
        por_categoria = por_categoria[:7] + [("Otras categorías", sum((v for _, v in por_categoria[7:]), CERO))]
    lista = lista_del_mes(s, *_mes_pedido(hoy), hoy)
    # El plazo del recibo ya está en su sello, salvo que esté vencido
    del_recibo = calendario.fechas_2593(s).get((recibo.anio, recibo.bimestre), ())
    cubre = (lista.cubre if lista.visible else set()) | {f"vencimiento:{v.id}" for v in del_recibo if v.fecha >= hoy}
    recaudado_anio = sum((r.valor for r in s.query(Recaudo).filter(Recaudo.fecha.between(inicio_anio, hoy))), CERO)
    recaudado_anio += sum((p.valor for p in s.query(PagoParticipacion)
                           .filter(PagoParticipacion.fecha.between(inicio_anio, hoy))), CERO)
    serie = [x for x in serie if x[0] <= hoy.month]
    filas_cartera.sort(key=lambda f: (-f["+90"], -f["61-90"], -f["total"]))

    return render_template(
        "tablero.html", hoy=hoy, ventas_mes=ventas_mes, ventas_anio=ventas_anio, recaudado_mes=recaudado_mes,
        part_mes=part_mes, part_anio=part_anio, otros_mes=otros_mes, otros_anio=otros_anio,
        filas_cartera=filas_cartera[:5], tot_cartera=tot_cartera, edades=cartera.EDADES, recibo=recibo,
        serie=serie, eje=_eje(serie), por_categoria=por_categoria,
        gastos_mes=reportes.total_gastos(s, inicio_mes, fin_mes),
        gastos_anio=reportes.total_gastos(s, inicio_anio, fin_mes), por_causar=reportes.personal_por_causar(s, hoy),
        recaudado_anio=recaudado_anio,
        alertas=_mes_anterior_sin_cerrar(s, lista, hoy) + alertas(s, hoy, cubre), lista=lista,
        nombre_bimestre=impuestos.nombre_bimestre(bim),
        bimestre_recibo=certificaciones.nombre_bimestre(recibo.anio, recibo.bimestre),
        proyeccion=impuestos.proyeccion_anual(s, hoy.year, hoy),
        libre=planeacion.libre_despues_de_obligaciones(s, hoy))


def _eje(serie):
    """Tope del eje del gráfico con un paso redondo (1; 1,25; 1,5; 2; 2,5; 3; 4; 5 o 7,5 por potencia de 10) y sus
    cinco etiquetas en millones (o miles): 50 M, 37,5 M, 25 M, 12,5 M, 0. Así no salen cortes como 50,5 M o 37,9 M."""
    from math import floor, log10
    tope = max([1] + [float(v) for _, ing, gas in serie for v in (ing, gas)])
    bruto = tope / 4
    mag = 10 ** floor(log10(bruto))
    paso = next(m * mag for m in (1, 1.25, 1.5, 2, 2.5, 3, 4, 5, 7.5, 10) if m * mag >= bruto)
    def corto(v):
        if not v:
            return "0"
        unidad, sufijo = (1_000_000, " M") if v >= 1_000_000 else (1_000, " mil") if v >= 1_000 else (1, "")
        texto = f"{v / unidad:,.2f}".rstrip("0").rstrip(".")
        return texto.replace(",", " ").replace(".", ",").replace(" ", ".") + sufijo
    etiquetas = [corto(paso * (4 - i)) for i in range(5)]
    return {"tope": paso * 4, "etiquetas": etiquetas}
