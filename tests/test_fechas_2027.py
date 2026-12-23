"""El F300 y el F260 del año gravable 2026 quedaban en el calendario después de su vencimiento (hasta la 1.7.0)."""
from datetime import date

from app import seed
from app.models import Vencimiento

F300, F260 = "Declaración anual consolidada de IVA (F300)", "Declaración anual SIMPLE (F260)"


def _v(s, obligacion):
    return s.query(Vencimiento).filter_by(obligacion=obligacion, periodo="Año gravable 2026").one()


def test_calendario_nuevo_trae_las_fechas_corregidas(cliente_web, s):
    assert _v(s, F300).fecha == date(2027, 2, 18) and _v(s, F260).fecha == date(2027, 4, 20)
    assert "21 de abril" in _v(s, F260).notas


def test_corrige_las_bases_anteriores_una_sola_vez(cliente_web, s):
    _v(s, F300).fecha, _v(s, F260).fecha = date(2027, 2, 19), date(2027, 4, 23)
    s.commit()
    assert seed.corregir_fechas_2027(s) == 2 and seed.corregir_fechas_2027(s) == 0
    assert _v(s, F300).fecha == date(2027, 2, 18) and _v(s, F260).fecha == date(2027, 4, 20)


def test_no_toca_lo_editado_ni_lo_cumplido(cliente_web, s):
    _v(s, F300).fecha = date(2027, 2, 16)  # la editó el usuario
    _v(s, F260).fecha, _v(s, F260).cumplido = date(2027, 4, 23), True
    s.commit()
    assert seed.corregir_fechas_2027(s) == 0
    assert _v(s, F300).fecha == date(2027, 2, 16) and _v(s, F260).fecha == date(2027, 4, 23)
