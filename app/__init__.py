"""Contabilidad Angel Lecompte S.A.S. — aplicación web local."""
import warnings
from datetime import date

from flask import Flask, abort, send_file

from . import config, formato
from .entorno import asegurar_librerias

asegurar_librerias()  # antes de importar SQLAlchemy: si Windows bloquea sus DLL, usar la versión en Python puro

from .db import Session, init_engine, sincronizar_esquema  # noqa: E402

warnings.filterwarnings("ignore", message=".*Decimal objects natively.*")
# Si Windows bloquea Pillow, fpdf2 avisa que no podrá insertar imágenes: el programa no las usa.
warnings.filterwarnings("ignore", message="Pillow could not be imported.*")

VERSION = "1.13.0"


def _reparaciones_al_actualizar(session):
    """Correcciones de datos que una versión nueva aplica una sola vez sobre bases de versiones anteriores."""
    from . import contab
    _corregir_fechas_2027(session)
    _preparar_anio(session)
    _releer_correos_bloqueados(session)
    _pasar_pila_a_causacion(session)
    _reparar_reversion_reteiva(session)
    _marcar_nc_proveedor_mal_a_credito(session)
    _llenar_dv(session)
    if contab.config(session, "reparacion_reteiva") == "si":
        return
    try:
        reparados = contab.reparar_reteiva_duplicada(session)
        contab.set_config(session, "reparacion_reteiva", "si")
        session.commit()
        if reparados:
            print(f"[actualización] reteIVA reclasificada una sola vez en {len(reparados)} bimestre(s): "
                  + ", ".join(f"{a}-{b}" for a, b in reparados))
    except Exception as e:  # noqa: BLE001 — nunca impide arrancar
        session.rollback()
        print(f"[actualización] no se pudo revisar la reteIVA de los pagos 2593: {e}")


def _corregir_fechas_2027(session):
    """El F300 y el F260 del año gravable 2026 quedaron con fecha posterior al vencimiento (ver seed)."""
    from . import contab, seed
    if contab.config(session, "fechas_2027_corregidas") == "si":
        return
    session.info["sin_bitacora"] = True  # no son cambios del usuario
    try:
        n = seed.corregir_fechas_2027(session)
        contab.set_config(session, "fechas_2027_corregidas", "si")
        session.commit()
        if n:
            print(f"[actualización] {n} fecha(s) de 2027 corregidas en el calendario tributario")
    except Exception as e:  # noqa: BLE001 — nunca impide arrancar
        session.rollback()
        print(f"[actualización] no se pudieron corregir las fechas de 2027: {e}")
    finally:
        session.info.pop("sin_bitacora", None)


def _preparar_anio(session):
    """Una vez por base: conserva la UVT con que se liquidaban los años anteriores a 2026 y señala las fechas calculadas.
    En cada arranque: agrega el calendario del año que empieza, si falta."""
    from . import calendario, contab, parametros
    session.info["sin_bitacora"] = True  # no son cambios del usuario
    try:
        if contab.config(session, "parametros_por_anio") != "si":
            anios = parametros.conservar_uvt_anteriores(session)
            calendario.marcar_calculadas(session)
            contab.set_config(session, "parametros_por_anio", "si")
            if anios:
                print("[actualización] se conserva la UVT anterior, por confirmar, en " + ", ".join(map(str, anios)))
        n = calendario.generar(session)
        session.commit()
        if n:
            print(f"[calendario] {n} vencimiento(s) agregados al calendario")
    except Exception as e:  # noqa: BLE001 — nunca impide arrancar
        session.rollback()
        print(f"[calendario] no se pudo preparar el año: {e}")
    finally:
        session.info.pop("sin_bitacora", None)


def _llenar_dv(session):
    """Una vez por base: escribe el dígito de verificación de los NIT que no lo tenían. Los demás no se cambian."""
    from . import contab, exogena
    if contab.config(session, "dv_calculados") == "si":
        return
    session.info["sin_bitacora"] = True  # no son cambios del usuario
    try:
        n = exogena.llenar_dv(session)
        contab.set_config(session, "dv_calculados", "si")
        session.commit()
        if n:
            print(f"[actualización] {n} dígito(s) de verificación calculados en clientes y proveedores")
    except Exception as e:  # noqa: BLE001 — nunca impide arrancar
        session.rollback()
        print(f"[actualización] no se pudieron calcular los dígitos de verificación: {e}")
    finally:
        session.info.pop("sin_bitacora", None)


def _releer_correos_bloqueados(session):
    """El correo daba por leído un mensaje aunque su factura no se registrara por el bloqueo (ver bandeja)."""
    from . import bandeja, contab
    if contab.config(session, "correos_bloqueados_releer") == "si":
        return
    try:
        n = bandeja.releer_correos_bloqueados(session)
        contab.set_config(session, "correos_bloqueados_releer", "si")
        session.commit()
        if n:
            print(f"[actualización] {n} correo(s) con facturas sin registrar por periodo bloqueado quedaron en Adjuntar")
    except Exception as e:  # noqa: BLE001 — nunca impide arrancar
        session.rollback()
        print(f"[actualización] no se pudieron revisar los correos con facturas sin registrar: {e}")


def _pasar_pila_a_causacion(session):
    """Bases de la 1.7.0: los aportes del empleador pasan a gasto del mes trabajado (ver nomina.reparar_planillas_170)."""
    from . import nomina
    session.info["sin_bitacora"] = True  # no son cambios del usuario
    try:
        reparadas = nomina.reparar_planillas_170(session)
        session.commit()
        if reparadas:
            print(f"[actualización] {len(reparadas)} planilla(s) PILA pasadas a causación en su mes trabajado: "
                  + ", ".join(reparadas))
    except Exception as e:  # noqa: BLE001 — nunca impide arrancar
        session.rollback()
        print(f"[actualización] no se pudieron pasar las planillas PILA a causación: {e}")
    finally:
        session.info.pop("sin_bitacora", None)


def _reparar_reversion_reteiva(session):
    """Bases anteriores a la 1.6: sus notas crédito no reversaban la reteIVA de la factura. Se calcula una sola vez
    en las que están fuera de periodos bloqueados o años cerrados; las demás las avisa el inicio."""
    from . import cartera, contab
    if contab.config(session, "reparacion_reversion_reteiva") == "si":
        return
    try:
        reparadas, pendientes = cartera.reparar_reversion_reteiva(session)
        contab.set_config(session, "reparacion_reversion_reteiva", "si")
        session.commit()
        if reparadas:
            print(f"[actualización] reteIVA reversada por notas crédito en {len(reparadas)} factura(s): "
                  + ", ".join(f.numero for f in reparadas))
        if pendientes:
            print(f"[actualización] {len(pendientes)} factura(s) con notas crédito en periodos bloqueados quedaron "
                  "sin reversar la reteIVA: " + ", ".join(f.numero for f in pendientes))
    except Exception as e:  # noqa: BLE001 — nunca impide arrancar
        session.rollback()
        print(f"[actualización] no se pudo revisar la reteIVA de las notas crédito: {e}")


def _marcar_nc_proveedor_mal_a_credito(session):
    """Bases de la 1.6.0: importaban toda NC de proveedor a crédito, aun sobre facturas de contado. Se marcan para
    revisar (sin tocar asientos ni periodos), donde se indica el banco del reintegro; el inicio las avisa. Una NC
    ya corregida no vuelve a marcarse."""
    from . import informes
    try:
        marcadas = [nc for nc in informes.notas_credito_proveedor_mal_a_credito(session) if nc.revisado]
        for nc in marcadas:
            nc.revisado = False
        session.commit()
        if marcadas:
            print(f"[actualización] {len(marcadas)} nota(s) crédito de proveedor por pagar sobre facturas de "
                  "contado o ya pagadas quedaron en Gastos → Revisar: indique el banco del reintegro")
    except Exception as e:  # noqa: BLE001 — nunca impide arrancar
        session.rollback()
        print(f"[actualización] no se pudieron revisar las notas crédito de proveedor: {e}")


def _pendientes_nav(s):
    """Contadores del menú lateral: trabajo pendiente que no debe esperar a que el usuario lo busque."""
    from .models import DocumentoPendiente, Gasto, MovimientoBanco
    try:
        with s.no_autoflush:  # no envía a la base lo que la ruta tenga a medio guardar
            return {"revisar": s.query(Gasto).filter(Gasto.revisado.is_(False)).count(),
                    "conciliar": s.query(MovimientoBanco).filter_by(estado="pendiente").count(),
                    "bandeja": s.query(DocumentoPendiente).filter_by(estado="pendiente").count()}
    except Exception:  # noqa: BLE001 — un contador nunca impide mostrar la pantalla
        return {}


def create_app(datos_dir=None, respaldo_automatico=False):
    if datos_dir is not None:
        from pathlib import Path
        config.DATOS_DIR = Path(datos_dir)
        config.DB_PATH = config.DATOS_DIR / "contabilidad.db"
        config.ADJUNTOS_DIR = config.DATOS_DIR / "adjuntos"
    config.DATOS_DIR.mkdir(parents=True, exist_ok=True)
    config.ADJUNTOS_DIR.mkdir(parents=True, exist_ok=True)
    from .sistema import aplicar_restauracion_pendiente, clave_secreta
    restaurado = aplicar_restauracion_pendiente()

    init_engine(f"sqlite:///{config.DB_PATH}")
    sincronizar_esquema()
    from .seed import sembrar
    sembrar(Session())
    _reparaciones_al_actualizar(Session())
    Session.remove()

    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024
    app.secret_key = clave_secreta()
    app.config["RESTAURADO"] = restaurado
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_HTTPONLY"] = True

    from .parametros import retencion_salarios_desde, simple_limite, simple_norma
    app.jinja_env.globals.update(simple_limite=simple_limite, simple_norma=simple_norma,
                                 retencion_salarios_desde=retencion_salarios_desde)
    app.jinja_env.filters["pesos"] = formato.pesos
    app.jinja_env.filters["monto"] = formato.monto  # celdas de detalle: 0 -> '—', negativos entre paréntesis
    app.jinja_env.filters["mil"] = formato.mil  # formularios DIAN: redondeo a miles (art. 577 E.T.)
    app.jinja_env.filters["plural"] = formato.plural
    app.jinja_env.filters["numero"] = formato.numero
    app.jinja_env.filters["fecha"] = formato.fecha
    app.jinja_env.filters["fecha_larga"] = formato.fecha_larga
    app.jinja_env.filters["entrada"] = formato.entrada
    app.jinja_env.filters["pct"] = lambda v: f"{float(v) * 100:.1f}".replace(".", ",") + " %"
    app.jinja_env.filters["pct1"] = lambda v: "—" if v is None else f"{float(v):.1f}".replace(".", ",") + " %"
    app.jinja_env.filters["legible"] = formato.legible  # historial: fechas, pesos, Sí/No y nombres de campo

    @app.teardown_appcontext
    def _cerrar(_exc):
        Session.remove()

    @app.context_processor
    def _contexto():
        from flask import request
        from . import informes
        from .contab import config as cfg
        from .sistema import ARCHIVO_RESTAURAR, es_local
        s = Session()
        return {"empresa_nombre": cfg(s, "empresa_nombre", ""), "hoy": date.today(), "version": VERSION,
                "local": es_local(request.remote_addr or ""),
                # ?anio=2025&cliente=3 -> url_con(anio=2026) conserva el cliente
                "url_con": lambda **cambios: formato.url_con(request.args, **cambios),
                "pendientes_nav": _pendientes_nav(s),
                "datos_firma": lambda: informes.datos_firma(s),  # ventana de descarga de los estados financieros
                # Aviso permanente: lo que se registre antes de reiniciar no quedará en la base restaurada
                "restauracion_pendiente": (config.DATOS_DIR / ARCHIVO_RESTAURAR).exists(),
                "restaurado": app.config.get("RESTAURADO")}

    @app.route("/salud")
    def salud():
        """Para el acceso directo: si responde, el programa ya está abierto y solo hay que mostrar el navegador."""
        from flask import jsonify
        return jsonify(programa="contabilidad", version=VERSION)

    @app.route("/salir-programa", methods=["POST"])
    def salir_programa():
        """Cierra el programa desde el menú (solo desde este computador): la alternativa a cerrar la ventana negra."""
        from flask import render_template, request
        from .sistema import apagar, es_local
        if not es_local(request.remote_addr or ""):
            abort(403)
        import threading
        threading.Timer(0.8, apagar).start()
        return render_template("reiniciando.html", titulo="El programa se cerró", cerrado=True)

    @app.before_request
    def _control_acceso():
        """Desde el propio computador no pide clave; desde otro equipo de la red, sí (si está activado)."""
        from flask import flash, redirect, render_template, request, session as sesion, url_for
        from .sistema import acceso_red_activo, es_local, host_permitido, huella_clave, misma_origen
        if not host_permitido(request):
            abort(400)  # DNS rebinding: un sitio externo con el nombre de su dominio apuntando a este equipo
        if request.method == "POST" and not misma_origen(request):
            abort(403)
        if request.endpoint == "static" or es_local(request.remote_addr or ""):
            return None
        s = Session()
        if not acceso_red_activo(s):
            abort(403)
        if sesion.get("autenticado"):
            if sesion.get("huella_clave") == huella_clave(s, app.secret_key):
                return None
            sesion.clear()  # la clave cambió desde que este equipo inició sesión: debe volver a ingresarla
        if request.path == "/acceso":
            if request.method == "POST":
                from .contab import config as cfg
                import hmac
                from .sistema import intentos_acceso
                ip = request.remote_addr or ""
                if intentos_acceso.bloqueado(ip):
                    flash("Demasiados intentos fallidos. Espere unos minutos e inténtelo de nuevo.", "error")
                elif hmac.compare_digest(request.form.get("clave", "").encode("utf-8"),
                                         cfg(s, "clave_acceso", "").encode("utf-8")):
                    intentos_acceso.limpiar(ip)
                    sesion["autenticado"] = True
                    sesion["huella_clave"] = huella_clave(s, app.secret_key)
                    sesion.permanent = True
                    from .routes import destino_seguro
                    return redirect(destino_seguro(request.form.get("siguiente"), "/"))
                else:
                    intentos_acceso.fallo(ip)
                    flash("Contraseña incorrecta.", "error")
            return render_template("acceso.html", siguiente=request.args.get("siguiente", "/"))
        return redirect(url_for("acceso", siguiente=request.path))

    @app.route("/acceso", methods=["GET", "POST"])
    def acceso():
        from flask import redirect
        return redirect("/")  # el control real está en before_request; desde el PC local no aplica

    @app.route("/salir", methods=["POST"])
    def salir():
        from flask import redirect, session as sesion
        sesion.clear()
        return redirect("/")

    @app.after_request
    def _cabeceras(respuesta):
        respuesta.headers.setdefault("X-Content-Type-Options", "nosniff")
        respuesta.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        respuesta.headers.setdefault("Referrer-Policy", "same-origin")
        return respuesta

    @app.errorhandler(OverflowError)
    def _fuera_de_rango(_e):
        # Un número gigantesco en la URL o en un filtro (99999999999999999999) no cabe en SQLite.
        from werkzeug.exceptions import NotFound
        return NotFound()

    @app.route("/favicon.ico")
    def favicon():
        from flask import redirect, url_for
        return redirect(url_for("static", filename="icono.svg"))

    @app.route("/archivo/<path:relativa>")
    def archivo(relativa):
        from .archivos import ruta_absoluta
        try:
            ruta = ruta_absoluta(relativa)
            if not ruta.is_file():  # carpetas y rutas inexistentes: 404
                abort(404)
        except (ValueError, OSError):  # ruta inválida o nombre demasiado largo
            abort(404)
        # XML y ZIP se descargan en vez de mostrarse: un XML recibido de un tercero no debe ejecutarse en el navegador.
        return send_file(ruta, as_attachment=ruta.suffix.lower() in (".xml", ".zip", ".html", ".htm", ".svg"))

    from .routes import (adjuntar, ajustes, bancos, buscar, contabilidad, cotizaciones, gastos, impuestos, informes, inicio,
                         nomina, participacion, pila, planeacion, terceros, ventas)
    for bp in (inicio.bp, ventas.bp, gastos.bp, terceros.bp, impuestos.bp, contabilidad.bp, ajustes.bp, buscar.bp,
               planeacion.bp, bancos.bp, informes.bp, cotizaciones.bp, participacion.bp, pila.bp, nomina.bp, adjuntar.bp):
        app.register_blueprint(bp)

    if respaldo_automatico:  # modo normal (no pruebas): depreciaciones del mes y tareas en segundo plano
        try:
            from .planeacion import causar_depreciaciones
            causar_depreciaciones(Session(), forzar=True)  # automática, como la causación del impuesto
        except Exception as e:  # noqa: BLE001
            print(f"[depreciación] {e}")
        finally:
            Session.remove()
        from sqlalchemy.orm import sessionmaker
        from .bitacora import activar
        from .db import engine
        from .tareas import iniciar
        fabrica = sessionmaker(bind=engine)
        activar(fabrica)  # lo que importan el correo y la carpeta vigilada también queda en el historial
        iniciar(fabrica)
    return app
