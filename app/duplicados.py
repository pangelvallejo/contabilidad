"""Un gasto, un registro: unir la factura electrónica con el gasto que ya se había registrado (casi siempre desde el
extracto del banco), deshacerlo, y revisar los pares que quedaron repetidos en versiones anteriores."""
import json
import re
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import or_
from sqlalchemy.orm import aliased

from . import archivos, bancos, bandeja, contab
from .importacion import DIAS_POSIBLE, _guardar_adjuntos, buscar_posible, normalizar, tercero_desde_parte
from .models import Asiento, DocumentoPendiente, Gasto, MovimientoBanco, PagoGasto
from .planeacion import borrar_depreciaciones, causar_depreciacion_de

# Lo que la factura cambia en el gasto y «Separar la factura» devuelve. La categoría no: es la que eligió el usuario.
FECHAS, VALORES = ("fecha", "vencimiento"), ("subtotal", "iva", "otros_impuestos", "total")
CAMPOS = FECHAS + VALORES + ("tipo_soporte", "numero", "cufe", "proveedor_id", "descripcion", "iva_descontable",
                             "forma_pago", "cuenta_pago")


def _lineas_banco(session, tipo, oid):
    return session.query(MovimientoBanco).filter_by(origen_tipo=tipo, origen_id=oid, estado="conciliado").all()


def _fechas_depreciacion(session, g):
    return [f for (f,) in session.query(Asiento.fecha).filter(Asiento.origen.like(f"depre:{g.id}:%"))]


class _permiso:
    """Transacción interna que respeta los periodos declarados (con `permitir` se registra en ellos y vuelven a quedar
    bloqueados) y los años cerrados, también para los cambios que no mueven asientos."""

    def __init__(self, session, fechas, permitir):
        self.session, self.fechas = session, set(fechas)
        self.bloqueo, self.punto = contab.bloqueo_movido(session, fechas, permitir), None

    def __enter__(self):
        self.bloqueo.__enter__()
        try:
            for f in self.fechas:
                contab.verificar_periodo(self.session, f)
        except Exception:
            self.bloqueo.__exit__(None, None, None)
            raise
        self.punto = self.session.begin_nested()
        return self.punto.__enter__()

    def __exit__(self, *error):
        self.punto.__exit__(*error)
        return self.bloqueo.__exit__(*error)


def _pagar(session, g, fecha, cuenta, lineas):
    """El gasto se pagó completo en `fecha` desde `cuenta`: de contado si es el día de la factura; si no, a crédito con
    ese pago. Las líneas del extracto quedan con el documento que respalda la salida del banco."""
    if g.fecha == fecha:
        g.forma_pago, g.cuenta_pago, g.vencimiento = "contado", cuenta, None
        for m in lineas:  # «Deshacer» en la conciliación ya no puede borrar el gasto: ahora es la factura
            m.origen_tipo, m.origen_id, m.creado_aqui = "gasto", g.id, False
        return None
    g.forma_pago, g.cuenta_pago = "credito", None
    p = PagoGasto(fecha=fecha, cuenta_pago=cuenta, valor=g.total)
    g.pagos.append(p)
    session.flush()
    for m in lineas:
        m.origen_tipo, m.origen_id = "pagogasto", p.id
    return p


def _contabilizar(session, g, depreciado=()):
    """`depreciado`: fechas de las cuotas de depreciación que se borraron; se vuelven a causar hasta la última."""
    session.flush()
    session.refresh(g)
    contab.contabilizar_gasto(session, g)
    for p in g.pagos:
        contab.contabilizar_pago_gasto(session, p)
    if depreciado:
        causar_depreciacion_de(session, g, max(depreciado))


def _guardar_descripcion(g, texto):
    """La descripción del usuario que se reemplaza por la de la factura queda en las notas. Devuelve el renglón."""
    if not texto or texto == g.descripcion:
        return None
    nota = f"Descripción anterior: {' '.join(texto.split())}"
    if nota in (g.notas or "").splitlines():
        return None
    g.anotar(nota)
    return nota


def completar_gasto(session, g, doc, leido, permitir=False, documento=None):
    """Une la factura electrónica al gasto ya registrado, sin duplicarlo. `documento`: su fila de la bandeja."""
    if g.id not in {x.id for x in buscar_posible(session, doc)}:
        raise ValueError("El gasto ya no coincide con la factura (valor, fecha o proveedor, o ya tiene la suya).")
    activo = g.categoria.cuenta.startswith("15")
    depreciado = _fechas_depreciacion(session, g) if activo else []
    fechas = [g.fecha, doc.fecha] + depreciado
    if not g.proveedor_id:
        fechas += [p.fecha for p in g.pagos]  # sus asientos pasan a nombre del proveedor
    with _permiso(session, fechas, permitir):
        if activo:
            borrar_depreciaciones(session, g.id)
        antes = {c: getattr(g, c) for c in CAMPOS}
        lineas = _lineas_banco(session, "gasto", g.id) if g.forma_pago == "contado" else []
        antes.update(pagos=[p.id for p in g.pagos], creado_aqui=any(m.creado_aqui for m in lineas), pago=None,
                     documento=documento.id if documento is not None else None)
        fecha_pago, cuenta = g.fecha, g.cuenta_pago or contab.CTA_CAJA
        g.proveedor = tercero_desde_parte(session, doc.emisor, proveedor=True)
        g.tipo_soporte = "DS" if doc.tipo == "DS" else "FE"
        g.numero, g.cufe, g.fecha = doc.numero, doc.cufe or None, doc.fecha
        g.vencimiento = doc.vencimiento if doc.vencimiento and doc.vencimiento > doc.fecha else None
        g.descripcion = doc.descripcion or g.descripcion
        antes["nota"] = _guardar_descripcion(g, antes["descripcion"])
        g.subtotal, g.iva = doc.subtotal - doc.descuentos + doc.cargos, doc.iva
        g.otros_impuestos, g.total = doc.otros_impuestos, doc.total
        g.iva_descontable = bool(g.categoria.iva_descontable_def and doc.iva > 0)
        session.flush()
        if antes["forma_pago"] == "contado":
            pago = _pagar(session, g, fecha_pago, cuenta, lineas)
            antes["pago"] = pago.id if pago is not None else None
        g.xml_archivo, pdf = _guardar_adjuntos("gastos", leido)
        if pdf:
            g.agregar_soportes(pdf)
            antes["soporte_puesto"] = pdf
        g.antes_de_completar = json.dumps(antes, default=str, ensure_ascii=False)
        _contabilizar(session, g, depreciado)
        if documento is not None:
            documento.estado = "resuelto"
    return g


def separar_factura(session, g):
    """Deshace completar_gasto: el gasto vuelve a sus datos anteriores y la factura queda otra vez en la bandeja."""
    if not g.antes_de_completar:
        raise ValueError("Este gasto no tiene una factura unida que se pueda separar.")
    antes = json.loads(g.antes_de_completar)
    documento = session.get(DocumentoPendiente, antes.get("documento") or 0)
    if documento is None or not documento.archivo or not archivos.ruta_absoluta(documento.archivo).is_file():
        raise ValueError("El archivo de la factura ya no está en la bandeja y se perdería al separarla.")
    if g.notas_credito:
        raise ValueError("El gasto tiene notas crédito asociadas; elimínelas primero.")
    for c in FECHAS:
        antes[c] = date.fromisoformat(antes[c]) if antes[c] else None
    for c in VALORES:
        antes[c] = Decimal(antes[c])
    pago = next((p for p in g.pagos if p.id == antes["pago"] and (p.fecha, p.cuenta_pago, p.valor)
                 == (antes["fecha"], antes["cuenta_pago"] or contab.CTA_CAJA, antes["total"])), None)
    if any(p is not pago and p.id not in antes["pagos"] for p in g.pagos):
        raise ValueError("El gasto tiene otros pagos registrados; elimínelos primero.")
    activo = g.categoria.cuenta.startswith("15")
    depreciado = _fechas_depreciacion(session, g) if activo else []
    fechas = [g.fecha, antes["fecha"]] + depreciado
    if not antes["proveedor_id"]:
        fechas += [p.fecha for p in g.pagos]
    with _permiso(session, fechas, False):
        if activo:
            borrar_depreciaciones(session, g.id)
        lineas = _lineas_banco(session, "gasto", g.id)
        if pago is not None:
            lineas += _lineas_banco(session, "pagogasto", pago.id)
            contab.borrar_asientos(session, f"pagogasto:{pago.id}")
            g.pagos.remove(pago)
        for m in lineas:
            m.origen_tipo, m.origen_id, m.creado_aqui = "gasto", g.id, antes["creado_aqui"]
        for c in CAMPOS:
            setattr(g, c, antes[c])
        puesto = antes.get("soporte_puesto")
        if puesto:
            g.otros_soportes = "\n".join(x for x in g.soportes_extra if x != puesto) or None
            if g.soporte_archivo == puesto:
                g.soporte_archivo = None
                g.agregar_soportes()  # si el usuario agregó otro, pasa a ser el principal
        if antes.get("nota"):
            g.notas = "\n".join(x for x in (g.notas or "").splitlines() if x != antes["nota"]) or None
        g.xml_archivo = g.antes_de_completar = None
        _contabilizar(session, g, depreciado)
        documento.estado, documento.motivo, documento.gasto_id = "pendiente", "posible_duplicado", g.id
        documento.mensaje = "Usted separó esta factura del gasto: únala al gasto que corresponda o regístrela aparte."
    return documento


# ------------------------------------------------------------------ registro a mano

def gasto_parecido(session, g):
    """Otro gasto de la misma fecha y total, con la misma categoría o el mismo proveedor, para preguntar antes de
    registrarlo dos veces."""
    if not g.total:
        return None
    with session.no_autoflush:
        return (session.query(Gasto)
                .filter(Gasto.fecha == g.fecha, Gasto.total == g.total,
                        (Gasto.tipo_soporte == "NC") == (g.tipo_soporte == "NC"),
                        or_(Gasto.categoria_id == g.categoria_id, Gasto.proveedor_id == (g.proveedor_id or 0)))
                .order_by(Gasto.id).first())


def _partir_numero(numero):
    """(prefijo, consecutivo) para comparar: «No. 7», «007» y «Cuenta de cobro 7» son ("", "7"); «FE-0010» y «FE10» son
    ("fe", "10"). Sin dígitos, como «S/N», no hay número."""
    texto = re.sub(r"[^a-z0-9]+", " ", normalizar(re.sub(r"[º°ª]", " ", numero or "")))
    texto = re.sub(r"\b(no|nro|num|numero|n|cuenta|cta|cc|de|cobro|factura|recibo|tiquete|electronica|venta)(?=\b|\d)", " ", texto)
    m = re.fullmatch(r"(.*?)0*(\d+)", texto.replace(" ", ""))
    return m.groups() if m else ("", "")


def gasto_repetido(session, proveedor_id, numero, fecha, total, tipo_soporte):
    """Un gasto que puede ser este mismo soporte: con ese número y proveedor, o por ese valor a pocos días y del mismo
    proveedor (o sin proveedor, como los que salen del extracto)."""
    buscado = _partir_numero(numero)

    def puede_ser(g):
        suyo = _partir_numero(g.numero)
        if g.proveedor_id and g.proveedor_id != proveedor_id:
            return bool(buscado[1]) and suyo == buscado  # al proveedor se le pudo leer mal el NIT
        # Con otro consecutivo son dos cobros iguales, si ambos números son del proveedor: el de un gasto creado desde el
        # extracto es la referencia del banco, y el de un documento soporte lo pone la firma
        return not (g.proveedor_id and buscado[1] and suyo[1] and suyo[1] != buscado[1] and g.origen != "banco"
                    and (g.tipo_soporte == "DS") == (tipo_soporte == "DS"))
    with session.no_autoflush:
        q = session.query(Gasto).filter((Gasto.tipo_soporte == "NC") == (tipo_soporte == "NC")).order_by(Gasto.id.desc())
        if proveedor_id and buscado[1]:
            igual = next((g for g in q.filter(Gasto.proveedor_id == proveedor_id) if _partir_numero(g.numero) == buscado), None)
            if igual is not None:
                return igual
        if not total or not fecha:
            return None
        margen = timedelta(days=DIAS_POSIBLE)
        cercanos = q.filter(Gasto.total == total, Gasto.fecha.between(fecha - margen, fecha + margen)).all()
        return min(filter(puede_ser, cercanos), key=lambda g: abs((g.fecha - fecha).days), default=None)


# ------------------------------------------------------------------ pares ya registrados

CLAVE_DISTINTOS = "gastos_distintos"


def _clave_par(con, sin):
    # Con la hora de creación: SQLite puede volver a usar el número de un gasto eliminado
    return "|".join(f"{g.id}@{g.creado:%Y%m%d%H%M%S}" for g in (con, sin))


def _distintos(session):
    try:
        return set(json.loads(contab.config(session, CLAVE_DISTINTOS, "[]")))
    except ValueError:
        return set()


def pares_repetidos(session):
    """Pares (con factura electrónica, sin ella) que pueden ser el mismo gasto, con la regla de buscar_posible."""
    con, sin = aliased(Gasto), aliased(Gasto)
    margen, distintos = timedelta(days=DIAS_POSIBLE), _distintos(session)
    pares = (session.query(con, sin).join(sin, con.total == sin.total)
             .filter(or_(con.cufe.isnot(None), con.xml_archivo.isnot(None)), sin.cufe.is_(None),
                     sin.xml_archivo.is_(None), con.tipo_soporte != "NC", sin.tipo_soporte != "NC", con.total > 0,
                     or_(sin.proveedor_id.is_(None), sin.proveedor_id == con.proveedor_id))
             .order_by(con.fecha.desc(), con.id).all())
    return [(a, b) for a, b in pares if abs(a.fecha - b.fecha) <= margen and _clave_par(a, b) not in distintos]


def marcar_distintos(session, con, sin):
    contab.set_config(session, CLAVE_DISTINTOS, json.dumps(sorted(_distintos(session) | {_clave_par(con, sin)})))


def unir_gastos(session, con, sin, permitir=False):
    """Deja un solo gasto: el que tiene la factura electrónica. El pago del otro (con su línea del extracto) pasa a él y
    el otro se elimina con sus asientos."""
    if (con.id, sin.id) not in {(a.id, b.id) for a, b in pares_repetidos(session)}:
        raise ValueError("Esos dos gastos ya no coinciden; revise la lista.")
    if con.notas_credito or sin.notas_credito:
        raise ValueError("Uno de los dos gastos tiene notas crédito asociadas: elimínelas primero y vuelva a registrarlas "
                         "después de unirlos.")

    def lineas_de(g):
        return _lineas_banco(session, "gasto", g.id) + [m for p in g.pagos
                                                        for m in _lineas_banco(session, "pagogasto", p.id)]
    lineas = lineas_de(sin)
    if lineas and lineas_de(con):
        raise ValueError("Cada uno está conciliado con una línea distinta del extracto: salió dinero dos veces, así que no "
                         "son el mismo gasto.")
    if con.pagos and sum(p.valor for p in con.pagos) < con.total:
        # Con un abono parcial, la salida de dinero del otro gasto se perdería al eliminarlo
        salidas = [sin.total] if sin.forma_pago == "contado" else [p.valor for p in sin.pagos]
        if Counter(salidas) - Counter(p.valor for p in con.pagos):
            raise ValueError("La factura ya tiene pagos registrados que no coinciden con los del otro gasto; elimínelos y "
                             "vuelva a unirlos.")
    depreciado = _fechas_depreciacion(session, sin)
    fechas = [con.fecha, sin.fecha, *(p.fecha for p in con.pagos + sin.pagos), *depreciado]
    with _permiso(session, fechas, permitir):
        if con.pagos:
            # La factura ya tiene su pago registrado: solo puede recibir la línea del extracto si es la misma salida
            if lineas:
                igual = next((p for p in con.pagos if p.valor == -lineas[0].valor
                              and p.cuenta_pago == lineas[0].banco.cuenta), None)
                if igual is None or len(lineas) > 1:
                    raise ValueError("La factura ya tiene pagos registrados que no coinciden con la línea del extracto; "
                                     "elimínelos y vuelva a unirlos.")
                lineas[0].origen_tipo, lineas[0].origen_id, lineas[0].creado_aqui = "pagogasto", igual.id, False
        elif sin.forma_pago == "contado":
            if lineas or not lineas_de(con):
                _pagar(session, con, sin.fecha, sin.cuenta_pago or contab.CTA_CAJA, lineas)
        elif sin.pagos:
            if lineas_de(con):
                raise ValueError("La factura ya está conciliada con el banco y el otro gasto tiene pagos: elimine primero "
                                 "el pago que no corresponda.")
            con.forma_pago, con.cuenta_pago = "credito", None
            for p in sin.pagos:
                nuevo = PagoGasto(fecha=p.fecha, cuenta_pago=p.cuenta_pago, valor=p.valor)
                con.pagos.append(nuevo)
                session.flush()
                for m in _lineas_banco(session, "pagogasto", p.id):
                    m.origen_id = nuevo.id
        # Lo que el usuario había escrito en el otro no se pierde
        if not con.asunto_id:
            con.asunto_id, con.reembolsable, con.reembolsado = sin.asunto_id, sin.reembolsable, sin.reembolsado
        con.agregar_soportes(sin.soporte_archivo, *sin.soportes_extra)
        con.vida_util_meses = con.vida_util_meses or sin.vida_util_meses
        con.recurrente = con.recurrente or sin.recurrente
        con.notas = "\n".join(dict.fromkeys(x for x in (con.notas, sin.notas) if x)) or None
        con.descripcion = con.descripcion or sin.descripcion
        _guardar_descripcion(con, sin.descripcion)
        borrar_depreciaciones(session, sin.id)
        contab.borrar_asientos(session, f"gasto:{sin.id}")
        for p in sin.pagos:
            contab.borrar_asientos(session, f"pagogasto:{p.id}")
        session.flush()
        bancos.liberar(session, "gasto", sin.id)
        session.delete(sin)
        _contabilizar(session, con, depreciado)
    return con


def comparacion_de(session, g):
    """Factura de la bandeja que parece ser este gasto, para mostrarla en su ficha: (documento, comparación) o None."""
    for p in session.query(DocumentoPendiente).filter_by(gasto_id=g.id, estado="pendiente", motivo="posible_duplicado"):
        c = bandeja.comparacion(session, p)
        if c and any(x.id == g.id for x in c["gastos"]):
            return p, c
    return None
