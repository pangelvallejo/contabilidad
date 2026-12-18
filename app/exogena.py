"""Información exógena (medios magnéticos) en Excel, formatos 1001, 1005, 1006, 1007, 1008 y 1009.

Genera la información base por tercero. Antes de presentar se debe confirmar la obligación de
reportar, la versión vigente de cada formato y las cuantías menores de la resolución del año.
"""
from collections import defaultdict
from datetime import date

from sqlalchemy import func
from sqlalchemy.orm import joinedload, selectinload

from . import cartera, contab
from .models import (CERO, Asiento, CertificacionParticipacion, ContratoParticipacion, DocumentoVenta, Gasto, Movimiento,
                     OtroIngreso, Tercero)
from .formato import plural
from .reportes import saldo_cuenta

COL_TERCERO = ["Tipo de documento", "Número identificación", "DV", "Primer apellido", "Segundo apellido",
               "Primer nombre", "Otros nombres", "Razón social", "Dirección", "Código dpto.", "Código mcp.",
               "País de residencia"]


def _datos_tercero(t: Tercero):
    natural = t.tipo_doc == "13"
    return [t.tipo_doc, t.nit, t.dv or "",
            (t.primer_apellido or "") if natural else "", (t.segundo_apellido or "") if natural else "",
            (t.primer_nombre or "") if natural else "", (t.otros_nombres or "") if natural else "",
            "" if natural else t.nombre, t.direccion or "", t.cod_departamento or "", (t.cod_municipio or "")[2:],
            t.pais or "169"]


def faltantes(t: Tercero):
    falta = []
    if not t.direccion:
        falta.append("dirección")
    if not t.cod_municipio and (t.pais or "169") == "169":  # los terceros del exterior van sin dpto. ni municipio
        falta.append("municipio")
    if t.tipo_doc == "13" and not (t.primer_apellido and t.primer_nombre):
        falta.append("nombres y apellidos")
    if t.tipo_doc == "31" and not t.dv:
        falta.append("DV")
    return falta


def _aviso(texto, enlace, falta=("tercero",)):
    """Aviso sin tercero real para la lista de incompletos, con un enlace a donde se corrige."""
    t = Tercero(nit="", nombre=texto)
    t.enlace = enlace
    return t, list(falta)


def generar(session, anio):
    inicio, fin = date(anio, 1, 1), date(anio, 12, 31)
    gastos = (session.query(Gasto).options(joinedload(Gasto.categoria))
              .filter(Gasto.fecha.between(inicio, fin), Gasto.proveedor_id.isnot(None)).all())
    ventas = (session.query(DocumentoVenta)
              .filter(DocumentoVenta.fecha.between(inicio, fin), DocumentoVenta.anulada.is_(False)).all())

    f1001 = defaultdict(lambda: [CERO, CERO])  # (concepto, tercero) -> pago deducible, IVA mayor valor del costo
    # 1005: impuesto descontable (compras) e IVA resultante por devoluciones en ventas (NC emitidas, por cliente)
    f1005 = defaultdict(lambda: [CERO, CERO])
    # 1006: impuesto generado (ventas) e IVA recuperado en devoluciones en compras (NC de proveedor, por proveedor)
    f1006 = defaultdict(lambda: [CERO, CERO])
    nc_otro_anio = []
    for g in gastos:
        if g.tipo_soporte == "NC":
            f1006[g.proveedor_id][1] += g.iva_desc_valor
            if g.referencia is not None and g.referencia.fecha.year != anio:
                # La factura ya se reportó completa en el 1001 de su año: no se resta de los pagos de este año
                nc_otro_anio.append(g)
                continue
        else:
            f1005[g.proveedor_id][0] += g.iva_desc_valor
        clave = (g.categoria.concepto_exogena, g.proveedor_id)
        f1001[clave][0] += g.signo * (g.total - g.iva)
        f1001[clave][1] += g.signo * (g.iva - g.iva_desc_valor)
    # PILA: aportes a seguridad social y parafiscales por administradora (sin los intereses de mora)
    from .models import LineaPila, PlanillaPila
    concepto_pila = {"pension": "5012", "salud": "5011", "arl": "5011", "ccf": "5010", "sena": "5010", "icbf": "5010"}
    for l in (session.query(LineaPila).join(PlanillaPila).filter(PlanillaPila.fecha.between(inicio, fin),
                                                                 LineaPila.tercero_id.isnot(None))):
        if l.subsistema in concepto_pila:
            f1001[(concepto_pila[l.subsistema], l.tercero_id)][0] += l.empleador + l.trabajador
    # El prevalidador no acepta valores negativos: una NC mayor que los pagos del año se trunca en cero y se avisa
    negativos_1001 = sorted({t for (_, t), v in f1001.items() if v[0] < 0 or v[1] < 0})
    for v in f1001.values():
        v[0], v[1] = max(v[0], CERO), max(v[1], CERO)

    f1007 = defaultdict(lambda: [CERO, CERO])  # ingresos brutos, devoluciones
    for v in ventas:
        if v.tipo == "NC":
            f1005[v.cliente_id][1] += v.iva
            f1007[v.cliente_id][1] += v.ingreso
        else:
            f1006[v.cliente_id][0] += v.iva
            f1007[v.cliente_id][0] += v.ingreso

    # Ingresos sin factura: 4003 intereses y rendimientos financieros, 4002 otros no operacionales
    f1007_otros = defaultdict(lambda: CERO)  # (concepto, tercero_id) -> valor
    sin_tercero = []
    for oi in session.query(OtroIngreso).filter(OtroIngreso.fecha.between(inicio, fin)):
        concepto = "4003" if oi.cuenta.startswith("4210") else ("4001" if oi.cuenta.startswith("41") else "4002")
        if oi.tercero_id is None:
            sin_tercero.append(oi)
            continue
        f1007_otros[(concepto, oi.tercero_id)] += oi.valor
    # Cuentas en participación: ingreso operacional certificado por el socio gestor (confirmar con el contador)
    for c in (session.query(CertificacionParticipacion).join(ContratoParticipacion)
              .filter(CertificacionParticipacion.fecha.between(inicio, fin))):
        f1007_otros[("4001", c.contrato.gestor_id)] += c.valor

    f1008 = defaultdict(lambda: CERO)  # (concepto, tercero) -> saldo al 31-12
    for doc, saldo in cartera.documentos_abiertos(session, al=fin):
        f1008[("1315", doc.cliente_id)] += saldo
    # Saldo por cobrar al socio gestor (138010) al 31-12: otras cuentas por cobrar (concepto 1317)
    for c in (session.query(CertificacionParticipacion)
              .options(selectinload(CertificacionParticipacion.pagos), joinedload(CertificacionParticipacion.contrato))
              .filter(CertificacionParticipacion.fecha <= fin)):
        saldo = c.valor - sum((p.valor for p in c.pagos if p.fecha <= fin), CERO)
        if saldo > 0:
            f1008[("1317", c.contrato.gestor_id)] += saldo

    f1009 = defaultdict(lambda: CERO)
    for g in (session.query(Gasto).options(selectinload(Gasto.pagos), selectinload(Gasto.notas_credito))
              .filter(Gasto.fecha <= fin, Gasto.forma_pago == "credito", Gasto.tipo_soporte != "NC",
                      Gasto.proveedor_id.isnot(None))):
        saldo = g.saldo_al(fin)  # la misma fórmula que la pantalla del gasto y cuentas por pagar
        if saldo:
            f1009[g.proveedor_id] += saldo
    # Notas crédito a crédito sin factura asociada: rebajan la cuenta por pagar del proveedor en libros (2205)
    nc_sueltas = (session.query(Gasto).filter(Gasto.fecha <= fin, Gasto.forma_pago == "credito", Gasto.tipo_soporte == "NC",
                                             Gasto.referencia_id.is_(None), Gasto.proveedor_id.isnot(None)).all())
    for nc in nc_sueltas:
        f1009[nc.proveedor_id] -= nc.total
    # (concepto, tercero) -> saldo al 31-12. Un saldo a favor con el proveedor no es cuenta por pagar.
    f1009 = {("2201", t): v for t, v in f1009.items() if v > 0}
    # Anticipos recibidos de clientes (2805) al 31-12, por cliente: demás pasivos (2206; confirmar con el contador)
    anticipos = (session.query(Movimiento.tercero_id, func.sum(Movimiento.credito - Movimiento.debito)).join(Asiento)
                 .filter(Movimiento.cuenta.like("2805%"), Asiento.fecha <= fin).group_by(Movimiento.tercero_id))
    anticipos_sin_tercero = CERO
    for t, v in anticipos:
        v = contab.redondear(v or 0)
        if v > 0 and t is None:
            anticipos_sin_tercero += v
        elif v > 0:
            f1009[("2206", t)] = f1009.get(("2206", t), CERO) + v
    # Reembolsos y préstamos del socio (235505) al 31-12, a nombre del socio: pasivos con socios (2202). Las líneas de
    # versiones anteriores quedaron con el proveedor como tercero, así que se toma el saldo de la cuenta completa.
    saldo_socio = -saldo_cuenta(session, contab.CTA_SOCIOS, fin)
    socio = contab.socio_id(session)
    if saldo_socio > 0 and socio is not None:
        f1009[("2202", socio)] = f1009.get(("2202", socio), CERO) + saldo_socio

    terceros = {t.id: t for t in session.query(Tercero)}
    hojas = {
        "1001 Pagos": (["Concepto"] + COL_TERCERO + ["Pago o abono en cuenta deducible",
                                                    "Pago o abono en cuenta no deducible",
                                                    "IVA mayor valor del costo deducible",
                                                    "IVA mayor valor del costo no deducible",
                                                    "Retención en la fuente practicada renta",
                                                    "Retención en la fuente asumida renta",
                                                    "Retención IVA régimen común", "Retención IVA no domiciliados"],
                       [[c] + _datos_tercero(terceros[t]) + [v[0], 0, v[1], 0, 0, 0, 0, 0]
                        for (c, t), v in sorted(f1001.items()) if v[0] or v[1]]),
        "1005 IVA descontable": (COL_TERCERO[:8] + ["Impuesto descontable", "IVA resultante por devoluciones"],
                                 [_datos_tercero(terceros[t])[:8] + [v[0], v[1]] for t, v in f1005.items()
                                  if v[0] or v[1]]),
        "1006 IVA generado": (COL_TERCERO[:8] + ["Impuesto generado", "IVA recuperado en devoluciones",
                                                 "Impuesto al consumo"],
                              [_datos_tercero(terceros[t])[:8] + [v[0], v[1], 0] for t, v in f1006.items()
                               if v[0] or v[1]]),
        "1007 Ingresos": (["Concepto"] + COL_TERCERO[:8] + ["País", "Ingresos brutos recibidos",
                                                           "Devoluciones, rebajas y descuentos"],
                          [["4001"] + _datos_tercero(terceros[t])[:8] + [terceros[t].pais or "169", v[0], v[1]]
                           for t, v in f1007.items() if v[0] or v[1]]
                          + [[c] + _datos_tercero(terceros[t])[:8] + [terceros[t].pais or "169", v, 0]
                             for (c, t), v in sorted(f1007_otros.items()) if v]),
        "1008 Cuentas por cobrar": (["Concepto"] + COL_TERCERO + ["Saldo cuentas por cobrar al 31-12"],
                                    [[c] + _datos_tercero(terceros[t]) + [v] for (c, t), v in f1008.items() if v]),
        "1009 Cuentas por pagar": (["Concepto"] + COL_TERCERO + ["Saldo cuentas por pagar al 31-12"],
                                   [[c] + _datos_tercero(terceros[t]) + [v] for (c, t), v in f1009.items() if v]),
    }
    usados = ({t for (_, t) in f1001} | set(f1005) | set(f1006) | set(f1007) | {t for (_, t) in f1008}
              | {t for (_, t) in f1009}
              | {t for (_, t) in f1007_otros})
    incompletos = [(terceros[t], faltantes(terceros[t])) for t in usados if faltantes(terceros[t])]
    sin_proveedor = session.query(Gasto).filter(Gasto.fecha.between(inicio, fin), Gasto.proveedor_id.is_(None),
                                                Gasto.tipo_soporte != "NC").all()
    if sin_proveedor:
        from .formato import pesos
        total = sum((g.total for g in sin_proveedor), CERO)
        incompletos.append(_aviso(f"{plural(len(sin_proveedor), 'gasto')} por {pesos(total)} sin proveedor "
                                  "(indíquelo en cada gasto para incluirlos en el 1001)", f"/gastos?anio={anio}"))
    if nc_sueltas:
        from .formato import pesos
        total = sum((nc.total for nc in nc_sueltas), CERO)
        incompletos.append(_aviso(f"{plural(len(nc_sueltas), 'nota crédito', 'notas crédito')} de proveedor por {pesos(total)} sin factura "
                                  "asociada (indíquela en cada nota para que el 1009 quede exacto)", f"/gastos?anio={anio}"))
    if saldo_socio > 0 and socio is None:
        from .formato import pesos
        incompletos.append(_aviso(f"Saldo de {pesos(saldo_socio)} en la 235505 (gastos pagados por el socio y sus "
                                  "préstamos) sin socio configurado: indíquelo en Configuración para incluirlo en el "
                                  "1009", "/configuracion/#empresa"))
    if anticipos_sin_tercero:
        from .formato import pesos
        incompletos.append(_aviso(f"Anticipos de clientes (2805) por {pesos(anticipos_sin_tercero)} sin tercero en la "
                                  "contabilidad: no se incluyeron en el 1009", "/contabilidad"))
    if sin_tercero:
        from .formato import pesos
        total = sum((oi.valor for oi in sin_tercero), CERO)
        incompletos.append(_aviso(f"{plural(len(sin_tercero), 'ingreso')} sin factura por {pesos(total)} sin tercero "
                                  "(indíquelo en Bancos → Ingresos sin factura)", f"/bancos/ingresos?anio={anio}"))
    if nc_otro_anio:
        from .formato import pesos
        total = sum((nc.total for nc in nc_otro_anio), CERO)
        incompletos.append(_aviso(f"{plural(len(nc_otro_anio), 'nota crédito', 'notas crédito')} de proveedor por {pesos(total)} sobre facturas "
                                  "de años anteriores: no se restan del 1001 de este año (revise con el contador si "
                                  "corresponde corregir el 1001 del año de la factura)", f"/gastos?anio={anio}", falta=()))
    for t in negativos_1001:
        incompletos.append(_aviso(f"{terceros[t].nombre} (NIT {terceros[t].nit}): las notas crédito superan los pagos "
                                  "del año en el 1001; el valor se reportó en cero (revise la categoría y la factura "
                                  "asociada de cada nota)", f"/terceros/{t}?volver=/impuestos/exogena?anio={anio}", falta=()))
    return hojas, incompletos
