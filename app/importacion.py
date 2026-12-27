"""Convierte documentos DIAN leídos en facturas de venta o gastos."""
import re
import unicodedata
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, or_

from . import archivos, bandeja, cartera, contab
from .config import TARIFA_RETEIVA
from .dian_xml import DocumentoDIAN, Parte, digito_verificacion, leer_archivo, nit_limpio
from .formato import pesos
from .models import Banco, CategoriaGasto, DocumentoPendiente, DocumentoVenta, Gasto, LineaVenta, Tercero


@dataclass
class Resultado:
    archivo: str
    ok: bool
    mensaje: str
    url: str | None = None
    motivo: str = ""              # por qué no se registró: registrado, acuse, rechazado, descartado o los de la bandeja
    pendiente: int | None = None  # documento de la bandeja de Adjuntar
    gasto_id: int | None = None   # gasto que parece ser el mismo
    tipo: str = "xml"             # qué documento es (clasificador.NOMBRES)

    @property
    def linea(self):
        """Renglón para el registro del correo y de la carpeta vigilada."""
        fin = " Quedó en Adjuntar, por resolver." if self.pendiente and self.motivo != "descartado" else ""
        return f"{'OK' if self.ok else 'NO'} {self.archivo}: {self.mensaje}{fin}"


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
    es_nit = or_(Tercero.tipo_doc.is_(None), Tercero.tipo_doc.in_(("", "31")))
    t = (session.query(Tercero)
         .filter(Tercero.dv.isnot(None), Tercero.dv != "", limpio == nit + Tercero.dv, es_nit).first())
    if t is not None or not (len(nit) == 9 and nit.isascii() and nit.isdecimal() and nit[0] in "89"):
        return t
    # Guardado con el DV en el número y sin llenar el campo del DV
    return (session.query(Tercero)
            .filter(or_(Tercero.dv.is_(None), Tercero.dv == ""), limpio == nit + digito_verificacion(nit), es_nit).first())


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
        cufe = doc.cufe.lower()  # el digitado a mano pudo quedar en mayúsculas
        por_cufe = (session.query(DocumentoVenta).filter(func.lower(DocumentoVenta.cufe) == cufe).first()
                    or session.query(Gasto).filter(func.lower(Gasto.cufe) == cufe).first())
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
        # Por defecto, la cuenta con que se le paga a ese proveedor; el usuario lo ajusta al revisar.
        g.cuenta_pago = _cuenta_habitual(session, proveedor)
    session.add(g)
    g.referencia = ref
    session.flush()
    contab.contabilizar_gasto(session, g)
    g.xml_archivo, g.soporte_archivo = _guardar_adjuntos("gastos", leido)  # al final: si algo falla no quedan huérfanos
    return g


def _cuenta_habitual(session, proveedor) -> str:
    """Cuenta desde la que se pagó por última vez a ese proveedor en un gasto ya revisado; si no hay, el primer banco."""
    ultimo = (session.query(Gasto).filter(Gasto.proveedor_id == proveedor.id, Gasto.revisado.is_(True),
                                          Gasto.forma_pago == "contado", Gasto.tipo_soporte != "NC",
                                          Gasto.cuenta_pago.isnot(None))
              .order_by(Gasto.fecha.desc(), Gasto.id.desc()).first())
    if ultimo is not None and session.query(Banco).filter_by(cuenta=ultimo.cuenta_pago, activo=False).first() is None:
        return ultimo.cuenta_pago
    banco = session.query(Banco).filter_by(activo=True).order_by(Banco.id).first()
    return banco.cuenta if banco else contab.CTA_CAJA


DIAS_POSIBLE = 15  # entre el pago y la factura


def buscar_posible(session, doc: DocumentoDIAN) -> list[Gasto]:
    """Gastos ya registrados que pueden ser esta misma factura: sin factura electrónica, por el mismo total, a 15 días o
    menos y del mismo proveedor (o sin proveedor, como los que salen del extracto). El más cercano en fecha primero."""
    if doc.tipo == "NC" or not doc.fecha or doc.total <= 0:
        return []
    t = buscar_tercero(session, nit_limpio(doc.emisor.nit, doc.emisor.dv))
    margen = timedelta(days=DIAS_POSIBLE)
    gastos = (session.query(Gasto)
              .filter(Gasto.cufe.is_(None), Gasto.xml_archivo.is_(None), Gasto.tipo_soporte != "NC",
                      Gasto.total == doc.total, Gasto.fecha.between(doc.fecha - margen, doc.fecha + margen),
                      or_(Gasto.proveedor_id.is_(None), Gasto.proveedor_id == (t.id if t else 0))).all())
    return sorted(gastos, key=lambda g: (abs((g.fecha - doc.fecha).days), g.id))


def _duplicado(session, doc, leido, previo) -> tuple:
    """(motivo, mensaje) de un documento que ya está registrado. Lo digitado a mano se completa con su CUFE y sus
    archivos, sin tocar las cifras."""
    msg = f"Ya estaba registrado ({doc.numero})."
    if isinstance(previo, DocumentoVenta) and previo.fecha != doc.fecha:
        msg += (f" Ojo: está registrado con fecha {previo.fecha:%d/%m/%Y} y el XML dice "
                f"{doc.fecha:%d/%m/%Y}; revise la fecha de la factura.")
    if isinstance(previo, Gasto) and doc.cufe and (previo.cufe or "").lower() == doc.cufe.lower() and not previo.xml_archivo:
        # Registrado desde el PDF o a mano, con su CUFE: el XML confirma las cifras y queda guardado en el gasto
        de_mas = previo.total - doc.total  # una propina que la factura no trae
        base = doc.subtotal - doc.descuentos + doc.cargos
        solo_otros = de_mas > 0 and abs(previo.otros_impuestos - doc.otros_impuestos - de_mas) <= 1 and abs(previo.subtotal - base) <= 1
        if abs(previo.iva - doc.iva) > 1 or abs(de_mas) > 1 and not solo_otros:
            return "error", (f"{msg} Pero está por {pesos(previo.total)} con IVA de {pesos(previo.iva)}, y la factura dice "
                             f"{pesos(doc.total)} con IVA de {pesos(doc.iva)}: corrija el gasto y vuelva a intentarlo.")
        previo.xml_archivo, pdf = _guardar_adjuntos("gastos", leido)
        if pdf:
            previo.agregar_soportes(pdf)
        msg += " Se guardó su XML."
        if de_mas > 1:
            msg += f" El gasto tiene {pesos(de_mas)} más que la factura en otros impuestos, por ejemplo una propina."
        if previo.fecha != doc.fecha:
            msg += f" Ojo: está registrado con fecha {previo.fecha:%d/%m/%Y} y el XML dice {doc.fecha:%d/%m/%Y}; revísela."
        if re.sub(r"\W", "", previo.numero or "").lower() != re.sub(r"\W", "", doc.numero).lower():
            msg += f" Ojo: está registrado con el número {previo.numero or '(vacío)'}; revíselo."
        emisor = buscar_tercero(session, nit_limpio(doc.emisor.nit, doc.emisor.dv))
        if emisor is None or emisor.id != previo.proveedor_id:
            msg += f" Ojo: la factura es de {doc.emisor.nombre} y el gasto está a nombre de otro proveedor; revíselo."
        return "registrado", msg
    if previo.cufe or not doc.cufe:
        return "registrado", msg
    if isinstance(previo, DocumentoVenta):
        previo.cufe = doc.cufe
        if not previo.xml_archivo and not previo.pdf_archivo:
            previo.xml_archivo, previo.pdf_archivo = _guardar_adjuntos("ventas", leido)
        return "registrado", msg + " Se completó su CUFE con el del XML."
    if previo.xml_archivo:
        return "registrado", msg
    if previo.total != doc.total:
        return "error", (f"{msg} Pero está por {pesos(previo.total)} y la factura dice {pesos(doc.total)}: corrija el "
                         "gasto y vuelva a intentarlo.")
    if doc.tipo == "NC":
        previo.cufe = doc.cufe
        previo.xml_archivo, pdf = _guardar_adjuntos("gastos", leido)
        previo.soporte_archivo = previo.soporte_archivo or pdf
        return "registrado", msg + " Se completó su CUFE con el del XML."
    return "posible_duplicado", ""


def _importar_documento(session, leido, nit, forzar, origen, permitir, aparte, ya_registrados=()) -> Resultado:
    """Registra un documento ya leído, o dice por qué no (`motivo`)."""
    etiqueta, doc = leido.nombre.rsplit("/", 1)[-1], leido.documento

    def no(motivo, mensaje, url=None, gasto_id=None):
        return Resultado(etiqueta, False, mensaje, url, motivo=motivo, gasto_id=gasto_id)

    if leido.error:
        return no("acuse" if leido.acuse else "error", leido.error)
    if doc.validado_dian is False:
        return no("error", f"La DIAN rechazó el documento {doc.numero} (según su AttachedDocument): no se registra.")
    if doc.moneda and doc.moneda != "COP":
        return no("error", f"Moneda {doc.moneda} no soportada (solo COP).")
    direccion = forzar or ("gasto" if aparte else None)
    if direccion is None:
        if nit_limpio(doc.emisor.nit, doc.emisor.dv) == nit:
            direccion = "venta"
        elif nit_limpio(doc.receptor.nit, doc.receptor.dv) == nit:
            direccion = "gasto"
        else:
            return no("ajeno", f"El documento {doc.numero} no es de la firma: emisor {doc.emisor.nombre} "
                               f"({doc.emisor.nit}), receptor {doc.receptor.nombre} ({doc.receptor.nit}).")
    previo = _existe(session, doc, direccion)
    if previo is not None and not (aparte and previo.cufe != doc.cufe):
        motivo, msg = _duplicado(session, doc, leido, previo)
        if motivo != "posible_duplicado":
            return no(motivo, msg, f"/ventas/{previo.id}" if isinstance(previo, DocumentoVenta) else f"/gastos/{previo.id}")
    if direccion == "gasto" and not aparte:
        posibles = buscar_posible(session, doc)
        if posibles:
            g = posibles[0]
            return no("posible_duplicado", f"La factura {doc.numero} de {doc.emisor.nombre} por {pesos(doc.total)} parece ser "
                      f"el gasto del {g.fecha:%d/%m/%Y} que ya está registrado sin factura.", f"/gastos/{g.id}", g.id)
        if doc.tipo == "NC" and doc.referencia_cufe and session.query(DocumentoPendiente).filter_by(
                tipo="xml", clave=doc.referencia_cufe, estado="pendiente").first():
            return no("error", f"La nota crédito {doc.numero} afecta una factura que está en esta bandeja: resuelva "
                               "primero la factura y vuelva a intentarlo.")
    if etiqueta in ya_registrados:
        return no("eliminado", f"El documento {doc.numero} por {pesos(doc.total)} ya se había registrado cuando llegó este "
                  "correo y después se eliminó.")
    # Solo con permiso expreso se registra en un periodo ya declarado (la fecha de bloqueo queda como estaba)
    with contab.bloqueo_movido(session, [doc.fecha], True) if permitir else nullcontext(), session.begin_nested():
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
            return Resultado(etiqueta, True, msg, f"/ventas/{v.id}")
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
        return Resultado(etiqueta, True, msg, f"/gastos/{g.id}")


def importar_archivo(session, nombre: str, contenido: bytes, forzar: str | None = None, origen="xml", *, permitir=False,
                     aparte=False, confirmar=True, ya_registrados=()):
    """Importa un XML/ZIP. Lo que no se registra queda en la bandeja de Adjuntar con su motivo, salvo los acuses y lo
    que ya estaba registrado.

    `forzar` = 'venta' | 'gasto' ignora la verificación de NIT (pruebas). `permitir`: también en un periodo bloqueado.
    `aparte`: es un gasto distinto de otro parecido ya registrado. `confirmar=False`: el llamador hace el commit.
    `ya_registrados`: nombres de los que se registraron la primera vez que se leyó el correo. Si ya no están, el usuario
    los eliminó: se le pregunta en la bandeja."""
    leidos = leer_archivo(nombre, contenido)
    nit = nit_limpio(contab.config(session, "empresa_nit", ""), contab.config(session, "empresa_dv", ""))
    resultados = []
    # En un lote, las notas crédito al final: la factura que afectan puede venir después en el ZIP.
    leidos.sort(key=lambda l: l.documento is not None and l.documento.tipo == "NC")
    for leido in leidos:
        clave = (leido.documento.cufe or "") if leido.documento else ""
        archivo = bandeja.empacar(leido) if leido.xml else (nombre, contenido)
        huella = bandeja.huella_de(leido.xml or contenido)
        previo = bandeja.buscar(session, "xml", huella, clave)
        if origen == "correo" and previo is not None and previo.estado == "descartado":
            resultados.append(Resultado(leido.nombre.rsplit("/", 1)[-1], False, "Usted ya había descartado este documento.",
                                        motivo="descartado", pendiente=previo.id))
            continue
        try:
            r = _importar_documento(session, leido, nit, forzar, origen, permitir, aparte, ya_registrados)
        except Exception as e:  # noqa: BLE001 — se informa al usuario y se sigue con los demás archivos
            r = Resultado(leido.nombre.rsplit("/", 1)[-1], False, f"Error al registrar: {e}",
                          motivo="bloqueado" if isinstance(e, contab.PeriodoBloqueado) else "error")
        if r.ok or r.motivo == "registrado":
            if previo is not None:
                previo.estado = "resuelto"
        elif r.motivo != "acuse":
            p = bandeja.guardar(session, "xml", *archivo, r.motivo, r.mensaje, clave=clave, huella=huella,
                                gasto_id=r.gasto_id, origen="manual" if origen == "xml" else origen, mejor=bool(leido.pdf))
            r.pendiente = p.id
            if p.estado == "descartado":
                r.mensaje += " Usted ya lo había descartado; puede reabrirlo."
                r.motivo = "descartado"
        r.mensaje += leido.nota
        resultados.append(r)
    if confirmar:
        session.commit()
    return resultados
