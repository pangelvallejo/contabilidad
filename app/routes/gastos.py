"""Gastos, IVA descontable y cuentas por pagar."""
import re
from datetime import date
from itertools import groupby

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from .. import archivos, bancos, bandeja, contab, duplicados, exportar, importacion, lectura, planeacion
from sqlalchemy.orm import selectinload

from ..db import Session
from ..dian_xml import digito_verificacion
from ..formato import MESES
from ..models import (CERO, TIPOS_SOPORTE, Asiento, Asunto, Banco, CategoriaGasto, Cuenta, DocumentoPendiente, Gasto,
                      PagoGasto, Tercero)
from . import XLSX, anio_arg, check, descargar, dinero, entero_requerido, explicar, fecha_arg, paginar_lista

bp = Blueprint("gastos", __name__)


def opciones_pago(s):
    """Cuentas desde las que se puede pagar un gasto: bancos, caja y reembolso al socio."""
    ops = [(b.cuenta, b.nombre) for b in s.query(Banco).filter_by(activo=True).order_by(Banco.id)]
    ops += [(contab.CTA_CAJA, "Caja (efectivo)"), (contab.CTA_SOCIOS, "Pagado por el socio (reembolsable)")]
    return ops


def _contexto_form(s, gastos=()):
    """Opciones de los formularios. A las listas filtradas (categorías activas, proveedores, asuntos abiertos, últimas
    facturas) se agregan los valores actuales de los gastos que se muestran: si no, al guardar el navegador enviaría
    otra opción y el gasto perdería en silencio su categoría, proveedor, asunto o factura asociada."""
    ctx = {"categorias": s.query(CategoriaGasto).filter_by(activa=True).order_by(CategoriaGasto.nombre).all(),
           "proveedores": s.query(Tercero).filter_by(es_proveedor=True).order_by(Tercero.nombre).all(),
           "opciones_pago": opciones_pago(s), "tipos": TIPOS_SOPORTE,
           "facturas_proveedor": s.query(Gasto).filter(Gasto.tipo_soporte != "NC", Gasto.proveedor_id.isnot(None))
           .order_by(Gasto.fecha.desc()).limit(300).all(),
           "asuntos": s.query(Asunto).options(selectinload(Asunto.cliente)).filter_by(estado="abierto")
           .order_by(Asunto.nombre).all()}
    for g in gastos:
        for clave, actual in (("categorias", g.categoria), ("proveedores", g.proveedor), ("asuntos", g.asunto),
                              ("facturas_proveedor", g.referencia)):
            if actual is not None and actual not in ctx[clave]:
                ctx[clave].append(actual)
        # La cuenta de pago (p. ej. un banco que se desactivó): sin ella el gasto pasaría al primer banco de la lista
        if g.cuenta_pago and g.cuenta_pago not in {cta for cta, _ in ctx["opciones_pago"]}:
            banco = s.query(Banco).filter_by(cuenta=g.cuenta_pago).first()
            cuenta = s.get(Cuenta, g.cuenta_pago)
            nombre = banco.nombre if banco else (cuenta.nombre if cuenta else g.cuenta_pago)
            ctx["opciones_pago"].append((g.cuenta_pago, nombre))
    return ctx


@bp.route("/gastos")
def lista():
    s = Session()
    anio = anio_arg()
    # anio=todos: sin límite de año (los enlaces de pendientes del tablero cuentan todos los años)
    todos = request.args.get("anio") == "todos"
    q = s.query(Gasto)
    if not todos:
        q = q.filter(Gasto.fecha.between(date(anio, 1, 1), date(anio, 12, 31)))
    categoria_id = request.args.get("categoria", type=int)
    if categoria_id:
        q = q.filter(Gasto.categoria_id == categoria_id)
    if request.args.get("revisar"):
        q = q.filter(Gasto.revisado.is_(False))
    if request.args.get("sin_soporte"):
        q = q.filter(Gasto.soporte_archivo.is_(None), Gasto.xml_archivo.is_(None))
    if request.args.get("por_pagar"):
        q = q.filter(Gasto.forma_pago == "credito")
    gastos = (q.options(selectinload(Gasto.proveedor), selectinload(Gasto.categoria), selectinload(Gasto.pagos),
                        selectinload(Gasto.notas_credito))
              .order_by(Gasto.fecha.desc(), Gasto.id.desc()).all())
    if request.args.get("por_pagar"):
        gastos = [g for g in gastos if g.saldo > 0]
    if request.args.get("xlsx"):
        enc = ["Fecha", "Tipo", "Número", "Proveedor", "NIT", "Categoría", "Cuenta", "Descripción", "Base", "IVA",
               "IVA descontable", "Otros impuestos", "Total", "Saldo por pagar", "CUFE"]
        datos = [[g.fecha, TIPOS_SOPORTE.get(g.tipo_soporte), g.numero or "",
                  g.proveedor.nombre if g.proveedor else "", g.proveedor.nit if g.proveedor else "",
                  g.categoria.nombre, g.categoria.cuenta, g.descripcion or "", g.signo * g.subtotal, g.signo * g.iva,
                  g.signo * g.iva_desc_valor, g.signo * g.otros_impuestos, g.signo * g.total,
                  g.saldo if g.tipo_soporte != "NC" else 0, g.cufe or ""] for g in gastos]
        return descargar(exportar.excel({"Gastos": (enc, datos)}), f"gastos_{'todos' if todos else anio}.xlsx", XLSX)
    totales = {k: sum((g.signo * getattr(g, k) for g in gastos), CERO)
               for k in ("subtotal", "iva", "iva_desc_valor", "total")}
    # Cortes por mes: las sumas de cada mes se calculan sobre toda la lista filtrada, no solo sobre la página
    sumas_mes = {}
    for g in gastos:
        m = sumas_mes.setdefault((g.fecha.year, g.fecha.month), {"n": 0, "subtotal": CERO, "iva": CERO, "total": CERO})
        m["n"] += 1
        for k in ("subtotal", "iva", "total"):
            m[k] += g.signo * getattr(g, k)
    gastos, pagina, paginas = paginar_lista(gastos)
    meses = [(f"{MESES[m - 1].capitalize()} {y}", list(filas), sumas_mes[(y, m)])
             for (y, m), filas in groupby(gastos, key=lambda g: (g.fecha.year, g.fecha.month))]
    return render_template("gastos/lista.html", gastos=gastos, meses=meses, totales=totales, anio=anio, todos=todos,
                           pagina=pagina, paginas=paginas, resumen=_resumen_gastos(s, None if todos else anio),
                           categorias=s.query(CategoriaGasto).order_by(CategoriaGasto.nombre).all(),
                           categoria_id=categoria_id, tipos=TIPOS_SOPORTE)


def _resumen_gastos(s, anio):
    """Cifras de la franja de Gastos para el año (o todos los años), sin los demás filtros de la lista."""
    q = s.query(Gasto).options(selectinload(Gasto.pagos), selectinload(Gasto.notas_credito))
    if anio:
        q = q.filter(Gasto.fecha.between(date(anio, 1, 1), date(anio, 12, 31)))
    gastos = q.all()
    por_pagar = [g for g in gastos if g.forma_pago == "credito" and g.tipo_soporte != "NC" and g.saldo > 0]
    return {"n": len(gastos),
            "subtotal": sum((g.signo * g.subtotal for g in gastos), CERO),
            "iva": sum((g.signo * g.iva for g in gastos), CERO),
            "iva_desc": sum((g.signo * g.iva_desc_valor for g in gastos), CERO),
            "por_pagar": sum((g.saldo for g in por_pagar), CERO), "n_por_pagar": len(por_pagar),
            "sin_soporte": sum(1 for g in gastos if not g.soporte_archivo and not g.xml_archivo),
            "por_revisar": sum(1 for g in gastos if not g.revisado)}


@bp.route("/gastos/importar", methods=["GET", "POST"])
def importar():
    resultados = None
    if request.method == "POST":
        s = Session()
        resultados = []
        forzar = request.form.get("forzar") or None
        for f in request.files.getlist("archivos"):
            if f.filename:
                resultados += importacion.importar_archivo(s, f.filename, f.read(), forzar=forzar)
    return render_template("importar.html", resultados=resultados, destino="gastos",
                           titulo="Importar facturas de proveedores")


def _proveedor_desde_form(s):
    pid = request.form.get("proveedor_id")
    if pid == "nuevo":
        nit = request.form.get("nuevo_nit", "").strip()
        nombre = request.form.get("nuevo_nombre", "").strip()
        if not nit or not nombre:
            raise ValueError("Para crear el proveedor indique NIT/cédula y nombre.")
        tipo, dv = request.form.get("nuevo_tipo_doc", "31"), ""
        t = s.query(Tercero).filter_by(nit=nit).first()
        # Con puntos, guion o dígito de verificación es el mismo NIT. Con letras u otra forma (98-7654321) se deja como está
        if t is None and tipo != "42" and re.fullmatch(r"(nit|c\.?c\.?)?[\s:.]*\d[\d.,'’\s]*([-–—]\s*\d)?", nit, re.I):
            limpio, dv = lectura.separar_documento(nit, tipo == "13")
            if dv and digito_verificacion(limpio) != dv:
                raise ValueError(f"El dígito de verificación no corresponde al NIT {limpio}.")
            nit = limpio or nit
        t = t or importacion.buscar_tercero(s, nit)
        if t is None:
            t = Tercero(nit=nit, nombre=nombre, tipo_doc=tipo, dv=dv if tipo == "31" and dv else None)
            s.add(t)
        t.es_proveedor = True
        s.flush()
        return t.id
    if not pid:
        return None
    t = s.get(Tercero, int(pid))
    if t is None:
        raise ValueError("El proveedor indicado no existe.")
    t.es_proveedor = True  # pudo estar registrado solo como cliente o empleado
    return t.id


def _cuenta_de_pago(s, codigo):
    """Cuenta de caja o bancos (clase 11, de movimiento) con la que se pagó, o el reembolso al socio que pagó de su
    bolsillo (235505); si no, un mensaje claro."""
    with s.no_autoflush:
        cta = s.get(Cuenta, codigo or "")
    if cta is None or not cta.movimiento or not (cta.codigo.startswith("11") or cta.codigo == contab.CTA_SOCIOS):
        raise ValueError("Elija la cuenta con la que se pagó (caja o un banco).")
    return cta.codigo


def _validar_factura_con_nc(g):
    """Una factura con notas crédito no puede dejar la cuenta por pagar (2205) en negativo sin que ningún informe lo
    muestre: ni pasar a contado con NC a crédito, ni quedar con un total menor que lo pagado más sus notas crédito."""
    if g.tipo_soporte == "NC" or not g.notas_credito:
        return
    nc_credito = sum((n.total for n in g.notas_credito if n.forma_pago == "credito"), CERO)
    if g.forma_pago == "contado" and nc_credito:
        raise ValueError("La factura tiene notas crédito que rebajan su cuenta por pagar; elimínelas o ajústelas antes "
                         "de marcarla de contado.")
    if g.total < sum((n.total for n in g.notas_credito), CERO) or (
            g.forma_pago == "credito" and g.total < sum((p.valor for p in g.pagos), CERO) + nc_credito):
        raise ValueError("El total no puede ser menor que lo ya pagado más las notas crédito asociadas; ajuste primero "
                         "los pagos o las notas crédito.")


def _llenar_gasto(s, g):
    antes = (g.tipo_soporte, g.referencia_id, g.iva, g.iva_descontable) if g.id else None
    g.tipo_soporte = request.form.get("tipo_soporte", "FE")
    if g.tipo_soporte not in TIPOS_SOPORTE:
        raise ValueError("Tipo de soporte no válido.")
    g.numero = request.form.get("numero", "").strip() or None
    g.cufe = re.sub(r"\s+", "", request.form.get("cufe", "")).lower() or None
    g.fecha = fecha_arg("fecha", date.today())
    g.vencimiento = fecha_arg("vencimiento")
    g.proveedor_id = _proveedor_desde_form(s)
    g.categoria_id = entero_requerido("categoria_id", "Seleccione la categoría del gasto.")
    if s.get(CategoriaGasto, g.categoria_id) is None:
        raise ValueError("La categoría indicada no existe.")
    g.descripcion = request.form.get("descripcion") or None
    g.subtotal = dinero("subtotal")
    g.iva = dinero("iva")
    g.iva_descontable = check("iva_descontable")
    g.otros_impuestos = dinero("otros_impuestos")
    if g.subtotal < 0 or g.iva < 0 or g.otros_impuestos < 0:
        raise ValueError("Los valores no pueden ser negativos (una nota crédito se registra con su tipo de soporte).")
    g.total = g.subtotal + g.iva + g.otros_impuestos
    g.forma_pago = request.form.get("forma_pago", "contado")
    if g.forma_pago not in ("contado", "credito"):
        raise ValueError("Forma de pago no válida.")
    if g.tipo_soporte == "NC":
        ref = s.get(Gasto, request.form.get("referencia_id", type=int) or 0)
        if ref is not None and ref.tipo_soporte == "NC":
            ref = None
        if ref is not None:
            # A crédito si cabe en lo pendiente (rebaja la cuenta por pagar); si no, reintegro al banco
            g.forma_pago = g.forma_pago_nota_credito(ref, g.forma_pago)
            # Al editar, solo si cambió algo del IVA: una nota crédito de un bimestre declarado se debe poder anotar
            if g.iva and ref.iva and g.iva_descontable != ref.iva_descontable and (
                    antes != ("NC", ref.id, g.iva, g.iva_descontable)):
                g.iva_descontable = ref.iva_descontable  # reversa lo que se descontó en la factura, ni más ni menos
                flash("El IVA de la nota crédito quedó como el de su factura: "
                      + ("descontable." if ref.iva_descontable else "no descontable."), "info")
        g.referencia = ref
    else:
        g.referencia = None  # solo una NC afecta una factura: si dejó de serlo, la factura recupera su saldo
    g.cuenta_pago = _cuenta_de_pago(s, request.form.get("cuenta_pago")) if g.forma_pago == "contado" else None
    g.notas = request.form.get("notas") or None
    g.recurrente = check("recurrente")
    g.asunto_id = request.form.get("asunto_id", type=int) or None
    if g.asunto_id and s.get(Asunto, g.asunto_id) is None:
        raise ValueError("El asunto indicado no existe.")
    g.reembolsable = check("reembolsable") and bool(g.asunto_id)
    if not g.reembolsable:
        g.reembolsado = False
    g.vida_util_meses = request.form.get("vida_util_meses", type=int) or None
    g.revisado = True
    if g.iva and g.iva_descontable and g.tipo_soporte not in ("FE", "DS", "NC"):
        # Art. 771-2 E.T.: sin factura electrónica o documento soporte no hay derecho al descontable.
        g.iva_descontable = False
        flash("El IVA se registró como NO descontable: solo es descontable con factura electrónica o "
              "documento soporte. Cambie el tipo de soporte si tiene la factura.", "advertencia")
    soporte = archivos.guardar_upload("gastos", request.files.get("soporte"))
    if soporte:
        anterior, g.soporte_archivo = g.soporte_archivo, soporte
        if anterior and s.query(DocumentoPendiente).filter_by(archivo=anterior).first() is not None:
            g.agregar_soportes(anterior)  # el recibido en Adjuntar no se pierde


@bp.route("/gastos/nuevo", methods=["GET", "POST"])
def nuevo():
    s = Session()
    parecido = None
    # Soporte recibido en Adjuntar: el formulario abre con el documento al lado y, si Claude lo leyó, con sus datos
    doc = request.args.get("doc", type=int)
    adjunto = _soporte_recibido(s, doc)
    if doc and adjunto is None:
        flash("Ese documento ya se registró o se descartó.", "info")
        return redirect(url_for("adjuntar.inicio"))
    if adjunto is not None and request.form.get("unir_a"):
        g = s.get(Gasto, request.form.get("unir_a", type=int) or 0)
        if g is not None:
            g.agregar_soportes(adjunto.archivo)
            adjunto.estado = "resuelto"
            s.commit()
            flash("El documento quedó como soporte de este gasto. Complete el proveedor y el número si faltan.", "ok")
            return redirect(url_for("gastos.detalle", id=g.id))
        flash("Ese gasto ya no existe.", "error")
    elif request.method == "POST":
        try:
            g = Gasto(origen="manual")
            _llenar_gasto(s, g)
            if adjunto is not None:
                if g.soporte_archivo:  # eligió otro archivo: el recibido no se pierde
                    g.agregar_soportes(adjunto.archivo)
                else:
                    g.soporte_archivo = adjunto.archivo
                adjunto.estado = "resuelto"  # en la misma transacción del gasto
            contab.verificar_periodo(s, g.fecha)  # también para gastos en cero, que no generan asiento
            igual = None if check("otro_gasto") else duplicados.gasto_parecido(s, g)
            if igual is None and adjunto is not None and not check("otro_gasto"):
                igual = duplicados.gasto_repetido(s, g.proveedor_id, g.numero, g.fecha, g.total, g.tipo_soporte)
            if igual is not None:
                parecido = igual.id
                raise ValueError("puede que este gasto ya esté registrado. Si es otro, marque «Es otro gasto» y "
                                 "guarde de nuevo (si había elegido un soporte, vuelva a elegirlo).")
            s.add(g)
            s.flush()
            s.refresh(g)
            contab.contabilizar_gasto(s, g)
            s.commit()
            flash("Gasto registrado.", "ok")
            if doc:
                return redirect(url_for("adjuntar.inicio") + "#bandeja")
            if request.form.get("otro"):
                return redirect(url_for("gastos.nuevo"))
            return redirect(url_for("gastos.lista"))
        except Exception as e:  # noqa: BLE001
            s.rollback()
            flash(f"No se pudo registrar: {explicar(e)}", "error")
            adjunto = _soporte_recibido(s, doc)
    form, avisos = request.form, []
    datos = lectura.lectura_de(adjunto)
    if datos:
        leido, avisos = lectura.formulario(s, datos, _texto_de(s, adjunto))
        if request.method == "GET":  # si algo falló al guardar, manda lo que escribió el usuario
            form, igual = leido, lectura.repetido(s, datos, leido)
            parecido = igual.id if igual is not None else None
    copiar = request.args.get("copiar", type=int)
    if request.method == "GET" and copiar:
        base = s.get(Gasto, copiar)
        if base is not None:
            # Duplicar: mismos datos, fecha de hoy, sin número ni CUFE (son del documento original).
            from ..formato import entrada
            form = {"tipo_soporte": base.tipo_soporte, "proveedor_id": str(base.proveedor_id or ""),
                    "categoria_id": str(base.categoria_id), "descripcion": base.descripcion or "",
                    "subtotal": entrada(base.subtotal), "iva": entrada(base.iva), "otros_impuestos": entrada(base.otros_impuestos),
                    "iva_descontable": "on" if base.iva_descontable else "", "forma_pago": base.forma_pago,
                    "cuenta_pago": base.cuenta_pago or "", "recurrente": "on" if base.recurrente else "",
                    "fecha": date.today().isoformat(), "notas": ""}
    ctx = _contexto_form(s)
    elegido = s.get(Tercero, int(form.get("proveedor_id"))) if (form.get("proveedor_id") or "").isdecimal() else None
    if elegido is not None and elegido not in ctx["proveedores"]:
        ctx["proveedores"].append(elegido)  # registrado solo como cliente o empleado: sin esto se guardaría sin proveedor
    return render_template("gastos/form.html", g=None, form=form, parecido=s.get(Gasto, parecido) if parecido else None,
                           adjunto=adjunto, leido=bool(datos), avisos=avisos, **ctx)


def _soporte_recibido(s, doc):
    p = s.get(DocumentoPendiente, doc) if doc else None
    return p if p is not None and p.tipo == "otro" and p.archivo and p.estado == "pendiente" else None


def _texto_de(s, p):
    """Texto del PDF de la bandeja; vacío si es una imagen o no se puede leer."""
    from ..db import soltar_bloqueo
    from ..recibos_dian import texto_pdf
    if not p.archivo.lower().endswith(".pdf"):
        return ""
    soltar_bloqueo(s)
    try:
        return " ".join(texto_pdf(bandeja.leer(p)))
    except (ValueError, OSError):
        return ""


@bp.route("/gastos/revisar", methods=["GET", "POST"])
def revisar():
    """Corrige en una sola pantalla la categoría, el IVA descontable y la forma de pago de los gastos importados."""
    s = Session()
    if request.method == "POST":
        ids = request.form.getlist("id")
        n = 0
        for gid in ids:
            g = s.get(Gasto, int(gid)) if str(gid).isdecimal() else None
            if g is None or not request.form.get(f"ok_{gid}"):
                continue
            try:
                categoria = s.get(CategoriaGasto, int(request.form[f"categoria_{gid}"]))
                if categoria is None:
                    raise ValueError("Categoría no válida.")
                if g.categoria.cuenta.startswith("15") and not categoria.cuenta.startswith("15"):
                    planeacion.borrar_depreciaciones(s, g.id)
                g.categoria_id = categoria.id
                g.iva_descontable = request.form.get(f"iva_{gid}") == "on" and g.tipo_soporte in ("FE", "DS", "NC")
                forma = request.form.get(f"forma_{gid}", g.forma_pago)
                if forma not in ("contado", "credito"):
                    raise ValueError("forma de pago no válida")
                if forma == "contado" and g.pagos:
                    raise ValueError("tiene pagos registrados; elimínelos antes de marcarlo de contado")
                conciliado_antes = (g.forma_pago, g.cuenta_pago)
                if g.tipo_soporte == "NC" and g.referencia is not None:
                    forma = g.forma_pago_nota_credito(g.referencia, forma)  # la misma regla que el formulario
                g.forma_pago = forma
                _validar_factura_con_nc(g)
                g.cuenta_pago = _cuenta_de_pago(s, request.form.get(f"cuenta_{gid}")) if g.forma_pago == "contado" else None
                bancos.exigir_sin_conciliar(s, "gasto", g.id, conciliado_antes, (g.forma_pago, g.cuenta_pago),
                                            fecha_antes=g.fecha)
                g.recurrente = request.form.get(f"rec_{gid}") == "on"
                g.revisado = True
                s.flush()
                s.refresh(g)
                contab.contabilizar_gasto(s, g)
                n += 1
            except Exception as e:  # noqa: BLE001
                s.rollback()
                flash(f"No se pudo guardar el gasto {g.numero or gid}: {explicar(e)}", "error")
                return redirect(url_for("gastos.revisar"))
        s.commit()
        flash(f"{n} gasto(s) revisado(s).", "ok")
        return redirect(url_for("gastos.revisar") if s.query(Gasto).filter_by(revisado=False).count()
                        else url_for("gastos.lista"))
    pendientes = s.query(Gasto).filter_by(revisado=False).order_by(Gasto.fecha.desc()).limit(200).all()
    return render_template("gastos/revisar.html", gastos=pendientes, **_contexto_form(s, pendientes))


@bp.route("/gastos/duplicados", methods=["GET", "POST"])
def repetidos():
    """Pares que pueden ser el mismo gasto (uno con factura electrónica y otro sin ella). No une nada solo."""
    s = Session()
    if request.method == "POST":
        try:
            con, sin = (s.get(Gasto, request.form.get(k, type=int) or 0) for k in ("con", "sin"))
            if con is None or sin is None:
                raise ValueError("Uno de los dos gastos ya no existe.")
            if request.form.get("accion") == "distintos":
                duplicados.marcar_distintos(s, con, sin)
                flash("Quedan como gastos distintos; ese par no se vuelve a proponer.", "ok")
            else:
                duplicados.unir_gastos(s, con, sin, permitir=check("mover_bloqueo"))
                flash(f"Quedó un solo gasto: el de la factura {con.numero or ''}.", "ok")
            s.commit()
        except Exception as e:  # noqa: BLE001
            s.rollback()
            flash(f"No se pudo: {explicar(e)}", "error")
        return redirect(url_for("gastos.repetidos"))
    return render_template("gastos/duplicados.html", pares=duplicados.pares_repetidos(s),
                           tope=contab.periodo_bloqueado_hasta(s), cuentas=dict(opciones_pago(s)))


@bp.route("/gastos/<int:id>", methods=["GET", "POST"])
def detalle(id):
    s = Session()
    g = s.get(Gasto, id) or abort(404)
    if request.method == "POST":
        accion = request.form.get("accion")
        try:
            if accion == "eliminar":
                if g.notas_credito:
                    raise ValueError("Tiene notas crédito asociadas; elimínelas primero.")
                planeacion.borrar_depreciaciones(s, g.id)
                bancos.liberar(s, "gasto", g.id)
                for p in g.pagos:
                    bancos.liberar(s, "pagogasto", p.id)
                contab.borrar_asientos(s, f"gasto:{g.id}")
                for p in g.pagos:
                    contab.borrar_asientos(s, f"pagogasto:{p.id}")
                rutas = [g.soporte_archivo, *g.soportes_extra]
                s.delete(g)
                s.flush()
                devueltos = bandeja.devolver(s, rutas)
                s.commit()
                flash("Gasto eliminado." + (" Su documento volvió a Adjuntar, por resolver." if devueltos else ""), "ok")
                return redirect(url_for("gastos.lista"))
            if accion == "separar":
                duplicados.separar_factura(s, g)
                s.commit()
                flash("El gasto volvió a sus datos anteriores y la factura quedó en Adjuntar, por resolver.", "ok")
                return redirect(url_for("gastos.detalle", id=id))
            if accion == "pago":
                valor = dinero("pago_valor")
                if valor <= 0 or valor > g.saldo:
                    raise ValueError("El valor del pago debe ser mayor que cero y no superar el saldo.")
                p = PagoGasto(fecha=fecha_arg("pago_fecha", date.today()),
                              cuenta_pago=_cuenta_de_pago(s, request.form.get("pago_cuenta")), valor=valor)
                s.add(p)
                g.pagos.append(p)
                s.flush()
                contab.contabilizar_pago_gasto(s, p)
                s.commit()
                flash("Pago registrado.", "ok")
                return redirect(url_for("gastos.detalle", id=id))
            if accion == "borrar_pago":
                p = s.query(PagoGasto).filter_by(id=request.form.get("pago_id", type=int) or 0, gasto_id=g.id).first()
                if p is None:
                    raise ValueError("El pago ya no existe.")
                bancos.liberar(s, "pagogasto", p.id)
                contab.borrar_asientos(s, f"pagogasto:{p.id}")
                s.delete(p)
                s.commit()
                return redirect(url_for("gastos.detalle", id=id))
            categoria_anterior, fecha_anterior = g.categoria.cuenta, g.fecha
            # Datos con efecto tributario (exógena, IVA) aunque no cambien el asiento: respetan el periodo bloqueado
            antes = (g.subtotal, g.iva, g.otros_impuestos, g.iva_descontable, g.categoria_id, g.tipo_soporte, g.fecha)
            if g.tipo_soporte != "NC" and request.form.get("tipo_soporte") == "NC" and (g.pagos or g.notas_credito):
                # Sus pagos y notas crédito quedarían colgados de una NC y su efecto en 2205 no saldría en ningún informe
                raise ValueError("La factura tiene pagos o notas crédito asociadas; elimínelos antes de cambiarla a "
                                 "nota crédito.")
            conciliado_antes = (g.total, g.forma_pago, g.cuenta_pago, g.fecha, g.tipo_soporte == "NC")
            _llenar_gasto(s, g)
            bancos.exigir_sin_conciliar(s, "gasto", g.id, conciliado_antes,
                                        (g.total, g.forma_pago, g.cuenta_pago, g.fecha, g.tipo_soporte == "NC"),
                                        fecha_antes=fecha_anterior)
            if (g.subtotal, g.iva, g.otros_impuestos, g.iva_descontable, g.categoria_id, g.tipo_soporte, g.fecha) != antes:
                contab.verificar_periodo(s, fecha_anterior)
                if g.fecha != fecha_anterior:
                    contab.verificar_periodo(s, g.fecha)
            if categoria_anterior.startswith("15") and not s.get(CategoriaGasto, g.categoria_id).cuenta.startswith("15"):
                planeacion.borrar_depreciaciones(s, g.id)  # dejó de ser activo
            elif categoria_anterior.startswith("15") and g.fecha != fecha_anterior:
                planeacion.borrar_depreciaciones(s, g.id)  # las cuotas se recalculan desde la nueva fecha de compra
            if g.forma_pago == "contado" and g.pagos:
                raise ValueError("El gasto tiene pagos registrados; elimínelos antes de marcarlo de contado.")
            if g.forma_pago == "credito" and g.pagos and g.total < sum((p.valor for p in g.pagos), CERO):
                raise ValueError("El total no puede ser menor que lo ya pagado; ajuste primero los pagos.")
            _validar_factura_con_nc(g)
            s.flush()
            s.refresh(g)
            contab.contabilizar_gasto(s, g)
            s.commit()
            flash("Cambios guardados.", "ok")
            return redirect(url_for("gastos.detalle", id=id))
        except Exception as e:  # noqa: BLE001
            s.rollback()
            flash(f"No se pudo guardar: {explicar(e)}", "error")
            g = s.get(Gasto, id)
    asientos = s.query(Asiento).filter(Asiento.origen.in_(
        [f"gasto:{g.id}"] + [f"pagogasto:{p.id}" for p in g.pagos])).order_by(Asiento.fecha).all()
    ctx = _contexto_form(s, [g])
    return render_template("gastos/form.html", g=g, form={}, asientos=asientos, cuentas=dict(ctx["opciones_pago"]),
                           recibida=duplicados.comparacion_de(s, g), **ctx)
