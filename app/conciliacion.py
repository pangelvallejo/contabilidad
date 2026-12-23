"""Propuestas para las líneas pendientes del extracto: el documento abierto que cada una paga o cobra, el traslado entre
bancos propios que forma con una línea de otro extracto y la categoría que se usó la última vez.

Proponer no registra nada: `aplicar` registra la que el usuario acepta y la vincula con la línea, y bancos.deshacer la
revierte. El lector del extracto y los documentos ya registrados (candidatos) están en bancos.py.
"""
import re
from dataclasses import dataclass
from datetime import date, timedelta
from functools import cached_property

from sqlalchemy.orm import selectinload

from . import bancos, cartera, contab, informes, prestaciones
from .formato import MESES
from .formato import pesos as _pesos
from .models import (CERO, Banco, CertificacionParticipacion, Gasto, MovimientoBanco, NominaEmpleado, OtroIngreso, PagoGasto,
                     PagoParticipacion, PagoPrestacion, Recaudo, fin_de_mes)

DIAS = 5  # distancia máxima entre la línea del extracto y lo que se le propone
CTA_INTERESES = "421005"
# Palabras de los extractos que no dicen de qué es el pago: con solo ellas no se aprende una categoría
GENERICAS = set("TRANSFERENCIA TRANSFERENCIAS TRANSF PAGO PAGOS PSE COMPRA COMPRAS DEBITO DEBITOS CREDITO ABONO ABONOS "
                "CONSIGNACION CONSIGNACIONES RETIRO RETIROS MOVIMIENTO AUTOMATICO VIRTUAL INTERNET SUCURSAL SUC CUENTA CTA "
                "BANCO BANCOS OTRO OTROS OTRA OTRAS TARJETA A AL CON DE DEL DESDE EL EN LA LOS LAS O POR Y".split())
# Lo que se repite en los nombres de las empresas y no identifica a ninguna
COMUNES = set("sociedad empresa grupo compania asociados asociadas abogados asesores consultores colombia limitada "
              "servicios".split())


def pesos(valor):
    """Con espacio fijo, para que el botón no parta el renglón entre el signo y la cifra."""
    return _pesos(valor).replace(" ", "\u00a0")


@dataclass
class Propuesta:
    accion: str        # vincular | nomina | prestacion | factura | cambiar_banco | certificacion | venta | intereses | traslado
    tipo: str          # con `id`, el documento que reclama: dos líneas con el mismo par compiten por él
    id: str
    texto: str
    exacta: bool = True
    fecha: date | None = None   # fecha contable de lo que se registraría o cambiaría; None: solo vincula
    objeto: object = None
    enlace: str = ""            # si falta un dato que solo se pide en su propia pantalla

    @property
    def clave(self):
        return f"{self.accion}:{self.tipo}:{self.id}"


def _por_valor(pares):
    """{valor: [objetos]} para encontrar de una vez los documentos que valen lo mismo que una línea."""
    res = {}
    for objeto, valor in pares:
        if valor > 0:
            res.setdefault(contab.redondear(valor), []).append(objeto)
    return res


class Abiertos:
    """Lo que está por pagar, por cobrar y por conciliar, leído una sola vez para proponer sobre muchas líneas."""

    def __init__(self, session):
        self.session, self._usados, self._prestaciones, self._propuestas = session, {}, {}, {}

    def usados(self, banco_id):
        if banco_id not in self._usados:
            self._usados[banco_id] = bancos._ya_conciliados(self.session, banco_id)
        return self._usados[banco_id]

    @cached_property
    def lineas(self):
        """{valor sin signo: líneas pendientes de todos los bancos}"""
        return _por_valor((m, abs(m.valor)) for m in self.session.query(MovimientoBanco).options(
            selectinload(MovimientoBanco.banco)).filter_by(estado="pendiente").order_by(MovimientoBanco.fecha, MovimientoBanco.id))

    @cached_property
    def nominas(self):
        return _por_valor((n, n.neto) for n in self.session.query(NominaEmpleado).options(
            selectinload(NominaEmpleado.lineas), selectinload(NominaEmpleado.descuentos), selectinload(NominaEmpleado.empleado))
            .filter(NominaEmpleado.pago_fecha.is_(None)).order_by(NominaEmpleado.periodo, NominaEmpleado.id))

    @cached_property
    def facturas(self):
        return _por_valor(informes.facturas_por_pagar(self.session, date.max))

    @cached_property
    def certificaciones(self):
        return [c for c in self.session.query(CertificacionParticipacion).options(
            selectinload(CertificacionParticipacion.pagos), selectinload(CertificacionParticipacion.contrato))
            .order_by(CertificacionParticipacion.fecha, CertificacionParticipacion.id) if c.saldo > 0]

    @cached_property
    def ventas(self):
        return _por_valor(cartera.documentos_abiertos(self.session))

    def prestaciones(self, fecha):
        """Las que faltaban por pagar en el mes de la línea."""
        fin = fin_de_mes(f"{fecha:%Y-%m}")
        if fin not in self._prestaciones:
            self._prestaciones[fin] = _por_valor((r, r.pendiente) for r in prestaciones.por_pagar(self.session, fin))
        return self._prestaciones[fin]

    def propuestas(self, mov):
        if mov.id not in self._propuestas:
            self._propuestas[mov.id] = propuestas(self.session, mov, self)
        return self._propuestas[mov.id]


# ------------------------------------------------------------------ propuestas

def propuestas(session, mov, ab=None):
    """Propuestas para una línea pendiente, de la más a la menos segura: el documento ya registrado, lo abierto por el mismo
    valor y el traslado entre bancos propios."""
    ab = ab or Abiertos(session)
    try:
        desde, hasta = mov.fecha - timedelta(days=DIAS), mov.fecha + timedelta(days=DIAS)
    except OverflowError:  # fecha absurda guardada por una versión anterior
        return []
    v, valor = abs(mov.valor), pesos(abs(mov.valor))
    res = [Propuesta("vincular", tipo, str(oid), f"Ya registrado: {texto}, {pesos(x)}")
           for tipo, oid, texto, x in bancos.candidatos(session, mov, usados=ab.usados(mov.banco_id))]
    res += (_salidas if mov.valor < 0 else _entradas)(session, mov, ab, v, valor, desde, hasta)
    for otra in ab.lineas.get(v, []):
        if (otra.valor == -mov.valor and otra.banco.cuenta != mov.banco.cuenta and desde <= otra.fecha <= hasta):
            sale = mov if mov.valor < 0 else otra
            texto = (f"Traslado a {otra.banco.nombre}, donde entró el {otra.fecha:%d/%m}" if sale is mov else
                     f"Traslado desde {otra.banco.nombre}, de donde salió el {otra.fecha:%d/%m}")
            res.append(Propuesta("traslado", "linea", str(otra.id), f"{texto}, {valor}", True, sale.fecha, otra))
    return res


def _nombre(g):
    return (g.proveedor.nombre if g.proveedor else g.categoria.nombre)[:40]


def _salidas(session, mov, ab, v, valor, desde, hasta):
    res = []
    meses = (f"{mov.fecha:%Y-%m}", f"{mov.fecha.replace(day=1) - timedelta(days=1):%Y-%m}")
    for n in ab.nominas.get(v, []):
        if n.periodo in meses:
            anio = f" de {n.periodo[:4]}" if n.periodo[:4] != str(mov.fecha.year) else ""
            res.append(Propuesta("nomina", "pagonomina", str(n.id), f"Pagar nómina de {MESES[int(n.periodo[5:]) - 1]}{anio}, "
                                 f"{n.empleado.nombre[:40]}, {valor}", True, mov.fecha, n))
    for r in ab.prestaciones(mov.fecha).get(v, []):
        res.append(_prestacion(session, mov, r, valor))
    for g in ab.facturas.get(v, []):
        if g.fecha <= hasta:
            res.append(Propuesta("factura", "gasto", str(g.id), f"Pagar {'factura ' + g.numero if g.numero else 'gasto'} de "
                                 f"{_nombre(g)} del {g.fecha:%d/%m}, {valor}", g.fecha <= mov.fecha, mov.fecha, g))
    cuentas = {b.cuenta: b.nombre for b in session.query(Banco)}
    for g in (session.query(Gasto).filter(Gasto.forma_pago == "contado", Gasto.tipo_soporte != "NC", Gasto.total == v,
                                          Gasto.fecha.between(desde, hasta), Gasto.cuenta_pago.like("11%"),
                                          Gasto.cuenta_pago != mov.banco.cuenta).order_by(Gasto.fecha, Gasto.id)):
        if ("gasto", g.id) not in ab.usados(mov.banco_id):
            res.append(Propuesta("cambiar_banco", "gasto", str(g.id), f"Es el gasto de {_nombre(g)} del {g.fecha:%d/%m}, registrado "
                                 f"en {cuentas.get(g.cuenta_pago, 'caja')}: pasarlo a este banco, {valor}", True, g.fecha, g))
    return res


def _prestacion(session, mov, r, valor):
    texto = f"{r.nombre.lower()} de {r.anio}, {r.empleado.nombre[:40]}, {valor}"
    oid = f"{r.empleado.id}-{r.concepto}-{r.anio}-{r.semestre or 0}"
    if r.concepto == "cesantias":
        fondo = _ultimo_fondo(session, r.empleado)
        if fondo is None:  # el fondo o el soporte del pago directo se piden en su pantalla
            return Propuesta("prestacion", "prestacion", oid, f"Registrar {texto} (falta el fondo)", False, mov.fecha, r,
                             f"/nomina/prestaciones/pago?empleado_id={r.empleado.id}&concepto={r.concepto}&anio={r.anio}")
        texto += f", al fondo {fondo.nombre[:30]}"
    return Propuesta("prestacion", "prestacion", oid, f"Pagar {texto}", True, mov.fecha, r)


def _ultimo_fondo(session, e):
    p = (session.query(PagoPrestacion).filter(PagoPrestacion.empleado_id == e.id, PagoPrestacion.fondo_id.isnot(None))
         .order_by(PagoPrestacion.fecha.desc(), PagoPrestacion.id.desc()).first())
    return p.fondo if p else None


def _menciona(descripcion, nombre):
    """¿La línea del banco nombra a ese tercero? Dos palabras de su nombre, o la única que lo distingue."""
    propias = [p for p in bancos._norm(nombre).split() if len(p) >= 4 and p not in COMUNES]
    en_linea = set(bancos._norm(descripcion).split())
    return bool(propias) and sum(p in en_linea for p in set(propias)) >= min(2, len(set(propias)))


def _entradas(session, mov, ab, v, valor, desde, hasta):
    res, cerca = [], []
    for c in ab.certificaciones:
        texto = f"certificación de {c.contrato.gestor.nombre[:40]} del {c.fecha:%d/%m/%Y}"
        if c.saldo == v and c.fecha <= hasta:
            res.append(Propuesta("certificacion", "certificacion", str(c.id), f"Cobrar {texto}, {valor}", c.fecha <= mov.fecha,
                                 mov.fecha, c))
        elif c.saldo > v and c.fecha <= hasta and _menciona(mov.descripcion, c.contrato.gestor.nombre):
            cerca.append(Propuesta("certificacion", "certificacion", str(c.id), f"Abonar {valor} a la {texto}, que tiene por cobrar "
                                   f"{pesos(c.saldo)}", False, mov.fecha, c))
    res += cerca
    for doc in ab.ventas.get(v, []):
        if doc.fecha <= mov.fecha:
            res.append(Propuesta("venta", "venta", str(doc.id), f"Cobrar factura {doc.numero} de {doc.cliente.nombre[:40]}, {valor}",
                                 True, mov.fecha, doc))
    if re.search(r"\b(interes|intereses|rendimiento|rendimientos)\b", bancos._norm(mov.descripcion)):
        res.append(Propuesta("intereses", "intereses", str(mov.id), f"Registrar como intereses, {valor}", False, mov.fecha))
    return res


def buscar(session, mov, clave):
    """La propuesta que el usuario aceptó, calculada otra vez: el documento pudo pagarse o cambiar mientras tanto."""
    p = next((p for p in propuestas(session, mov) if p.clave == clave and not p.enlace), None)
    if p is None:
        raise ValueError("Esa propuesta ya no corresponde: el documento cambió o ya se usó en otra línea. Revise las que "
                         "aparecen ahora.")
    return p


def seguras(session, banco_id, ab=None):
    """[(línea, propuesta)] que se pueden aceptar en lote: el valor coincide exactamente, es la única propuesta de la línea,
    ninguna otra línea de ningún banco reclama el mismo documento y no toca un mes declarado ni un año cerrado."""
    ab, res, tope, cerrados = ab or Abiertos(session), [], contab.periodo_bloqueado_hasta(session), {}

    def abierta(fecha):
        if fecha is None:
            return True
        if fecha.year not in cerrados:
            cerrados[fecha.year] = contab.anio_cerrado(session, fecha.year)
        return not (tope and fecha <= tope) and not cerrados[fecha.year]

    for mov in (session.query(MovimientoBanco).filter_by(banco_id=banco_id, estado="pendiente")
                .order_by(MovimientoBanco.fecha, MovimientoBanco.id)):
        lista = ab.propuestas(mov)
        if len(lista) != 1 or not lista[0].exacta or not abierta(lista[0].fecha):
            continue
        p = lista[0]
        if p.accion == "traslado" and [(q.tipo, q.id) for q in ab.propuestas(p.objeto)] != [("linea", str(mov.id))]:
            continue  # la línea del otro banco también puede ser otra cosa
        if any((q.tipo, q.id) == (p.tipo, p.id) for m in ab.lineas.get(abs(mov.valor), []) if m is not mov
               for q in ab.propuestas(m)):
            continue
        res.append((mov, p))
    return res


# ------------------------------------------------------------------ registrar y vincular

def _vincular(mov, tipo, oid, creado):
    mov.origen_tipo, mov.origen_id, mov.estado, mov.creado_aqui = tipo, oid, "conciliado", creado


def aplicar(session, mov, p):
    """Registra la propuesta aceptada y concilia la línea. Devuelve el mensaje para el usuario."""
    x, v = p.objeto, abs(mov.valor)
    if p.accion == "vincular":
        _vincular(mov, p.tipo, int(p.id), False)
        return "Movimiento vinculado."
    if p.accion == "nomina":
        x.pago_fecha, x.pago_banco_id, x.pago_valor = mov.fecha, mov.banco_id, v
        session.flush()
        contab.contabilizar_pago_nomina(session, x)
        _vincular(mov, "pagonomina", x.id, True)
        return f"Nómina de {x.empleado.nombre} pagada y conciliada."
    if p.accion == "prestacion":
        pago = PagoPrestacion(empleado=x.empleado, concepto=x.concepto, anio=x.anio, semestre=x.semestre, fecha=mov.fecha,
                              banco=mov.banco, valor=v,
                              fondo=_ultimo_fondo(session, x.empleado) if x.concepto == "cesantias" else None)
        prestaciones.registrar_pago(session, pago)
        _vincular(mov, "pagoprestacion", pago.id, True)
        return f"{x.nombre} de {x.empleado.nombre}: pago registrado y conciliado."
    if p.accion == "factura":
        return pagar_factura(session, mov, x)
    if p.accion == "cambiar_banco":
        mov.cuenta_anterior, x.cuenta_pago = x.cuenta_pago, mov.banco.cuenta
        session.flush()
        contab.contabilizar_gasto(session, x)
        _vincular(mov, "gasto", x.id, False)
        return f"El gasto quedó pagado desde {mov.banco.nombre} y conciliado."
    if p.accion == "certificacion":
        return cobrar_certificacion(session, mov, x)
    if p.accion == "venta":
        return cobrar_cliente(session, mov, x.cliente_id, {x: v})
    if p.accion == "intereses":
        return otro_ingreso(session, mov, CTA_INTERESES, "Intereses")
    return trasladar(session, mov, x.banco, x)


def pagar_factura(session, mov, g):
    if mov.valor >= 0:
        raise ValueError("Solo las salidas de dinero se registran como pago a proveedor.")
    if -mov.valor > g.saldo:
        raise ValueError("El valor supera el saldo de la factura del proveedor.")
    p = PagoGasto(fecha=mov.fecha, cuenta_pago=mov.banco.cuenta, valor=-mov.valor)
    session.add(p)
    g.pagos.append(p)
    session.flush()
    contab.contabilizar_pago_gasto(session, p)
    _vincular(mov, "pagogasto", p.id, True)
    return f"Pago aplicado a {g.numero or 'la factura'}; saldo pendiente {pesos(g.saldo)}."


def cobrar_cliente(session, mov, cliente_id, aplicaciones=None, medio_electronico=False):
    """Recaudo del cliente, aplicado a `aplicaciones` ({factura: valor}) o, sin ellas, a sus facturas más antiguas."""
    if mov.valor <= 0:
        raise ValueError("Solo las entradas de dinero se registran como recaudo.")
    rec = Recaudo(fecha=mov.fecha, cliente_id=cliente_id, banco_id=mov.banco_id, valor=mov.valor,
                  medio_electronico=medio_electronico, referencia=(mov.referencia or mov.descripcion)[:80],
                  notas="Conciliación bancaria")
    session.add(rec)
    if aplicaciones is None:
        aplicaciones = {doc: v for doc, _, v in cartera.aplicar_automatico(session, cliente_id, mov.valor, hasta=mov.fecha)[0]}
        mensaje = ("Recaudo registrado y aplicado a las facturas más antiguas." if aplicaciones
                   else "Recaudo registrado como anticipo (el cliente no tiene facturas pendientes).")
    else:
        mensaje = f"Recaudo registrado y aplicado a la factura {', '.join(doc.numero for doc in aplicaciones)}."
    cartera.registrar_aplicaciones(rec, aplicaciones)
    session.flush()
    contab.contabilizar_recaudo(session, rec)
    _vincular(mov, "recaudo", rec.id, True)
    return mensaje


def cobrar_certificacion(session, mov, c):
    if mov.valor <= 0:
        raise ValueError("Solo las entradas de dinero se registran como pago del socio gestor.")
    if mov.valor > c.saldo:
        raise ValueError("La transferencia supera el saldo por cobrar de esa certificación.")
    p = PagoParticipacion(fecha=mov.fecha, banco_id=mov.banco_id, valor=mov.valor,
                          referencia=(mov.referencia or mov.descripcion or "")[:80] or None)
    c.pagos.append(p)
    session.flush()
    session.refresh(p)
    contab.contabilizar_pago_participacion(session, p)
    _vincular(mov, "pagoparticipacion", p.id, True)
    return f"Pago de {c.contrato.gestor.nombre} aplicado a la certificación; por cobrar {pesos(c.saldo)}."


def otro_ingreso(session, mov, cuenta, nombre):
    oi = OtroIngreso(fecha=mov.fecha, banco_id=mov.banco_id, cuenta=cuenta, valor=mov.valor, descuentos=CERO,
                     concepto=(mov.descripcion or nombre)[:160], referencia=(mov.referencia or "")[:80] or None,
                     notas="Conciliación bancaria")
    session.add(oi)
    session.flush()
    session.refresh(oi)
    contab.contabilizar_otro_ingreso(session, oi)
    _vincular(mov, "otroingreso", oi.id, True)
    return f"Ingreso registrado en {nombre}. Puede completar el tercero en Ingresos sin factura."


def opuesta(session, mov, banco):
    """La única línea pendiente de ese banco que puede ser la otra parte del traslado; None si no hay o hay varias."""
    lineas = [p.objeto for p in propuestas(session, mov) if p.accion == "traslado" and p.objeto.banco_id == banco.id]
    return lineas[0] if len(lineas) == 1 else None


def trasladar(session, mov, banco, otra=None):
    """Traslado entre dos bancos propios: un solo asiento, con la fecha de la salida, que respalda la línea de cada extracto.
    Sin `otra`, la línea del segundo banco se vincula cuando se importe su extracto."""
    if banco.cuenta == mov.banco.cuenta:
        raise ValueError("Elija otro banco: los dos llevan la misma cuenta contable.")
    origen, destino = (mov.banco, banco) if mov.valor < 0 else (banco, mov.banco)
    fecha = otra.fecha if otra is not None and mov.valor > 0 else mov.fecha
    v = abs(mov.valor)
    a = contab.guardar_asiento(session, origen=None, tipo="AJ", fecha=fecha, tercero_id=None,
                               descripcion=f"Traslado de {origen.nombre} a {destino.nombre}",
                               lineas=[(destino.cuenta, v, 0, None, None), (origen.cuenta, 0, v, None, None)])
    for linea in filter(None, (mov, otra)):
        _vincular(linea, "asiento", a.id, True)
    if otra is not None:
        return f"Traslado de {origen.nombre} a {destino.nombre} registrado; quedaron conciliadas las líneas de los dos bancos."
    return (f"Traslado de {origen.nombre} a {destino.nombre} registrado. La línea de {banco.nombre} queda por vincular en su "
            "conciliación.")


# ------------------------------------------------------------------ categoría aprendida

def clave_descripcion(descripcion):
    """La descripción sin tildes, cifras ni signos, en mayúsculas; vacía si lo que queda no dice de qué es el pago."""
    palabras = re.sub(r"[\d_]+", " ", bancos._norm(descripcion)).upper().split()
    return " ".join(palabras) if any(len(p) > 1 and p not in GENERICAS for p in palabras) else ""


def categorias_aprendidas(session, movs):
    """{id de la línea: categoría activa que tuvo la última salida conciliada con la misma descripción}."""
    claves = {m.id: clave_descripcion(m.descripcion) for m in movs if m.valor < 0}
    buscadas = set(filter(None, claves.values()))
    if not buscadas:
        return {}
    ultimas = {}
    for descripcion, tipo, oid in (session.query(MovimientoBanco.descripcion, MovimientoBanco.origen_tipo, MovimientoBanco.origen_id)
                                   .filter(MovimientoBanco.estado == "conciliado", MovimientoBanco.valor < 0,
                                           MovimientoBanco.origen_tipo.in_(("gasto", "pagogasto")))
                                   .order_by(MovimientoBanco.fecha, MovimientoBanco.id)):
        clave = clave_descripcion(descripcion)
        if clave in buscadas:
            ultimas[clave] = (tipo, oid)
    res = {}
    for mid, clave in claves.items():
        tipo, oid = ultimas.get(clave, (None, None))
        documento = session.get(Gasto if tipo == "gasto" else PagoGasto, oid) if tipo else None
        g = documento.gasto if tipo == "pagogasto" and documento is not None else documento
        if g is not None and g.categoria.activa:
            res[mid] = g.categoria
    return res
