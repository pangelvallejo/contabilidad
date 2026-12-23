"""Información exógena (medios magnéticos) en Excel, formatos 1001, 1005, 1006, 1007, 1008 y 1009, y los datos de la
nómina para el formato 2276.

Genera la información base por tercero. Antes de presentar se debe confirmar la obligación de
reportar, la versión vigente de cada formato y las cuantías menores de la resolución del año.
"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import func
from sqlalchemy.orm import joinedload, selectinload

from . import cartera, contab, impuestos, parametros
from .dian_xml import digito_verificacion
from .nomina import PARAFISCALES
from .models import (CERO, Asiento, CertificacionParticipacion, ContratoParticipacion, DocumentoVenta, Empleado, Gasto,
                     Movimiento, NominaEmpleado, OtroIngreso, PagoPrestacion, PlanillaPila, Tercero)
from .formato import pesos, plural
from .reportes import balance_general, saldo_cuenta

COL_TERCERO = ["Tipo de documento", "Número identificación", "DV", "Primer apellido", "Segundo apellido",
               "Primer nombre", "Otros nombres", "Razón social", "Dirección", "Código dpto.", "Código mcp.",
               "País de residencia"]


# Documentos de personas naturales: registro civil, tarjeta de identidad, cédulas, pasaporte, PEP y PPT
PERSONA_NATURAL = {"11", "12", "13", "22", "41", "47", "48"}
TIPOS_DOCUMENTO = {"31": "NIT", "13": "Cédula de ciudadanía", "22": "Cédula de extranjería", "12": "Tarjeta de identidad",
                   "41": "Pasaporte", "47": "Permiso especial de permanencia (PEP)",
                   "48": "Permiso por protección temporal (PPT)", "42": "Documento extranjero"}


def _trae_dv_pegado(nit):
    """NIT de sociedad (empieza por 8 o 9) escrito con su dígito de verificación al final."""
    return len(nit) == 10 and nit[0] in "89" and digito_verificacion(nit[:9]) == nit[9]


def dv_calculado(t: Tercero):
    """Dígito de verificación que le corresponde a un NIT; vacío si no es un NIT o el número no permite calcularlo."""
    nit = t.nit or ""
    if t.tipo_doc != "31" or not (nit.isascii() and nit.isdecimal()) or len(nit) > 15 or _trae_dv_pegado(nit):
        return ""
    return digito_verificacion(nit)


def llenar_dv(session):
    """Escribe el DV de los NIT que no lo tienen; los que ya lo tienen no se tocan. Devuelve cuántos llenó."""
    n = 0
    for t in session.query(Tercero).filter(Tercero.tipo_doc == "31"):
        if not t.dv and (dv := dv_calculado(t)):
            t.dv = dv
            n += 1
    return n


def _datos_tercero(t: Tercero):
    natural = t.tipo_doc in PERSONA_NATURAL
    return [t.tipo_doc, t.nit, t.dv or dv_calculado(t),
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
    if t.tipo_doc in PERSONA_NATURAL and not (t.primer_apellido and t.primer_nombre):
        falta.append("nombres y apellidos")
    if t.tipo_doc == "31":
        dv = dv_calculado(t)
        if _trae_dv_pegado(t.nit or ""):
            falta.append("NIT sin el DV (parece tenerlo al final del número)")
        elif not dv and not t.dv:
            falta.append("NIT solo con números")
        elif dv and t.dv and t.dv != dv:
            falta.append(f"DV correcto (tiene {t.dv} y a ese NIT le corresponde {dv})")
    return falta


def _datos_2276(t: Tercero):
    datos = _datos_tercero(t)
    return datos[:2] + [t.nombre] + datos[3:7] + datos[8:11]


def _aviso(texto, enlace, falta=("tercero",)):
    """Aviso sin tercero real para la lista de incompletos, con un enlace a donde se corrige."""
    t = Tercero(nit="", nombre=texto)
    t.enlace = enlace
    return t, list(falta)


# Entidades que la contabilidad no siempre trae como tercero: (NIT, DV, nombre)
ENTIDADES = {**PARAFISCALES,
             "dian": ("800197268", "4", "DIRECCION DE IMPUESTOS Y ADUANAS NACIONALES DIAN")}
CONCEPTO_PILA = {"pension": "5012", "salud": "5011", "arl": "5011", "ccf": "5010", "sena": "5010", "icbf": "5010"}
# Pasivos por aportes de la nómina y la PILA: cuenta -> subsistemas a los que se giran
APORTES_POR_PAGAR = {"237005": ("salud",), "237006": ("arl",), "237010": ("ccf", "sena", "icbf", "esap", "men"),
                     "238030": ("pension",)}


class _Entidades:
    """Terceros que hacen falta en el informe aunque no estén registrados (SENA, ICBF, DIAN). Los que faltan se arman
    en memoria, con un número negativo como identificador: generar el informe no crea terceros."""

    def __init__(self, session):
        self.session, self.nuevos = session, {}

    def id(self, clave):
        nit, dv, nombre = ENTIDADES[clave]
        t = self.session.query(Tercero).filter_by(nit=nit).first()
        if t is not None:
            return t.id
        numero = -1 - list(ENTIDADES).index(clave)
        if numero not in self.nuevos:
            t = Tercero(tipo_doc="31", nit=nit, dv=dv, nombre=nombre, pais="169")
            t.enlace = "/terceros/nuevo?tipo=proveedor"
            self.nuevos[numero] = t
        return numero


def _voluntarios(planilla):
    """Aportes voluntarios a pensión por código de administradora. Las planillas antiguas no los guardaron y se leen
    de su PDF adjunto; None si ya no está o no se puede leer."""
    if all(l.voluntario is not None for l in planilla.lineas if l.subsistema == "pension"):
        return {l.codigo: l.voluntario for l in planilla.lineas if l.subsistema == "pension"}
    from . import archivos, pila
    try:
        leida = pila.leer_pila(archivos.ruta_absoluta(planilla.archivo).read_bytes())
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    res = defaultdict(lambda: CERO)
    for l in leida.lineas:
        res[l.codigo] += l.voluntario_afiliado + l.voluntario_aportante
    return res


def _aportes_pila(session, anio, entidades):
    """Aportes de la PILA del año para el 1001: ({(concepto, tercero): valor}, líneas sin tercero, voluntarios,
    planillas cuyos voluntarios no se pudieron revisar).

    Cada planilla va en el año en que su aporte se causó (el del mes trabajado, asiento pilacausa) y, si no tiene
    causación aparte, en el año del pago: el mismo año en que está su gasto. Sin intereses de mora ni aportes
    voluntarios a pensión (el 5012 es de aportes obligatorios)."""
    causacion = {int(o.split(":")[1]): f for o, f in session.query(Asiento.origen, Asiento.fecha)
                 .filter(Asiento.origen.like("pilacausa:%")) if o.split(":")[1].isdecimal()}
    valores, sin_tercero, voluntario, sin_revisar = defaultdict(lambda: CERO), [], CERO, []
    planillas = session.query(PlanillaPila).options(selectinload(PlanillaPila.lineas)).order_by(PlanillaPila.id)
    for p in planillas:
        if causacion.get(p.id, p.fecha).year != anio:
            continue
        # Solo hay que buscarlos si en pensión se pagó más que la cotización: solidaridad (obligatoria) o voluntarios
        exceso = any(l.subsistema == "pension" and l.empleador + l.trabajador > l.cotizacion for l in p.lineas)
        aparte = _voluntarios(p) if exceso else {}
        if aparte is None:
            sin_revisar.append(p)
            aparte = {}
        for l in p.lineas:
            valor = l.empleador + l.trabajador
            if l.subsistema == "pension":
                v = min(aparte.get(l.codigo, CERO), valor)
                voluntario, valor = voluntario + v, valor - v
            tercero = l.tercero_id or (entidades.id(l.subsistema) if l.subsistema in ENTIDADES else None)
            if not valor:
                continue
            if tercero is None or l.subsistema not in CONCEPTO_PILA:
                sin_tercero.append((l, valor))
            else:
                valores[(CONCEPTO_PILA[l.subsistema], tercero)] += valor
    return valores, sin_tercero, voluntario, sin_revisar


def _saldos_por_tercero(session, prefijo, fin):
    """{tercero: saldo crédito} de las cuentas que empiezan por el prefijo, al corte."""
    q = (session.query(Movimiento.tercero_id, func.sum(Movimiento.credito), func.sum(Movimiento.debito)).join(Asiento)
         .filter(Movimiento.cuenta.like(f"{prefijo}%"), Asiento.fecha <= fin).group_by(Movimiento.tercero_id))
    return {t: v for t, cr, db in q if (v := contab.redondear(cr or 0) - contab.redondear(db or 0))}


def _pesos_administradoras(session, subsistemas, fin, entidades):
    """Peso de cada administradora en los aportes que se deben al corte: las planillas de meses trabajados hasta el
    corte que se pagaron después y, si aún no hay, la última planilla registrada."""
    tope = f"{fin.year}-{fin.month:02d}"
    planillas = (session.query(PlanillaPila).options(selectinload(PlanillaPila.lineas))
                 .filter(PlanillaPila.periodo_pension <= tope).order_by(PlanillaPila.periodo_pension, PlanillaPila.id).all())
    pendientes = [p for p in planillas if p.fecha > fin] or planillas[-1:]
    pesos_ = defaultdict(lambda: CERO)
    for p in pendientes:
        for l in p.lineas:
            if l.subsistema in subsistemas:
                t = l.tercero_id or (entidades.id(l.subsistema) if l.subsistema in ENTIDADES else None)
                # salud y pensión: lo que se retuvo al trabajador; los demás aportes son del empleador
                pesos_[t] += l.trabajador or l.empleador
    return {t: v for t, v in pesos_.items() if t is not None and v > 0}


def _aportes_por_pagar(session, fin, entidades):
    """Pasivo por aportes a seguridad social y parafiscales al corte, por administradora: ({tercero: saldo}, sin asignar).

    La nómina puede haber acreditado la retención a nombre del empleado y la PILA haberla debitado a nombre de la EPS o
    la AFP. Por eso se parte del saldo de cada cuenta: lo que quedó a nombre de empleados, sin tercero o con saldo
    contrario se compensa y se reparte entre las administradoras."""
    empleados = {t for t, in session.query(Empleado.tercero_id)}
    res, sin_asignar = defaultdict(lambda: CERO), CERO
    for cuenta, subsistemas in APORTES_POR_PAGAR.items():
        saldos = _saldos_por_tercero(session, cuenta, fin)
        total = sum(saldos.values(), CERO)
        if total <= 0:
            continue
        propios = {t: v for t, v in saldos.items() if t is not None and t not in empleados and v > 0}
        resto = total - sum(propios.values(), CERO)
        if resto > 0:
            pesos_ = _pesos_administradoras(session, subsistemas, fin, entidades)
            if not pesos_:
                sin_asignar += resto
            suma, queda = sum(pesos_.values(), CERO), resto
            for i, (t, peso) in enumerate(sorted(pesos_.items())):
                parte = queda if i == len(pesos_) - 1 else contab.redondear(resto * peso / suma, "1")
                propios[t] = propios.get(t, CERO) + parte
                queda -= parte
        elif resto < 0:  # hay saldos contrarios de otros terceros: se compensan en proporción
            suma, queda = total - resto, total
            for i, t in enumerate(sorted(propios)):
                propios[t] = queda if i == len(propios) - 1 else contab.redondear(propios[t] * total / suma, "1")
                queda -= propios[t]
        for t, v in propios.items():
            res[t] += v
    return res, sin_asignar


# ------------------------------------------------------------------ cuentas en participación

# Desde el año gravable 2026 el formato 1001 trae un concepto para los costos que le tocan a un partícipe. El programa
# pide el dato y no afirma que sea obligatorio.
CONCEPTO_COSTOS_PARTICIPE, DESDE_COSTOS_PARTICIPE = "5103", 2026


def _certificaciones(session, inicio, fin):
    return (session.query(CertificacionParticipacion)
            .options(joinedload(CertificacionParticipacion.contrato).joinedload(ContratoParticipacion.gestor))
            .filter(CertificacionParticipacion.fecha.between(inicio, fin))
            .order_by(CertificacionParticipacion.fecha, CertificacionParticipacion.id).all())


def clave_costos(anio, gestor_id):
    return f"costos_participacion_{anio}_{gestor_id}"


def costos_participe(session, anio):
    """[(gestor, costos del contrato a cargo de la firma o None si no se han indicado)] de los gestores del año."""
    if anio < DESDE_COSTOS_PARTICIPE:
        return []
    gestores = {c.contrato.gestor_id: c.contrato.gestor
                for c in _certificaciones(session, date(anio, 1, 1), date(anio, 12, 31))}
    res = []
    for id_, gestor in gestores.items():
        texto = contab.config(session, clave_costos(anio, id_))
        res.append((gestor, contab.d(texto) if texto else None))
    return res


def _certificaciones_por_pedir(certs):
    """Avisos de los ingresos reconocidos al registrar un 2593: falta la certificación del gestor, o llegó después y se
    registró aparte (el mismo ingreso podría estar dos veces en la contabilidad)."""
    avisos = []
    for c in certs:
        if not (c.referencia or "").startswith("Formulario 2593 ") or c.soporte_archivo:
            continue
        bimestre = impuestos.bimestre_de(c.fecha)
        nombre = f"bimestre {bimestre} ({impuestos.nombre_bimestre(bimestre)})"
        despues = [x for x in certs if x.id > c.id and x.contrato.gestor_id == c.contrato.gestor_id
                   and impuestos.bimestre_de(x.fecha) == bimestre and not (x.referencia or "").startswith("Formulario 2593 ")]
        if despues:
            texto = (f"El {nombre} tiene un ingreso de {pesos(c.valor)} reconocido con el 2593 y otra certificación de "
                     f"{c.contrato.gestor.nombre} por {pesos(sum((x.valor for x in despues), CERO))} registrada después. Si es "
                     "el mismo ingreso, elimine una de las dos")
        else:
            texto = (f"Falta la certificación del gestor para el {nombre}: el ingreso de {pesos(c.valor)} se "
                     "reconoció con el 2593. Adjúntela en ese mismo registro, sin crear otro")
        avisos.append(_aviso(texto, f"/participacion/certificacion/{c.id}", falta=()))
    return avisos


# ------------------------------------------------------------------ datos de la nómina para el formato 2276

HOJA_2276 = "Datos para el formato 2276"
TITULO_2276 = "Datos para el formato 2276: confirme versión y columnas con la resolución del año"
NOTA_2276 = ("Por empleado, con lo pagado en el año: cada nómina y cada prestación cuenta en el año de la fecha de su pago, y "
             "las cesantías del fondo, en el año en que se consignaron. No es el archivo del prevalidador ni trae todas sus "
             "columnas (por ejemplo, el ingreso laboral promedio).")
VALORES_2276 = ["Salarios", "Auxilio de transporte", "Prestaciones sociales pagadas (prima y vacaciones)",
                "Cesantías e intereses pagados al trabajador", "Cesantías consignadas al fondo", "Otros pagos",
                "Aporte de salud del trabajador", "Aporte de pensión del trabajador", "Retención en la fuente"]
SALARIO, AUXILIO, PRESTACIONES, CESANTIAS, FONDO, OTROS, SALUD, PENSION, RETENCION = range(len(VALORES_2276))
COLUMNA_2276 = {"auxilio_transporte": AUXILIO, "prima": PRESTACIONES, "vacaciones": PRESTACIONES,
                "cesantias": CESANTIAS, "intereses_cesantias": CESANTIAS}


def _datos_laborales(session, inicio, fin):
    """({tercero del empleado: valores de VALORES_2276}, avisos), por fecha de pago."""
    filas, avisos = defaultdict(lambda: [CERO] * len(VALORES_2276)), []
    nominas = session.query(NominaEmpleado).options(joinedload(NominaEmpleado.empleado), selectinload(NominaEmpleado.lineas),
                                                    selectinload(NominaEmpleado.descuentos)).order_by(NominaEmpleado.periodo).all()
    for n in nominas:
        if not (n.pago_fecha and inicio <= n.pago_fecha <= fin):
            continue
        f = filas[n.empleado.tercero_id]
        f[SALARIO] += n.salario
        f[SALUD] += n.salud
        f[PENSION] += n.pension
        for l in n.lineas:
            f[COLUMNA_2276.get(l.concepto, OTROS)] += l.valor
        f[RETENCION] += sum((x.valor for x in n.descuentos if x.concepto == "retencion"), CERO)
    for p in (session.query(PagoPrestacion).options(joinedload(PagoPrestacion.empleado))
              .filter(PagoPrestacion.fecha.between(inicio, fin))):
        columna = FONDO if p.concepto == "cesantias" and p.fondo_id else COLUMNA_2276.get(p.concepto, OTROS)
        filas[p.empleado.tercero_id][columna] += p.valor
    sin_pagar = [n for n in nominas if n.periodo[:4] == str(inicio.year) and n.devengado > 0
                 and (n.pago_fecha is None or n.pago_fecha > fin)]
    if sin_pagar:
        meses = sorted({f"{n.periodo[5:]}/{n.periodo[:4]}" for n in sin_pagar})
        avisos.append(_aviso(f"{plural(len(sin_pagar), 'nómina')} de {inicio.year} sin pago registrado al 31/12/{inicio.year} por "
                             f"{pesos(sum((n.devengado for n in sin_pagar), CERO))} (meses {', '.join(meses)}): no están en los "
                             "datos del 2276, que se arman con lo pagado. Registre el pago o consulte con el contador si debe "
                             "reportarlas", f"/nomina/?anio={inicio.year}", falta=()))
    return filas, avisos


# ------------------------------------------------------------------ ¿hay que reportar?

TOPE_UVT = 2400


@dataclass
class IngresosFrenteAlTope:
    anio: int
    ingresos: Decimal
    tope: Decimal | None      # None: la UVT del año no está confirmada
    con_movimientos: bool     # ¿hay contabilidad de ese año en el programa?

    @property
    def supera(self):
        return self.tope is not None and self.ingresos > self.tope

    @property
    def concluye(self):
        return self.tope is not None and self.con_movimientos


def obligacion(session, anio):
    """Ingresos brutos contables del año y del anterior frente a 2.400 UVT de cada uno: (años, resultado). El resultado es
    'supera', 'no_supera' o None si falta un dato. Nunca concluye que no hay obligación."""
    anios = []
    for a in (anio, anio - 1):
        inicio, fin = date(a, 1, 1), date(a, 12, 31)
        uvt, estado, _ = parametros.valor(session, "uvt", a)
        anios.append(IngresosFrenteAlTope(
            a, impuestos.ingresos_brutos(session, inicio, fin, base="causacion"),
            None if estado == "provisional" else TOPE_UVT * uvt,
            session.query(Asiento.id).filter(Asiento.fecha.between(inicio, fin)).first() is not None))
    if any(x.supera for x in anios):
        return anios, "supera"
    return anios, "no_supera" if all(x.concluye for x in anios) else None


# ------------------------------------------------------------------ formatos

def generar(session, anio):
    entidades = _Entidades(session)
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
    # PILA: aportes a seguridad social y parafiscales por administradora
    aportes, pila_sin_tercero, voluntario, pila_sin_revisar = _aportes_pila(session, anio, entidades)
    for clave, valor in aportes.items():
        f1001[clave][0] += valor
    costos = costos_participe(session, anio)
    for gestor, valor in costos:
        if valor:
            f1001[(CONCEPTO_COSTOS_PARTICIPE, gestor.id)][0] += valor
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

    # Ingresos sin factura: 4003 intereses y rendimientos financieros, 4002 otros no operacionales, 4012 cuentas en
    # participación
    f1007_otros = defaultdict(lambda: CERO)  # (concepto, tercero_id) -> valor
    sin_tercero = []
    for oi in session.query(OtroIngreso).filter(OtroIngreso.fecha.between(inicio, fin)):
        concepto = ("4012" if oi.cuenta == contab.CTA_INGRESOS_PARTICIPACION else "4003" if oi.cuenta.startswith("4210")
                    else "4001" if oi.cuenta.startswith("41") else "4002")
        if oi.tercero_id is None:
            sin_tercero.append(oi)
            continue
        f1007_otros[(concepto, oi.tercero_id)] += oi.valor
    # Cuentas en participación: con el NIT del gestor y sin repetirlas en el 4001. Las certificaciones son las mismas que
    # están en la contabilidad, incluidas las que se reconocieron al registrar un 2593.
    certs = _certificaciones(session, inicio, fin)
    for c in certs:
        f1007_otros[("4012", c.contrato.gestor_id)] += c.valor
    negativos_1007 = {k: v for k, v in f1007_otros.items() if v < 0 or (v == 0 and k[0] == "4012")}
    f1007_otros = {k: v for k, v in f1007_otros.items() if v > 0}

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
    # Aportes a seguridad social y parafiscales sin pagar al 31-12 (2214), por administradora. La PILA de diciembre se
    # paga en enero, así que en un año con empleados siempre queda saldo.
    aportes_1009, aportes_sin_asignar = _aportes_por_pagar(session, fin, entidades)
    for t, v in aportes_1009.items():
        f1009[("2214", t)] = f1009.get(("2214", t), CERO) + v
    # Salarios y demás pasivos laborales (25), por empleado: 2215; las cesantías consolidadas (2510) van en el 2214
    laborales_sin_tercero = CERO
    for prefijo, concepto in (("2510", "2214"), ("25", "2215")):
        saldos = _saldos_por_tercero(session, prefijo, fin)
        if prefijo == "25":
            for t, v in _saldos_por_tercero(session, "2510", fin).items():
                saldos[t] = saldos.get(t, CERO) - v
        for t, v in saldos.items():
            if v > 0 and t is None:
                laborales_sin_tercero += v
            elif v > 0:
                f1009[(concepto, t)] = f1009.get((concepto, t), CERO) + v
    # Impuestos por pagar al 31-12, a nombre de la DIAN (2204): retenciones (2365), SIMPLE (2404) e IVA (2408). Un saldo a favor no es
    # cuenta por pagar.
    impuestos_por_pagar = sum((max(-saldo_cuenta(session, c, fin), CERO) for c in ("2365", "2404", "2408")), CERO)
    if impuestos_por_pagar:
        f1009[("2204", entidades.id("dian"))] = impuestos_por_pagar

    laborales, avisos_laborales = _datos_laborales(session, inicio, fin)
    terceros = {t.id: t for t in session.query(Tercero)} | entidades.nuevos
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
    if laborales:
        hojas[HOJA_2276] = (COL_TERCERO[:2] + ["Nombre completo"] + COL_TERCERO[3:7] + COL_TERCERO[8:11] + VALORES_2276,
                            [_datos_2276(terceros[t]) + v for t, v in sorted(laborales.items(),
                                                                             key=lambda x: terceros[x[0]].nombre)])
    usados = ({t for (_, t) in f1001} | set(f1005) | set(f1006) | set(f1007) | {t for (_, t) in f1008}
              | {t for (_, t) in f1009}
              | {t for (_, t) in f1007_otros} | set(laborales))
    incompletos = [(terceros[t], faltantes(terceros[t])) for t in usados if faltantes(terceros[t])]
    for t in laborales:
        if terceros[t].tipo_doc == "31":  # a un trabajador se le reporta con su documento de persona, no con NIT
            incompletos.append(_aviso(f"{terceros[t].nombre}: el empleado figura con NIT; indique su tipo de documento",
                                      f"/terceros/{t}?volver=/impuestos/exogena?anio={anio}", falta=()))
    incompletos += _certificaciones_por_pedir(certs) + avisos_laborales
    sin_costos = [g.nombre for g, valor in costos if valor is None]
    if sin_costos:
        incompletos.append(_aviso(f"Escriba los costos del contrato con {' y con '.join(sin_costos)} que le corresponden a la "
                                  f"firma en {anio} (salen de la contabilidad del gestor): desde 2026 el formato 1001 tiene un concepto para los partícipes "
                                  f"({CONCEPTO_COSTOS_PARTICIPE}). Confirme en la resolución si debe reportarlos",
                                  f"/impuestos/exogena?anio={anio}#costos", falta=()))
    for (concepto, t), v in sorted(negativos_1007.items()):
        incompletos.append(_aviso(f"{terceros[t].nombre} (NIT {terceros[t].nit}): sus ingresos del concepto {concepto} suman "
                                  f"{pesos(v)} en el año y no se incluyeron en el 1007", f"/participacion/?anio={anio}"
                                  if concepto == "4012" else f"/bancos/ingresos?anio={anio}", falta=()))
    # Control: el 1007 debe sumar los ingresos del estado de resultados
    suma_1007 = sum((v[0] - v[1] for v in f1007.values()), CERO) + sum(f1007_otros.values(), CERO)
    contables = impuestos.ingresos_brutos(session, inicio, fin, base="causacion")
    diferencia = (contables - suma_1007 - sum((oi.valor for oi in sin_tercero), CERO) - sum(negativos_1007.values(), CERO))
    if diferencia:
        incompletos.append(_aviso(f"El 1007 suma {pesos(suma_1007)} y los ingresos de la contabilidad de {anio}, {pesos(contables)}: "
                                  f"hay {pesos(diferencia)} de asientos hechos a mano, que no vienen de una factura, un ingreso "
                                  "sin factura o una certificación. Defina con el contador si van en el 1007",
                                  f"/contabilidad/mayor?cuenta=4&desde={anio}-01-01&hasta={anio}-12-31", falta=()))
    sin_proveedor = session.query(Gasto).filter(Gasto.fecha.between(inicio, fin), Gasto.proveedor_id.is_(None),
                                                Gasto.tipo_soporte != "NC").all()
    if pila_sin_tercero:
        total = sum((v for _, v in pila_sin_tercero), CERO)
        nombres = ", ".join(sorted({l.nombre for l, _ in pila_sin_tercero}))
        incompletos.append(_aviso(f"Aportes de la PILA por {pesos(total)} sin administradora identificada ({nombres}): "
                                  "no se incluyeron en el 1001", f"/pila/?anio={anio}", falta=("NIT de la administradora",)))
    if voluntario:
        incompletos.append(_aviso(f"Aportes voluntarios a pensión por {pesos(voluntario)} pagados con la PILA: no van en el "
                                  "5012, que es de aportes obligatorios (defina con el contador en qué concepto se reportan)",
                                  f"/pila/?anio={anio}", falta=()))
    if pila_sin_revisar:
        incompletos.append(_aviso(f"{plural(len(pila_sin_revisar), 'planilla')} de la PILA sin su PDF "
                                  f"({', '.join(p.numero for p in pila_sin_revisar)}): el 5012 puede incluir aportes voluntarios a "
                                  "pensión, además del fondo de solidaridad", f"/pila/{pila_sin_revisar[0].id}", falta=()))
    if sin_proveedor:
        total = sum((g.total for g in sin_proveedor), CERO)
        incompletos.append(_aviso(f"{plural(len(sin_proveedor), 'gasto')} por {pesos(total)} sin proveedor "
                                  "(indíquelo en cada gasto para incluirlos en el 1001)", f"/gastos?anio={anio}"))
    if nc_sueltas:
        total = sum((nc.total for nc in nc_sueltas), CERO)
        incompletos.append(_aviso(f"{plural(len(nc_sueltas), 'nota crédito', 'notas crédito')} de proveedor por {pesos(total)} sin factura "
                                  "asociada (indíquela en cada nota para que el 1009 quede exacto)", f"/gastos?anio={anio}"))
    if saldo_socio > 0 and socio is None:
        incompletos.append(_aviso(f"Saldo de {pesos(saldo_socio)} en la 235505 (gastos pagados por el socio y sus "
                                  "préstamos) sin socio configurado: indíquelo en Configuración para incluirlo en el "
                                  "1009", "/configuracion/#empresa"))
    laboral_pendiente = laborales_sin_tercero + aportes_sin_asignar
    if laboral_pendiente:
        incompletos.append(_aviso(f"Pasivos laborales por {pesos(laboral_pendiente)} sin tercero en la contabilidad (2370, "
                                  "2380 y 25): no se incluyeron en el 1009", "/contabilidad"))
    # Control: el 1009 debe sumar lo mismo que el pasivo del balance
    diferencia = balance_general(session, fin)["pasivo"] - sum(f1009.values(), CERO)
    if diferencia:
        incompletos.append(_aviso(f"El 1009 suma {pesos(sum(f1009.values(), CERO))} y el pasivo del balance al 31/12/{anio}, "
                                  f"{pesos(diferencia + sum(f1009.values(), CERO))}: revise la diferencia de {pesos(diferencia)} "
                                  "(saldos sin tercero o de cuentas que este informe no lee)",
                                  f"/contabilidad/balance?corte={anio}-12-31", falta=()))
    if anticipos_sin_tercero:
        incompletos.append(_aviso(f"Anticipos de clientes (2805) por {pesos(anticipos_sin_tercero)} sin tercero en la "
                                  "contabilidad: no se incluyeron en el 1009", "/contabilidad"))
    if sin_tercero:
        total = sum((oi.valor for oi in sin_tercero), CERO)
        incompletos.append(_aviso(f"{plural(len(sin_tercero), 'ingreso')} sin factura por {pesos(total)} sin tercero "
                                  "(indíquelo en Bancos → Ingresos sin factura)", f"/bancos/ingresos?anio={anio}"))
    if nc_otro_anio:
        total = sum((nc.total for nc in nc_otro_anio), CERO)
        incompletos.append(_aviso(f"{plural(len(nc_otro_anio), 'nota crédito', 'notas crédito')} de proveedor por {pesos(total)} sobre facturas "
                                  "de años anteriores: no se restan del 1001 de este año (revise con el contador si "
                                  "corresponde corregir el 1001 del año de la factura)", f"/gastos?anio={anio}", falta=()))
    for t in negativos_1001:
        incompletos.append(_aviso(f"{terceros[t].nombre} (NIT {terceros[t].nit}): las notas crédito superan los pagos "
                                  "del año en el 1001; el valor se reportó en cero (revise la categoría y la factura "
                                  "asociada de cada nota)", f"/terceros/{t}?volver=/impuestos/exogena?anio={anio}", falta=()))
    return hojas, incompletos
