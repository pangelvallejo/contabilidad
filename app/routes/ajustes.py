"""Configuración: datos de la empresa, bancos, categorías y respaldos."""
import re
from datetime import date

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from sqlalchemy import or_

from pathlib import Path

from .. import calendario, config, contab, correo, impuestos, lectura, nomina, parametros, respaldo, sistema, vigilancia
from ..tareas import ESTADO
from ..db import Session
from ..models import Banco, CategoriaGasto, Cuenta, Empleado, Gasto, Tercero
from ..formato import leer_pesos, pesos
from . import a_pesos, avisar_correo, check, explicar

bp = Blueprint("ajustes", __name__, url_prefix="/configuracion")

CAMPOS_EMPRESA = ["empresa_nombre", "empresa_nit", "empresa_dv", "empresa_direccion", "empresa_ciudad",
                  "empresa_cod_municipio", "empresa_email", "empresa_telefono", "empresa_ciiu", "simple_base",
                  "carpeta_respaldo", "respaldos_a_conservar", "periodo_bloqueado_hasta", "carpeta_vigilada",
                  "correo_servidor", "correo_usuario", "correo_clave", "correo_carpeta", "correo_dias", "correo_filtro",
                  "iva_arrastre_saldo_favor", "acceso_red", "clave_acceso", "actualizaciones_repo", "github_token",
                  "correo_smtp", "correo_copia", "correo_pdf", "resumen_mensual", "resumen_correo", "ica_por_mil",
                  "socio_tercero_id"]


SECRETOS = {"correo_clave", "github_token", "clave_acceso"}


def _ruta_valida(ruta: str) -> bool:
    if len(ruta) > 240 or "\x00" in ruta or any(len(parte) > 200 for parte in re.split(r"[\\/]", ruta)):
        return False
    try:
        Path(ruta).exists()
    except (OSError, ValueError, RuntimeError):
        return False
    return True


def _guardar_uvt(s, anio, texto):
    """UVT de un año. Con cero o un valor negativo no se podría liquidar ningún impuesto, así que se rechaza; «fija»
    vuelve al valor que trae el programa."""
    if not anio.isdecimal() or not 2000 <= int(anio) <= 2100:
        flash("El año de la UVT no es válido. No se cambió.", "error")
        return
    if texto.lower() == "fija":
        parametros.quitar(s, "uvt", int(anio))
        s.flush()
        origen = parametros.uvt_provisional(s, int(anio))
        flash(f"La UVT de {anio} vuelve " + (f"a ser provisional, la de {origen}" if origen else "al valor fijo del programa")
              + f": {pesos(impuestos.uvt(int(anio), s))}.", "ok")
        return
    try:
        valor = a_pesos(texto)
        if valor <= 0:
            raise ValueError("Debe ser mayor que cero.")
    except ValueError as e:
        flash(f"No se cambió la UVT de {anio}. {explicar(e)} Para volver al valor fijo del programa escriba «fija».", "error")
        return
    parametros.confirmar(s, "uvt", int(anio), valor)


def _reiniciando(script=None, titulo="Reiniciando el programa…"):
    """Responde una página de espera y reinicia un instante después, cuando la respuesta ya salió."""
    import threading
    threading.Timer(1.5, sistema.reiniciar, args=(script,)).start()
    return render_template("reiniciando.html", titulo=titulo, segundos=25 if script else 10)


@bp.route("/", methods=["GET", "POST"])
def inicio():
    s = Session()
    if request.method == "POST":
        accion = (request.form.getlist("accion") or [""])[-1]  # el botón pulsado va después del campo oculto
        if accion in ("empresa", "probar_correo", "revisar_correo", "revisar_carpeta", "enviar_resumen"):
            # Los botones de prueba también guardan lo escrito: se prueba lo que el usuario ve en pantalla.
            nit_antes = contab.config(s, "empresa_nit", "")
            for campo in CAMPOS_EMPRESA:
                if campo in request.form:
                    valor = request.form.get(campo, "").strip()
                    if campo in SECRETOS and not valor:
                        continue  # el campo se muestra vacío por seguridad; vacío = conservar la guardada
                    if campo in ("empresa_nit", "empresa_dv"):
                        valor = re.sub(r"\D", "", valor)
                    if campo == "periodo_bloqueado_hasta" and valor:
                        valor = _fecha_iso(valor)
                        if valor is None:
                            flash("La fecha de bloqueo no es válida; use el selector de fecha.", "error")
                            continue
                    if campo in ("carpeta_respaldo", "carpeta_vigilada") and valor and not _ruta_valida(valor):
                        flash(f"La ruta de {campo.replace('_', ' ')} no es válida (demasiado larga o con caracteres "
                              "no permitidos).", "error")
                        continue
                    if campo == "respaldos_a_conservar":
                        continue  # se valida como entero más abajo
                    if campo == "socio_tercero_id" and valor and (not valor.isdigit()
                                                                  or s.get(Tercero, int(valor)) is None):
                        flash("El socio elegido no existe; se mantuvo el anterior.", "error")
                        continue
                    if campo == "acceso_red" and valor != "si" and contab.config(s, "acceso_red", "no") == "si":
                        sistema.cerrar_sesiones_red(s)  # apagar el acceso en red expulsa a los equipos remotos
                    contab.set_config(s, campo, valor)
            if "correo_soportes" in request.form:
                try:
                    correo.guardar_remitentes(s, request.form["correo_soportes"])
                except ValueError as e:
                    flash(f"No se cambiaron los correos desde los que envía soportes: {e}", "error")
            if contab.config(s, "empresa_nit", "") != nit_antes:
                s.flush()
                n = calendario.recalcular(s)
                calendario.generar(s)
                if n:
                    flash(f"Con el nuevo NIT cambiaron {n} fecha(s) calculadas del calendario tributario.", "info")
            if request.form.get("uvt_anio") and request.form.get("uvt_valor", "").strip():
                _guardar_uvt(s, request.form["uvt_anio"].strip(), request.form["uvt_valor"].strip())
            if "respaldos_a_conservar" in request.form:
                try:
                    contab.set_config(s, "respaldos_a_conservar", str(max(1, int(request.form["respaldos_a_conservar"]))))
                except ValueError:
                    flash("«Respaldos a conservar» debe ser un número entero; se mantuvo el valor anterior.", "error")
            if accion != "empresa":
                s.commit()
            flash("Datos guardados.", "ok")
        if accion == "banco":
            bid = request.form.get("id", type=int)
            b = s.get(Banco, bid) if bid else None
            if not request.form.get("nombre", "").strip():
                flash("El banco necesita un nombre.", "error")
                return redirect(url_for("ajustes.inicio") + "#banco")
            if b is None:
                codigo = _nueva_subcuenta(s, "112005")
                s.add(Cuenta(codigo=codigo, nombre=request.form["nombre"], naturaleza="D", movimiento=True))
                s.flush()  # la cuenta debe existir antes del banco (clave foránea)
                b = Banco(cuenta=codigo)
                s.add(b)
            b.nombre = request.form["nombre"]
            b.numero = request.form.get("numero") or None
            b.tipo = request.form.get("tipo") or None
            b.activo = check("activo") if bid else True
            s.get(Cuenta, b.cuenta).nombre = b.nombre
            flash("Banco guardado.", "ok")
        elif accion == "categoria":
            cid = request.form.get("id", type=int)
            nombre = request.form.get("nombre", "").strip()
            repetida = s.query(CategoriaGasto).filter(CategoriaGasto.nombre == nombre,
                                                      CategoriaGasto.id != (cid or 0)).first()
            if not nombre or repetida or s.get(Cuenta, request.form.get("cuenta", "")) is None:
                flash("La categoría necesita un nombre único y una cuenta válida.", "error")
                return redirect(url_for("ajustes.inicio") + "#categoria")
            c = (s.get(CategoriaGasto, cid) if cid else None) or CategoriaGasto()
            if c.id and c.cuenta != request.form["cuenta"] and s.query(Gasto.id).filter_by(categoria_id=c.id).first():
                # Los gastos ya contabilizados (y su depreciación, si es activo) quedaron en la cuenta actual: cambiarla
                # aquí los reclasificaría en retroactivo sin asiento (un gasto llevado a resultados se depreciaría).
                flash(f"La categoría «{c.nombre}» ya tiene gastos registrados en la cuenta {c.cuenta}; no se cambió. "
                      "Para usar otra cuenta cree una categoría nueva y desactive esta: así la nueva cuenta aplica solo "
                      "a los gastos que se registren desde ahora (o cambie la categoría de cada gasto, que se "
                      "recontabiliza).", "error")
                return redirect(url_for("ajustes.inicio") + "#categoria")
            c.nombre = nombre
            c.cuenta = request.form["cuenta"]
            c.concepto_exogena = request.form.get("concepto_exogena") or "5016"
            c.palabras_clave = request.form.get("palabras_clave") or None
            c.iva_descontable_def = check("iva_descontable_def")
            c.activa = check("activa") if cid else True
            s.add(c)
            flash("Categoría guardada.", "ok")
        elif accion == "probar_correo":
            try:
                flash(correo.probar(s), "ok")
            except Exception as e:  # noqa: BLE001
                flash(f"No se pudo conectar al correo: {correo.explicar_error(e)}", "error")
        elif accion == "revisar_correo":
            avisar_correo(s, correo.revisar(s))
        elif accion == "enviar_resumen":
            try:
                from .. import tareas
                hoy = date.today()
                anio, mes = (hoy.year - 1, 12) if hoy.month == 1 else (hoy.year, hoy.month - 1)
                destino = tareas.enviar_resumen(s, anio, mes)
                flash(f"Resumen de {anio}-{mes:02d} enviado a {destino}.", "ok")
            except Exception as e:  # noqa: BLE001
                flash(f"No se pudo enviar el resumen: {explicar(e)}", "error")
        elif accion == "revisar_carpeta":
            res = vigilancia.revisar(s)
            if not res:
                flash("No había archivos nuevos en la carpeta vigilada (o la carpeta no existe).", "info")
            for archivo, ok, msg in res:
                flash(f"{archivo}: {msg}", "ok" if ok else "error")
        elif accion in ("claude", "probar_claude"):
            anterior, nueva = lectura.clave(), request.form.get("clave_claude", "").strip()
            try:
                if "claude_tope" in request.form:
                    limite = leer_pesos(request.form["claude_tope"])
                    if limite <= 0:
                        raise ValueError("El tope mensual debe ser mayor que cero.")
                    contab.set_config(s, "claude_tope", str(limite))
                if nueva:
                    lectura.guardar_clave(nueva)
                s.commit()
                flash(lectura.probar(s) if accion == "probar_claude" else "Datos guardados.", "ok")
            except lectura.ClaveRechazada as e:
                s.rollback()
                if nueva and anterior:
                    lectura.guardar_clave(anterior)
                elif nueva:
                    lectura.quitar_clave()
                flash(f"No se pudo: {explicar(e)}" + ((" Se conservó la clave anterior." if anterior else
                                                       " La clave no se guardó.") if nueva else ""), "error")
            except Exception as e:  # noqa: BLE001
                s.rollback()
                flash(f"No se pudo: {explicar(e)}", "error")
        elif accion == "quitar_claude":
            lectura.quitar_clave()
            flash("La clave se borró de este computador. Para anularla del todo, elimínela también en Claude Console.", "ok")
        elif accion == "restaurar":
            try:
                archivo = request.files.get("archivo_respaldo")
                if archivo is not None and archivo.filename:
                    contenido = archivo.read()
                else:
                    elegido = Path(request.form.get("respaldo_existente", ""))
                    if elegido.name not in {p.name for p in sistema.respaldos_disponibles(s)}:
                        raise ValueError("Seleccione un respaldo.")
                    contenido = (respaldo.carpeta_destino(s) / elegido.name).read_bytes()
                sistema.programar_restauracion(contenido)
                flash("Respaldo listo para restaurar. Reinicie el programa para aplicarlo (botón de abajo). Lo que "
                      "registre antes de reiniciar no quedará en la base restaurada.", "ok")
            except Exception as e:  # noqa: BLE001
                flash(f"No se pudo preparar la restauración: {explicar(e)}", "error")
        elif accion == "cancelar_restauracion":
            (config.DATOS_DIR / sistema.ARCHIVO_RESTAURAR).unlink(missing_ok=True)
            flash("Restauración cancelada: se conservan los datos actuales.", "ok")
        elif accion == "reiniciar":
            s.commit()
            return _reiniciando()
        elif accion == "buscar_actualizacion":
            try:
                info = sistema.verificar_actualizacion(s)
                if info["hay_nueva"]:
                    flash(f"Hay una versión nueva: {info['version']} (actual {sistema.version_actual()}). "
                          f"{info['notas'][:400]}", "info")
                    contab.set_config(s, "actualizacion_disponible", info["version"])
                else:
                    flash(f"El programa está al día (versión {sistema.version_actual()}).", "ok")
                    contab.set_config(s, "actualizacion_disponible", "")
            except Exception as e:  # noqa: BLE001
                flash(f"No se pudo consultar: {explicar(e)}", "error")
        elif accion == "aplicar_actualizacion":
            try:
                info = sistema.verificar_actualizacion(s)
                if not info["hay_nueva"]:
                    raise ValueError("No hay una versión nueva.")
                script = sistema.descargar_actualizacion(s, info)
                respaldo.crear_respaldo(s)
                s.commit()
                return _reiniciando(script, f"Instalando la versión {info['version']}…")
            except Exception as e:  # noqa: BLE001
                flash(f"No se pudo actualizar: {explicar(e)}", "error")
        elif accion == "respaldo":
            try:
                ruta = respaldo.crear_respaldo(s)
                flash(f"Respaldo creado en {ruta}", "ok")
            except Exception as e:  # noqa: BLE001
                flash(f"No se pudo crear el respaldo: {explicar(e)}", "error")
        try:
            s.commit()
        except Exception as e:  # noqa: BLE001
            s.rollback()
            flash(f"No se pudo guardar: {explicar(e)}", "error")
        seccion = request.form.get("seccion") or (accion or "")
        return redirect(url_for("ajustes.inicio") + "#" + seccion)
    valores = {c: contab.config(s, c, "") for c in CAMPOS_EMPRESA + ["ultimo_respaldo", "correo_soportes"]}
    guardados = {c: bool(valores[c]) for c in SECRETOS}
    for c in SECRETOS:
        valores[c] = ""  # nunca se devuelven al navegador (podría abrirse desde otro equipo de la red)
    anio = date.today().year
    uvts = [(a, *parametros.valor(s, "uvt", a)) for a in (anio, anio + 1)]
    return render_template("ajustes.html", v=valores, guardados=guardados, bancos=s.query(Banco).order_by(Banco.id).all(),
                           categorias=s.query(CategoriaGasto).order_by(CategoriaGasto.nombre).all(),
                           cuentas_gasto=s.query(Cuenta).filter(Cuenta.movimiento.is_(True),
                                                                 or_(Cuenta.codigo.like("5%"),
                                                                     Cuenta.codigo.like("15%"))).order_by(Cuenta.codigo).all(),
                           claude={"activa": lectura.activa(), "tope": lectura.tope(s), **lectura.uso(s)},
                           carpeta_respaldo=respaldo.carpeta_destino(s), datos_dir=config.DATOS_DIR, uvts=uvts,
                           terceros=s.query(Tercero).order_by(Tercero.nombre).all(),
                           estado_tareas=ESTADO, version=sistema.version_actual(), ip_local=sistema.ip_local(),
                           puerto=config.PUERTO, respaldos=sistema.respaldos_disponibles(s),
                           actualizacion=contab.config(s, "actualizacion_disponible", ""),
                           restaurado=current_app.config.get("RESTAURADO"))


def empleados_bajo_el_minimo(s, anio, hoy=None):
    """[(empleado, salario propuesto)] de los activos que ganan menos del mínimo confirmado de ese año."""
    minimo, estado, _ = parametros.valor(s, "smmlv", anio)
    if estado == "provisional" or anio < (hoy or date.today()).year:
        return []
    filas = [(e, minimo * nomina.MINIMO_INTEGRAL if e.salario_integral else minimo)
             for e in s.query(Empleado).filter_by(activo=True)
             if e.fecha_retiro is None or e.fecha_retiro.year >= anio]
    return sorted([(e, m) for e, m in filas if 0 < e.salario < m], key=lambda f: f[0].nombre)


@bp.route("/anio/<int:anio>", methods=["GET", "POST"])
def valores_anio(anio):
    """UVT, salario mínimo y subsidio de transporte de un año, con lo propuesto y su fuente."""
    if not 2000 <= anio <= 2100:
        abort(404)
    s = Session()
    if request.method == "POST":
        try:
            quitar, hechos = request.form.get("quitar"), []
            if quitar in parametros.TABLAS:
                parametros.quitar(s, quitar, anio)
                hechos.append(f"{parametros.NOMBRES[quitar]}: se quitó el valor confirmado")
            else:
                for clave, nombre in parametros.NOMBRES.items():
                    if check(f"ok_{clave}"):
                        try:
                            valor = a_pesos(request.form.get(f"valor_{clave}", ""))
                        except ValueError as e:
                            raise ValueError(f"{nombre}: {explicar(e)}") from e
                        parametros.confirmar(s, clave, anio, valor)
                        hechos.append(f"{nombre} {pesos(valor)}")
                for e, propuesto in empleados_bajo_el_minimo(s, anio):
                    if check(f"empleado_{e.id}"):
                        e.salario = propuesto
                        hechos.append(f"salario de {e.nombre} {pesos(propuesto)}")
            if not hechos:
                raise ValueError("Marque la casilla de lo que quiere guardar.")
            s.commit()
            flash(f"Valores de {anio} guardados. {'; '.join(hechos)}.", "ok")
        except Exception as e:  # noqa: BLE001
            s.rollback()
            flash(f"No se guardó nada. {explicar(e)}", "error")
        return redirect(url_for("ajustes.valores_anio", anio=anio))
    distintos = parametros.distintos_de_la_norma(s, anio)
    filas = [{"clave": c, "nombre": n, "vigente": parametros.valor(s, c, anio), "propuesto": parametros.propuesto(c, anio),
              "distinto": c in distintos}
             for c, n in parametros.NOMBRES.items()]
    return render_template("ajustes_anio.html", anio=anio, filas=filas, empleados=empleados_bajo_el_minimo(s, anio))


def _nueva_subcuenta(s, padre):
    existentes = [c.codigo for c in s.query(Cuenta).filter(Cuenta.codigo.like(f"{padre}__"))]
    n = max((int(c[-2:]) for c in existentes), default=0) + 1
    return f"{padre}{n:02d}"


def _fecha_iso(texto):
    """Acepta 2026-12-31 o 31/12/2026 y devuelve ISO; None si no es una fecha."""
    from datetime import datetime
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(texto.strip(), fmt).date().isoformat()
        except ValueError:
            continue
    return None
