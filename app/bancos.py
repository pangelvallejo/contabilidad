"""Importación de extractos bancarios (CSV o Excel) y conciliación con los movimientos registrados.

El lector reconoce las columnas por su nombre (fecha, descripción, valor o débito/crédito) sin importar
el banco; si el archivo no trae encabezados reconocibles, la importación lo informa y no carga nada.
"""
import csv
import hashlib
import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from openpyxl import load_workbook

from sqlalchemy import func, or_

from . import contab
from .models import CERO, Asiento, Banco, MovimientoBanco, Movimiento, PagoGasto, PagoImpuesto, Recaudo

NOMBRES = {
    "fecha": ("fecha", "fecha transaccion", "fecha de transaccion", "fecha movimiento", "date", "fecha operacion"),
    "descripcion": ("descripcion", "concepto", "detalle", "transaccion", "description", "referencia 1", "movimiento"),
    "valor": ("valor", "monto", "importe", "amount", "valor transaccion", "vlr"),
    "debito": ("debito", "debitos", "retiro", "retiros", "salida", "salidas", "cargo", "egreso", "debit"),
    "credito": ("credito", "creditos", "consignacion", "consignaciones", "deposito", "entrada", "abono", "ingreso",
                "credit"),
    "referencia": ("referencia", "documento", "no. documento", "comprobante", "ref", "referencia 2"),
    "naturaleza": ("naturaleza", "tipo", "tipo movimiento", "tipo de movimiento", "d c", "dc", "signo", "db cr",
                   "debito credito", "tipo transaccion"),
}
SALIDAS = ("d", "db", "dr", "debito", "debit", "retiro", "salida", "egreso", "cargo", "-")


def _norm(t):
    t = unicodedata.normalize("NFKD", str(t or "")).encode("ascii", "ignore").decode().lower().strip()
    return re.sub(r"[^a-z0-9 ]+", " ", t).strip()


def _numero(v):
    if v is None or v == "":
        return CERO
    if isinstance(v, (int, float, Decimal)):
        return Decimal(str(v))
    t = str(v).strip().replace("$", "").replace(" ", "").replace("COP", "")
    neg = t.startswith("-") or t.startswith("(") or t.endswith("-")
    t = t.strip("()-+")
    if not t:
        return CERO
    # El separador decimal es el ÚLTIMO que aparece (1.234.567,89 ó 1,234,567.89 ó 6,000.00 ó 250.000)
    ultimo_punto, ultima_coma = t.rfind("."), t.rfind(",")
    if ultimo_punto > ultima_coma:
        decimal_ok = len(t) - ultimo_punto - 1 != 3 or "," in t  # "250.000" sin coma = miles
        t = t.replace(",", "")
        if not decimal_ok:
            t = t.replace(".", "")
    elif ultima_coma > ultimo_punto:
        # "1,500,000" o "6,000" (miles al estilo inglés, sin decimales) frente a "1.500,50" o "250,00"
        if len(t) - ultima_coma - 1 == 3 and "." not in t:
            t = t.replace(",", "")
        else:
            t = t.replace(".", "").replace(",", ".")
    try:
        valor = Decimal(t)
    except InvalidOperation:
        return CERO
    if not valor.is_finite():  # 'nan' o 'inf' de una celda vacía exportada por una hoja de cálculo
        return CERO
    return -valor if neg else valor


def _fecha(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    t = str(v or "").strip()[:19]
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%Y/%m/%d", "%d/%m/%y", "%d.%m.%Y", "%Y%m%d", "%d/%m/%Y %H:%M",
                "%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%d-%m-%y"):
        try:
            f = datetime.strptime(t, fmt).date()
        except ValueError:
            continue
        return f if 2000 <= f.year <= 2100 else None  # una fecha de otro siglo es una celda mal leída
    return None


TOPE_FILAS, TOPE_COLUMNAS, TOPE_EXCEL = 100_000, 50, 100 * 1024 * 1024  # este, descomprimido
FILAS_EXCEL = 1_048_576  # las que tiene una hoja


class TablaDemasiadoGrande(ValueError):
    pass


def _con_datos(filas):
    """Las filas con algún dato. Un Excel con formato hasta la última fila trae un millón de filas vacías."""
    res = []
    for fila in filas:
        if any(c is not None and c != "" for c in fila):
            if len(res) == TOPE_FILAS:
                raise TablaDemasiadoGrande(f"El archivo tiene más de {TOPE_FILAS:,} filas: impórtelo por partes, por "
                                           "ejemplo un mes a la vez.".replace(",", ".", 1))
            res.append(list(fila))
    return res


def leer_tabla(nombre: str, contenido: bytes):
    """Devuelve lista de filas (listas de celdas) del CSV o de la primera hoja del Excel, sin las vacías."""
    if nombre.lower().endswith((".xlsx", ".xlsm")):
        with zipfile.ZipFile(io.BytesIO(contenido)) as z:
            if sum(i.file_size for i in z.infolist()) > TOPE_EXCEL:
                raise TablaDemasiadoGrande("El Excel es demasiado grande para ser un extracto; no se leyó.")
        wb = load_workbook(io.BytesIO(contenido), read_only=True, data_only=True)
        ws = wb.active
        return _con_datos(ws.iter_rows(values_only=True, max_row=min(ws.max_row or FILAS_EXCEL, FILAS_EXCEL),
                                       max_col=min(ws.max_column or TOPE_COLUMNAS, TOPE_COLUMNAS)))
    texto = None
    for cod in ("utf-8-sig", "latin-1"):
        try:
            texto = contenido.decode(cod)
            break
        except UnicodeDecodeError:
            continue
    muestra = texto[:4000]
    try:
        dialecto = csv.Sniffer().sniff(muestra, delimiters=";,\t|")
    except csv.Error:
        dialecto = csv.excel
        dialecto.delimiter = ";" if muestra.count(";") > muestra.count(",") else ","
    return _con_datos(csv.reader(io.StringIO(texto), dialecto))


def detectar_columnas(filas):
    """Busca la fila de encabezados y devuelve (índice fila encabezado, {campo: índice columna})."""
    for i, fila in enumerate(filas[:30]):
        normal = [_norm(c) for c in fila]
        mapa = {}
        for campo, nombres in NOMBRES.items():
            for j, c in enumerate(normal):
                if c in nombres and campo not in mapa:
                    mapa[campo] = j
        if "fecha" in mapa and ("valor" in mapa or "debito" in mapa or "credito" in mapa):
            return i, mapa
    return None, {}


@dataclass
class LineaExtracto:
    fecha: date
    descripcion: str
    valor: Decimal
    referencia: str | None


def extraer(filas, mapa, fila_encabezado):
    """Devuelve (líneas, omitidas): filas sin fecha o sin valor reconocible, y filas de saldo, se omiten."""
    lineas = []
    omitidas = 0
    inicio = fila_encabezado + 1 if fila_encabezado is not None else 0
    # La columna de naturaleza (D/C) solo manda cuando el archivo trae los valores sin signo: si hay negativos, el
    # signo ya viene en el valor y "Tipo" describe la operación (Pago, Transferencia…), no el sentido.
    con_signo = "valor" in mapa and any(
        _numero(f[mapa["valor"]]) < 0 for f in filas[inicio:] if f and mapa["valor"] < len(f))
    for fila in filas[inicio:]:
        if not fila or all(c in (None, "") for c in fila):
            continue

        def celda(campo):
            j = mapa.get(campo)
            return fila[j] if j is not None and j < len(fila) else None

        f = _fecha(celda("fecha"))
        desc = str(celda("descripcion") or "").strip()[:250] or "Movimiento"
        if f is None or _norm(desc).startswith("saldo"):
            omitidas += 1
            continue
        if "valor" in mapa:
            valor = _numero(celda("valor"))
            nat = _norm(celda("naturaleza")) if "naturaleza" in mapa and not con_signo else ""
            if valor > 0 and nat and (nat in SALIDAS or nat.startswith(("debit", "retiro", "salida", "egreso", "cargo"))):
                valor = -valor  # el banco trae el valor sin signo y el sentido en otra columna
        else:
            valor = _numero(celda("credito")) - abs(_numero(celda("debito")))
        if valor == 0:
            omitidas += 1
            continue
        ref = str(celda("referencia") or "").strip()[:80] or None
        lineas.append(LineaExtracto(f, desc, contab.redondear(valor), ref))
    return lineas, omitidas


def importar_extracto(session, banco: Banco, nombre: str, contenido: bytes, mapa_manual=None):
    """Guarda las líneas nuevas del extracto. Devuelve (nuevas, repetidas, omitidas)."""
    filas = leer_tabla(nombre, contenido)
    if mapa_manual:
        enc, mapa = mapa_manual.get("fila_encabezado"), mapa_manual
    else:
        enc, mapa = detectar_columnas(filas)
    if not mapa:
        raise ValueError("No se reconocieron las columnas del extracto (se necesitan fecha y valor, o débito/crédito).")
    nuevas = repetidas = 0
    lineas, omitidas = extraer(filas, mapa, enc)
    # La huella no depende del orden del archivo: dos movimientos idénticos el mismo día se numeran 1, 2…
    # y solo se agregan los que superen a los ya guardados con esa misma huella base.
    contador = {}
    for l in lineas:
        base = f"{l.fecha}|{l.valor}|{_norm(l.descripcion)}|{l.referencia or ''}"
        contador[base] = contador.get(base, 0) + 1
        huella = hashlib.sha1(f"{base}|#{contador[base]}".encode()).hexdigest()
        if session.query(MovimientoBanco).filter_by(banco_id=banco.id, huella=huella).first():
            repetidas += 1
            continue
        session.add(MovimientoBanco(banco_id=banco.id, fecha=l.fecha, descripcion=l.descripcion, valor=l.valor,
                                    referencia=l.referencia, huella=huella))
        nuevas += 1
    session.commit()
    return nuevas, repetidas, omitidas


# ------------------------------------------------------------------ conciliación

def _ya_conciliados(session, banco_id=None):
    """Pares (tipo, id) que ya respaldan una línea del extracto. Un asiento manual puede respaldar una línea en cada banco
    (un traslado entre cuentas propias): con `banco_id`, los asientos cuentan solo si se usaron en ese banco."""
    q = session.query(MovimientoBanco.origen_tipo, MovimientoBanco.origen_id).filter_by(estado="conciliado")
    if banco_id is not None:
        q = q.filter(or_(MovimientoBanco.origen_tipo != "asiento", MovimientoBanco.banco_id == banco_id))
    return set(q)


def candidatos(session, mov: MovimientoBanco, dias=5, usados=None):
    """Movimientos registrados en el programa que podrían corresponder a la línea del extracto.
    `usados` (pares ya conciliados) puede pasarse calculado una vez para muchas líneas."""
    if usados is None:
        usados = _ya_conciliados(session, mov.banco_id)
    try:
        desde, hasta = mov.fecha - timedelta(days=dias), mov.fecha + timedelta(days=dias)
    except OverflowError:  # fecha absurda guardada por una versión anterior
        return []
    res = []
    cuenta = mov.banco.cuenta
    if mov.valor > 0:
        for r in session.query(Recaudo).filter(Recaudo.banco_id == mov.banco_id, Recaudo.fecha.between(desde, hasta),
                                               Recaudo.valor == mov.valor):
            if ("recaudo", r.id) not in usados:
                res.append(("recaudo", r.id, f"Recaudo {r.cliente.nombre} {r.fecha:%d/%m}", r.valor))
        from .models import OtroIngreso
        for oi in session.query(OtroIngreso).filter(OtroIngreso.banco_id == mov.banco_id,
                                                    OtroIngreso.fecha.between(desde, hasta)):
            if oi.neto == mov.valor and ("otroingreso", oi.id) not in usados:
                res.append(("otroingreso", oi.id, f"{oi.concepto[:40]} {oi.fecha:%d/%m}", oi.neto))
        from .models import PagoParticipacion
        for pp in session.query(PagoParticipacion).filter(PagoParticipacion.banco_id == mov.banco_id,
                                                          PagoParticipacion.fecha.between(desde, hasta),
                                                          PagoParticipacion.valor == mov.valor):
            if ("pagoparticipacion", pp.id) not in usados:
                res.append(("pagoparticipacion", pp.id,
                            f"Cuentas en participación {pp.certificacion.contrato.gestor.nombre[:30]} {pp.fecha:%d/%m}",
                            pp.valor))
        # La nota crédito de contado de un proveedor es un reintegro: dinero que entra al banco
        from .models import Gasto
        for g in session.query(Gasto).filter(Gasto.cuenta_pago == cuenta, Gasto.forma_pago == "contado",
                                             Gasto.tipo_soporte == "NC", Gasto.fecha.between(desde, hasta),
                                             Gasto.total == mov.valor):
            if ("gasto", g.id) not in usados:
                nombre = g.proveedor.nombre if g.proveedor else g.categoria.nombre
                res.append(("gasto", g.id, f"Nota crédito {nombre} {g.fecha:%d/%m}", g.total))
    else:
        v = -mov.valor
        for p in session.query(PagoGasto).filter(PagoGasto.cuenta_pago == cuenta, PagoGasto.fecha.between(desde, hasta),
                                                 PagoGasto.valor == v):
            if ("pagogasto", p.id) not in usados:
                nombre = p.gasto.proveedor.nombre if p.gasto.proveedor else p.gasto.categoria.nombre
                res.append(("pagogasto", p.id, f"Pago {nombre} {p.fecha:%d/%m}", p.valor))
        from .models import Gasto
        for g in session.query(Gasto).filter(Gasto.cuenta_pago == cuenta, Gasto.forma_pago == "contado",
                                             Gasto.tipo_soporte != "NC", Gasto.fecha.between(desde, hasta),
                                             Gasto.total == v):
            if ("gasto", g.id) not in usados:
                nombre = g.proveedor.nombre if g.proveedor else g.categoria.nombre
                res.append(("gasto", g.id, f"Gasto {nombre} {g.fecha:%d/%m}", g.total))
        for p in session.query(PagoImpuesto).filter(PagoImpuesto.banco_id == mov.banco_id,
                                                    PagoImpuesto.fecha.between(desde, hasta)):
            if p.total == v and ("impuesto", p.id) not in usados:
                res.append(("impuesto", p.id, f"Impuesto {p.formulario} {p.fecha:%d/%m}", p.total))
        from .models import PlanillaPila
        for p in session.query(PlanillaPila).filter(PlanillaPila.banco_id == mov.banco_id,
                                                    PlanillaPila.fecha.between(desde, hasta), PlanillaPila.total == v):
            if ("pila", p.id) not in usados:
                res.append(("pila", p.id, f"PILA {p.numero} {p.periodo_salud} {p.fecha:%d/%m}", p.total))
        from .models import NominaEmpleado
        for n in session.query(NominaEmpleado).filter(NominaEmpleado.pago_banco_id == mov.banco_id,
                                                      NominaEmpleado.pago_fecha.between(desde, hasta),
                                                      NominaEmpleado.pago_valor == v):
            if ("pagonomina", n.id) not in usados:
                res.append(("pagonomina", n.id, f"Nómina {n.periodo} {n.empleado.nombre[:30]} {n.pago_fecha:%d/%m}",
                            n.pago_valor))
        from .models import PagoPrestacion
        for p in session.query(PagoPrestacion).filter(PagoPrestacion.banco_id == mov.banco_id,
                                                      PagoPrestacion.fecha.between(desde, hasta), PagoPrestacion.valor == v):
            if ("pagoprestacion", p.id) not in usados:
                res.append(("pagoprestacion", p.id, f"{p.nombre} {p.empleado.nombre[:30]} {p.fecha:%d/%m}", p.valor))
    # Asientos manuales sobre la cuenta del banco
    for m in (session.query(Movimiento).join(Asiento).filter(Movimiento.cuenta == cuenta, Asiento.origen.is_(None),
                                                            Asiento.fecha.between(desde, hasta))):
        neto = m.debito - m.credito
        if neto == mov.valor and ("asiento", m.asiento_id) not in usados:
            res.append(("asiento", m.asiento_id, f"Asiento {m.asiento.descripcion[:40]}", abs(neto)))
    return res


def conciliar_automatico(session, banco_id):
    """Vincula las líneas pendientes que tienen un único candidato, siempre que ese documento no sea también el
    candidato de otra línea del extracto (dos consignaciones iguales el mismo día se dejan para revisión manual)."""
    usados = _ya_conciliados(session, banco_id)
    pendientes = session.query(MovimientoBanco).filter_by(banco_id=banco_id, estado="pendiente").all()
    opciones = {mov.id: [(c[0], c[1]) for c in candidatos(session, mov, usados=usados)] for mov in pendientes}
    demanda = {}
    for lista in opciones.values():
        for clave in lista:
            demanda[clave] = demanda.get(clave, 0) + 1
    n = 0
    for mov in pendientes:
        lista = opciones[mov.id]
        if len(lista) == 1 and demanda[lista[0]] == 1:
            mov.origen_tipo, mov.origen_id, mov.estado, mov.creado_aqui = lista[0][0], lista[0][1], "conciliado", False
            n += 1
    session.commit()
    return n


def saldo_extracto(session, banco_id, hasta=None):
    q = session.query(MovimientoBanco).filter_by(banco_id=banco_id)
    if hasta:
        q = q.filter(MovimientoBanco.fecha <= hasta)
    return sum((m.valor for m in q), CERO)


def sugerir_categoria_bancaria(descripcion: str):
    """Para cargos típicos del banco: 4x1000, comisiones, cuota de manejo, intereses."""
    d = _norm(descripcion)
    if "4x1000" in d or "gmf" in d or "gravamen" in d or "4 x 1000" in d:
        return "Gravamen 4x1000"
    if "comision" in d or "cuota de manejo" in d or "cuota manejo" in d:
        return "Comisiones (pasarela Bold, bancos)"
    if "iva" in d and ("comision" in d or "cuota" in d):
        return "Comisiones (pasarela Bold, bancos)"
    if "interes" in d:
        return "Intereses"
    return None


TIPOS_ORIGEN = {"recaudo", "pagogasto", "gasto", "impuesto", "asiento", "otroingreso", "pagoparticipacion", "pila",
                "pagonomina", "pagoprestacion"}


def origen_existe(session, tipo, oid) -> bool:
    from .models import Gasto
    from .models import NominaEmpleado, OtroIngreso, PagoParticipacion, PagoPrestacion, PlanillaPila
    modelo = {"recaudo": Recaudo, "pagogasto": PagoGasto, "gasto": Gasto, "impuesto": PagoImpuesto, "asiento": Asiento,
              "otroingreso": OtroIngreso, "pagoparticipacion": PagoParticipacion, "pila": PlanillaPila,
              "pagonomina": NominaEmpleado, "pagoprestacion": PagoPrestacion}
    return tipo in modelo and session.get(modelo[tipo], oid) is not None


def exigir_sin_conciliar(session, tipo, oid, antes, ahora, fecha_antes=None):
    """Un documento conciliado con una línea del extracto no puede dejar de coincidir con ella (valor, sentido,
    banco o forma de pago, o una fecha lejana): la línea seguiría «conciliada» con un documento que ya no le
    corresponde. `antes` y `ahora` son tuplas con esos datos antes y después de la edición; si no cambiaron, no se
    exige nada. Si cambiaron, se acepta mientras el documento ya editado siga siendo candidato de la línea, a ±5 días
    (o a la distancia que ya tenía, `fecha_antes`, si se vinculó a mano más lejos): corregir la fecha con la de la
    factura no obliga a deshacer. Debe llamarse con los cambios ya aplicados al documento en la sesión."""
    if oid is None or antes == ahora:
        return
    # Un traslado entre bancos respalda dos líneas, una en cada extracto: las dos deben seguir coincidiendo
    for linea in session.query(MovimientoBanco).filter_by(origen_tipo=tipo, origen_id=oid, estado="conciliado").all():
        dias = 5 if fecha_antes is None else max(5, abs((fecha_antes - linea.fecha).days))
        if (tipo, oid) not in {(c[0], c[1]) for c in candidatos(session, linea, dias=dias, usados=set())}:
            _rechazar_cambio(linea)


def _rechazar_cambio(conciliado):
    mensaje = (f"Este documento está conciliado con la línea del extracto del {conciliado.fecha:%d/%m/%Y} y con este "
               "cambio dejaría de coincidir con ella (valor, banco, forma de pago o una fecha alejada de la del "
               "extracto); deshaga la conciliación (Bancos → Conciliación) antes de cambiarlo.")
    if conciliado.creado_aqui:
        mensaje += (" Ojo: este documento se creó desde el extracto y «Deshacer» lo elimina; después tendría que "
                    "registrarlo de nuevo. Si solo corrige la fecha, use una a no más de 5 días de la del extracto.")
    raise ValueError(mensaje)


def huella_asiento(fecha, lineas):
    """Lo que respalda la línea del extracto en un asiento manual: su fecha y lo que mueve en caja y bancos (11xx).
    `lineas`: (cuenta, débito, crédito, ...)."""
    return fecha, sorted((c, contab.redondear(db) - contab.redondear(cr)) for c, db, cr, *_ in lineas
                         if str(c).startswith("11"))


def liberar(session, tipo, oid):
    """Cuando se elimina un documento, sus líneas de extracto vuelven a 'pendiente'."""
    for m in session.query(MovimientoBanco).filter_by(origen_tipo=tipo, origen_id=oid):
        m.estado, m.origen_tipo, m.origen_id, m.creado_aqui, m.cuenta_anterior = "pendiente", None, None, False, None


def fecha_documento(session, mov):
    """Fecha contable de lo que «Deshacer» borraría o cambiaría; None si solo suelta la línea."""
    if not mov.creado_aqui and not mov.cuenta_anterior:
        return None
    a = (session.get(Asiento, mov.origen_id) if mov.origen_tipo == "asiento" else
         session.query(Asiento).filter_by(origen=f"{mov.origen_tipo}:{mov.origen_id}").first())
    return a.fecha if a is not None else None


def deshacer(session, mov: MovimientoBanco):
    """Devuelve la línea a pendiente. Si el documento vinculado lo creó la conciliación, lo elimina también (en un
    traslado, soltando la línea del otro banco); si solo le cambió el banco a un gasto, le devuelve el que tenía. Devuelve
    cuántos documentos del gasto eliminado volvieron a Adjuntar."""
    from . import contab
    from .models import Gasto
    tipo, oid, creado, cuenta = mov.origen_tipo, mov.origen_id, mov.creado_aqui, mov.cuenta_anterior
    mov.estado, mov.origen_tipo, mov.origen_id, mov.creado_aqui, mov.cuenta_anterior = "pendiente", None, None, False, None
    if not creado:
        g = session.get(Gasto, oid) if cuenta and tipo == "gasto" else None
        if g is not None and g.forma_pago == "contado" and g.cuenta_pago == mov.banco.cuenta:
            g.cuenta_pago = cuenta
            contab.contabilizar_gasto(session, g)
        return
    if tipo == "gasto":
        g = session.get(Gasto, oid)
        if g is not None:
            if g.notas_credito:
                raise ValueError("El gasto creado desde el extracto tiene notas crédito asociadas; elimínelas primero.")
            from .planeacion import borrar_depreciaciones
            borrar_depreciaciones(session, g.id)  # si se clasificó como activo fijo, sus cuotas se van con él
            for p in g.pagos:
                liberar(session, "pagogasto", p.id)
                contab.borrar_asientos(session, f"pagogasto:{p.id}")
            contab.borrar_asientos(session, f"gasto:{g.id}")
            rutas = [g.soporte_archivo, *g.soportes_extra]
            session.delete(g)
            session.flush()
            from .bandeja import devolver
            return devolver(session, rutas)
    elif tipo == "recaudo":
        r = session.get(Recaudo, oid)
        if r is not None:
            if r.cruces:
                raise ValueError("El recaudo creado desde el extracto tiene su anticipo cruzado con facturas; "
                                 "elimine primero esos cruces.")
            contab.borrar_asientos(session, f"recaudo:{r.id}")
            session.delete(r)
    elif tipo == "pagogasto":
        p = session.get(PagoGasto, oid)
        if p is not None:
            contab.borrar_asientos(session, f"pagogasto:{p.id}")
            session.delete(p)
    elif tipo == "asiento":
        a = session.get(Asiento, oid)
        if a is not None:
            contab.verificar_periodo(session, a.fecha)
            liberar(session, "asiento", oid)
            session.delete(a)
    elif tipo == "pagonomina":
        from .models import NominaEmpleado
        n = session.get(NominaEmpleado, oid)
        if n is not None:
            n.pago_fecha = n.pago_banco_id = n.pago_valor = None
            session.flush()
            contab.contabilizar_pago_nomina(session, n)
    elif tipo == "pagoprestacion":
        from . import prestaciones
        from .models import PagoPrestacion
        p = session.get(PagoPrestacion, oid)
        if p is not None:
            prestaciones.eliminar_pago(session, p)
    elif tipo == "pagoparticipacion":
        from .models import PagoParticipacion
        pp = session.get(PagoParticipacion, oid)
        if pp is not None:
            contab.borrar_asientos(session, f"pagoparticipacion:{pp.id}")
            session.delete(pp)
    elif tipo == "otroingreso":
        from .models import OtroIngreso
        oi = session.get(OtroIngreso, oid)
        if oi is not None:
            contab.borrar_asientos(session, f"otroingreso:{oi.id}")
            session.delete(oi)


# ------------------------------------------------------------------ saldos

def saldos_bancos(session, corte=None):
    """Saldo contable de cada banco (cuenta 11xx del PUC) a la fecha de corte, con lo pendiente por conciliar."""
    from . import reportes
    filas = []
    for b in session.query(Banco).order_by(Banco.activo.desc(), Banco.id):
        pendientes = session.query(MovimientoBanco).filter_by(banco_id=b.id, estado="pendiente").count()
        ultimo = (session.query(func.max(MovimientoBanco.fecha)).filter_by(banco_id=b.id).scalar())
        filas.append({"banco": b, "saldo": reportes.saldo_cuenta(session, b.cuenta, corte), "pendientes": pendientes,
                      "ultimo_extracto": ultimo})
    total = sum((f["saldo"] for f in filas if f["banco"].activo), Decimal("0"))
    return filas, total
