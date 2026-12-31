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


def test_valores_de_2027(cliente_web, s):
    assert [parametros.valor(s, c, 2027) for c in parametros.TABLAS] == [
        (D(55673), "programa", 2027), (D(1927746), "programa", 2027), (D(294254), "programa", 2027)]
    assert parametros.pendientes(s, 2027) == [] and parametros.uvt_provisional(s, 2028) == 2027
    t = cliente_web.get("/configuracion/anio/2027").data.decode()
    for texto in ("55.673", "1.927.746", "294.254", "Resolución DIAN 000045 de 2026", "Decreto 1985 de 2026",
                  "Decreto 1986 de 2026", "130.000 UVT", "Ley 2646 de 2026", "Del programa"):
        assert texto in t, texto
    assert "Provisional" not in t and "Ley 2646" not in cliente_web.get("/configuracion/anio/2026").data.decode()
    # lo que el usuario ya hubiera guardado manda, y se señala si no es el de la norma
    t = _guardar(cliente_web, s, valor_uvt="55.000", ok_uvt="on", valor_smmlv="1.927.746", ok_smmlv="on")
    assert impuestos.uvt(2027, s) == 55000 and t.count("Distinto del de la norma") == 1 and "Confirmado</span>" in t
    _guardar(cliente_web, s, quitar="uvt")
    assert parametros.valor(s, "uvt", 2027) == (D(55673), "programa", 2027)


def test_provisional_hasta_confirmar(cliente_web, s, sin_2027):
    assert parametros.valor(s, "uvt", 2027) == (D(52374), "provisional", 2026)
    assert parametros.valor(s, "uvt", 2026) == (D(52374), "programa", 2026)
    assert impuestos.uvt(2024) == 47065 and impuestos.uvt(2025, s) == 49799
    assert parametros.pendientes(s, 2027) == ["uvt", "smmlv", "auxilio_transporte"] and not parametros.pendientes(s, 2026)
    t = cliente_web.get("/configuracion/anio/2027").data.decode()
    assert "55.673" in t and "1.927.746" in t and "294.254" in t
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
def test_rechaza_valores_invalidos_sin_guardar_nada(cliente_web, s, malo, sin_2027):
    t = _guardar(cliente_web, s, valor_uvt="55.673", ok_uvt="on", valor_smmlv=malo, ok_smmlv="on")
    assert "No se guardó nada" in t and parametros.pendientes(s, 2027) == ["uvt", "smmlv", "auxilio_transporte"]


MESES_Y_VALORES = ((1, 60_000_000), (3, 140_000_000), (5, 300_000_000), (9, 45_000_000), (11, 900_000_000))


def _tarifas(s, anio):
    return [impuestos.recibo_2593(s, anio, b).tarifa for b in range(1, 7)]


def test_la_ley_2646_no_cambia_2026(cliente_web, s):
    for mes, valor in MESES_Y_VALORES:
        _ingreso(s, date(2026, mes, 15), valor)
    assert _tarifas(s, 2026) == [D("0.073"), D("0.12"), D("0.145"), D("0.059"), D("0.059"), D("0.145")]
    dec = impuestos.declaracion_simple(s, 2026)
    assert dec.tarifa == D("0.12") and not dec.supera_limite
    _ingreso(s, date(2026, 12, 15), 4_000_000_000)  # 103.963 UVT
    dec = impuestos.declaracion_simple(s, 2026)
    assert dec.tarifa == D("0.145") and dec.supera_limite and _tarifas(s, 2026)[5] == D("0.145")
    assert parametros.simple_limite(2026) == parametros.simple_limite(2023) == 100000
    t = cliente_web.get("/impuestos/simple?anio=2026").data.decode()
    assert "Ley 2155 de 2021" in t and "Ley 2646" not in t and "100.000 UVT" in t


def test_simple_de_2027_con_la_ley_2646(cliente_web, s):
    # Límites de cada tramo, igual o superior al anterior e inferior al siguiente (arts. 72 y 75 de la ley)
    for tabla, casos in ((parametros.simple_tabla_anual(2027), ((0, "0.059"), (6000, "0.073"), (15000, "0.12"), (30000, "0.145"),
                                                               (99999, "0.145"), (100000, "0.16"), (129999, "0.16"))),
                         (parametros.simple_tabla_bimestral(2027), ((999, "0.059"), (1000, "0.073"), (2500, "0.12"), (5000, "0.145"),
                                                                    (16665, "0.145"), (16666, "0.16"), (21665, "0.16"), (40000, "0.16")))):
        for uvt, esperada in casos:
            assert impuestos.tarifa(D(uvt) * 55673, 2027, tabla) == D(esperada), uvt
    _ingreso(s, date(2027, 12, 15), 55673 * 129_999)
    dec = impuestos.declaracion_simple(s, 2027)
    assert dec.tarifa == D("0.16") and not dec.supera_limite and _tarifas(s, 2027)[5] == D("0.16")
    _ingreso(s, date(2027, 12, 16), 55673)
    assert impuestos.declaracion_simple(s, 2027).supera_limite  # 130.000 UVT: deben ser inferiores
    for ruta in ("simple", "f260"):
        t = cliente_web.get(f"/impuestos/{ruta}?anio=2027").data.decode()
        assert "art. 75 de la Ley 2646 de 2026" in t and "130.000 UVT" in t and "Sentencia C-540" not in t, ruta
    assert "el 50 % de lo pagado" in cliente_web.get("/informes/regimenes?anio=2027").data.decode()
    assert "Ley 2646" not in cliente_web.get("/informes/regimenes?anio=2026").data.decode()


def test_el_tablero_recuerda_subir_los_salarios_al_minimo(cliente_web, s):
    def textos(hoy):
        return " | ".join(t for _, t, _, _ in alertas(s, hoy))
    e = _empleado(s, "1750905")
    _empleado(s, "5000000", "10000002")
    assert "inferior al mínimo" not in textos(date(2026, 11, 30))
    assert "1 empleado con salario inferior al mínimo de 2027" in textos(date(2026, 12, 31))
    assert "1 empleado con salario inferior al mínimo de 2027" in textos(date(2027, 2, 1))
    _guardar(cliente_web, s, **{f"empleado_{e}": "on"})
    assert s.get(Empleado, e).salario == 1927746 and "inferior al mínimo" not in textos(date(2027, 2, 1))
    # de marzo en adelante puede ser jornada parcial, y quien se retiró en 2026 no cuenta para 2027
    parcial = s.get(Empleado, _empleado(s, "950000", "10000003"))
    assert "1 empleado con" in textos(date(2027, 2, 1)) and "inferior al mínimo" not in textos(date(2027, 3, 1))
    parcial.fecha_retiro = date(2026, 11, 30)
    s.commit()
    assert "inferior al mínimo" not in textos(date(2027, 1, 15))


def test_un_valor_guardado_distinto_del_de_la_norma_se_avisa(cliente_web, s):
    def textos(hoy):
        return " | ".join(t for _, t, _, _ in alertas(s, hoy))
    assert "Valores de 2027: Decreto 1985 de 2026 y Decreto 1986 de 2026." in cliente_web.get("/nomina/?anio=2027").data.decode()
    _guardar(cliente_web, s, valor_uvt="52.374", ok_uvt="on", valor_smmlv="1.927.746", ok_smmlv="on")
    assert "Valores de 2027 distintos de los de la norma: UVT" in textos(date(2027, 1, 5))
    _guardar(cliente_web, s, quitar="uvt", valor_smmlv="1.927.746")
    assert "distintos de los de la norma" not in textos(date(2027, 1, 5))
    _guardar(cliente_web, s, valor_smmlv="1.900.000", ok_smmlv="on")
    assert "Decreto 1985" not in cliente_web.get("/nomina/?anio=2027").data.decode()


def test_avisos_de_nomina_de_2027(cliente_web, s):
    e = _empleado(s, "6000000")
    for periodo, retencion in (("2026-12", False), ("2027-01", True)):  # 78 UVT de 2026 y 74 de 2027
        cliente_web.post("/nomina/nuevo", data={"periodo": periodo})
        n = s.query(NominaEmpleado).filter_by(periodo=periodo).one()
        t = cliente_web.get(f"/nomina/{periodo}").data.decode()
        assert nomina.requiere_retencion(s, n) == retencion == ("pagos desde 65 UVT" in t), periodo
        assert ("devenga más de tres salarios mínimos" in t) == (periodo >= "2027"), periodo
    # 6.000.000 son 3,1 mínimos: 4,5 %. Al corregir el descuento el aviso se quita
    assert "el 4,5 % de su base de cotización, unos $ 270.000" in t and "la nómina tiene $ 240.000" in t
    cliente_web.post("/nomina/2027-01", data={"accion": "editar", "nomina_id": n.id, "dias": "30", "salario": "6.000.000",
                                              "salud": "270.000", "pension": "240.000"})
    assert "devenga más de tres" not in cliente_web.get("/nomina/2027-01").data.decode()
    s.get(Empleado, e).salario = 3 * 1927746
    s.commit()
    cliente_web.post("/nomina/nuevo", data={"periodo": "2027-02"})
    assert "devenga más de tres" not in cliente_web.get("/nomina/2027-02").data.decode()


def test_sobretasa_del_ordinario_se_advierte(cliente_web, s):
    _ingreso(s, date(2027, 1, 15), 200_000_000)
    def pagina(corte):
        return cliente_web.get(f"/informes/regimenes?anio=2027&corte={corte}").data.decode()
    assert "sobretasa" not in pagina("2027-12-31")
    _ingreso(s, date(2027, 1, 16), 2_300_000_000)
    from app import informes, parametros
    c = informes.comparar_regimenes(s, 2027, date(2027, 12, 31))
    assert c["tarifa_renta"] == D("0.40") and c["renta"] == contab.redondear(c["utilidad"] * D("0.4"), "1")
    assert "incluye la sobretasa de 5 puntos" in pagina("2027-12-31")
    # En el margen de indiferencia los dos cuestan lo mismo o, si cae en el salto, es el del umbral de 38.000 UVT
    assert c["margen_indiferencia"] is not None and c["diferencia"] == c["ordinario"] - c["simple"]
    _ingreso(s, date(2029, 1, 15), 2_500_000_000)
    c = informes.comparar_regimenes(s, 2029, date(2029, 12, 31))
    assert c["tarifa_renta"] == D("0.35") and c["sobretasa_posible"] == contab.redondear(c["utilidad"] / 20, "1") > 0
    assert parametros.valor(s, "uvt", 2029)[1] == "provisional"


def test_indiferencia_con_sobretasa(s, monkeypatch):
    """El margen de indiferencia, puesto en la fórmula del ordinario, da el costo del SIMPLE a ambos lados del umbral."""
    from app import informes
    _ingreso(s, date(2027, 1, 15), 6_500_000_000)
    c = informes.comparar_regimenes(s, 2027, date(2027, 12, 31))
    umbral, renta = 38000 * 55673, (c["simple"] - c["ica"]) / D("0.40")
    assert renta > umbral  # con estos ingresos la igualdad cae sobre el umbral: se despeja con 40 %
    assert c["margen_indiferencia"] == informes._pct(renta, c["ingresos"])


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


def test_avisos_solo_cuando_es_provisional(cliente_web, s, sin_2027):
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


def test_nomina_con_valores_provisionales_pide_confirmacion(cliente_web, s, sin_2027):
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


def test_salarios_bajo_el_minimo_solo_los_marcados(cliente_web, s, sin_2027):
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


@pytest.mark.parametrize("salario,integral,dias,esperado", [
    (3 * 1927746, False, 30, None), (6_000_000, False, 30, ("4.5", 270_000)), (8_000_000, False, 30, ("5.5", 440_000)),
    (4_000_000, False, 15, ("5.5", 220_000)), (26_000_000, True, 30, ("5.5", 1_001_000)),
    (25_000_000, False, 30, ("6", 1_500_000)), (60_000_000, False, 30, ("6.5", 3_132_600))])
def test_salud_del_trabajador_desde_2027(s, salario, integral, dias, esperado):
    n = NominaEmpleado(periodo="2027-01", dias=dias, salario=D(salario),
                       empleado=Empleado(salario=D(salario), salario_integral=integral))
    r = nomina.salud_trabajador_2027(s, n)
    assert r == (esperado and (D(esperado[0]), D(esperado[1])))
    n.periodo = "2026-12"
    assert nomina.salud_trabajador_2027(s, n) is None
