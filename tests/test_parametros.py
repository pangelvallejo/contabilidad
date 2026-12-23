"""UVT, salario mínimo, subsidio de transporte y tablas del SIMPLE por año (app/parametros.py)."""
from datetime import date
from decimal import Decimal as D

import pytest

from app import config, contab, impuestos, nomina, parametros
from app.models import Empleado, NominaEmpleado, Tercero
from app.routes.inicio import alertas


def _guardar(cliente_web, s, anio=2027, **datos):
    t = cliente_web.post(f"/configuracion/anio/{anio}", data=datos, follow_redirects=True).data.decode()
    s.expire_all()
    return t


def _empleado(s, salario, documento="10000001", integral=False):
    e = Empleado(tercero=Tercero(nit=documento, nombre=f"EMPLEADO {documento}", es_empleado=True), salario=D(salario),
                 salario_integral=integral)
    s.add(e)
    s.commit()
    return e.id


def _ingreso(s, fecha, valor):
    contab.guardar_asiento(s, origen=None, tipo="AJ", fecha=fecha, descripcion="Honorarios ficticios", tercero_id=None,
                           lineas=[("110505", valor, 0, None, None), ("415595", 0, valor, None, None)])
    s.commit()


def test_provisional_hasta_confirmar(cliente_web, s):
    assert parametros.valor(s, "uvt", 2027) == (D(52374), "provisional", 2026)
    assert parametros.valor(s, "uvt", 2026) == (D(52374), "programa", 2026)
    assert impuestos.uvt(2024) == 47065 and impuestos.uvt(2025, s) == 49799
    assert parametros.pendientes(s, 2027) == ["uvt", "smmlv", "auxilio_transporte"] and not parametros.pendientes(s, 2026)
    t = cliente_web.get("/configuracion/anio/2027").data.decode()
    assert "55.673" in t and "1.927.746" in t and "294.254" in t and "sin sanción conocida" in t
    assert impuestos.uvt(2027, s) == 52374 and nomina.smmlv(s, 2027) == 1750905  # lo propuesto no se usa
    _guardar(cliente_web, s, valor_uvt="55.673", valor_smmlv="1.927.746")  # sin marcar no se guarda
    assert impuestos.uvt(2027, s) == 52374
    _guardar(cliente_web, s, valor_uvt="55.673", ok_uvt="on", valor_smmlv="1")
    assert parametros.valor(s, "uvt", 2027) == (D(55673), "confirmado", 2027)
    assert parametros.pendientes(s, 2027) == ["smmlv", "auxilio_transporte"]
    assert parametros.valor(s, "uvt", 2028) == (D(55673), "provisional", 2027)
    _guardar(cliente_web, s, quitar="uvt")
    assert parametros.valor(s, "uvt", 2027) == (D(52374), "provisional", 2026)


@pytest.mark.parametrize("malo", ["0", "-5", "abc", ""])
def test_rechaza_valores_invalidos_sin_guardar_nada(cliente_web, s, malo):
    t = _guardar(cliente_web, s, valor_uvt="55.673", ok_uvt="on", valor_smmlv=malo, ok_smmlv="on")
    assert "No se guardó nada" in t and parametros.pendientes(s, 2027) == ["uvt", "smmlv", "auxilio_transporte"]


def test_2026_no_cambia_y_la_reforma_no_rige(cliente_web, s, monkeypatch):
    for mes, valor in ((1, 60_000_000), (3, 140_000_000), (5, 300_000_000), (9, 45_000_000), (11, 900_000_000)):
        _ingreso(s, date(2026, mes, 15), valor)
    def cifras():
        return ([(r.tarifa, r.anticipo_simple) for r in (impuestos.recibo_2593(s, 2026, b) for b in range(1, 7))],
                impuestos.declaracion_simple(s, 2026))
    antes = cifras()
    assert [t for t, _ in antes[0]] == [D("0.073"), D("0.12"), D("0.145"), D("0.059"), D("0.059"), D("0.145")]
    assert antes[1].tarifa == D("0.12") and not antes[1].supera_limite
    _guardar(cliente_web, s, valor_uvt="55.673", ok_uvt="on")
    assert cifras() == antes
    for f in (parametros.simple_tabla_anual, parametros.simple_tabla_bimestral, parametros.simple_limite):
        assert f(2027) == f(2026) == f(2023)
    assert parametros.simple_limite(2027) == 100000 and not config.REFORMA_2026["activa"]
    monkeypatch.setitem(config.REFORMA_2026, "activa", True)
    assert parametros.simple_limite(2027) == 100000  # falta además cotejar la ley publicada
    monkeypatch.setitem(config.REFORMA_2026, "verificada", True)
    assert parametros.simple_limite(2027) == 130000 and parametros.simple_limite(2026) == 100000


def test_actualizar_conserva_la_uvt_de_los_anios_anteriores(cliente_web, s):
    _ingreso(s, date(2025, 3, 10), 51_000_000)  # 974 UVT de 2026 y 1.024 de 2025: cambia de tarifa
    assert impuestos.recibo_2593(s, 2025, 2).tarifa == D("0.073")
    assert parametros.conservar_uvt_anteriores(s) == [2025]
    s.commit()
    assert parametros.valor(s, "uvt", 2025) == (D(52374), "provisional", 2026)
    assert impuestos.recibo_2593(s, 2025, 2).tarifa == D("0.059")
    t = cliente_web.get("/impuestos/simple?anio=2025").data.decode()
    assert "Calculado con la UVT de 2026: la de 2025 no está confirmada" in t
    assert "49.799" in cliente_web.get("/configuracion/anio/2025").data.decode()
    _guardar(cliente_web, s, 2025, valor_uvt="49.799", ok_uvt="on")
    assert impuestos.recibo_2593(s, 2025, 2).tarifa == D("0.073")
    _guardar(cliente_web, s, 2025, quitar="uvt")
    assert parametros.valor(s, "uvt", 2025) == (D(49799), "programa", 2025)


def test_avisos_solo_cuando_es_provisional(cliente_web, s):
    for ruta in ("/impuestos/simple", "/impuestos/f260", "/informes/regimenes"):
        assert "Calculado con la UVT de 2026" in cliente_web.get(f"{ruta}?anio=2027").data.decode(), ruta
        assert "Calculado con la UVT" not in cliente_web.get(f"{ruta}?anio=2026").data.decode(), ruta
    def textos(hoy):
        return " | ".join(t for _, t, _, _ in alertas(s, hoy))
    assert "sin confirmar" not in textos(date(2026, 11, 30))
    assert "Valores de 2027 sin confirmar: UVT" in textos(date(2026, 12, 1)) and "Salario" not in textos(date(2026, 12, 1))
    _empleado(s, "2500000")
    assert "UVT, Salario mínimo mensual, Subsidio de transporte" in textos(date(2027, 5, 1))
    _guardar(cliente_web, s, ok_uvt="on", valor_uvt="55.673", ok_smmlv="on", valor_smmlv="1.927.746",
             ok_auxilio_transporte="on", valor_auxilio_transporte="294.254")
    assert "sin confirmar" not in textos(date(2027, 5, 1))
    assert "Calculado con la UVT" not in cliente_web.get("/impuestos/f260?anio=2027").data.decode()


def test_nomina_con_valores_provisionales_pide_confirmacion(cliente_web, s):
    e = _empleado(s, "2500000")
    t = cliente_web.post("/nomina/nuevo", data={"periodo": "2027-01"}, follow_redirects=True).data.decode()
    assert s.query(NominaEmpleado).count() == 0 and "no están confirmados" in t and 'name="usar_provisionales"' in t
    cliente_web.post("/nomina/2027-01", data={"accion": "agregar_empleado", "empleado_id": e})
    assert s.query(NominaEmpleado).count() == 0
    cliente_web.post("/nomina/nuevo", data={"periodo": "2027-01", "usar_provisionales": "on"})
    assert s.query(NominaEmpleado).count() == 1
    _guardar(cliente_web, s, ok_smmlv="on", valor_smmlv="1.927.746", ok_auxilio_transporte="on",
             valor_auxilio_transporte="294.254")
    cliente_web.post("/nomina/nuevo", data={"periodo": "2027-02"})
    assert s.query(NominaEmpleado).count() == 2


def test_salarios_bajo_el_minimo_solo_los_marcados(cliente_web, s):
    ids = [_empleado(s, "1750905", "10000001"), _empleado(s, "1750905", "10000002"), _empleado(s, "5000000", "10000003"),
           _empleado(s, "23000000", "10000004", integral=True)]
    cliente_web.post("/nomina/nuevo", data={"periodo": "2026-12"})
    assert "inferior al mínimo" not in cliente_web.get("/configuracion/anio/2027").data.decode()
    t = _guardar(cliente_web, s, ok_smmlv="on", valor_smmlv="1.927.746")
    assert "inferior al mínimo de 2027" in t and t.count("Subir el salario") == 3 and "EMPLEADO 10000003" not in t
    assert s.get(Empleado, ids[0]).salario == 1750905  # confirmar el mínimo no cambia salarios
    _guardar(cliente_web, s, **{f"empleado_{ids[0]}": "on", f"empleado_{ids[2]}": "on"})
    assert [s.get(Empleado, i).salario for i in ids] == [1927746, 1750905, 5000000, 23000000]
    assert {n.salario for n in s.query(NominaEmpleado)} == {1750905, 5000000, 23000000}


def test_configuracion_enlaza_y_rechaza_anios_absurdos(cliente_web):
    anio = date.today().year
    t = cliente_web.get("/configuracion/").data.decode()
    assert f"/configuracion/anio/{anio}" in t and f"Preparar {anio + 1}" in t
    assert cliente_web.get("/configuracion/anio/1800").status_code == 404
