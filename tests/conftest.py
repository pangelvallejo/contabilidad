import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))


@pytest.fixture()
def app(tmp_path):
    from app import create_app
    from app.db import Session
    aplicacion = create_app(tmp_path / "datos")
    aplicacion.config["TESTING"] = True
    yield aplicacion
    Session.remove()


@pytest.fixture()
def cliente_web(app):
    return app.test_client()


@pytest.fixture()
def s(app):
    """La sesión del hilo (el mismo objeto que usan las rutas): con transacciones BEGIN IMMEDIATE, dos sesiones
    abiertas en el mismo hilo se bloquearían entre sí."""
    from app.db import Session
    return Session


@pytest.fixture
def sin_2027(monkeypatch):
    """El programa como estaba antes de publicarse las normas de 2027: solo anunciadas."""
    from app import config
    for tabla in (config.UVT, config.SMMLV, config.AUXILIO_TRANSPORTE):
        monkeypatch.delitem(tabla, 2027)
    monkeypatch.setitem(config.PROPUESTOS, 2027, {
        "uvt": (55673, "Proyecto de resolución"), "smmlv": (1927746, "Falta el decreto"),
        "auxilio_transporte": (294254, "Falta el decreto")})
