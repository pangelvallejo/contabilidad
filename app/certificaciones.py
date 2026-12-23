"""Certificaciones de cuentas en participación: qué bimestres faltan, cuál sigue, en qué bimestre queda el ingreso y qué
conviene revisar. El ingreso se reconoce en el bimestre certificado, aunque el gestor expida el documento después."""
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import func
from sqlalchemy.orm import selectinload

from . import contab, impuestos
from .calendario import MESES_BIMESTRE
from .formato import pesos
from .models import CERO, Asiento, CertificacionParticipacion, Config, ContratoParticipacion, PagoImpuesto, fin_de_mes

SIN_INGRESOS = "participacion_sin_ingresos_"  # + contrato, año y bimestre: el usuario dijo que no hubo ingresos


def nombre_bimestre(anio, bimestre):
    return f"{MESES_BIMESTRE[bimestre - 1]} {anio}"


@dataclass
class Periodo:
    """Un bimestre de un contrato que no tiene certificación."""
    contrato: ContratoParticipacion
    anio: int
    bimestre: int
    sin_ingresos: bool = False
    marcable: bool = False  # ningún ingreso cae en él: se puede marcar sin ingresos

    @property
    def nombre(self):
        return nombre_bimestre(self.anio, self.bimestre)

    @property
    def enlace(self):
        """El formulario, con el contrato y el periodo ya puestos."""
        return f"/participacion/certificacion/nueva?contrato={self.contrato.id}&periodo={self.anio}-{self.bimestre}"


def periodo_de(c):
    """(desde, hasta) que cubre una certificación. Sin periodo escrito, el bimestre de su fecha."""
    desde = c.periodo_desde or c.periodo_hasta or c.fecha
    hasta = c.periodo_hasta or c.periodo_desde or c.fecha
    return (c.periodo_desde or impuestos.rango_bimestre(desde.year, impuestos.bimestre_de(desde))[0],
            c.periodo_hasta or impuestos.rango_bimestre(hasta.year, impuestos.bimestre_de(hasta))[1])


def bimestre_de(f):
    return f.year, impuestos.bimestre_de(f)


def bimestres(desde, hasta):
    """[(desde, hasta)] del periodo, cortado por bimestres."""
    res = []
    while desde <= hasta:
        fin = min(impuestos.rango_bimestre(*bimestre_de(desde))[1], hasta)
        res.append((desde, fin))
        desde = fin + timedelta(days=1)
    return res


def repartir(desde, hasta, valor):
    """[(desde, hasta, valor)] por bimestre, en proporción a los meses de cada uno: es una propuesta para corregir con
    lo que diga la certificación."""
    partes = bimestres(desde, hasta)
    meses = [h.month - d.month + 1 for d, h in partes]
    valores = [contab.redondear(valor * m / sum(meses), "1") for m in meses[:-1]]
    return [(d, h, v) for (d, h), v in zip(partes, valores + [valor - sum(valores, CERO)])]


def _contratos(session):
    return (session.query(ContratoParticipacion).options(selectinload(ContratoParticipacion.certificaciones))
            .filter_by(activo=True).order_by(ContratoParticipacion.nombre).all())


def _comienzo(session, k):
    """Desde cuándo se esperan certificaciones: el inicio del contrato o, si no se escribió, la primera certificación.
    Lo anterior al primer año llevado en el programa no se pide (los saldos iniciales suelen ir al 31 de diciembre)."""
    desde = k.fecha_inicio or min((periodo_de(c)[0] for c in k.certificaciones), default=None) or k.creado.date()
    primero = session.query(func.min(Asiento.fecha)).scalar()
    return max(desde, date((primero + timedelta(days=1)).year, 1, 1)) if primero else desde


def _marcados(session):
    claves = session.query(Config.clave).filter(Config.clave.like(f"{SIN_INGRESOS}%"), Config.valor == "si")
    return {tuple(int(x) for x in clave[len(SIN_INGRESOS):].split("_")) for (clave,) in claves}


def marcar_sin_ingresos(session, contrato_id, anio, bimestre, marcar=True):
    contab.set_config(session, f"{SIN_INGRESOS}{contrato_id}_{anio}_{bimestre}", "si" if marcar else None)


def olvidar_contrato(session, contrato_id):
    """Al borrar un contrato se van sus marcas: otro nuevo podría quedar con el mismo número."""
    for c in session.query(Config).filter(Config.clave.like(f"{SIN_INGRESOS}%")):
        if re.match(rf"{SIN_INGRESOS}{contrato_id}_", c.clave):
            session.delete(c)


def _meses_sin_cubrir(k, comienzo, anio, bimestre):
    """[(primer día, último día)] de los meses del bimestre, desde que empezó el contrato, sin certificación."""
    periodos = [periodo_de(c) for c in k.certificaciones]
    meses = [(date(anio, m, 1), fin_de_mes(f"{anio}-{m:02d}")) for m in (2 * bimestre - 1, 2 * bimestre)]
    return [(inicio, fin) for inicio, fin in meses
            if fin >= comienzo and not any(d <= fin and h >= inicio for d, h in periodos)]


def _cubierto(k, comienzo, anio, bimestre):
    return not _meses_sin_cubrir(k, comienzo, anio, bimestre)


def del_bimestre(session, anio, bimestre):
    """[(contrato, None si está certificado o el Periodo que falta)] de los contratos activos en ese bimestre."""
    fin, marcados, res = impuestos.rango_bimestre(anio, bimestre)[1], _marcados(session), []
    for k in _contratos(session):
        comienzo = _comienzo(session, k)
        if comienzo <= fin:
            res.append((k, None if _cubierto(k, comienzo, anio, bimestre)
                        else Periodo(k, anio, bimestre, (k.id, anio, bimestre) in marcados)))
    return res


def sin_certificar(session, hoy):
    """Bimestres terminados sin certificación de cada contrato activo, también los marcados sin ingresos. Los años
    cerrados no se piden: ya no se pueden cambiar."""
    marcados, cerrados, res = _marcados(session), {}, []
    for k in _contratos(session):
        comienzo = _comienzo(session, k)
        anio, bimestre = comienzo.year, impuestos.bimestre_de(comienzo)
        while impuestos.rango_bimestre(anio, bimestre)[1] < hoy:
            if anio not in cerrados:
                cerrados[anio] = contab.anio_cerrado(session, anio)
            if not cerrados[anio] and not _cubierto(k, comienzo, anio, bimestre):
                res.append(Periodo(k, anio, bimestre, (k.id, anio, bimestre) in marcados))
            anio, bimestre = (anio, bimestre + 1) if bimestre < 6 else (anio + 1, 1)
    return sorted(res, key=lambda p: (p.anio, p.bimestre, p.contrato.nombre))


def faltantes(session, hoy):
    return [p for p in sin_certificar(session, hoy) if not p.sin_ingresos]


def _mes_final(inicio, meses):
    """Último día del mes en que termina un periodo de `meses` meses que empieza en `inicio`."""
    n = inicio.year * 12 + inicio.month - 1 + meses - 1
    return fin_de_mes(f"{n // 12}-{n % 12 + 1:02d}")


def periodo_siguiente(session, k, hoy):
    """(desde, hasta) que se propone para la próxima certificación: el que sigue a la última, de la misma duración. Sin
    certificaciones, el primer bimestre que falte o el que está en curso."""
    marcados = _marcados(session)
    if not k.certificaciones:
        for p in sin_certificar(session, hoy):
            if p.contrato.id == k.id and not p.sin_ingresos:
                return impuestos.rango_bimestre(p.anio, p.bimestre)
        f = max(hoy, _comienzo(session, k))
        return impuestos.rango_bimestre(f.year, impuestos.bimestre_de(f))
    desde, hasta = max((periodo_de(c) for c in k.certificaciones), key=lambda p: p[1])
    meses = (hasta.year - desde.year) * 12 + hasta.month - desde.month + 1
    inicio = hasta + timedelta(days=1)
    while (k.id, inicio.year, impuestos.bimestre_de(inicio)) in marcados:
        inicio = impuestos.rango_bimestre(inicio.year, impuestos.bimestre_de(inicio))[1] + timedelta(days=1)
    if desde.day == 1 and inicio.day == 1:
        return inicio, _mes_final(inicio, meses)
    return inicio, impuestos.rango_bimestre(inicio.year, impuestos.bimestre_de(inicio))[1]


def bimestre_distinto(c):
    """(bimestre de la fecha, bimestre del periodo), con su año, si la certificación tiene fecha de otro bimestre."""
    if not c.periodo_hasta:
        return None
    fecha, periodo = bimestre_de(c.fecha), bimestre_de(c.periodo_hasta)
    return (fecha, periodo) if fecha != periodo else None


def en_otro_bimestre(session):
    """Certificaciones de un solo bimestre cuyo ingreso quedó en otro. No se mueven solas: la pantalla ofrece pasarlas.
    Las que ya se declararon con un 2593 se quedan en el bimestre de ese recibo."""
    certs = (session.query(CertificacionParticipacion).options(selectinload(CertificacionParticipacion.contrato))
             .filter(CertificacionParticipacion.periodo_hasta.isnot(None), CertificacionParticipacion.declarada_2593.isnot(True))
             .order_by(CertificacionParticipacion.fecha, CertificacionParticipacion.id))
    return [c for c in certs if bimestre_distinto(c) and len(bimestres(*periodo_de(c))) == 1]


def declarados(session, fechas):
    """{(año, bimestre): ¿su 2593 ya se pagó?} de los bimestres de `fechas` que están pagados o bloqueados."""
    tope, res = contab.periodo_bloqueado_hasta(session), {}
    for f in fechas:
        anio, bimestre = bimestre_de(f)
        pagado = session.query(PagoImpuesto.id).filter_by(formulario="2593", anio=anio, bimestre=bimestre).first() is not None
        if pagado or tope and f <= tope:
            res[anio, bimestre] = pagado
    return dict(sorted(res.items()))


@dataclass
class Cambio:
    """Lo que un registro hace en bimestres declarados. `contable` en False: solo cambiaron textos."""
    avisos: list
    contable: bool = True


@contextmanager
def cambio_de_bimestre(session, fechas, permitir):
    """Envuelve el registro de un ingreso que afecta los bimestres de `fechas`. Si alguno está bloqueado o su 2593 ya se
    pagó, exige el permiso expreso (`permitir`) y dice cuánto cambia el anticipo. No toca los pagos registrados, y los
    años cerrados siguen protegidos por guardar_asiento."""
    fechas = [f for f in fechas if f]
    pagados = declarados(session, fechas)
    antes = {b: impuestos.recibo_2593(session, *b).anticipo_simple for b in pagados}
    cambio = Cambio([])
    with contab.bloqueo_movido(session, fechas, True):
        yield cambio
        session.flush()
    if not cambio.contable:
        return
    for b, pagado in pagados.items():
        nombre, dif = nombre_bimestre(*b), impuestos.recibo_2593(session, *b).anticipo_simple - antes[b]
        cambia = f"{'con' if dif > 0 else 'sin'} este ingreso el anticipo cambia en {pesos(dif)}" if dif else "el anticipo no cambia"
        inicio = f"El recibo 2593 de {nombre} ya se pagó" if pagado else f"El bimestre {nombre} está bloqueado"
        cambio.avisos.append(f"{inicio}: {cambia}." + (" Revise con el contador si debe corregirlo." if dif else ""))
    if cambio.avisos and not permitir:
        raise contab.PeriodoBloqueado(" ".join(cambio.avisos) + " Para registrarlo marque «Permitir cambiar un bimestre ya "
                                      "declarado o bloqueado».")


def pasar_al_certificado(session, c, permitir):
    """Pasa el ingreso al último día de su periodo certificado. Devuelve los avisos, o None si ya estaba en su bimestre."""
    if not bimestre_distinto(c):
        return None
    if c.declarada_2593 or len(bimestres(*periodo_de(c))) > 1:
        raise ValueError("Esta certificación no se puede pasar: ya se declaró con un 2593 o abarca varios bimestres.")
    with cambio_de_bimestre(session, [c.fecha, c.periodo_hasta], permitir) as cambio:
        c.fecha_emision, c.fecha = c.fecha_emision or c.fecha, c.periodo_hasta
        contab.contabilizar_certificacion_participacion(session, c)
    return cambio.avisos


def avisos(session, c):
    """Lo que conviene revisar de una certificación guardada. Son avisos: no impiden nada."""
    res = []
    if c.periodo_desde and c.periodo_hasta:
        cruzadas = (session.query(CertificacionParticipacion)
                    .filter(CertificacionParticipacion.id != c.id, CertificacionParticipacion.periodo_desde <= c.periodo_hasta,
                            CertificacionParticipacion.periodo_hasta >= c.periodo_desde)
                    .order_by(CertificacionParticipacion.periodo_desde))
        for otra in cruzadas:
            if otra.declarada_2593 and not c.declarada_2593:
                bimestre = nombre_bimestre(otra.periodo_hasta.year, impuestos.bimestre_de(otra.periodo_hasta))
                res.append(f"El 2593 de {bimestre} ya reconoció {pesos(otra.valor)} de {otra.contrato.nombre}: verifique que no "
                           "sea el mismo ingreso. Si lo es, elimine esta y adjunte el documento en la que creó el 2593.")
            elif otra.contrato_id == c.contrato_id:
                res.append(f"El periodo se cruza con el de la certificación {otra.referencia or 'sin referencia'} "
                           f"({otra.periodo_desde:%d/%m/%Y} a {otra.periodo_hasta:%d/%m/%Y}, {pesos(otra.valor)}).")
    distinto = bimestre_distinto(c)
    if distinto:
        fecha, periodo = distinto
        res.append(f"El periodo es {nombre_bimestre(*periodo)}, pero la fecha ({c.fecha:%d/%m/%Y}) cae en {nombre_bimestre(*fecha)}: "
                   "el ingreso queda reconocido en el bimestre de la fecha. Si debe quedar en el del periodo, use el último día "
                   "del periodo como fecha."
                   + (" Son años distintos, así que cambia el impuesto de ambos: consúltelo con el contador."
                      if fecha[0] != periodo[0] else ""))
    return res


# ------------------------------------------------------------------ certificación del gestor (art. 18 E.T.)

@dataclass
class Fila:
    """Un periodo del certificado: un ingreso registrado o, sin `cert`, un bimestre marcado sin ingresos."""
    desde: date
    hasta: date
    cert: CertificacionParticipacion | None = None
    cruza: bool = False  # otro ingreso del contrato cubre parte del mismo periodo

    def dato(self, campo):
        """La marca solo dice que no hubo ingresos: de los costos y gastos no se sabe."""
        if self.cert:
            return getattr(self.cert, campo)
        return None if campo in ("costos_contrato", "gastos_contrato") else CERO

    @property
    def bimestre(self):
        return impuestos.bimestre_de(self.desde)

    @property
    def porcentaje(self):
        """El registrado o, si no se escribió, el pactado cuando los valores del periodo lo confirman."""
        if self.cert is None or self.cert.porcentaje:
            return self.cert.porcentaje if self.cert else None
        pactado, base = self.cert.contrato.porcentaje, self.cert.ingresos_contrato
        return pactado if pactado and base and abs(base * pactado / 100 - self.cert.valor) <= 1 else None

    @property
    def no_cuadra(self):
        """Los ingresos del contrato por el porcentaje no dan lo que le corresponde al partícipe."""
        c = self.cert
        return bool(c and c.ingresos_contrato is not None and c.porcentaje
                    and abs(c.ingresos_contrato * c.porcentaje / 100 - c.valor) > 1)


@dataclass
class Certificado:
    """Lo que certifica el gestor de un contrato en un periodo, con lo que ya está registrado."""
    contrato: ContratoParticipacion
    filas: list
    faltan: list          # bimestres terminados del periodo pedido sin información completa
    parciales: list       # ingresos cuyo periodo se sale del pedido: no se pueden partir
    huecos: list = field(default_factory=list)  # nombres de los que faltan dentro de lo certificado: el documento lo dice

    @property
    def desde(self):
        return min(f.desde for f in self.filas)

    @property
    def hasta(self):
        return max(f.hasta for f in self.filas)

    def total(self, campo):
        """None si a algún periodo le falta el dato: una suma parcial parecería el total."""
        valores = [f.dato(campo) for f in self.filas]
        return None if any(v is None for v in valores) else sum(valores, CERO)

    @property
    def con_retencion(self):
        return any(f.dato("retencion") for f in self.filas)

    @property
    def por_periodo(self):
        """Un certificado por cada ingreso registrado."""
        return [Certificado(self.contrato, [f], [], []) for f in self.filas if f.cert]


def certificado_de(c):
    """El de un solo ingreso, con su propio periodo."""
    return Certificado(c.contrato, [Fila(*periodo_de(c), c)], [], [])


def certificados(session, desde, hasta, hoy, contrato_id=None):
    """Un certificado por contrato, activo o no, con los ingresos registrados cuyo periodo cae entre `desde` y `hasta`."""
    q = (session.query(ContratoParticipacion)
         .options(selectinload(ContratoParticipacion.certificaciones), selectinload(ContratoParticipacion.gestor)))
    if contrato_id:
        q = q.filter(ContratoParticipacion.id == contrato_id)
    marcados, res = _marcados(session), []
    for k in q.order_by(ContratoParticipacion.nombre, ContratoParticipacion.id):
        filas, parciales = [], []
        for c in k.certificaciones:
            d, h = periodo_de(c)
            if desde <= d and h <= hasta:
                filas.append(Fila(d, h, c))
            elif d <= hasta and h >= desde:
                parciales.append(c)
        if not filas and not parciales:
            continue
        # Lo certificado puede ser anterior a lo que se pide en la lista: sus huecos también cuentan
        comienzo, faltan, meses = min([_comienzo(session, k), *(f.desde for f in filas)]), [], []
        for f in filas:
            f.cruza = any(o is not f and o.desde <= f.hasta and o.hasta >= f.desde for o in filas)
        ultimo = hoy if k.activo else max(periodo_de(c)[1] for c in k.certificaciones) + timedelta(days=1)
        for d, h in bimestres(desde, hasta):
            anio, bimestre = bimestre_de(d)
            if h < comienzo or h >= ultimo or _cubierto(k, comienzo, anio, bimestre):
                continue
            libre = not any(f.desde <= h and f.hasta >= d for f in filas) and not any(
                periodo_de(c)[0] <= h and periodo_de(c)[1] >= d for c in parciales)
            if libre and (k.id, anio, bimestre) in marcados:
                filas.append(Fila(max(d, comienzo), h))
            else:
                faltan.append(Periodo(k, anio, bimestre, marcable=libre))
                meses += [(m, faltan[-1].nombre) for m in _meses_sin_cubrir(k, comienzo, anio, bimestre)]
        x = Certificado(k, sorted(filas, key=lambda f: (f.desde, f.hasta)) if any(f.cert for f in filas) else [], faltan, parciales)
        if x.filas:
            x.huecos = list(dict.fromkeys(nombre for (d, h), nombre in meses if d <= x.hasta and h >= x.desde))
        res.append(x)
    return res
