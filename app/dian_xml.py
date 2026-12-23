"""Lectura de documentos electrónicos DIAN (UBL 2.1).

Acepta el contenedor `AttachedDocument` que entrega el software gratuito de la DIAN y los
proveedores, o el `Invoice` / `CreditNote` / `DebitNote` directo. También archivos ZIP.
"""
import io
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

# Topes al descomprimir ZIP (correo, carpeta vigilada e importación manual): un ZIP pequeño puede declarar o
# contener gigas de datos (bomba ZIP). Una factura con su PDF ocupa unos pocos megas.
TOPE_ENTRADA_ZIP = 20 * 1024 * 1024    # por archivo descomprimido
TOPE_TOTAL_ZIP = 100 * 1024 * 1024     # suma de lo descomprimido, incluidos los ZIP anidados
TOPE_ENTRADAS_ZIP = 1000

TIPOS_RAIZ = {"Invoice": "FV", "CreditNote": "NC", "DebitNote": "ND"}
IMPUESTOS = {"01": "IVA", "03": "ICA", "04": "INC", "05": "ReteIVA", "06": "ReteRenta", "07": "ReteICA"}


class ErrorXML(Exception):
    pass


class EsAcuse(ErrorXML):
    """Acuse o evento de la DIAN: no es un documento que se registre."""


@dataclass
class Parte:
    nit: str = ""
    dv: str = ""
    tipo_doc: str = "31"
    nombre: str = ""
    email: str = ""
    telefono: str = ""
    direccion: str = ""
    ciudad: str = ""
    cod_municipio: str = ""


@dataclass
class Linea:
    descripcion: str
    cantidad: Decimal
    base: Decimal
    iva_pct: Decimal
    iva: Decimal


@dataclass
class DocumentoDIAN:
    tipo: str  # FV, NC, ND; DS para documento soporte
    numero: str
    cufe: str
    fecha: date
    vencimiento: date | None
    moneda: str
    emisor: Parte
    receptor: Parte
    subtotal: Decimal
    descuentos: Decimal
    cargos: Decimal
    base_gravada: Decimal
    total: Decimal
    impuestos: dict = field(default_factory=dict)  # {"IVA": valor, "INC": valor}
    retenciones: dict = field(default_factory=dict)  # {"ReteIVA": valor}
    lineas: list = field(default_factory=list)
    notas: list = field(default_factory=list)
    referencia_numero: str = ""
    referencia_cufe: str = ""
    forma_pago: str = ""  # 1 contado, 2 crédito
    validado_dian: bool | None = None
    anticipo: Decimal = Decimal(0)  # PrepaidAmount: anticipo ya recibido que se descuenta del valor a pagar

    @property
    def iva(self):
        return self.impuestos.get("IVA", Decimal(0))

    @property
    def otros_impuestos(self):
        return sum((v for k, v in self.impuestos.items() if k != "IVA"), Decimal(0))

    @property
    def descripcion(self):
        textos = []
        for l in self.lineas:
            if l.descripcion and l.descripcion not in textos:
                textos.append(l.descripcion)
        return "; ".join(textos)[:500]


def _p(ruta):
    """'cac:A/cbc:B' -> '{*}A/{*}B' (ignora prefijos de espacio de nombres)."""
    return "/".join("{*}" + parte.split(":")[-1] if parte not in (".", "..") else parte
                    for parte in ruta.split("/"))


def _txt(el, ruta, defecto=""):
    if el is None:
        return defecto
    n = el.find(_p(ruta))
    return n.text.strip() if n is not None and n.text else defecto


def _dec(el, ruta):
    t = _txt(el, ruta)
    try:
        return Decimal(t) if t else Decimal(0)
    except InvalidOperation:
        return Decimal(0)


def _fecha(t):
    if not t or t.startswith("0001"):
        return None
    try:
        return date.fromisoformat(t[:10])
    except ValueError:
        return None


_PESOS_DV = (3, 7, 13, 17, 19, 23, 29, 37, 41, 43, 47, 53, 59, 67, 71)


def digito_verificacion(nit: str) -> str:
    """Dígito de verificación del NIT según el algoritmo de la DIAN (módulo 11)."""
    digitos = re.sub(r"\D", "", nit or "")
    suma = sum(int(c) * p for c, p in zip(reversed(digitos), _PESOS_DV)) % 11
    return str(suma if suma < 2 else 11 - suma)


def nit_limpio(texto: str, dv: str = "") -> str:
    """Deja solo dígitos y quita el DV cuando viene separado (900123456-7) o pegado a un NIT de 9 dígitos.

    Un NIT de 10 dígitos (cédula de persona natural) que termina en el mismo número que su DV no se recorta: se
    recorta solo si el DV corresponde a los 9 primeros dígitos y no al número completo."""
    texto = texto or ""
    separado = re.fullmatch(r"\s*([\d.\s]+?)\s*-\s*(\d)\s*", texto)
    if separado:
        return re.sub(r"\D", "", separado.group(1))
    digitos = re.sub(r"\D", "", texto)
    if dv and len(digitos) == 10 and digitos[-1] == dv:
        dv_completo = digito_verificacion(digitos) == dv
        dv_nueve = digito_verificacion(digitos[:9]) == dv
        # Si el DV sirve para ambos, decide el primer dígito: los NIT de 9 dígitos de sociedades empiezan por 8 o 9,
        # las cédulas de 10 dígitos por 1.
        conservar = dv_completo and (not dv_nueve or digitos[0] == "1")
        if not conservar:
            digitos = digitos[:-1]
    return digitos


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _parte(party):
    p = Parte()
    if party is None:
        return p
    for ruta in ("cac:PartyTaxScheme/cbc:CompanyID", "cac:PartyLegalEntity/cbc:CompanyID",
                 "cac:PartyIdentification/cbc:ID"):
        n = party.find(_p(ruta))
        if n is not None and n.text and n.text.strip():
            p.dv = n.get("schemeID", "") if len(n.get("schemeID", "")) == 1 else ""
            p.nit = nit_limpio(n.text, p.dv) or n.text.strip()
            p.tipo_doc = n.get("schemeName", "31") or "31"
            break
    p.nombre = (_txt(party, "cac:PartyTaxScheme/cbc:RegistrationName")
                or _txt(party, "cac:PartyLegalEntity/cbc:RegistrationName")
                or _txt(party, "cac:PartyName/cbc:Name"))
    p.email = _txt(party, "cac:Contact/cbc:ElectronicMail")
    p.telefono = _txt(party, "cac:Contact/cbc:Telephone")
    for ruta in ("cac:PartyTaxScheme/cac:RegistrationAddress", "cac:PhysicalLocation/cac:Address"):
        dirn = party.find(_p(ruta))
        if dirn is not None:
            p.direccion = _txt(dirn, "cac:AddressLine/cbc:Line")
            p.ciudad = _txt(dirn, "cbc:CityName")
            p.cod_municipio = _txt(dirn, "cbc:ID")
            break
    return p


def _impuestos(contenedor, etiqueta):
    """Suma por tipo de impuesto los TaxTotal/WithholdingTaxTotal directos del documento."""
    res, bases = {}, {}
    for total in contenedor.findall(_p(etiqueta)):
        for sub in total.findall(_p("cac:TaxSubtotal")):
            codigo = _txt(sub, "cac:TaxCategory/cac:TaxScheme/cbc:ID")
            nombre = IMPUESTOS.get(codigo, _txt(sub, "cac:TaxCategory/cac:TaxScheme/cbc:Name") or codigo)
            res[nombre] = res.get(nombre, Decimal(0)) + _dec(sub, "cbc:TaxAmount")
            bases[nombre] = bases.get(nombre, Decimal(0)) + _dec(sub, "cbc:TaxableAmount")
    return res, bases


def _documento_ubl(raiz) -> DocumentoDIAN:
    nombre = _local(raiz.tag)
    tipo = TIPOS_RAIZ[nombre]
    if tipo == "FV" and _txt(raiz, "cbc:InvoiceTypeCode") == "05":
        tipo = "DS"
    impuestos, bases = _impuestos(raiz, "cac:TaxTotal")
    retenciones, _ = _impuestos(raiz, "cac:WithholdingTaxTotal")
    tot = raiz.find(_p("cac:LegalMonetaryTotal"))
    if tot is None:
        tot = raiz.find(_p("cac:RequestedMonetaryTotal"))  # notas débito
    lineas = []
    etiqueta_linea = {"FV": "InvoiceLine", "DS": "InvoiceLine", "NC": "CreditNoteLine", "ND": "DebitNoteLine"}[tipo]
    for ln in raiz.findall("{*}" + etiqueta_linea):
        desc = _txt(ln, "cac:Item/cbc:Description") or _txt(ln, "cbc:Note")
        cantidad = (_dec(ln, "cbc:InvoicedQuantity") or _dec(ln, "cbc:CreditedQuantity")
                    or _dec(ln, "cbc:DebitedQuantity") or Decimal(1))
        iva = Decimal(0)
        pct = Decimal(0)
        for sub in ln.findall(_p("cac:TaxTotal/cac:TaxSubtotal")):
            if _txt(sub, "cac:TaxCategory/cac:TaxScheme/cbc:ID") == "01":
                iva += _dec(sub, "cbc:TaxAmount")
                pct = _dec(sub, "cac:TaxCategory/cbc:Percent") or pct
        lineas.append(Linea(desc, cantidad, _dec(ln, "cbc:LineExtensionAmount"), pct, iva))

    medios = raiz.findall(_p("cac:PaymentMeans"))
    medio = next((m for m in medios if _txt(m, "cbc:ID") == "2"), None)
    if medio is None:
        medio = next((m for m in medios if _fecha(_txt(m, "cbc:PaymentDueDate"))), None)
    if medio is None and medios:
        medio = medios[0]
    vencimiento = _fecha(_txt(medio, "cbc:PaymentDueDate")) or _fecha(_txt(raiz, "cbc:DueDate"))
    return DocumentoDIAN(
        tipo=tipo,
        numero=_txt(raiz, "cbc:ID"),
        cufe=_txt(raiz, "cbc:UUID"),
        fecha=_fecha(_txt(raiz, "cbc:IssueDate")),
        vencimiento=vencimiento,
        moneda=_txt(raiz, "cbc:DocumentCurrencyCode", "COP"),
        emisor=_parte(raiz.find(_p("cac:AccountingSupplierParty/cac:Party"))),
        receptor=_parte(raiz.find(_p("cac:AccountingCustomerParty/cac:Party"))),
        subtotal=_dec(tot, "cbc:LineExtensionAmount"),
        descuentos=_dec(tot, "cbc:AllowanceTotalAmount"),
        cargos=_dec(tot, "cbc:ChargeTotalAmount"),
        base_gravada=bases.get("IVA", Decimal(0)),
        # El valor de la factura incluye el anticipo que el emisor descontó del valor a pagar (PrepaidAmount):
        # PayableAmount = TaxInclusiveAmount − descuentos + cargos − PrepaidAmount.
        total=_dec(tot, "cbc:PayableAmount") + _dec(tot, "cbc:PrepaidAmount"),
        anticipo=_dec(tot, "cbc:PrepaidAmount"),
        impuestos=impuestos,
        retenciones=retenciones,
        lineas=lineas,
        notas=[n.text.strip() for n in raiz.findall("{*}Note") if n.text and n.text.strip()],
        referencia_numero=_txt(raiz, "cac:BillingReference/cac:InvoiceDocumentReference/cbc:ID"),
        referencia_cufe=_txt(raiz, "cac:BillingReference/cac:InvoiceDocumentReference/cbc:UUID"),
        forma_pago=_txt(medio, "cbc:ID"),
    )


def leer_xml(contenido: bytes | str) -> DocumentoDIAN:
    try:
        if isinstance(contenido, str):
            # Texto ya decodificado (CDATA): se ignora la declaración encoding interna.
            raiz = ET.fromstring(contenido.lstrip("\ufeff \r\n\t"))
        else:
            raiz = ET.fromstring(contenido.lstrip(b"\xef\xbb\xbf \r\n\t"))
    except ET.ParseError as e:
        raise ErrorXML("El archivo está dañado o incompleto; descárguelo de nuevo.") from e
    nombre = _local(raiz.tag)
    if nombre == "AttachedDocument":
        interno = raiz.find(_p("cac:Attachment/cac:ExternalReference/cbc:Description"))
        if interno is None or not (interno.text or "").strip():
            raise ErrorXML("El contenedor AttachedDocument no trae el documento electrónico adjunto.")
        doc = leer_xml(interno.text.strip())
        codigo = _txt(raiz, "cac:ParentDocumentLineReference/cac:DocumentReference/"
                            "cac:ResultOfVerification/cbc:ValidationResultCode")
        if codigo:
            doc.validado_dian = codigo.lstrip("0") == "2"
        return doc
    if nombre in TIPOS_RAIZ:
        doc = _documento_ubl(raiz)
        faltan = [campo for campo, valor in (("número (cbc:ID)", doc.numero), ("fecha (cbc:IssueDate)", doc.fecha),
                                             ("NIT del emisor", doc.emisor.nit), ("NIT del receptor", doc.receptor.nit))
                  if not valor]
        if faltan:
            raise ErrorXML("El XML está incompleto: falta " + ", ".join(faltan) + ".")
        return doc
    if nombre == "ApplicationResponse":
        raise EsAcuse("Es un acuse/evento de la DIAN (ApplicationResponse), no una factura.")
    raise ErrorXML(f"Tipo de documento no reconocido: {nombre}")


@dataclass
class ArchivoLeido:
    nombre: str
    documento: DocumentoDIAN | None
    xml: bytes | None
    pdf: bytes | None
    pdf_nombre: str | None
    error: str | None = None
    acuse: bool = False
    nota: str = ""  # PDF del ZIP que no corresponden a ninguno de sus XML


def _base_documento(ruta: str) -> str:
    """'carpeta/ad09001234.xml' -> '09001234': sin carpeta, extensión ni prefijo ad/fv/fe/nc/nd de la DIAN."""
    base = ruta.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()
    return re.sub(r"^(ad|fv|fe|nc|nd|ar)", "", base)


def _util(ruta: str) -> bool:
    partes = ruta.replace("\\", "/").split("/")
    return "__MACOSX" not in partes and not partes[-1].startswith("._")


class _ZipDemasiadoGrande(Exception):
    pass


def _leer_entrada(z, nombre, presupuesto):
    """Lee una entrada del ZIP por bloques, sin fiarse del tamaño declarado, y corta al pasar los topes."""
    info = z.getinfo(nombre)
    if info.file_size > TOPE_ENTRADA_ZIP or info.file_size > presupuesto[0]:
        raise _ZipDemasiadoGrande(nombre)
    partes, leido = [], 0
    with z.open(info) as f:
        while True:
            bloque = f.read(1024 * 1024)
            if not bloque:
                break
            leido += len(bloque)
            if leido > TOPE_ENTRADA_ZIP or leido > presupuesto[0]:
                raise _ZipDemasiadoGrande(nombre)
            partes.append(bloque)
    presupuesto[0] -= leido
    return b"".join(partes)


def leer_archivo(nombre: str, contenido: bytes, _nivel=0, _presupuesto=None) -> list[ArchivoLeido]:
    """Lee un .xml o un .zip (con uno o varios XML y sus PDF; admite ZIP dentro de ZIP)."""
    if nombre.lower().endswith(".zip") or contenido[:2] == b"PK":
        if _nivel > 2:
            return [ArchivoLeido(nombre, None, None, None, None, "ZIP con demasiados niveles anidados")]
        presupuesto = _presupuesto if _presupuesto is not None else [TOPE_TOTAL_ZIP]  # compartido con los anidados
        try:
            z = zipfile.ZipFile(io.BytesIO(contenido))
            entradas = [n for n in z.namelist() if _util(n) and not n.endswith("/")]
            if len(entradas) > TOPE_ENTRADAS_ZIP:
                return [ArchivoLeido(nombre, None, None, None, None,
                                     f"El ZIP tiene demasiados archivos ({len(entradas)}); el máximo es "
                                     f"{TOPE_ENTRADAS_ZIP}.")]
            contenidos = {n: _leer_entrada(z, n, presupuesto) for n in entradas
                          if n.lower().endswith((".xml", ".pdf", ".zip"))}
        except _ZipDemasiadoGrande as e:
            return [ArchivoLeido(nombre, None, None, None, None,
                                 f"El ZIP es demasiado grande al descomprimirlo ({e}); el máximo es "
                                 f"{TOPE_ENTRADA_ZIP // (1024 * 1024)} MB por archivo y "
                                 f"{TOPE_TOTAL_ZIP // (1024 * 1024)} MB en total. No se importó.")]
        except Exception as e:  # noqa: BLE001 — BadZipFile, zlib.error, RuntimeError (cifrado), NotImplementedError
            detalle = "está protegido con contraseña" if "password" in str(e).lower() else "está dañado o no es válido"
            return [ArchivoLeido(nombre, None, None, None, None, f"El ZIP {detalle} ({type(e).__name__}).")]
        z.read = contenidos.__getitem__  # todo quedó leído y verificado arriba
        xmls = [n for n in entradas if n.lower().endswith(".xml")]
        pdfs = [n for n in entradas if n.lower().endswith(".pdf")]
        res, usados = [], set()
        for x in xmls:
            r = leer_archivo(x, z.read(x))[0]
            pdf = next((p for p in pdfs if _base_documento(p) == _base_documento(x)), None)
            if pdf is None and r.documento is not None and r.documento.numero:
                pdf = next((p for p in pdfs if r.documento.numero.lower() in p.lower()), None)
            if pdf is None and len(xmls) == 1 and len(pdfs) == 1:
                pdf = pdfs[0]
            if pdf:
                r.pdf, r.pdf_nombre = z.read(pdf), pdf.rsplit("/", 1)[-1]
                usados.add(pdf)
            res.append(r)
        sobran = [p.rsplit("/", 1)[-1] for p in pdfs if p not in usados]
        if res and sobran:
            res[-1].nota = (f" El ZIP también trae {', '.join(sobran)}, que no se usó: si es otro documento, adjúntelo "
                            "aparte.")
        for interno in (n for n in entradas if n.lower().endswith(".zip")):
            res.extend(leer_archivo(interno, z.read(interno), _nivel + 1, presupuesto))
        if not res:
            res.append(ArchivoLeido(nombre, None, None, None, None, "El ZIP no contiene archivos XML"))
        return res
    try:
        return [ArchivoLeido(nombre, leer_xml(contenido), contenido, None, None)]
    except ErrorXML as e:
        return [ArchivoLeido(nombre, None, contenido, None, None, str(e), acuse=isinstance(e, EsAcuse))]
    except Exception as e:  # noqa: BLE001 — XML con una estructura que el lector no previó
        return [ArchivoLeido(nombre, None, contenido, None, None, f"No se pudo interpretar el XML ({type(e).__name__}: {e}).")]
