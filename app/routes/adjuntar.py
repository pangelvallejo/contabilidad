"""Adjuntar: un solo lugar para los documentos, con la bandeja de los que falta resolver."""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from .. import bancos, bandeja, contab, correo, duplicados, lectura
from ..clasificador import NOMBRES
from ..db import Session
from ..models import Banco, DocumentoPendiente, Gasto
from . import avisar_correo, avisar_por_resolver, check, destino_seguro, entero_requerido, explicar
from .gastos import opciones_pago

bp = Blueprint("adjuntar", __name__)

ESTADOS = {"registrado": ("Nota", "Ya estaba"), "acuse": ("Nota", "No se registra"), "descartado": ("Nota", "Descartado"),
           "rechazado": ("crit", "No se guardó")}
MOTIVOS = {"posible_duplicado": ("adv", "¿Es el mismo gasto?"), "bloqueado": ("adv", "Periodo bloqueado"),
           "ajeno": ("crit", "De otra empresa"), "error": ("crit", "No se pudo registrar"),
           "eliminado": ("adv", "¿Registrarla de nuevo?"), "por_confirmar": ("ok", "Listo para revisar"), "elegir_banco": ("ok", "Falta el banco"),
           "por_leer": ("Nota", "Por leer"), "leido": ("ok", "Leído, falta confirmar")}
ORIGENES = {"manual": "adjuntado", "correo": "llegó por correo", "carpeta": "de la carpeta vigilada"}


@bp.route("/adjuntar", methods=["GET", "POST"])
def inicio():
    resultados = None
    if request.method == "POST":
        resultados = []
        for f in request.files.getlist("archivos"):
            if not f.filename:
                continue
            contenido = f.read()
            s = Session()
            try:
                recibidos = bandeja.recibir(s, f.filename, contenido)
                for r in recibidos:  # de un ZIP, también cuál fue el archivo que se adjuntó
                    if f.filename.lower().endswith(".zip") and r.archivo != f.filename:
                        r.archivo = f"{f.filename}: {r.archivo}"
                resultados += recibidos
            except Exception as e:  # noqa: BLE001 — un archivo con problemas no impide recibir los demás
                s.rollback()
                from ..importacion import Resultado
                resultados.append(Resultado(f.filename, False, f"No se guardó: {explicar(e)}", motivo="rechazado",
                                            tipo="otro"))
    s = Session()
    q = s.query(DocumentoPendiente).order_by(DocumentoPendiente.creado.desc(), DocumentoPendiente.id.desc())
    pendientes = q.filter_by(estado="pendiente").all()
    descartados = q.filter_by(estado="descartado").limit(50).all()
    comparaciones = {p.id: bandeja.comparacion(s, p) for p in pendientes if p.motivo == "posible_duplicado"}
    return render_template("adjuntar.html", resultados=resultados, pendientes=pendientes, descartados=descartados,
                           comparaciones=comparaciones, nombres=NOMBRES, estados=ESTADOS, motivos=MOTIVOS, origenes=ORIGENES,
                           listos={t: [p.id for p in pendientes if p.tipo == t and p.motivo == "por_confirmar"]
                                   for t in ("pila", "2593")},
                           lectura_activa=lectura.activa(), leyendo=request.method == "GET" and lectura.leyendo_cola()
                           and any(p.motivo == "por_leer" for p in pendientes),
                           legibles={p.id for p in pendientes if p.archivo and lectura.se_puede_leer(p.nombre)},
                           cuentas=dict(opciones_pago(s)), tope=contab.periodo_bloqueado_hasta(s),
                           bancos=s.query(Banco).filter_by(activo=True).order_by(Banco.id).all())


@bp.route("/adjuntar/correo", methods=["POST"])
def buscar_en_correo():
    """El botón del tablero y de Adjuntar: lo mismo que la revisión automática, en el momento."""
    s = Session()
    if not correo.configuracion(s)["activo"]:
        return redirect(url_for("ajustes.inicio", falta="correo") + "#correo")
    avisar_correo(s, correo.revisar(s))
    return redirect(destino_seguro(request.form.get("volver"), url_for("adjuntar.inicio")))


@bp.route("/adjuntar/<int:id>", methods=["POST"])
def accion(id):
    s = Session()
    p = s.get(DocumentoPendiente, id) or abort(404)
    volver = destino_seguro(request.form.get("volver"), url_for("adjuntar.inicio"))
    hacer = request.form.get("accion")
    try:
        if p.estado == "resuelto" or (p.estado == "descartado" and hacer != "reabrir"):
            flash("Ese documento ya se había resuelto o descartado.", "info")
        elif hacer == "descartar":
            p.estado = "descartado"
            s.commit()
            flash(f"«{p.nombre}» salió de la bandeja sin registrarse. El archivo se conserva y puede reabrirlo abajo, en "
                  "Descartados.", "ok")
        elif hacer == "reabrir":
            p.estado = "pendiente"
            s.commit()
            flash(f"«{p.nombre}» volvió a la bandeja.", "ok")
        elif p.motivo == "ajeno":
            raise ValueError("El documento es de otra empresa; solo se puede descartar.")
        elif hacer == "leer" and p.tipo == "otro":
            datos = lectura.leer_pendiente(s, p)
            if lectura.TIPOS[datos["tipo"]]:
                return redirect(url_for("gastos.nuevo", doc=id))
            flash(p.mensaje, "info")
        elif hacer == "extracto" and p.tipo == "extracto":
            return _extracto(s, p)
        elif hacer == "completar" and p.tipo == "xml":
            g = s.get(Gasto, request.form.get("gasto_id", type=int) or 0)
            if g is None:
                raise ValueError("Elija el gasto que corresponde a la factura.")
            leido = bandeja.documento_xml(p)
            if leido is None:
                raise ValueError("El archivo de la factura ya no se puede leer; vuelva a adjuntarlo.")
            duplicados.completar_gasto(s, g, leido.documento, leido, permitir=check("mover_bloqueo"), documento=p)
            s.commit()
            flash(f"La factura {g.numero} quedó unida al gasto que ya estaba registrado.", "ok")
            avisar_por_resolver(s)
            return redirect(url_for("gastos.detalle", id=g.id))
        elif hacer in ("reintentar", "aparte"):
            for r in bandeja.reintentar(s, p, permitir=check("mover_bloqueo"), aparte=hacer == "aparte"):
                flash(r.mensaje, "ok" if r.ok else "info" if r.motivo in ("registrado", "por_confirmar") else "error")
        else:
            raise ValueError("Acción no reconocida.")
    except Exception as e:  # noqa: BLE001
        s.rollback()
        flash(f"No se pudo: {explicar(e)}", "error")
    return redirect(volver)


def _extracto(s, p):
    """Importa el extracto en el banco elegido y sigue en la conciliación."""
    banco = s.get(Banco, entero_requerido("banco_id", "Elija el banco del extracto."))
    if banco is None:
        raise ValueError("Elija el banco del extracto.")
    contenido = bandeja.leer(p)
    p.estado = "resuelto"  # en la misma transacción de las líneas importadas
    nuevas, repetidas, omitidas = bancos.importar_extracto(s, banco, p.nombre, contenido)
    auto = bancos.conciliar_automatico(s, banco.id)
    flash(f"{nuevas} movimiento(s) importado(s) en {banco.nombre}, {repetidas} ya existían. {auto} conciliado(s) "
          "automáticamente.", "ok")
    if omitidas:
        flash(f"{omitidas} fila(s) del archivo se omitieron (sin fecha o valor, o líneas de saldo).", "info")
    avisar_por_resolver(s)
    return redirect(url_for("bancos.conciliacion", banco=banco.id))
