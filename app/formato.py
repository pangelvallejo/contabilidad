"""Formatos de presentación en español de Colombia."""
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from markupsafe import Markup

MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre"]


def pesos(valor, decimales=False, signo=True):
    if valor is None or valor == "":
        return ""
    valor = Decimal(str(valor))
    if not decimales and valor == valor.to_integral_value():
        texto = f"{abs(valor):,.0f}"
    else:
        texto = f"{abs(valor):,.2f}"
    texto = texto.replace(",", "X").replace(".", ",").replace("X", ".")
    prefijo = "$ " if signo else ""
    # Signo menos tipográfico (U+2212): del mismo ancho que las cifras, no se confunde con un guion
    return f"\u2212{prefijo}{texto}" if valor < 0 else f"{prefijo}{texto}"


def numero(valor):
    return pesos(valor, signo=False)


def fecha(valor):
    if not valor:
        return ""
    if isinstance(valor, str):
        valor = date.fromisoformat(valor)
    return valor.strftime("%d/%m/%Y")


def fecha_larga(valor):
    return f"{valor.day} de {MESES[valor.month - 1]} de {valor.year}" if valor else ""


def entrada(valor):
    """Valor para un campo de formulario, con separador de miles: 1274400.00 -> 1.274.400; 1234.5 -> 1.234,50.
    leer_pesos() interpreta ambos formatos al guardar."""
    if isinstance(valor, Decimal):
        texto = pesos(valor, decimales=valor != valor.to_integral_value(), signo=False)
        return texto.replace("\u2212", "-")  # en un campo se escribe con el guion del teclado
    return "" if valor is None else valor


# Lectura de cifras escritas a mano. La misma regla está en base.html (leerPesos): si cambia una, cambia la otra.
_ENTERO = re.compile(r"[0-9]+")
_MILES_PUNTO = re.compile(r"[1-9][0-9]{0,2}(\.[0-9]{3})+(,[0-9]+)?")       # 4.711.000 · 1.234,50
_MILES_COMA = re.compile(r"[1-9][0-9]{0,2}(,[0-9]{3})+\.[0-9]+|[1-9][0-9]{0,2}(,[0-9]{3}){2,}")  # 6,000.00 · 4,711,000
_AMBIGUO = re.compile(r"[1-9][0-9]{0,2},[0-9]{3}")                         # 1,500: ¿mil quinientos o uno y medio?
_CIENTIFICO = re.compile(r"[0-9]+(\.[0-9]+)?[eE]\+?[0-9]{1,3}")            # 1.5E+9, como lo copia Excel
_DECIMAL_COMA = re.compile(r"[0-9]*,[0-9]+")                               # 1234,5
_DECIMAL_PUNTO = re.compile(r"[0-9]*\.([0-9]{1,2}|[0-9]{4,})")             # 1234.5


def leer_pesos(texto) -> Decimal:
    """Valor en pesos de un campo de formulario. Vacío es cero.

    El formato es el colombiano (1.234.567,89), y también se entienden sin duda '4711000', '1234.5' y las cifras con
    comas de miles que se pegan de Excel o de un extracto en inglés ('4,711,000', '1,500,000.00'). Una sola coma
    seguida de tres cifras ('1,500') se puede leer de dos maneras: se rechaza en vez de adivinar."""
    if texto is None or isinstance(texto, (int, Decimal)):
        return Decimal(texto or 0)
    original = str(texto).strip()
    t = re.sub(r"[$\s]", "", original).replace("\u2212", "-")
    if not t:
        return Decimal("0")
    negativo, t = t.startswith("-"), t.removeprefix("-")
    if _AMBIGUO.fullmatch(t):
        entero, dec = t.split(",")
        raise ValueError(f"El valor '{original}' se puede leer de dos maneras: escriba {entero}.{dec} si son miles de "
                         f"pesos, o {entero},{dec.rstrip('0') or '0'} si son decimales.")
    if _MILES_PUNTO.fullmatch(t) or _DECIMAL_COMA.fullmatch(t):
        t = t.replace(".", "").replace(",", ".")
    elif _MILES_COMA.fullmatch(t):
        t = t.replace(",", "")
    elif not (_ENTERO.fullmatch(t) or _DECIMAL_PUNTO.fullmatch(t) or _CIENTIFICO.fullmatch(t)):
        raise ValueError(f"El valor '{original}' no es un número válido (use 1.234.567,89).")
    return -Decimal(t) if negativo else Decimal(t)


def leer_porcentaje(texto) -> Decimal:
    """Porcentaje o tarifa: nunca lleva separador de miles, así que el punto y la coma son siempre el decimal
    ('33.333' y '33,333 %' son 33,333)."""
    t = re.sub(r"[%\s]", "", str(texto or "")).replace(",", ".")
    if not re.fullmatch(r"-?([0-9]+(\.[0-9]*)?|\.[0-9]+)", t):
        raise ValueError(f"'{texto}' no es un porcentaje válido (por ejemplo 19 o 33,33).")
    return Decimal(t)


def monto(valor, signo=True, salida=False, cero=None):
    """Cifra de una celda de detalle: el cero sale como '—' atenuado y el negativo entre paréntesis.
    En totales, liquidaciones, talón y KPI se usa |pesos, porque allí un cero es un resultado.
    En la fila de total de una tabla cuyo detalle usa |monto: |monto(cero='$ 0'), con el mismo negativo del detalle.
    salida=True: paréntesis sin rojo, para egresos (flujo de efectivo)."""
    if valor is None or valor == "":
        return ""
    v = Decimal(str(valor))
    if v == 0:
        return Markup('<span class="cero">—</span>') if cero is None else cero
    if v < 0:
        clase = "salida" if salida else "neg"
        return Markup('<span class="%s">(%s)</span>') % (clase, pesos(abs(v), signo=signo))
    return pesos(v, signo=signo)


def mil(valor):
    """Redondeo al múltiplo de 1.000 más cercano (art. 577 E.T.), solo para presentar los formularios DIAN."""
    if valor is None or valor == "":
        return valor
    return (Decimal(str(valor)) / 1000).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * 1000


def plural(n, singular, plural_=None):
    """'1 factura' / '5 facturas'. Si no se da el plural, se agrega 's'."""
    return f"{numero(n)} {singular if n == 1 else (plural_ or singular + 's')}"


def url_con(args, **cambios):
    """Query string con los parámetros actuales y los cambios indicados (None quita el parámetro)."""
    from urllib.parse import urlencode
    pares = [(k, v) for k in args for v in args.getlist(k) if k not in cambios]
    pares += [(k, v) for k, v in cambios.items() if v is not None and v != ""]
    return "?" + urlencode(pares)


# ------------------------------------------------------------------ historial de cambios en lenguaje del libro
# Nombres de los campos (modelo y configuración) como los lee el usuario en las pantallas.
CAMPOS_LEGIBLES = {
    "activa": "Activa", "activo": "Activo", "anio": "Año", "anulada": "Anulada", "aplica_reteiva": "Aplica reteIVA",
    "aportes_pension": "Aportes a pensión", "asunto_id": "Asunto", "banco_id": "Banco", "base": "Base",
    "base_gravada": "Base gravada", "bimestre": "Bimestre", "categoria_id": "Categoría",
    "cert_recibido": "Certificado recibido", "ciudad": "Ciudad", "cliente_id": "Cliente", "cod_municipio": "Municipio",
    "codigo": "Código", "concepto": "Concepto", "concepto_exogena": "Concepto 1001", "condiciones": "Condiciones",
    "credito": "Crédito", "cuenta": "Cuenta", "cuenta_pago": "Cuenta de pago", "cumplido": "Cumplido", "cufe": "CUFE",
    "debito": "Débito", "declarada_2593": "Declarada en el 2593", "descripcion": "Descripción",
    "descuentos": "Descuentos", "direccion": "Dirección", "dv": "DV", "email": "Correo", "es_cliente": "Es cliente",
    "es_proveedor": "Es proveedor", "estado": "Estado", "fecha": "Fecha", "fecha_inicio": "Fecha de inicio", "fecha_emision": "Fecha de emisión",
    "forma_pago": "Forma de pago", "formulario": "Formulario", "gestor_id": "Socio gestor",
    "honorarios_pactados": "Honorarios pactados", "ingresos_contrato": "Ingresos del contrato",
    "costos_contrato": "Costos del contrato", "gastos_contrato": "Gastos del contrato",
    "firma_representante": "Representante legal del gestor", "firma_representante_doc": "Documento del representante",
    "firma_contador": "Contador o revisor fiscal del gestor", "firma_contador_tp": "Tarjeta profesional",
    "ingresos_declarados": "Ingresos declarados", "iva": "IVA", "iva_descontable": "IVA descontable",
    "iva_descontable_def": "IVA descontable", "iva_pct": "Tarifa de IVA", "medio_electronico": "Medio electrónico",
    "nit": "NIT", "nombre": "Nombre", "notas": "Notas", "numero": "Número",
    "numero_formulario": "Número de formulario", "obligacion": "Obligación", "otros_impuestos": "Otros impuestos",
    "pais": "País", "palabras_clave": "Palabras clave", "periodo": "Periodo", "periodo_desde": "Periodo desde",
    "periodo_hasta": "Periodo hasta", "plazo_dias": "Plazo (días)", "porcentaje": "Porcentaje",
    "proveedor_id": "Proveedor", "recaudo_id": "Recaudo", "recibo_490": "Recibo 490", "recurrente": "Recurrente",
    "reembolsable": "Reembolsable", "reembolsado": "Reembolsado", "referencia": "Referencia",
    "retainer_mensual": "Retainer mensual", "reteiva_aplica": "Aplica reteIVA", "reteiva_fecha": "Fecha del reteIVA",
    "reteiva_reversada": "ReteIVA reversada", "reteiva_reversada_fecha": "Fecha de reversión del reteIVA",
    "reteiva_valor": "ReteIVA", "revisado": "Revisado", "subtotal": "Subtotal", "telefono": "Teléfono",
    "tercero_id": "Tercero", "tipo": "Tipo", "tipo_doc": "Tipo de documento", "tipo_soporte": "Tipo de soporte",
    "titulo": "Título", "total": "Total", "validez_dias": "Validez (días)", "valor": "Valor", "valor_iva": "IVA",
    "valor_simple": "Valor del SIMPLE", "vencimiento": "Vencimiento", "vida_util_meses": "Vida útil (meses)",
    # claves de la configuración
    "eeff_representante": "Representante legal que firma los estados financieros",
    "eeff_representante_doc": "Documento del representante legal",
    "eeff_contador": "Contador que firma los estados financieros", "eeff_contador_tp": "Tarjeta profesional del contador",
    "eeff_certificar": "Certificación de los estados financieros (art. 37 de la Ley 222 de 1995)",
    "empresa_nombre": "Razón social", "empresa_nit": "NIT de la firma", "empresa_dv": "DV de la firma",
    "empresa_direccion": "Dirección de la firma", "empresa_ciudad": "Ciudad de la firma",
    "empresa_cod_municipio": "Código municipio DANE", "empresa_email": "Correo de la firma",
    "empresa_telefono": "Teléfono de la firma", "empresa_ciiu": "CIIU", "simple_base": "Base de ingresos del SIMPLE",
    "carpeta_respaldo": "Carpeta de respaldo", "respaldos_a_conservar": "Respaldos a conservar",
    "periodo_bloqueado_hasta": "Contabilidad bloqueada hasta", "carpeta_vigilada": "Carpeta vigilada",
    "correo_servidor": "Servidor de correo", "correo_usuario": "Correo de facturas",
    "correo_clave": "Contraseña del correo", "correo_carpeta": "Carpeta del correo",
    "correo_dias": "Días de correo a revisar", "correo_filtro": "Filtro de asuntos",
    "correo_smtp": "Servidor de salida",
    "correo_copia": "Copia de lo enviado", "resumen_mensual": "Resumen mensual", "resumen_correo": "Correo del resumen",
    "iva_arrastre_saldo_favor": "Saldo a favor de IVA", "acceso_red": "Acceso desde la red",
    "clave_acceso": "Contraseña de acceso", "actualizaciones_repo": "Repositorio de actualizaciones",
    "github_token": "Token de GitHub", "ica_por_mil": "ICA por mil", "socio_tercero_id": "Socio que paga gastos",
    "claude_tope": "Tope mensual de lecturas con Claude (US$)", "correo_pdf": "Conservar los PDF del correo sin XML",
    "dia_civico_dian": "Día cívico de abril no hábil para la DIAN", "norma": "Norma",
    # nómina
    "ajustada": "Ajustada a mano", "salario_integral": "Salario integral", "fecha_de_pago": "Fecha de pago",
    "planilla_de_la_pila": "Planilla de la PILA", "dias": "Días", "pension": "Pensión",
    "con_auxilio": "Con subsidio de transporte", "sin_auxilio": "Sin subsidio este mes",
    "dias_sin_auxilio": "Días sin subsidio", "dias_vacaciones": "Días de vacaciones", "fecha_retiro": "Fecha de retiro",
    "participa_actividad": "Participa directamente en la actividad", "retencion": "Retención trasladada por el gestor",
}
# Campos cuyo valor es dinero: en el detalle se les antepone '$'. Los demás (NIT, cuenta, número) quedan tal cual.
CAMPOS_PESOS = {"aportes_pension", "base", "base_gravada", "credito", "debito", "descuentos", "honorarios_pactados",
                "ingresos_contrato", "costos_contrato", "gastos_contrato", "ingresos_declarados", "iva", "iva_descontable", "otros_impuestos",
                "retainer_mensual", "retencion", "reteiva_valor", "subtotal", "total", "valor", "valor_iva", "valor_simple"}


def _fechas_legibles(texto):
    import re
    return re.sub(r"\b(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}:\d{2})[\d:.]*)?\b",
                  lambda m: f"{m[3]}/{m[2]}/{m[1]}" + (f" {m[4]}" if m[4] else ""), texto)


def _valor_legible(valor, campo, con_pesos=True):
    import re
    v = valor.strip()
    if v in ("True", "False"):
        return "Sí" if v == "True" else "No"
    v = _fechas_legibles(v)
    if con_pesos and campo in CAMPOS_PESOS and re.fullmatch(r"[\u2212-]?\d{1,3}(\.\d{3})*(,\d+)?", v):
        # bitacora._texto ya escribió el Decimal con numero(): '4.711.000' o '−1.234,50'
        negativo = v[0] in "\u2212-"
        return ("\u2212" if negativo else "") + "$ " + v.lstrip("\u2212-")
    return v


# Posición del valor en la descripción que escribe bitacora.VIGILADOS para cada entidad (-1 = último token).
# Solo esa cifra se lee como pesos: números de factura, referencias bancarias o códigos PUC quedan como están.
POSICION_VALOR = {"Recaudo": -1, "Cruce de anticipo": -1, "Gasto": -1, "Pago a proveedor": -1,
                  "Ingreso sin factura": -1, "Certificación de cuentas en participación": -1,
                  "Pago de cuentas en participación": -1, "Movimiento bancario": 1}


def legible(texto, entidad=None):
    """Texto del historial de cambios en lenguaje del libro: fechas ISO -> dd/mm/aaaa, True/False -> Sí/No,
    nombres de campo según CAMPOS_LEGIBLES y cifras en pesos.
    - Detalle 'campo: antes → después; …': cada valor se lee según su campo (solo los de dinero llevan '$'; en la
      configuración el campo es siempre 'valor' y no es dinero: entidad='Configuración').
    - Descripción del registro ('FE-0037 2026-12-20 1428000'): solo la cifra en la posición que define
      POSICION_VALOR para la entidad sale en pesos; cualquier otro número se deja tal cual."""
    import re
    if texto is None or texto == "":
        return ""
    texto = str(texto)
    if texto in CAMPOS_LEGIBLES and entidad in (None, "Configuración"):  # cambio de configuración: la clave
        return CAMPOS_LEGIBLES[texto]
    if entidad == "Configuración" and (m := re.fullmatch(r"(uvt|smmlv|auxilio_transporte)_(\d{4})", texto)):
        return {"uvt": "UVT", "smmlv": "Salario mínimo", "auxilio_transporte": "Subsidio de transporte"}[m[1]] + f" de {m[2]}"
    if entidad == "Configuración" and (m := re.fullmatch(r"costos_participacion_(\d{4})_\d+", texto)):
        return f"Costos de cuentas en participación de {m[1]}"
    if entidad == "Configuración" and (m := re.fullmatch(r"participacion_sin_ingresos_\d+_(\d{4})_([1-6])", texto)):
        from .calendario import MESES_BIMESTRE
        return f"Sin ingresos de cuentas en participación en {MESES_BIMESTRE[int(m[2]) - 1]} de {m[1]}"
    if re.match(r"^[a-z_0-9]+: ", texto) and " \u2192 " in texto:
        con_pesos = entidad != "Configuración"
        partes = []
        for parte in texto.split("; "):
            campo, sep, resto = parte.partition(": ")
            antes, flecha, despues = resto.partition(" \u2192 ")
            if not sep or not flecha:
                partes.append(_fechas_legibles(parte))
                continue
            # En la configuración el nombre ya está en la descripción: solo se muestra 'antes → después'
            rotulo = "" if not con_pesos and campo == "valor" else \
                f"{CAMPOS_LEGIBLES.get(campo, campo.replace('_', ' ').capitalize())}: "
            partes.append(f"{rotulo}{_valor_legible(antes, campo, con_pesos)} \u2192 "
                          f"{_valor_legible(despues, campo, con_pesos)}")
        return "; ".join(partes)
    pos = POSICION_VALOR.get(entidad)
    if pos is not None:
        tokens = texto.split(" ")
        if len(tokens) > (pos if pos >= 0 else -pos - 1) and re.fullmatch(r"-?\d+(\.\d+)?", tokens[pos]):
            tokens[pos] = pesos(Decimal(tokens[pos]))
            texto = " ".join(tokens)
    texto = _fechas_legibles(texto)
    return re.sub(r"\b(True|False)\b", lambda m: "Sí" if m[1] == "True" else "No", texto)
