"""Utilidades comunes de las vistas."""
import re
from datetime import date

from flask import Response, abort, flash, redirect, request
from markupsafe import Markup

from ..contab import config as valor_config, d, redondear
from ..formato import fecha, leer_porcentaje, leer_pesos, pesos, plural, url_con
from ..informes import datos_firma
from ..reportes import anios_sin_cerrar, personal_por_causar


def fecha_arg(nombre, defecto=None):
    valor = request.args.get(nombre) or request.form.get(nombre)
    if not valor:
        return defecto
    try:
        f = date.fromisoformat(valor)
    except ValueError:
        return defecto
    return f if 2000 <= f.year <= 2100 else defecto


def periodo(hasta_hoy=False):
    """Rango desde/hasta de la consulta; por defecto el año en curso completo.
    hasta_hoy=True (estados financieros): por defecto corta hoy, igual que el balance, para que la utilidad del
    estado de resultados coincida con el resultado del ejercicio del balance de la pestaña vecina."""
    hoy = date.today()
    desde = fecha_arg("desde", date(hoy.year, 1, 1))
    hasta = fecha_arg("hasta", min(hoy, date(hoy.year, 12, 31)) if hasta_hoy else date(hoy.year, 12, 31))
    return desde, hasta


def anio_arg():
    try:
        anio = int(request.args.get("anio") or date.today().year)
    except ValueError:
        return date.today().year
    return anio if 2000 <= anio <= 2100 else date.today().year


def a_pesos(texto):
    """Pesos con dos decimales de un texto escrito por el usuario (ver formato.leer_pesos). El tope se aplica al valor
    ya redondeado, que es el que se guarda."""
    return d(redondear(leer_pesos(texto)))


# Tarifas que se guardan con dinero(): son decimales, no pesos ('9.660' por mil es 9,66)
TARIFAS = {"ica_por_mil"}


def dinero(nombre):
    texto = (request.form.get(nombre) or "0").strip()
    return redondear(leer_porcentaje(texto)) if nombre in TARIFAS else a_pesos(texto)


def entero_requerido(nombre, mensaje):
    """Entero obligatorio del formulario; si falta o no es numérico, un mensaje entendible en vez del error técnico."""
    valor = request.form.get(nombre, "").strip()
    if not valor.lstrip("-").isdecimal():
        raise ValueError(mensaje)
    return int(valor)


def explicar(e: Exception) -> str:
    """Texto para el usuario de un error inesperado: traduce los de la base de datos y recorta lo técnico."""
    texto = str(e)
    if "FOREIGN KEY" in texto:
        return "Hace referencia a un registro que ya no existe (cliente, categoría, cuenta o banco)."
    if "UNIQUE" in texto:
        m = re.search(r"UNIQUE constraint failed: \w+\.(\w+)", texto)
        campo = m.group(1) if m else ""
        return f"Ya existe un registro con ese mismo dato{f' ({campo})' if campo else ''}."
    if "sqlite3." in texto or "[SQL:" in texto:
        return "La base de datos rechazó la operación: " + texto.split("[SQL:")[0].split(")", 1)[-1].strip()[:200]
    return texto


def documento_origen(s, origen, oid=None):
    """(nombre, enlace) del documento que originó un asiento o que se vinculó a una línea del extracto. Se llama con el
    origen del asiento ('gasto:12', 'depre:7:202603') o con el tipo y el número por separado. Es el único lugar que
    traduce los orígenes: un tipo nuevo se agrega aquí. El enlace es '' si el documento ya no existe."""
    from ..models import (Asiento, CertificacionParticipacion, CruceAnticipo, DocumentoVenta, Gasto, NominaEmpleado,
                          OtroIngreso, PagoGasto, PagoImpuesto, PagoParticipacion, PagoPrestacion, PlanillaPila, Recaudo)
    tipo, _, resto = (origen or "").partition(":")
    numero = str(oid) if oid is not None else resto.partition(":")[0]
    n = int(numero) if numero.isdecimal() else 0

    def gasto(g):
        return f"gasto {g.numero}" if g.numero else f"gasto del {g.fecha:%d/%m/%Y}"

    def impuesto(p):
        if p.formulario == "2593":
            return f"Pago del recibo 2593, bimestre {p.bimestre} de {p.anio}", f"/impuestos/simple?anio={p.anio}"
        return f"Pago del F{p.formulario} de {p.anio}", f"/impuestos/f{p.formulario}?anio={p.anio}"

    clases = {"FV": "Factura de venta", "NC": "Nota crédito", "ND": "Nota débito"}
    # tipo: (modelo, nombre si el documento ya no está, función que da nombre y enlace)
    documentos = {
        "venta": (DocumentoVenta, "Factura de venta", lambda x: (f"{clases.get(x.tipo, x.tipo)} {x.numero}", f"/ventas/{x.id}")),
        "recaudo": (Recaudo, "Recaudo", lambda x: (f"Recaudo de {x.cliente.nombre}", f"/recaudos/{x.id}")),
        "cruce": (CruceAnticipo, "Cruce de anticipo",
                  lambda x: (f"Cruce de anticipo con la factura {x.documento.numero}", f"/ventas/{x.documento_id}")),
        "gasto": (Gasto, "Gasto", lambda x: (f"G{gasto(x)[1:]}", f"/gastos/{x.id}")),
        "pagogasto": (PagoGasto, "Pago a proveedor", lambda x: (f"Pago a proveedor del {gasto(x.gasto)}", f"/gastos/{x.gasto_id}")),
        "depre": (Gasto, "Depreciación de un activo", lambda x: (f"Depreciación del {gasto(x)}", f"/gastos/{x.id}")),
        "otroingreso": (OtroIngreso, "Ingreso sin factura",
                        lambda x: (f"Ingreso sin factura: {x.concepto}", f"/bancos/ingresos/{x.id}")),
        "participacion": (CertificacionParticipacion, "Certificación de cuentas en participación",
                          lambda x: ("Certificación de cuentas en participación", f"/participacion/certificacion/{x.id}")),
        "pagoparticipacion": (PagoParticipacion, "Pago de cuentas en participación",
                              lambda x: ("Pago de cuentas en participación",
                                         f"/participacion/certificacion/{x.certificacion_id}")),
        "impuesto": (PagoImpuesto, "Pago de impuesto", impuesto),
        "pila": (PlanillaPila, "Planilla PILA", lambda x: (f"Planilla PILA {x.numero}", f"/pila/{x.id}")),
        "pilacausa": (PlanillaPila, "Planilla PILA",
                      lambda x: (f"Planilla PILA {x.numero} (aportes del mes trabajado)", f"/pila/{x.id}")),
        "nomina": (NominaEmpleado, "Nómina", lambda x: (f"Nómina de {x.empleado.nombre}, {x.periodo}", f"/nomina/{x.periodo}")),
        "pagonomina": (NominaEmpleado, "Pago de nómina",
                       lambda x: (f"Pago de la nómina de {x.empleado.nombre}, {x.periodo}", f"/nomina/{x.periodo}")),
        "pagoprestacion": (PagoPrestacion, "Pago de prestaciones",
                           lambda x: (f"{x.nombre} de {x.empleado.nombre}", f"/nomina/prestaciones?anio={x.anio}")),
        "asiento": (Asiento, "Asiento manual", lambda x: (x.descripcion if x.descripcion.startswith("Traslado de ")
                                                         else f"Asiento {x.tipo}-{x.numero}", f"/contabilidad/asiento/{x.id}")),
    }
    if tipo == "simple":
        return f"Causación del impuesto SIMPLE {n}", f"/impuestos/f260?anio={n}"
    if tipo == "prestaciones":
        return f"Prestaciones sociales por pagar de {n}", f"/nomina/prestaciones?anio={n}"
    if tipo == "cierre":
        return f"Cierre del año {n}", f"/contabilidad/cierre?anio={n}"
    if tipo not in documentos:
        return "Documento automático", ""
    modelo, nombre, describir = documentos[tipo]
    documento = s.get(modelo, n) if n else None
    return describir(documento) if documento is not None else (nombre, "")


def check(nombre):
    return request.form.get(nombre) in ("1", "on", "true", "si")


def descargar(contenido: bytes, nombre: str, tipo: str):
    # El nombre puede venir de datos del usuario (el nombre de un banco): sin comillas, barras ni caracteres que
    # Windows o el encabezado HTTP no admiten.
    import unicodedata
    from urllib.parse import quote
    nombre = re.sub(r'[\x00-\x1f\x7f-\x9f"\\/:*?<>|\[\]]', "-", nombre)
    # El servidor escribe los encabezados en latin-1: lo que no quepa (—, comillas tipográficas, emoji) se aproxima
    # o se reemplaza en `filename`, y el nombre completo va en `filename*` (RFC 5987), que leen los navegadores.
    respaldo = "".join(c if ord(c) < 256 else
                       (unicodedata.normalize("NFKD", c).encode("latin-1", "ignore").decode("latin-1") or "-")
                       for c in nombre)
    respaldo = re.sub(r'[\x00-\x1f\x7f-\x9f"\\]', "-", respaldo)
    return Response(contenido, mimetype=tipo,
                    headers={"Content-Disposition": f"attachment; filename=\"{respaldo}\"; "
                                                    f"filename*=UTF-8''{quote(nombre, safe='')}"})


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def destino_seguro(valor, defecto):
    """Solo permite redirigir a rutas internas de la aplicación."""
    return valor if valor and valor.startswith("/") and not valor.startswith("//") else defecto


def _impide_certificar(s, periodos, cuadre, causacion):
    """Por qué el informe no se puede certificar (art. 37 de la Ley 222 de 1995), con lo que el programa sabe que está mal
    o que falta, o None. periodos: los (desde, hasta) que muestra, con desde None en los que son a una fecha."""
    if not (valor_config(s, "empresa_nombre", "") and valor_config(s, "empresa_nit", "")):
        return "faltan el nombre o el NIT de la empresa en Configuración."
    if any(desde and desde > hasta for desde, hasta in periodos):
        return "la fecha «Desde» es posterior a «Hasta»."
    ultimo = max(hasta for _, hasta in periodos)
    if ultimo > date.today():
        return (f"el informe llega hasta el {fecha(ultimo)}. Elija un periodo que ya haya terminado o una fecha de corte "
                "hasta hoy.")
    if cuadre:
        return "el informe no cuadra. Corríjalo antes de certificarlo."
    if not causacion:
        return None
    for desde, hasta in periodos:
        fin, valor = personal_por_causar(s, hasta)
        if valor:
            return (f"al {fecha(hasta)} faltan {pesos(valor)} de nómina y aportes de ese mes, que están registrados con fecha "
                    f"{fecha(fin)}. Elija como fecha final el último día de un mes.")
        for anio in anios_sin_cerrar(s, desde, hasta):
            return Markup('el año {0} no se ha cerrado, y en el cierre se registran el impuesto SIMPLE, las prestaciones y las '
                          'depreciaciones que falten. <a href="/contabilidad/cierre?anio={0}">Cerrar el año {0}</a>.').format(anio)


def para_firma(s, periodos=(), cuadre=0, causacion=True):
    """Los firmantes del informe, si se pidió descargarlo para firma. periodos: solo en los estados financieros, que son
    los que se pueden certificar. causacion: False en el que solo mira el efectivo. Si algo impide certificarlo, se vuelve
    a la pantalla con la explicación."""
    if not request.args.get("firmas"):
        return None
    certificar = bool(periodos and request.args.get("certificar"))
    motivo = _impide_certificar(s, periodos, cuadre, causacion) if certificar else None
    if motivo:
        flash(Markup("No se puede certificar: {} También puede descargarlo sin la certificación.").format(motivo), "error")
        abort(redirect(request.path + url_con(request.args, pdf=None, firmas=None, certificar=None)))
    return {**datos_firma(s), "certificar": certificar}


def avisar_por_resolver(s, resueltos=True):
    """Después de registrar un documento de la bandeja de Adjuntar: cuántos quedan, con el enlace para volver."""
    from ..models import DocumentoPendiente
    n = s.query(DocumentoPendiente).filter_by(estado="pendiente").count() if resueltos else 0
    if n:
        flash(Markup('{} {} por resolver. <a href="/adjuntar#bandeja">Volver a Adjuntar</a>').format(
            "Queda" if n == 1 else "Quedan", plural(n, "documento")), "info")


def avisar_correo(s, res):
    """El resultado de buscar facturas en el correo, en pocas líneas: los avisos viajan en una cookie, que tiene tope."""
    from ..correo import configuracion
    from .. import lectura
    from ..models import DocumentoPendiente, Gasto
    if lectura.activa() and s.query(DocumentoPendiente.id).filter_by(estado="pendiente", motivo="por_leer").first():
        from ..tareas import leer_aparte
        leer_aparte()  # también los que quedaron de antes
    if res.error:  # lo que se registró antes de la falla también se dice
        flash(res.error, "error")
        if not (res.importados or res.pendientes or res.mensajes):
            return
    elif not (res.importados or res.pendientes or res.quedan):
        dias = configuracion(s)["correo_dias"] or 30
        flash(f"No hay facturas ni soportes nuevos en el correo (últimos {dias} días).", "info")
    if res.por_leer:
        flash(Markup('{}. Claude {} está leyendo; puede tardar un minuto. <a href="/adjuntar#bandeja">Ver en Adjuntar</a>').format(
            "Llegó un soporte que usted envió" if res.por_leer == 1 else f"Llegaron {res.por_leer} soportes que usted envió",
            "lo" if res.por_leer == 1 else "los"), "ok")
    pendientes = res.pendientes - res.por_leer
    if res.importados or pendientes:
        por_revisar = res.importados and s.query(Gasto.id).filter_by(revisado=False).first()
        flash(Markup("Correo revisado: {}{}.{}{}").format(
            plural(res.importados, "documento registrado", "documentos registrados"),
            f" y {pendientes} por resolver" if pendientes else "",
            Markup(' <a href="/gastos/revisar">Ver gastos por revisar</a>') if por_revisar else "",
            Markup(' <a href="/adjuntar#bandeja">Resolver en Adjuntar</a>') if pendientes else ""), "ok")
    lineas = [f"{asunto}: {linea}"[:180] for asunto, varias in res.mensajes for linea in varias]
    for texto in lineas[:5]:
        flash(texto, "info")
    if len(lineas) > 5:
        flash(f"Y {len(lineas) - 5} resultados más.", "info")
    if res.quedan:
        flash("Quedan mensajes por leer: vuelva a buscar.", "info")


POR_PAGINA = 100


def paginar(consulta, por_pagina=POR_PAGINA):
    """Devuelve (elementos, pagina, total_paginas) según ?pagina=."""
    try:
        pagina = max(1, int(request.args.get("pagina") or 1))
    except ValueError:
        pagina = 1
    total = consulta.order_by(None).count()
    paginas = max(1, -(-total // por_pagina))
    pagina = min(pagina, paginas)
    return consulta.offset((pagina - 1) * por_pagina).limit(por_pagina).all(), pagina, paginas


def paginar_lista(elementos, por_pagina=POR_PAGINA):
    """Como `paginar`, pero sobre una lista ya calculada (cuando los totales necesitan todos los elementos)."""
    try:
        pagina = max(1, int(request.args.get("pagina") or 1))
    except ValueError:
        pagina = 1
    paginas = max(1, -(-len(elementos) // por_pagina))
    pagina = min(pagina, paginas)
    return elementos[(pagina - 1) * por_pagina: pagina * por_pagina], pagina, paginas
