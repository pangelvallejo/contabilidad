"""Actualizaciones, restauración de respaldos, reinicio y acceso desde la red local."""
import io
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen

from . import config, contab
from .db import soltar_bloqueo

RAIZ = Path(__file__).resolve().parents[1]  # carpeta del programa (donde están iniciar.bat y app/)
REPO_DEFECTO = "pangelvallejo/contabilidad"
ARCHIVO_RESTAURAR = "restaurar.zip"


# ------------------------------------------------------------------ versión y actualizaciones

def version_actual():
    from . import VERSION
    return VERSION


def _tupla(v):
    return tuple(int(x) for x in str(v).lstrip("vV").split(".") if x.isdecimal())


def es_mas_nueva(remota, local):
    return _tupla(remota) > _tupla(local)


def _repo(session):
    return contab.config(session, "actualizaciones_repo", REPO_DEFECTO)


def _peticion(url, session=None, aceptar="application/vnd.github+json"):
    cab = {"Accept": aceptar, "User-Agent": "contabilidad-angel-lecompte"}
    token = contab.config(session, "github_token") if session is not None else None
    if token:
        cab["Authorization"] = f"Bearer {token}"
    return Request(url, headers=cab)


def instalacion_portable() -> bool:
    return (RAIZ / "python" / "python.exe").exists()


def verificar_actualizacion(session):
    """Consulta el último lanzamiento en GitHub. Devuelve dict con version, hay_nueva, url_zip, notas."""
    url = f"https://api.github.com/repos/{_repo(session)}/releases/latest"
    peticion = _peticion(url, session)
    soltar_bloqueo(session)  # la consulta a GitHub puede tardar: sin retener la base mientras tanto
    with urlopen(peticion, timeout=20) as r:
        datos = json.loads(r.read().decode("utf-8"))
    version = datos.get("tag_name", "")
    # Instalación portable: el paquete con Python. Instalación con iniciar.bat: solo el código fuente.
    activo = next((a for a in datos.get("assets", []) if a["name"].lower().endswith(".zip")), None)
    if not instalacion_portable():
        activo = None
    url_zip = activo["browser_download_url"] if activo else datos.get("zipball_url")
    return {"version": version, "hay_nueva": es_mas_nueva(version, version_actual()), "url_zip": url_zip,
            "notas": datos.get("body") or "", "portable": activo is not None, "nombre": activo["name"] if activo else ""}


def descargar_actualizacion(session, info):
    """Descarga el ZIP a la carpeta de datos y deja listo el script que lo aplica al reiniciar."""
    destino = config.DATOS_DIR / "actualizacion"
    if destino.exists():
        import shutil
        shutil.rmtree(destino, ignore_errors=True)
    destino.mkdir(parents=True)
    # El zipball de la API (instalación con iniciar.bat) responde 415 si se pide application/octet-stream;
    # los archivos adjuntos del lanzamiento (portable) se descargan igual con */*.
    peticion = _peticion(info["url_zip"], session, aceptar="*/*")
    soltar_bloqueo(session)  # la descarga puede tardar minutos: sin retener la base mientras tanto
    with urlopen(peticion, timeout=300) as r:
        contenido = r.read()
    return preparar_actualizacion(contenido, destino)


def preparar_actualizacion(contenido_zip: bytes, destino: Path) -> Path:
    """Extrae el ZIP y localiza la carpeta que contiene `app/`. Devuelve la ruta del script de aplicación."""
    with zipfile.ZipFile(io.BytesIO(contenido_zip)) as z:
        z.extractall(destino)
    inicio = next((p for p in destino.rglob("app/__init__.py")), None)
    if inicio is None:
        raise ValueError("El paquete descargado no contiene el programa (carpeta app/).")
    origen = inicio.parent.parent  # la carpeta que contiene app/, iniciar.bat, etc.
    excluir = ["contabilidad.db"]
    # Instalación con Python propio: no se toca su entorno (.venv). Portable: se copia también la carpeta python
    # del paquete, que trae las librerías de la versión nueva (Contabilidad.bat no ejecuta pip).
    no_copiar = [".venv", "__pycache__", ".git"]
    if not instalacion_portable():
        excluir.append("Contabilidad.bat")  # ese iniciador solo sirve con el Python incluido
        no_copiar.append("python")
    iniciador = "Contabilidad.bat" if instalacion_portable() else "iniciar.bat"
    script = destino / "aplicar_actualizacion.bat"
    # Copia todo menos los datos del usuario y el entorno de Python ya instalado; luego reinicia.
    # chcp 65001: el archivo está en UTF-8 para que funcionen rutas con tildes (C:\Users\Ángel).
    def bat(ruta):  # en un .bat, '%' se expande aunque vaya entre comillas: '%%' es el '%' literal
        return str(ruta).replace("%", "%%")

    contenido = (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "timeout /t 3 /nobreak >nul\r\n"
        f'robocopy "{bat(origen)}" "{bat(RAIZ)}" /E /XD {" ".join(no_copiar)} /XF {" ".join(excluir)} /NFL /NDL /NJH /NJS >nul\r\n'
        "if errorlevel 8 (\r\n"
        "  echo No se pudieron copiar los archivos de la actualizacion. Cierre el programa y vuelva a intentarlo.\r\n"
        "  pause\r\n"
        ")\r\n"
        f'start "" /d "{bat(RAIZ)}" "{bat(RAIZ / iniciador)}"\r\n')
    script.write_bytes(contenido.encode("utf-8"))  # bytes: evita que Windows duplique el retorno de carro
    return script


# ------------------------------------------------------------------ reinicio

def _cerrar_base():
    """Vuelca el WAL y suelta las conexiones antes de salir, para no dejar la base a medio escribir."""
    try:
        from .db import Session, engine
        Session.remove()
        if engine is not None:
            engine.dispose()
        con = sqlite3.connect(config.DB_PATH)
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.close()
    except Exception:  # noqa: BLE001
        pass


def apagar():
    """Cierra la base con cuidado y termina el proceso (desde el menú Otros → Cerrar el programa)."""
    from .respaldo import _lock
    with _lock:
        _cerrar_base()
    os._exit(0)


def reiniciar(script: Path | None = None):
    """Lanza el script indicado (o el iniciador) en una ventana nueva y cierra este proceso."""
    from .respaldo import _lock
    with _lock:  # si el hilo de tareas está creando un respaldo, esperar a que termine
        _cerrar_base()
    if sys.platform == "win32":
        objetivo = script or next((RAIZ / n for n in ("Contabilidad.bat", "iniciar.bat") if (RAIZ / n).exists()), None)
        if objetivo is None:
            raise RuntimeError("No se encontró el iniciador del programa.")
        subprocess.Popen(["cmd", "/c", "start", "", str(objetivo)], cwd=str(objetivo.parent),
                         creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
    else:
        if script is not None:
            subprocess.Popen(["sh", "-c", f"sleep 3; cd '{RAIZ}'; cp -r '{script.parent}'/*/app . 2>/dev/null; "
                                         f"{sys.executable} -m app"], start_new_session=True)
        else:
            subprocess.Popen([sys.executable, "-m", "app"], cwd=str(RAIZ), start_new_session=True)
    os._exit(0)


# ------------------------------------------------------------------ restauración de respaldos

def respaldos_disponibles(session):
    from .respaldo import carpeta_destino
    try:
        carpeta = carpeta_destino(session)
        if not carpeta.exists():
            return []
        return sorted(carpeta.glob("respaldo_*.zip"), reverse=True)[:30]
    except (OSError, ValueError):  # carpeta configurada con un nombre inválido o demasiado largo
        return []


def validar_respaldo(contenido_zip: bytes):
    """Comprueba que el ZIP esté sano y que contabilidad.db sea una base SQLite íntegra del programa."""
    try:
        z = zipfile.ZipFile(io.BytesIO(contenido_zip))
    except zipfile.BadZipFile:
        raise ValueError("El archivo no es un ZIP válido.") from None
    with z:
        if "contabilidad.db" not in z.namelist():
            raise ValueError("El archivo no es un respaldo del programa (no contiene contabilidad.db).")
        try:
            danado = z.testzip()
        except Exception:  # noqa: BLE001 — cifrado, compresión no soportada, truncado
            danado = "contabilidad.db"
        if danado:
            raise ValueError(f"El respaldo está dañado (archivo {danado}); use otro respaldo.")
        try:
            base = z.read("contabilidad.db")
        except Exception:  # noqa: BLE001
            raise ValueError("No se pudo leer contabilidad.db dentro del respaldo.") from None
    if not base.startswith(b"SQLite format 3\x00"):
        raise ValueError("contabilidad.db dentro del respaldo no es una base de datos SQLite.")
    with tempfile.TemporaryDirectory() as tmp:
        ruta = Path(tmp) / "verificar.db"
        ruta.write_bytes(base)
        try:
            con = sqlite3.connect(str(ruta))  # copia privada: sin URI (un '#' o '?' en la ruta temporal la rompería)
            try:
                estado = con.execute("PRAGMA integrity_check").fetchone()[0]
                tablas = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            finally:
                con.close()
        except sqlite3.Error as e:
            raise ValueError(f"La base de datos del respaldo no se puede abrir: {e}") from None
    if estado != "ok":
        raise ValueError(f"La base de datos del respaldo está dañada ({estado}).")
    if "cuentas" not in tablas or "config" not in tablas:
        raise ValueError("La base de datos del respaldo no es de este programa (faltan sus tablas).")


def programar_restauracion(contenido_zip: bytes):
    """Valida el ZIP y lo deja en la carpeta de datos; se aplica al siguiente arranque (con la base cerrada)."""
    validar_respaldo(contenido_zip)
    (config.DATOS_DIR / ARCHIVO_RESTAURAR).write_bytes(contenido_zip)


def aplicar_restauracion_pendiente():
    """Se llama antes de abrir la base: si hay un respaldo programado, conserva la base actual y lo restaura."""
    pendiente = config.DATOS_DIR / ARCHIVO_RESTAURAR
    if not pendiente.exists():
        return None
    try:
        validar_respaldo(pendiente.read_bytes())
    except ValueError as e:
        # Nunca se aparta la base actual por un respaldo que no sirve: se descarta el pendiente y se sigue.
        pendiente.rename(config.DATOS_DIR / f"restaurar_rechazado_{datetime.now():%Y%m%d_%H%M%S}.zip")
        print(f"[restaurar] respaldo rechazado: {e}")
        return None
    marca = datetime.now().strftime("%Y%m%d_%H%M%S")
    if config.DB_PATH.exists():
        # Integra el WAL en el archivo principal antes de apartarlo, para que la copia quede completa.
        con = sqlite3.connect(config.DB_PATH)
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.close()
        config.DB_PATH.rename(config.DATOS_DIR / f"contabilidad_antes_de_restaurar_{marca}.db")
    for sufijo in ("-wal", "-shm"):
        extra = Path(str(config.DB_PATH) + sufijo)
        if extra.exists():
            extra.unlink()
    with zipfile.ZipFile(pendiente) as z:
        z.extract("contabilidad.db", config.DATOS_DIR)
        for n in z.namelist():
            if n.startswith("adjuntos/") and not n.endswith("/"):
                z.extract(n, config.DATOS_DIR)
    pendiente.unlink()
    return marca


# ------------------------------------------------------------------ acceso desde la red local

def clave_secreta():
    """Clave de sesión persistente (necesaria para que el inicio de sesión sobreviva a reinicios)."""
    archivo = config.DATOS_DIR / "clave.secreta"
    if archivo.exists() and os.name != "nt":
        try:
            os.chmod(archivo, 0o600)  # instalaciones anteriores la crearon con los permisos por defecto
        except OSError:
            pass
    if not archivo.exists():
        # Solo legible por el usuario (en Windows los permisos POSIX no aplican; la carpeta ya es del usuario).
        fd = os.open(archivo, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32))
    return archivo.read_text().strip()


class _IntentosAcceso:
    """Freno a la fuerza bruta en /acceso: tras 5 fallos seguidos desde una IP, 15 minutos de espera."""
    MAXIMO, ESPERA = 5, 15 * 60

    def __init__(self):
        self._fallos = {}

    def bloqueado(self, ip):
        n, ultimo = self._fallos.get(ip, (0, 0.0))
        if n >= self.MAXIMO and time.monotonic() - ultimo < self.ESPERA:
            return True
        if n >= self.MAXIMO:
            self._fallos.pop(ip, None)  # la espera ya pasó
        return False

    def fallo(self, ip):
        n, _ = self._fallos.get(ip, (0, 0.0))
        self._fallos[ip] = (n + 1, time.monotonic())
        if len(self._fallos) > 1000:
            ahora = time.monotonic()
            # Los bloqueos vigentes nunca se podan (si no, bastaría inundar la tabla desde otras IP para liberarlos)
            bloqueados = {ip: v for ip, v in self._fallos.items() if v[0] >= self.MAXIMO and ahora - v[1] < self.ESPERA}
            resto = sorted((kv for kv in self._fallos.items() if kv[0] not in bloqueados), key=lambda kv: kv[1][1])
            self._fallos = {**dict(resto[-500:]), **bloqueados}

    def limpiar(self, ip):
        self._fallos.pop(ip, None)


intentos_acceso = _IntentosAcceso()


def acceso_red_activo(session):
    return contab.config(session, "acceso_red", "no") == "si" and bool(contab.config(session, "clave_acceso"))


def ip_local():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def es_local(direccion: str) -> bool:
    return direccion in ("127.0.0.1", "::1", "localhost")


def host_permitido(request) -> bool:
    """Protección contra DNS rebinding: una página web cuyo dominio se hace apuntar a 127.0.0.1 llega con su propio
    nombre en el encabezado Host (y Origin coincide con él). Solo se aceptan nombres que un sitio externo no controla:
    localhost, una dirección IP escrita como tal (127.0.0.1, ::1 o la IP del equipo en la red, como la muestra
    Configuración) y, con el acceso en red activado, el nombre de este computador."""
    import ipaddress
    from urllib.parse import urlsplit
    try:
        nombre = urlsplit("//" + (request.host or "")).hostname
    except ValueError:
        return False
    if not nombre:
        return False
    if nombre == "localhost":
        return True
    try:
        ipaddress.ip_address(nombre)
        return True
    except ValueError:
        pass
    equipo = socket.gethostname().lower()
    if nombre not in (equipo, f"{equipo}.local", f"{equipo}.lan"):
        return False
    from .db import Session
    return acceso_red_activo(Session())


def huella_clave(session, secreto) -> str:
    """Huella de la clave de acceso en red guardada en la sesión del equipo remoto: si la clave cambia, las sesiones
    abiertas con la anterior dejan de valer. También dejan de valer al desactivar el acceso en red
    (`version_acceso`, ver cerrar_sesiones_red): volver a activarlo con la misma clave no las revive."""
    import hashlib
    import hmac
    clave = contab.config(session, "clave_acceso", "") or ""
    version = contab.config(session, "version_acceso", "0") or "0"
    return hmac.new(str(secreto).encode("utf-8"), f"{version}\x00{clave}".encode("utf-8"),
                    hashlib.sha256).hexdigest()[:32]


def cerrar_sesiones_red(session):
    """Invalida las sesiones abiertas desde otros equipos (cambia la huella de huella_clave)."""
    try:
        version = int(contab.config(session, "version_acceso", "0") or 0)
    except ValueError:
        version = 0
    contab.set_config(session, "version_acceso", str(version + 1))


def misma_origen(request) -> bool:
    """Protección CSRF sin tokens: un formulario enviado desde otra página web trae Origin/Referer ajenos."""
    origen = request.headers.get("Origin") or request.headers.get("Referer")
    if not origen:
        return True  # navegadores modernos siempre envían Origin en POST entre sitios
    from urllib.parse import urlsplit
    return urlsplit(origen).netloc == request.host
