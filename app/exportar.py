"""Exportación a Excel y PDF (estado de cuenta)."""
import io
import re
import unicodedata
from datetime import date
from decimal import Decimal

from fpdf import FPDF
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .formato import fecha, fecha_larga, pesos

FORMATO_PESOS = '#,##0.00;[Red]-#,##0.00'
ALTO_FIRMAS = 48  # mm que ocupan los espacios para firmar, con el aire para la firma
INICIO_FORMULA = ("=", "+", "-", "@", "\t", "\r")  # textos que Excel podría interpretar como fórmula


def excel(hojas: dict) -> bytes:
    """hojas: {nombre: (encabezados, filas)}; un tercer elemento, si lo hay, son los textos que van debajo de la tabla."""
    wb = Workbook()
    wb.remove(wb.active)
    for nombre, (encabezados, filas, *pie) in hojas.items():
        # Excel no admite / \ : * ? [ ] en el nombre de la hoja (p. ej. un banco llamado «Ahorros 1/2»)
        ws = wb.create_sheet(re.sub(r"[\\/:*?\[\]]", "-", str(nombre))[:31].strip("'") or "Hoja")
        ws.append(encabezados)
        for celda in ws[1]:
            celda.font = Font(bold=True, color="FFFFFF")
            celda.fill = PatternFill("solid", fgColor="1F3A5F")
            celda.alignment = Alignment(wrap_text=True, vertical="center")
        # Una sola pasada por celda (formato al crearla): un libro diario de 20.000 líneas sale en segundos.
        for r, fila in enumerate(filas, start=2):
            for i, v in enumerate(fila, start=1):
                if isinstance(v, Decimal):
                    v = float(v)
                c = ws.cell(row=r, column=i, value=v)
                if isinstance(v, str) and v.startswith(INICIO_FORMULA):
                    # Un texto de un tercero (nombre en un XML, descripción…) nunca se guarda como fórmula
                    c.data_type = "s"
                    c.quotePrefix = True
                elif isinstance(v, float):
                    c.number_format = "0.0" if "%" in str(encabezados[i - 1]) else FORMATO_PESOS
                elif isinstance(v, date):
                    c.number_format = "dd/mm/yyyy"
        for i, texto in enumerate(pie[0] if pie else (), start=len(filas) + 3):
            ws.cell(row=i, column=1, value=texto)
        for i, enc in enumerate(encabezados, start=1):
            letra = get_column_letter(i)
            ancho = max([len(str(enc))] + [len(str(f[i - 1])) for f in filas[:200] if i - 1 < len(f)])
            ws.column_dimensions[letra].width = min(max(10, ancho + 2), 60)
        ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _latin1(texto):
    texto = str(texto or "").replace("–", "-").replace("\u2212", "-").replace("—", "-").replace("“", '"').replace("”", '"').replace("’", "'").replace("‘", "'")
    # Lo que las letras del PDF no traen se aproxima (ń -> n) antes que perderlo
    return "".join(c if ord(c) < 256 else unicodedata.normalize("NFKD", c).encode("latin-1", "ignore").decode("latin-1") or "?"
                   for c in texto)


def estado_de_cuenta_pdf(empresa: dict, cliente, filas, total, corte: date) -> bytes:
    """filas: lista de dicts con numero, fecha, vencimiento, total, reteiva, notas, abonos, saldo, dias."""
    pdf = FPDF(orientation="P", unit="mm", format="Letter")
    pdf.set_auto_page_break(True, margin=15)
    pdf.add_page()
    pdf.set_font("helvetica", "B", 14)
    pdf.cell(0, 7, _latin1(empresa["nombre"]), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("helvetica", "", 9)
    pdf.cell(0, 5, _latin1(f"NIT {empresa['nit']}  {empresa.get('direccion') or ''}  {empresa.get('ciudad') or ''}"),
             new_x="LMARGIN", new_y="NEXT")
    if empresa.get("email") or empresa.get("telefono"):
        pdf.cell(0, 5, _latin1(f"{empresa.get('email') or ''}  {empresa.get('telefono') or ''}"),
                 new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    pdf.set_font("helvetica", "B", 12)
    pdf.cell(0, 7, "ESTADO DE CUENTA", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("helvetica", "", 10)
    pdf.cell(0, 6, _latin1(f"Cliente: {cliente.nombre}   NIT {cliente.nit_completo}"), new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 6, _latin1(f"Fecha de corte: {fecha(corte)}"), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)

    columnas = [("Factura", 22, "L"), ("Fecha", 18, "C"), ("Vence", 18, "C"), ("Valor", 26, "R"),
                ("ReteIVA", 20, "R"), ("Notas crédito", 24, "R"), ("Abonos", 24, "R"), ("Saldo", 26, "R"),
                ("Días venc.", 16, "R")]
    pdf.set_font("helvetica", "B", 8)
    pdf.set_fill_color(31, 58, 95)
    pdf.set_text_color(255)
    for titulo, ancho, al in columnas:
        pdf.cell(ancho, 7, _latin1(titulo), border=0, align=al, fill=True)
    pdf.ln()
    pdf.set_text_color(0)
    pdf.set_font("helvetica", "", 8)
    for i, f in enumerate(filas):
        pdf.set_fill_color(242, 245, 249)
        valores = [f["numero"], fecha(f["fecha"]), fecha(f["vencimiento"]), pesos(f["total"]),
                   pesos(f["reteiva"]), pesos(f.get("notas", 0)), pesos(f["abonos"]), pesos(f["saldo"]),
                   str(f["dias"]) if f["dias"] > 0 else "-"]
        for (titulo, ancho, al), v in zip(columnas, valores):
            pdf.cell(ancho, 6, _latin1(v), align=al, fill=i % 2 == 0)
        pdf.ln()
    pdf.set_font("helvetica", "B", 10)
    pdf.ln(2)
    pdf.cell(sum(c[1] for c in columnas[:7]), 7, "TOTAL A PAGAR", align="R")
    pdf.cell(columnas[7][1], 7, _latin1(pesos(total)), align="R")
    pdf.ln(12)
    pdf.set_font("helvetica", "", 8)
    pdf.multi_cell(0, 4, _latin1(
        "Si ya realizó el pago, por favor haga caso omiso de este estado de cuenta y envíenos el soporte. "
        "Si nos practicó retención de IVA, le agradecemos remitir el certificado correspondiente."))
    return bytes(pdf.output())


class _Informe(FPDF):
    centrado = False  # los informes llevan el encabezado centrado; los recibos, propuestas y certificados del gestor, no

    def __init__(self, empresa, titulo, subtitulo="", orientacion="P"):
        super().__init__(orientation=orientacion, unit="mm", format="Letter")
        self.empresa, self.titulo, self.subtitulo = empresa, titulo, subtitulo
        self.set_auto_page_break(True, margin=15)

    def header(self):
        if self.centrado:
            for estilo, tam, alto, texto, aire in (
                    ("B", 12, 6, self.empresa.get("nombre", ""), 0), ("", 8, 4, f"NIT {self.empresa.get('nit', '')}", 2),
                    ("B", 13, 7, self.titulo, 0), ("", 9, 5, self.subtitulo, 0)):
                if texto:
                    self.set_font("helvetica", estilo, tam)
                    _celda(self, self.epw, alto, texto, "C", tam, new_x="LMARGIN", new_y="NEXT")
                    self.ln(aire)
            self.ln(3)
            return
        self.set_font("helvetica", "B", 12)
        self.cell(0, 6, _latin1(self.empresa.get("nombre", "")), new_x="LMARGIN", new_y="NEXT")
        self.set_font("helvetica", "", 8)
        self.cell(0, 4, _latin1(f"NIT {self.empresa.get('nit', '')}  {self.empresa.get('ciudad') or ''}"),
                  new_x="LMARGIN", new_y="NEXT")
        self.ln(2)
        self.set_font("helvetica", "B", 13)
        self.cell(0, 7, _latin1(self.titulo), new_x="LMARGIN", new_y="NEXT")
        if self.subtitulo:
            self.set_font("helvetica", "", 9)
            self.cell(0, 5, _latin1(self.subtitulo), new_x="LMARGIN", new_y="NEXT")
        self.ln(3)

    def footer(self):
        self.set_y(-12)
        self.set_font("helvetica", "I", 7)
        self.cell(0, 5, _latin1(f"Página {self.page_no()} · generado el {date.today():%d/%m/%Y}"), align="R")


def _empresa_dict(session):
    from .contab import config as cfg
    emp = {k: cfg(session, f"empresa_{k}", "") for k in ("nombre", "direccion", "ciudad", "email", "telefono")}
    emp["nit"] = f"{cfg(session, 'empresa_nit', '')}-{cfg(session, 'empresa_dv', '')}"
    return emp


def informe_pdf(empresa, titulo, subtitulo, columnas, filas, orientacion="P", notas=None, firmas=None) -> bytes:
    """Tabla genérica. columnas: [(título, ancho_mm, alineación)]; filas: listas de celdas; una fila puede ser
    un dict {"celdas": [...], "estilo": "grupo"|"total"|"res"} para resaltarla.
    firmas: los datos de quienes firman (routes.para_firma), para dejar al final sus espacios."""
    pdf = _Informe(empresa, titulo, subtitulo, orientacion)
    pdf.centrado = True
    ancho_total = sum(c[1] for c in columnas)
    margen = max((pdf.w - ancho_total) / 2, 5)  # la tabla también va centrada, bajo el encabezado
    pdf.set_margins(margen, pdf.t_margin, margen)
    pdf.add_page()
    certificacion, alto_firmas = "", ALTO_FIRMAS
    if firmas and firmas.get("certificar"):
        certificacion = _latin1(_certificacion(empresa))
        pdf.set_font("helvetica", "", 9)
        alto_firmas += 24 + 4.5 * len(pdf.multi_cell(0, 4.5, certificacion, dry_run=True, output="LINES"))

    def encabezado():
        pdf.set_font("helvetica", "B", 8)
        pdf.set_fill_color(31, 58, 95)
        pdf.set_text_color(255)
        for t, w, al in columnas:
            pdf.cell(w, 6, _latin1(t), align=al, fill=True)
        pdf.ln()
        pdf.set_text_color(0)

    encabezado()
    for i, fila in enumerate(filas):
        estilo = ""
        celdas = fila
        if isinstance(fila, dict):
            celdas, estilo = fila["celdas"], fila.get("estilo", "")
        # Las últimas filas pasan a la hoja de las firmas: nadie firma una hoja sin cifras
        sin_espacio = firmas and i == len(filas) - 3 and pdf.get_y() + 3 * 5.5 + alto_firmas > pdf.page_break_trigger
        if pdf.get_y() > pdf.h - 25 or sin_espacio:
            pdf.add_page()
            encabezado()
        pdf.set_font("helvetica", "B" if estilo else "", 8)
        if estilo == "total":
            pdf.set_fill_color(220, 226, 235)
        else:
            pdf.set_fill_color(242, 245, 249)
        relleno = estilo in ("total", "grupo") or (not estilo and i % 2 == 0)
        for (t, w, al), v in zip(columnas, celdas):
            texto = _latin1(pesos(v) if isinstance(v, Decimal) else (fecha(v) if isinstance(v, date) else str(v)))
            tam = 8
            while tam > 5 and pdf.get_string_width(texto) > w - 1.5:
                tam -= 0.5
                pdf.set_font_size(tam)  # una cifra larga se encoge antes que perder dígitos
            if pdf.get_string_width(texto) > w - 1.5:
                while texto and pdf.get_string_width(texto + "...") > w - 1.5:  # "…" no existe en latin-1
                    texto = texto[:-1]
                texto += "..."
            pdf.cell(w, 5.5, texto, align=al, fill=relleno)
            pdf.set_font_size(8)
        pdf.ln()
    if notas:
        pdf.ln(4)
        pdf.set_font("helvetica", "", 8)
        for n in notas:
            pdf.multi_cell(0, 4, _latin1(n), new_x="LMARGIN", new_y="NEXT")
    if firmas:
        if pdf.get_y() + alto_firmas > pdf.page_break_trigger:
            pdf.add_page()
        if certificacion:
            pdf.ln(8)
            pdf.set_font("helvetica", "B", 10)
            pdf.cell(0, 6, _latin1("Certificación (artículo 37 de la Ley 222 de 1995)"), new_x="LMARGIN", new_y="NEXT")
            pdf.set_font("helvetica", "", 9)
            pdf.multi_cell(0, 4.5, certificacion, new_x="LMARGIN", new_y="NEXT")
            pdf.ln(3)
            pdf.cell(0, 6, _latin1(f"Fecha de la certificación: {fecha_larga(date.today())}"), new_x="LMARGIN", new_y="NEXT")
        pdf.ln(22)
        _firmas(pdf, ("Representante legal", firmas["eeff_representante"], f"Documento: {firmas['eeff_representante_doc']}"),
                ("Contador público", firmas["eeff_contador"], f"Tarjeta profesional: {firmas['eeff_contador_tp']}"))
    return bytes(pdf.output())


def _certificacion(empresa) -> str:
    """La declaración que pide el artículo 37 de la Ley 222 de 1995. Las afirmaciones son las del artículo 3 del Anexo 6
    del Decreto 2420 de 2015."""
    return (f"Los suscritos, representante legal y contador público de {empresa['nombre']}, con NIT {empresa['nit']}, bajo cuya "
            "responsabilidad se preparó este estado financiero, certificamos que hemos verificado previamente las afirmaciones "
            "contenidas en él, conforme al reglamento, y que las mismas se han tomado fielmente de los libros. La verificación comprendió las afirmaciones de existencia, integridad, derechos y "
            "obligaciones, valuación, y presentación y revelación.")


def _firmas(pdf, izquierda, derecha):
    """Dos espacios para firmar, uno al lado del otro. Cada uno: (calidad, nombre, documento); lo que falte se llena a mano."""
    y = pdf.get_y()
    pdf.set_font("helvetica", "", 10)
    for x, (calidad, nombre, documento) in ((pdf.l_margin, izquierda), (pdf.l_margin + 100, derecha)):
        for i, renglon in enumerate(("_" * 38, calidad, f"Nombre: {nombre or ''}", documento)):
            pdf.set_xy(x, y + 6 * i)
            _celda(pdf, min(92, pdf.w - pdf.r_margin - x), 6, renglon, "L", 10)


def desprendible_pdf(empresa, n, mes) -> bytes:
    """Desprendible de la nómina de un empleado en un mes, para entregárselo."""
    e = n.empleado
    filas = [[f"Salario ({n.dias} días)", n.salario, ""]] + [[l.nombre, l.valor, ""] for l in n.lineas]
    filas += [["Salud del trabajador", "", n.salud], ["Pensión del trabajador", "", n.pension]]
    filas += [[x.nombre, "", x.valor] for x in n.descuentos]
    filas += [{"celdas": ["Total", n.devengado, n.deducciones], "estilo": "grupo"},
              {"celdas": ["Neto a pagar", n.neto, ""], "estilo": "total"}]
    notas = []
    if n.pago_fecha:
        banco = f" desde {n.pago_banco.nombre}" if n.pago_banco else ""
        notas.append(f"Pagado el {fecha(n.pago_fecha)}{banco}: {pesos(n.pago_valor)}.")
    notas.append("Comprobante interno de pago. No es un documento de nómina electrónica.")
    cargo = f" · {e.cargo}" if e.cargo else ""
    return informe_pdf(empresa, f"Desprendible de nómina - {mes}", f"{e.nombre} · Documento {e.documento}{cargo}",
                       [("Concepto", 106, "L"), ("Devengado", 45, "R"), ("Deducciones", 45, "R")], filas, notas=notas)


def certificaciones_gestor_pdf(empresa, certificados) -> bytes:
    """Borrador de la certificación del socio gestor (parágrafo 1 del art. 18 E.T.) con los datos registrados, una por
    página o más si el detalle no cabe. Lo que no se ha escrito queda en blanco para llenarlo a mano: el documento solo
    vale con las firmas del gestor."""
    pdf = _Informe({}, "Certificación del socio gestor")
    for x in certificados:
        _certificacion_gestor(pdf, empresa, x)
    return bytes(pdf.output())


def _certificacion_gestor(pdf, empresa, x):
    k, gestor, blanco = x.contrato, x.contrato.gestor, "_" * 24
    pdf.empresa = {"nombre": gestor.nombre, "nit": gestor.nit_completo, "ciudad": gestor.ciudad}
    pdf.subtitulo = f"Cuentas en participación · {fecha(x.desde)} a {fecha(x.hasta)}"
    pdf.add_page()

    def parrafo(texto):
        pdf.set_font("helvetica", "", 10)
        pdf.multi_cell(0, 5.5, _latin1(texto), new_x="LMARGIN", new_y="NEXT")
        pdf.ln(3)

    def tasa(p):
        return f"{p.normalize():f} %".replace(".", ",") if p else None

    parrafo(f"{gestor.nombre}, con NIT {gestor.nit_completo}, socio gestor del contrato de cuentas en participación "
            f"\"{k.nombre}\", certifica a {empresa['nombre']}, con NIT {empresa['nit']}, en su calidad de partícipe, la "
            f"siguiente información del contrato entre el {fecha(x.desde)} y el {fecha(x.hasta)}, de conformidad con el "
            "parágrafo 1 del artículo 18 del Estatuto Tributario:")
    if len(x.filas) == 1:
        _renglones(pdf, [("Ingresos del contrato en el periodo", x.total("ingresos_contrato")),
                         ("Costos del contrato en el periodo", x.total("costos_contrato")),
                         ("Gastos del contrato en el periodo", x.total("gastos_contrato")),
                         ("Participación del partícipe", tasa(x.filas[0].porcentaje)),
                         ("Ingresos que corresponden al partícipe", x.total("valor"))], blanco)
    else:
        _detalle(pdf, x, tasa)
    if x.con_retencion:
        _renglones(pdf, [("Retención en la fuente trasladada al partícipe", x.total("retencion"))], blanco)
    pdf.ln(5)
    if x.huecos:
        parrafo(f"No incluye información completa de: {', '.join(x.huecos)}.")
    parrafo("Los valores se tomaron de la contabilidad del socio gestor, que facturó las operaciones a su nombre.")
    if pdf.get_y() + 70 > pdf.page_break_trigger:  # la fecha y las firmas no se separan
        pdf.add_page()
    parrafo(f"Fecha de expedición: {blanco}")  # la del día en que se firme, también para periodos pasados
    pdf.ln(14)
    y = pdf.get_y()
    _firmas(pdf, ("Representante legal del socio gestor", k.firma_representante, f"Documento: {k.firma_representante_doc or ''}"),
            ("Contador público o revisor fiscal", k.firma_contador, f"Tarjeta profesional: {k.firma_contador_tp or ''}"))
    pdf.set_xy(pdf.l_margin, y + 34)
    pdf.set_font("helvetica", "I", 8)
    pdf.multi_cell(0, 4, _latin1("Borrador preparado por el partícipe para revisión del socio gestor. Antes de firmar, compare los "
                                 "valores con la contabilidad del gestor. Sin las firmas no es una certificación."))


def _celda(pdf, ancho, alto, texto, alinear, tam, **kw):
    """Una celda cuyo texto se encoge antes que salirse."""
    texto = _latin1(texto)
    pdf.set_font_size(tam)
    while tam > 5 and pdf.get_string_width(texto) > ancho - 2:
        tam -= 0.5
        pdf.set_font_size(tam)
    pdf.cell(ancho, alto, texto, align=alinear, **kw)


def _renglones(pdf, filas, blanco):
    for etiqueta, v in filas:
        pdf.set_font("helvetica", "B" if etiqueta.startswith("Ingresos que") else "", 10)
        pdf.cell(125, 7, _latin1(etiqueta), border="B")
        pdf.cell(0, 7, _latin1(blanco if v is None else pesos(v) if isinstance(v, Decimal) else v), border="B", align="R",
                 new_x="LMARGIN", new_y="NEXT")


def _detalle(pdf, x, tasa):
    """Certificación de varios periodos: un renglón por cada uno y el total."""
    columnas = [("Periodo", 42, "L"), ("Ingresos del contrato", 36, "R"), ("Costos", 32, "R"), ("Gastos", 32, "R"),
                ("Participación", 20, "R"), ("Ingresos del partícipe", 34, "R")]

    def renglon(celdas, estilo=""):
        if pdf.get_y() + 7 > pdf.page_break_trigger:
            pdf.add_page()
        pdf.set_font("helvetica", estilo, 9)
        for (_, ancho, alinear), v in zip(columnas, celdas):
            _celda(pdf, ancho, 7, "_" * 14 if v is None else pesos(v) if isinstance(v, Decimal) else v, alinear, 9, border="B")
        pdf.ln()

    renglon([c[0] for c in columnas], "B")
    for f in x.filas:
        periodo = f"{fecha(f.desde)} a {fecha(f.hasta)}"
        renglon([periodo, f.dato("ingresos_contrato"), f.dato("costos_contrato"), f.dato("gastos_contrato"),
                 "Sin ingresos" if f.cert is None else tasa(f.porcentaje), f.dato("valor")])
    renglon(["Total", x.total("ingresos_contrato"), x.total("costos_contrato"), x.total("gastos_contrato"), "", x.total("valor")], "B")


def recibo_de_caja_pdf(empresa, rec) -> bytes:
    """Comprobante para el cliente de un pago recibido y las facturas que cubrió."""
    pdf = _Informe(empresa, f"Recibo de caja No. {rec.id}", f"Fecha: {fecha(rec.fecha)}")
    pdf.add_page()
    pdf.set_font("helvetica", "", 10)
    pdf.cell(0, 6, _latin1(f"Recibido de: {rec.cliente.nombre}   NIT {rec.cliente.nit_completo}"), new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 6, _latin1(f"Valor recibido: {pesos(rec.valor)}   Cuenta: {rec.banco.nombre}"
                           f"{'   Ref. ' + rec.referencia if rec.referencia else ''}"), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    columnas = [("Factura", 40, "L"), ("Fecha", 30, "C"), ("Valor factura", 40, "R"), ("Abono", 40, "R")]
    pdf.set_font("helvetica", "B", 9)
    pdf.set_fill_color(31, 58, 95)
    pdf.set_text_color(255)
    for t, w, al in columnas:
        pdf.cell(w, 6, t, align=al, fill=True)
    pdf.ln()
    pdf.set_text_color(0)
    pdf.set_font("helvetica", "", 9)
    for a in rec.aplicaciones:
        for (t, w, al), v in zip(columnas, [a.documento.numero, fecha(a.documento.fecha), pesos(a.documento.total),
                                            pesos(a.valor)]):
            pdf.cell(w, 6, _latin1(v), align=al)
        pdf.ln()
    if rec.anticipo_inicial > 0:  # lo que quedó como anticipo al recibir el pago (aunque luego se haya cruzado)
        pdf.cell(110, 6, "Anticipo (sin aplicar a facturas)", align="R")
        pdf.cell(40, 6, _latin1(pesos(rec.anticipo_inicial)), align="R")
        pdf.ln()
    pdf.ln(10)
    pdf.set_font("helvetica", "", 8)
    pdf.multi_cell(0, 4, _latin1("Este recibo acredita el pago recibido. La factura electrónica correspondiente fue "
                                 "emitida a través de la DIAN."))
    return bytes(pdf.output())


def cotizacion_pdf(empresa, cot) -> bytes:
    """Propuesta de honorarios para el cliente, con las líneas, IVA, total y condiciones."""
    pdf = _Informe(empresa, f"Propuesta de honorarios {cot.numero}",
                   f"Fecha: {fecha(cot.fecha)} · válida hasta el {fecha(cot.vence)}")
    pdf.add_page()
    pdf.set_font("helvetica", "", 10)
    pdf.cell(0, 6, _latin1(f"Para: {cot.cliente.nombre}   NIT {cot.cliente.nit_completo}"), new_x="LMARGIN", new_y="NEXT")
    if cot.cliente.email or cot.cliente.direccion:
        pdf.cell(0, 6, _latin1(f"{cot.cliente.direccion or ''}  {cot.cliente.email or ''}"), new_x="LMARGIN", new_y="NEXT")
    if cot.asunto:
        pdf.cell(0, 6, _latin1(f"Asunto: {cot.asunto.nombre}"), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    pdf.set_font("helvetica", "B", 11)
    pdf.multi_cell(0, 6, _latin1(cot.titulo))
    pdf.ln(2)
    columnas = [("Concepto", 115, "L"), ("Honorarios", 30, "R"), ("IVA", 25, "R"), ("Total", 25, "R")]
    pdf.set_font("helvetica", "B", 9)
    pdf.set_fill_color(31, 58, 95)
    pdf.set_text_color(255)
    for t, w, al in columnas:
        pdf.cell(w, 6, t, align=al, fill=True)
    pdf.ln()
    pdf.set_text_color(0)
    pdf.set_font("helvetica", "", 9)
    for l in cot.lineas:
        texto = _latin1(l.descripcion)
        renglones = pdf.multi_cell(115, 5, texto, dry_run=True, output="LINES")
        alto = 5 * max(1, len(renglones))
        if pdf.get_y() + alto > pdf.page_break_trigger:
            pdf.add_page()
        y = pdf.get_y()
        pagina = pdf.page_no()
        alto_cel = min(alto, pdf.page_break_trigger - y)  # una descripción más larga que la página fluye sola
        pdf.set_xy(pdf.l_margin + 115, y)
        pdf.cell(30, alto_cel, _latin1(pesos(l.valor)), align="R")
        pdf.cell(25, alto_cel, _latin1(pesos(l.iva)), align="R")
        pdf.cell(25, alto_cel, _latin1(pesos(l.valor + l.iva)), align="R")
        pdf.set_xy(pdf.l_margin, y)
        pdf.multi_cell(115, 5, texto, new_x="LMARGIN", new_y="NEXT")
        if pdf.page_no() == pagina:
            pdf.set_y(y + alto)
    pdf.ln(2)
    pdf.set_font("helvetica", "B", 10)
    for etiqueta, v in (("Subtotal honorarios", cot.subtotal), ("IVA", cot.iva), ("TOTAL", cot.total)):
        pdf.cell(145, 6, etiqueta, align="R")
        pdf.cell(50, 6, _latin1(pesos(v)), align="R")
        pdf.ln()
    if cot.condiciones:
        pdf.ln(4)
        pdf.set_font("helvetica", "B", 9)
        pdf.cell(0, 5, "Condiciones", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("helvetica", "", 9)
        pdf.multi_cell(0, 4.5, _latin1(cot.condiciones))
    pdf.ln(6)
    pdf.set_font("helvetica", "", 8)
    pdf.multi_cell(0, 4, _latin1("Los honorarios se facturarán electrónicamente a través de la DIAN una vez aceptada "
                                 "esta propuesta. Régimen SIMPLE de Tributación: no practicar retención en la fuente "
                                 "a título de renta (art. 911 E.T.)."))
    return bytes(pdf.output())
