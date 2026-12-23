"""Tablero principal."""
from datetime import date, timedelta

from flask import Blueprint, render_template

from .. import bancos, cartera, impuestos, informes, reportes
from ..formato import plural
from ..db import Session
from ..models import (CERO, CertificacionParticipacion, DocumentoVenta, Gasto, OtroIngreso, PagoParticipacion, Recaudo,
                      Tercero, Vencimiento, fin_de_mes)

bp = Blueprint("inicio", __name__)


def alertas(s, hoy):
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
    por_revisar = s.query(Gasto).filter(Gasto.revisado.is_(False)).count()
    if por_revisar:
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
        res.append(("advertencia", plural(len(por_cobrar), "certificación", "certificaciones")
                    + " de cuentas en participación sin pago del gestor hace más de 30 días", sum((c.saldo for c in por_cobrar), CERO), "/participacion/"))
    for v in (s.query(Vencimiento).filter(Vencimiento.cumplido.is_(False), Vencimiento.fecha <= hoy + timedelta(days=30))
              .order_by(Vencimiento.fecha)):
        nivel = "critico" if v.fecha < hoy else "advertencia"
        texto = "Vencido" if v.fecha < hoy else f"Vence el {v.fecha:%d/%m/%Y}"
        res.append((nivel, f"{texto}: {v.obligacion} — {v.periodo}", None, "/impuestos/calendario"))
    return res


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
    recibo = impuestos.recibo_2593(s, hoy.year, bim)
    serie = reportes.serie_mensual(s, hoy.year)
    por_categoria = reportes.gastos_por_categoria(s, inicio_anio, fin_mes)
    if len(por_categoria) > 8:  # las menores van juntas, para que la lista sume el total del año
        por_categoria = por_categoria[:7] + [("Otras categorías", sum((v for _, v in por_categoria[7:]), CERO))]
    saldos_bancos, total_bancos = bancos.saldos_bancos(s, hoy)
    recaudado_anio = sum((r.valor for r in s.query(Recaudo).filter(Recaudo.fecha.between(inicio_anio, hoy))), CERO)
    recaudado_anio += sum((p.valor for p in s.query(PagoParticipacion)
                           .filter(PagoParticipacion.fecha.between(inicio_anio, hoy))), CERO)
    serie = [x for x in serie if x[0] <= hoy.month]
    filas_cartera.sort(key=lambda f: (-f["+90"], -f["61-90"], -f["total"]))

    return render_template(
        "tablero.html", ventas_mes=ventas_mes, ventas_anio=ventas_anio, recaudado_mes=recaudado_mes,
        part_mes=part_mes, part_anio=part_anio, otros_mes=otros_mes, otros_anio=otros_anio,
        filas_cartera=filas_cartera[:5], tot_cartera=tot_cartera, edades=cartera.EDADES, recibo=recibo,
        serie=serie, eje=_eje(serie), por_categoria=por_categoria,
        gastos_mes=reportes.total_gastos(s, inicio_mes, fin_mes),
        gastos_anio=reportes.total_gastos(s, inicio_anio, fin_mes), por_causar=reportes.personal_por_causar(s, hoy),
        recaudado_anio=recaudado_anio,
        alertas=alertas(s, hoy), nombre_bimestre=impuestos.nombre_bimestre(bim),
        proyeccion=impuestos.proyeccion_anual(s, hoy.year, hoy),
        saldos_bancos=[f for f in saldos_bancos if f["banco"].activo], total_bancos=total_bancos)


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
