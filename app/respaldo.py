"""Copias de seguridad automáticas (por defecto en la carpeta de OneDrive)."""
import os
import sqlite3
import tempfile
import threading
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from . import config
from .db import soltar_bloqueo

_lock = threading.Lock()


def carpeta_por_defecto() -> Path:
    for var in ("OneDriveCommercial", "OneDriveConsumer", "OneDrive"):
        if os.environ.get(var):
            return Path(os.environ[var]) / "Respaldos Contabilidad Angel Lecompte"
    onedrive = Path.home() / "OneDrive"
    if onedrive.exists():
        return onedrive / "Respaldos Contabilidad Angel Lecompte"
    return config.DATOS_DIR / "respaldos"


def carpeta_destino(session) -> Path:
    from .contab import config as cfg
    return Path(cfg(session, "carpeta_respaldo") or carpeta_por_defecto())


def crear_respaldo(session) -> Path:
    from .contab import config as cfg, set_config
    with _lock:
        destino = carpeta_destino(session)
        try:
            conservar = max(1, int(cfg(session, "respaldos_a_conservar", "30")))
        except ValueError:
            conservar = 30
        soltar_bloqueo(session)  # copiar y comprimir los soportes puede tardar: sin retener la base mientras tanto
        destino.mkdir(parents=True, exist_ok=True)
        nombre = destino / f"respaldo_{datetime.now():%Y%m%d_%H%M%S}.zip"
        with tempfile.TemporaryDirectory() as tmp:
            copia = Path(tmp) / "contabilidad.db"
            origen = sqlite3.connect(config.DB_PATH)
            dest = sqlite3.connect(copia)
            with dest:
                origen.backup(dest)
            dest.close()
            origen.close()
            temporal = nombre.with_suffix(".zip.tmp")  # se renombra al final: nunca queda un .zip a medio escribir
            with zipfile.ZipFile(temporal, "w", zipfile.ZIP_DEFLATED) as z:
                z.write(copia, "contabilidad.db")
                if config.ADJUNTOS_DIR.exists():
                    for f in config.ADJUNTOS_DIR.rglob("*"):
                        if f.is_file():
                            z.write(f, Path("adjuntos") / f.relative_to(config.ADJUNTOS_DIR))
            temporal.replace(nombre)
        for viejo in sorted(destino.glob("respaldo_*.zip.tmp")):
            viejo.unlink(missing_ok=True)
        for viejo in sorted(destino.glob("respaldo_*.zip"))[:-conservar]:
            viejo.unlink(missing_ok=True)
        set_config(session, "ultimo_respaldo", datetime.now().isoformat(timespec="seconds"))
        session.commit()
        return nombre


def respaldo_pendiente(session, horas=24) -> bool:
    from .contab import config as cfg
    ultimo = cfg(session, "ultimo_respaldo")
    if not ultimo:
        return True
    return datetime.now() - datetime.fromisoformat(ultimo) > timedelta(hours=horas)
