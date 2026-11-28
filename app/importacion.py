"""Convierte documentos DIAN leídos en facturas de venta o gastos."""
import re
import unicodedata
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, or_

from . import archivos, cartera, contab
from .config import TARIFA_RETEIVA
from .dian_xml import DocumentoDIAN, Parte, leer_archivo, nit_limpio
from .formato import pesos
from .models import Banco, CategoriaGasto, DocumentoVenta, Gasto, LineaVenta, Tercero


@dataclass
class Resultado:
    archivo: str
    ok: bool
    mensaje: str
    url: str | None = None


def normalizar(texto: str) -> str:
    texto = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", texto)


def buscar_tercero(session, nit: str):
    """Tercero con ese NIT, aunque se haya registrado a mano con puntos o guion (900.123.456-7) o con el dígito de
    verificación pegado (9001234567, solo para NIT: una cédula de 10 dígitos nunca se recorta)."""
    if not nit:
        return None
    t = session.query(Tercero).filter_by(nit=nit).first()
    if t is not None:
        return t
    limpio = func.replace(func.replace(func.replace(Tercero.nit, ".", ""), "-", ""), " ", "")
    t = session.query(Tercero).filter(limpio == nit).first()
    if t is not None:
        return t
    return (session.query(Tercero)
            .filter(Tercero.dv.isnot(None), Tercero.dv != "", limpio == nit + Tercero.dv,
                    or_(Tercero.tipo_doc.is_(None), Tercero.tipo_doc.in_(("", "31")))).first())


def tercero_desde_parte(session, parte: Parte, *, cliente=False, proveedor=False) -> Tercero:
    nit = nit_limpio(parte.nit, parte.dv) or parte.nit
    t = buscar_tercero(session, nit)
    if t is None:
        t = Tercero(nit=nit, nombre=parte.nombre or nit, plazo_dias=30)
        session.add(t)
    # Completa datos faltantes sin pisar lo que el usuario ya editó
    for campo in ("dv", "email", "telefono", "direccion", "ciudad", "cod_municipio"):
        valor = getattr(parte, campo)
        if valor and not getattr(t, campo):
            setattr(t, campo, valor[:200])
    if parte.tipo_doc and t.tipo_doc in (None, "", "31"):
        t.tipo_doc = parte.tipo_doc
    t.es_cliente = t.es_cliente or cliente
    t.es_proveedor = t.es_proveedor or proveedor
    session.flush()
    return t


def _buscar_clave(texto_n: str, clave: str) -> bool:
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(clave)}(?:es|s)?(?![a-z0-9])", texto_n))


def sugerir_categoria(session, proveedor: Tercero | None, texto: str) -> tuple[CategoriaGasto, bool]:
    """Devuelve (categoría, segura). Prioriza la última categoría usada con el mismo proveedor,
    luego las palabras clave que coinciden con el nombre del proveedor y por último con la descripción."""
    if proveedor is not None and proveedor.id:
        ultimo = (session.query(Gasto).filter(Gasto.proveedor_id == proveedor.id, Gasto.revisado.is_(True))
                  .order_by(Gasto.fecha.desc(), Gasto.id.desc()).first())
        if ultimo:
            return ultimo.categoria, True
    nombre_n = f" {normalizar(proveedor.nombre if proveedor else '')} "
    texto_n = f" {normalizar(texto)} "
    mejor, puntos = None, (0, 0)
    for cat in session.query(CategoriaGasto).filter_by(activa=True):
        for clave in (cat.palabras_clave or "").split(","):
            clave = normalizar(clave).strip()
            if not clave:
                continue
            if _buscar_clave(nombre_n, clave):
                candidato = (2, len(clave))
            elif _buscar_clave(texto_n, clave):
                candidato = (1, len(clave))
            else:
                continue
            if candidato > puntos:
                mejor, puntos = cat, candidato
    if mejor:
        return mejor, False
    defecto = (session.query(CategoriaGasto).filter_by(nombre="Otros gastos").first()
               or session.query(CategoriaGasto).filter_by(activa=True).order_by(CategoriaGasto.id).first())
    if defecto is None:
        raise ValueError("No hay categorías de gasto activas; cree una en Configuración.")
    return defecto, False


def _guardar_adjuntos(carpeta, leido):
    xml = archivos.guardar(carpeta, leido.nombre.rsplit("/", 1)[-1] if leido.nombre.lower().endswith(".xml")
                           else "documento.xml", leido.xml) if leido.xml else None
    pdf = archivos.guardar(carpeta, leido.pdf_nombre, leido.pdf) if leido.pdf else None
    return xml, pdf


def _existe(session, doc: DocumentoDIAN, direccion: str):
    """Documento ya registrado: por CUFE o por número y tercero (una factura digitada a mano no tiene CUFE). En
    ventas no se exige la misma fecha, igual que en Ventas → Nueva: la factura digitada pudo quedar con otra."""
    if doc.cufe:
        por_cufe = (session.query(DocumentoVenta).filter_by(cufe=doc.cufe).first()
                    or session.query(Gasto).filter_by(cufe=doc.cufe).first())
        if por_cufe is not None:
            return por_cufe
    if direccion == "venta":
        if not doc.numero:
            return None
        t = buscar_tercero(session, nit_limpio(doc.receptor.nit, doc.receptor.dv))
        tipo = doc.tipo if doc.tipo in ("FV", "NC", "ND") else "FV"
        return t and (session.query(DocumentoVenta)
                      .filter(DocumentoVenta.numero == doc.numero, DocumentoVenta.cliente_id == t.id,
                              DocumentoVenta.tipo == tipo).first())
    if not doc.numero or not doc.fecha:
        return None
    t = buscar_tercero(session, nit_limpio(doc.emisor.nit, doc.emisor.dv))
    soporte = "NC" if doc.tipo == "NC" else ("DS" if doc.tipo == "DS" else "FE")
    return t and (session.query(Gasto).filter(Gasto.numero == doc.numero, Gasto.fecha == doc.fecha,
                                              Gasto.proveedor_id == t.id, Gasto.tipo_soporte == soporte).first())


def importar_venta(session, doc: DocumentoDIAN, leido) -> DocumentoVenta:
    cliente = tercero_desde_parte(session, doc.receptor, cliente=True)
    tipo = doc.tipo if doc.tipo in ("FV", "NC", "ND") else "FV"
    v = DocumentoVenta(tipo=tipo, numero=doc.numero, cufe=doc.cufe or None, fecha=doc.fecha, cliente=cliente,
                       subtotal=doc.subtotal, descuentos=doc.descuentos, base_gravada=doc.base_gravada,
                       iva=doc.iva, total=doc.total, notas="\n".join(doc.notas)[:2000] or None)
    v.vencimiento = doc.vencimiento or (doc.fecha + timedelta(days=cliente.plazo_dias or 0))
    if tipo == "NC":
        ref = None
        if doc.referencia_cufe:
            ref = session.query(DocumentoVenta).filter_by(cufe=doc.referencia_cufe).first()
        if ref is None and doc.referencia_numero:
            ref = session.query(DocumentoVenta).filter(DocumentoVenta.numero == doc.referencia_numero,
                                                       DocumentoVenta.tipo != "NC",
                                                       DocumentoVenta.cliente_id == cliente.id).first()
        if ref is not None and ref.cliente_id != cliente.id:
            raise ValueError(f"La nota crédito afecta la factura {ref.numero}, que es de otro cliente.")
        if ref is not None and ref.anulada:
            raise ValueError(f"La nota crédito afecta la factura {ref.numero}, que está anulada.")
        if ref is None and doc.referencia_numero:
            raise ValueError(f"La nota crédito afecta la factura {doc.referencia_numero}, que no está registrada. "
                             "Importe primero esa factura.")
        if ref is None:
            raise ValueError("La nota crédito no indica la factura que afecta (sin BillingReference). Regístrela a "
                             "mano en Ventas → Nueva, eligiendo la factura.")
        saldo_previo = cartera.saldo_documento(session, ref)  # para el mensaje: el saldo antes de esta NC
        v.referencia = ref
        v.asunto_id = ref.asunto_id
    rete_xml = doc.retenciones.get("ReteIVA")
    if tipo != "NC" and (rete_xml or (cliente.aplica_reteiva and doc.iva > 0)):
        v.reteiva_aplica = True
        v.reteiva_valor = rete_xml or contab.redondear(doc.iva * contab.d(TARIFA_RETEIVA), "1")
        v.reteiva_fecha = doc.fecha
    for l in doc.lineas:
        v.lineas.append(LineaVenta(descripcion=l.descripcion, cantidad=l.cantidad, base=l.base,
                                   iva_pct=l.iva_pct, iva=l.iva))
    session.add(v)
    session.flush()
    contab.contabilizar_venta(session, v)
    if tipo == "NC":
        # Misma regla que en Ventas → Nueva: la NC reversa la reteIVA proporcional y no deja la factura en negativo.
        cartera.repartir_reversion_reteiva(session, v.referencia, desde=(v.fecha, v.id))
        saldo = cartera.saldo_documento(session, v.referencia)
        if saldo < 0:
            raise ValueError(f"La nota crédito ({pesos(v.total)}) supera el saldo pendiente de la factura "
                             f"{v.referencia.numero} ({pesos(saldo_previo)}).")
    elif doc.anticipo > 0:
        # Anticipo descontado en la factura (PrepaidAmount): se cruza con los anticipos del cliente ya recibidos.
        restante = doc.anticipo
        for rec in cartera.anticipos_disponibles(session, cliente.id, hasta=doc.fecha):
            valor = min(restante, rec.sin_aplicar, cartera.saldo_documento(session, v))
            if valor <= 0:
                break
            cartera.cruzar_anticipo(session, rec, v, valor, doc.fecha, notas="Anticipo indicado en la factura electrónica")
            restante -= valor
    v.xml_archivo, v.pdf_archivo = _guardar_adjuntos("ventas", leido)
    return v


def importar_gasto(session, doc: DocumentoDIAN, leido, origen="xml") -> Gasto:
    proveedor = tercero_desde_parte(session, doc.emisor, proveedor=True)
    categoria, segura = sugerir_categoria(session, proveedor, f"{doc.descripcion} {proveedor.nombre}")
    vencimiento = doc.vencimiento if (doc.vencimiento and doc.vencimiento > doc.fecha) else None
    credito = doc.forma_pago == "2" or vencimiento is not None  # "crédito" en el XML, o un plazo posterior a la emisión
    # Con anticipo descontado (PrepaidAmount) el total incluye lo que ya se le pagó al proveedor: el gasto queda a
    # crédito para no sacar del banco el total, y el anticipo se registra como pago del gasto (ver el mensaje).
    credito = credito or (doc.anticipo > 0 and doc.tipo != "NC")
    if credito and vencimiento is None:
        vencimiento = doc.fecha + timedelta(days=proveedor.plazo_dias or 30)
    ref = None
    if doc.tipo == "NC":  # nota crédito del proveedor: se asocia a la factura que afecta para descontar su saldo
        if doc.referencia_cufe:
            ref = session.query(Gasto).filter(Gasto.cufe == doc.referencia_cufe, Gasto.tipo_soporte != "NC").first()
        if ref is None and doc.referencia_numero:
            ref = session.query(Gasto).filter(Gasto.numero == doc.referencia_numero, Gasto.proveedor_id == proveedor.id,
                                              Gasto.tipo_soporte != "NC").first()
        if ref is not None:
            # Reversa lo que se contabilizó en la factura: su categoría y su IVA descontable, no los de la categoría
            categoria = ref.categoria
    g = Gasto(tipo_soporte="NC" if doc.tipo == "NC" else ("DS" if doc.tipo == "DS" else "FE"),
              numero=doc.numero, cufe=doc.cufe or None, fecha=doc.fecha, vencimiento=vencimiento,
              proveedor=proveedor, categoria=categoria, descripcion=doc.descripcion or None,
              subtotal=doc.subtotal - doc.descuentos + doc.cargos, iva=doc.iva,
              iva_descontable=(ref.iva_descontable if ref is not None else categoria.iva_descontable_def) and doc.iva > 0,
              otros_impuestos=doc.otros_impuestos, total=doc.total, origen=origen, revisado=segura,
              forma_pago="credito" if (credito or doc.tipo == "NC") else "contado")
    if ref is not None:
        # Igual que el registro manual: a crédito solo si cabe en lo pendiente de la factura a crédito; si la
        # factura es de contado o ya está pagada en esa parte, es un reintegro y el usuario indica el banco al revisar.
        # Una NC mayor que la factura se rechaza (ValueError).
        g.forma_pago = g.forma_pago_nota_credito(ref, None)
        if g.forma_pago == "contado":
            g.revisado = False
    if g.forma_pago == "contado":
        # Por defecto queda pagado desde el primer banco; el usuario lo ajusta al revisar.
        banco = session.query(Banco).filter_by(activo=True).order_by(Banco.id).first()
        g.cuenta_pago = banco.cuenta if banco else contab.CTA_CAJA
    session.add(g)
    g.referencia = ref
    session.flush()
    contab.contabilizar_gasto(session, g)
    g.xml_archivo, g.soporte_archivo = _guardar_adjuntos("gastos", leido)  # al final: si algo falla no quedan huérfanos
    return g


def importar_archivo(session, nombre: str, contenido: bytes, forzar: str | None = None, origen="xml"):
    """Importa un XML/ZIP. `forzar` = 'venta' | 'gasto' ignora la verificación de NIT (pruebas)."""
    nit = nit_limpio(contab.config(session, "empresa_nit", ""), contab.config(session, "empresa_dv", ""))
    resultados = []
    leidos = leer_archivo(nombre, contenido)
    # En un lote, las notas crédito al final: la factura que afectan puede venir después en el ZIP.
    leidos.sort(key=lambda l: l.documento is not None and l.documento.tipo == "NC")
    for leido in leidos:
        etiqueta = leido.nombre.rsplit("/", 1)[-1]
        if leido.error:
            resultados.append(Resultado(etiqueta, False, leido.error))
            continue
        doc = leido.documento
        if doc.validado_dian is False:
            resultados.append(Resultado(etiqueta, False, f"La DIAN rechazó el documento {doc.numero} (según su "
                                                         "AttachedDocument): no se registra."))
            continue
        if doc.moneda and doc.moneda != "COP":
            resultados.append(Resultado(etiqueta, False, f"Moneda {doc.moneda} no soportada (solo COP)."))
            continue
        direccion = forzar
        if direccion is None:
            if nit_limpio(doc.emisor.nit, doc.emisor.dv) == nit:
                direccion = "venta"
            elif nit_limpio(doc.receptor.nit, doc.receptor.dv) == nit:
                direccion = "gasto"
        if direccion is None:
            resultados.append(Resultado(
                etiqueta, False,
                f"El documento {doc.numero} no es de la firma: emisor {doc.emisor.nombre} ({doc.emisor.nit}), "
                f"receptor {doc.receptor.nombre} ({doc.receptor.nit})."))
            continue
        previo = _existe(session, doc, direccion)
        if previo:
            msg = f"Ya estaba registrado ({doc.numero})."
            if isinstance(previo, DocumentoVenta) and previo.fecha != doc.fecha:
                msg += (f" Ojo: está registrado con fecha {previo.fecha:%d/%m/%Y} y el XML dice "
                        f"{doc.fecha:%d/%m/%Y}; revise la fecha de la factura.")
            if isinstance(previo, DocumentoVenta) and not previo.cufe and doc.cufe:
                # Factura digitada a mano: se completa con el CUFE y los archivos del XML.
                previo.cufe = doc.cufe
                if not previo.xml_archivo and not previo.pdf_archivo:
                    previo.xml_archivo, previo.pdf_archivo = _guardar_adjuntos("ventas", leido)
                msg += " Se completó su CUFE con el del XML."
            resultados.append(Resultado(etiqueta, False, msg, f"/ventas/{previo.id}" if isinstance(previo, DocumentoVenta)
                                        else None))
            continue
        try:
            with session.begin_nested():
                if direccion == "venta":
                    v = importar_venta(session, doc, leido)
                    nombre_tipo = {"FV": "Factura", "NC": "Nota crédito", "ND": "Nota débito"}[v.tipo]
                    msg = f"{nombre_tipo} {v.numero} a {v.cliente.nombre} por {pesos(v.total)}"
                    if doc.anticipo > 0:
                        cruzado = sum((c.valor for c in v.cruces), Decimal(0))
                        msg += f" (trae un anticipo de {pesos(doc.anticipo)}"
                        if cruzado >= doc.anticipo:
                            msg += ", cruzado con el anticipo recibido del cliente)"
                        else:
                            msg += (f"; se cruzaron {pesos(cruzado)} con anticipos del cliente: registre el recaudo "
                                    "del anticipo y crúcelo desde la factura)")
                    resultados.append(Resultado(etiqueta, True, msg, f"/ventas/{v.id}"))
                else:
                    g = importar_gasto(session, doc, leido, origen)
                    msg = f"Gasto {g.numero} de {g.proveedor.nombre} por {pesos(g.total)} → {g.categoria.nombre}"
                    if g.tipo_soporte == "NC" and g.forma_pago == "contado" and not g.revisado:
                        msg += (" (revisar: la factura es de contado o ya está pagada; indique el banco donde el "
                                "proveedor reintegró el dinero)")
                    elif not g.revisado:
                        msg += " (revisar categoría)"
                    if doc.anticipo > 0 and g.tipo_soporte != "NC":
                        msg += (f" — trae un anticipo de {pesos(doc.anticipo)} ya pagado al proveedor: quedó a crédito; "
                                "registre ese anticipo como pago del gasto (con la fecha y la cuenta de donde salió) "
                                f"para que la cuenta por pagar quede en {pesos(g.total - doc.anticipo)}")
                    if g.tipo_soporte == "NC" and g.referencia is None:
                        msg += " — nota crédito sin factura asociada: indique en el gasto la factura que afecta"
                    resultados.append(Resultado(etiqueta, True, msg, f"/gastos/{g.id}"))
        except Exception as e:  # noqa: BLE001 — se informa al usuario y se sigue con los demás archivos
            resultados.append(Resultado(etiqueta, False, f"Error al registrar: {e}"))
    session.commit()
    return resultados
