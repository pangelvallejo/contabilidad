"""Calendario calculado con el NIT (app/calendario.py) y su paso a la base."""
from datetime import date
from decimal import Decimal as D

from app import calendario as c
from app import contab, impuestos
from app.models import Empleado, PagoImpuesto, PlanillaPila, Tercero, Vencimiento
from app.routes.inicio import alertas

NIT = "900000077"


def _fechas(nit, anio, bimestres=range(1, 7)):
    return [c.recibo_2593(nit, anio, b).fecha for b in bimestres]


def _limpiar(s, nit=NIT):
    """Base sin el calendario del año que dejó el arranque, que depende de la fecha en que corre la prueba."""
    for v in s.query(Vencimiento).filter(Vencimiento.norma.isnot(None), Vencimiento.periodo != "Año gravable 2026",
                                         Vencimiento.periodo.notlike("Bimestre 6 %2026")):
        s.delete(v)
    s.query(Vencimiento).filter_by(obligacion=c.EXOGENA).delete()
    for anio in range(2027, 2100):
        if contab.config(s, f"calendario_generado_{anio}"):
            contab.set_config(s, f"calendario_generado_{anio}", "")
    contab.set_config(s, "empresa_nit", nit)
    for v in s.query(Vencimiento).filter(Vencimiento.fecha >= date(2027, 1, 1)):
        v.cumplido = False
    c.marcar_calculadas(s)
    s.commit()


def _v(s, obligacion, periodo):
    return s.query(Vencimiento).filter_by(obligacion=obligacion, periodo=periodo).one_or_none()


def _empleado(s, ingreso=None):
    t = Tercero(nit="10000001", nombre="EMPLEADO FICTICIO", es_empleado=True)
    s.add(Empleado(tercero=t, salario=D("2000000"), fecha_ingreso=ingreso))
    s.commit()


# ------------------------------------------------------------------ reglas

def test_festivos():
    assert c.pascua(2027) == date(2027, 3, 28) and c.pascua(2026) == date(2026, 4, 5)
    f27 = c.festivos(2027)
    assert {date(2027, 7, 12), date(2027, 3, 22), date(2027, 3, 25), date(2027, 5, 10), date(2027, 5, 31),
            date(2027, 6, 7), date(2027, 7, 5), date(2027, 11, 1), date(2027, 11, 15)} <= f27 and len(f27) == 19
    assert date(2025, 7, 9) not in c.festivos(2025) and date(2025, 7, 14) not in c.festivos(2025)
    assert c.dia_civico(2026) == date(2026, 4, 17) and c.dia_civico(2027) == date(2027, 4, 16)


def test_recibos_2593_del_digito_7():
    assert _fechas(NIT, 2026, (1, 2, 4, 5, 6)) == [date(2026, 5, 21), date(2026, 6, 19), date(2026, 9, 17),
                                                   date(2026, 11, 20), date(2027, 1, 21)]
    assert c.dia_habil(2026, 7, 13) == date(2026, 7, 21)
    assert c.dia_habil(2026, 7, 13, nueve_de_julio=False) == date(2026, 7, 17)
    assert _fechas(NIT, 2027) == [date(2027, 5, 20), date(2027, 6, 18), date(2027, 7, 22), date(2027, 9, 17),
                                  date(2027, 11, 19), date(2028, 1, 20)]
    assert "21 de julio" in c.recibo_2593(NIT, 2027, 3).nota and c.recibo_2593(NIT, 2027, 1).nota is None


def test_declaraciones_anuales():
    assert c.f300(NIT, 2027).fecha == date(2027, 2, 18) and c.f300(NIT, 2026).fecha == date(2026, 2, 19)
    # 2026, con el día cívico: del 20 al 24 de abril; en 2027 se avisa la más temprana y la nota dice la calculada
    assert [c.dia_habil(2026, 4, n, civico=True).day for n in range(11, 16)] == [20, 21, 22, 23, 24]
    assert [c.dia_habil(2027, 4, n, civico=True).day for n in range(11, 16)] == [15, 19, 20, 21, 22]
    p = c.f260(NIT, 2027)
    assert p.fecha == date(2027, 4, 20) and "21 de abril" in p.nota and "16" in p.nota
    assert c.f260(NIT, 2027, civico=False).nota is None


def test_los_diez_digitos_no_retroceden():
    orden = [f"90000000{d}" for d in "1234567890"]
    for regla in (*[lambda n, b=b: c.recibo_2593(n, 2027, b) for b in range(1, 7)], lambda n: c.f300(n, 2027),
                  lambda n: c.f260(n, 2027)):
        fechas = [regla(n).fecha for n in orden]
        assert fechas == sorted(fechas)


def test_exogena_por_dos_digitos():
    casos = {"01": (5, 14), "07": (5, 17), "17": (5, 19), "27": (5, 21), "37": (5, 25), "47": (5, 27), "55": (5, 28),
             "57": (6, 1), "67": (6, 3), "77": (6, 8), "87": (6, 10), "97": (6, 14), "00": (6, 14)}
    for fin, (mes, dia) in casos.items():
        assert c.exogena("9000000" + fin, 2027).fecha == date(2027, mes, dia), fin


def test_pila_por_dos_digitos():
    esperado = [(1, 21), (2, 17), (3, 17), (4, 19), (5, 20), (6, 18), (7, 22), (8, 19), (9, 17), (10, 20), (11, 19), (12, 20)]
    assert [c.fecha_pila(NIT, 2027, m) for m in range(1, 13)] == [date(2027, m, d) for m, d in esperado]
    assert c.fecha_pila("900000000", 2027, 4) == date(2027, 4, 2) and c.fecha_pila("900000099", 2027, 4) == date(2027, 4, 22)
    dias = [next(d for h, d in c.DIAS_PILA if n <= h) for n in range(100)]
    assert dias == sorted(dias) and set(dias) == set(range(2, 17))


def test_laborales_avisan_el_habil_anterior():
    p = {(x.obligacion, x.periodo): x for x in c.vencimientos_del_anio(NIT, 2027)}
    assert p[c.INTERESES, "Año 2026"].fecha == date(2027, 1, 29) and "31 de enero" in p[c.INTERESES, "Año 2026"].nota
    assert p[c.CESANTIAS, "Año 2026"].fecha == date(2027, 2, 12)
    assert p[c.PRIMA, "Primer semestre 2027"].fecha == date(2027, 6, 30) and p[c.PRIMA, "Segundo semestre 2027"].fecha == date(2027, 12, 20)
    assert p[c.MATRICULA, "Año 2027"].fecha == p[c.ASAMBLEA, "Ejercicio 2026"].fecha == date(2027, 3, 31)
    assert c.vencimientos_del_anio("", 2027) == []


# ------------------------------------------------------------------ en la base

def test_genera_una_sola_vez_y_lo_borrado_no_vuelve(cliente_web, s):
    _limpiar(s)
    assert c.generar(s, date(2026, 11, 30)) == 0
    n = c.generar(s, date(2026, 12, 1))
    s.commit()
    assert n == 13 and c.generar(s, date(2027, 3, 1)) == 0  # F300 y F260 ya los trae la instalación
    v = _v(s, c.RECIBO, "Bimestre 1 (ene-feb) 2027")
    assert v.fecha == date(2027, 5, 20) and v.estado == "calculada" and not v.cumplido
    assert impuestos.recibo_2593(s, 2027, 1).vencimiento == date(2027, 5, 20)
    s.delete(v)
    s.commit()
    assert c.generar(s, date(2027, 1, 2)) == 0 and _v(s, c.RECIBO, "Bimestre 1 (ene-feb) 2027") is None
    c.generar(s, date(2027, 12, 1))
    assert _v(s, c.F260, "Año gravable 2027").fecha.year == 2028


def test_dos_arranques_no_duplican(tmp_path):
    from app import create_app
    from app.db import Session
    cuentas = []
    for _ in range(2):
        create_app(tmp_path / "datos")
        cuentas.append(Session().query(Vencimiento).count())
        Session.remove()
    assert cuentas[0] == cuentas[1]


def test_lo_pasado_y_lo_pagado(cliente_web, s):
    _limpiar(s)
    contab.guardar_asiento(s, origen=None, tipo="AJ", fecha=date(2027, 1, 5), descripcion="Prueba", tercero_id=None,
                           lineas=[("110505", 1000, 0, None, None), ("310505", 0, 1000, None, None)])
    s.add(PagoImpuesto(formulario="2593", anio=2027, bimestre=1, fecha=date(2027, 5, 10), valor_simple=1000, valor_iva=0,
                       banco_id=1))
    s.commit()
    c.generar(s, date(2027, 7, 1))
    assert _v(s, c.RECIBO, "Bimestre 1 (ene-feb) 2027").cumplido
    assert not _v(s, c.RECIBO, "Bimestre 2 (mar-abr) 2027").cumplido  # impuesto sin pago: se avisa
    v = _v(s, c.MATRICULA, "Año 2027")
    assert v.cumplido and "Verifique" in v.notas


def test_sin_nit_no_genera_y_lo_dice(cliente_web, s):
    _limpiar(s, "")
    assert c.generar(s, date(2027, 1, 2)) == 0
    t = cliente_web.get("/impuestos/calendario").data.decode()
    assert "Escriba el NIT en" in t


def test_cambiar_el_nit_recalcula_solo_lo_calculado(cliente_web, s):
    _limpiar(s)
    c.generar(s, date(2026, 12, 1))
    editada, cumplida = _v(s, c.RECIBO, "Bimestre 1 (ene-feb) 2027"), _v(s, c.RECIBO, "Bimestre 2 (mar-abr) 2027")
    editada.estado, editada.fecha, cumplida.cumplido = "usuario", date(2027, 5, 3), True
    s.commit()
    cliente_web.post("/configuracion/", data={"accion": "empresa", "empresa_nit": "900000011"})
    s.expire_all()
    assert _v(s, c.RECIBO, "Bimestre 1 (ene-feb) 2027").fecha == date(2027, 5, 3)
    assert _v(s, c.RECIBO, "Bimestre 2 (mar-abr) 2027").fecha == date(2027, 6, 18)
    assert _v(s, c.RECIBO, "Bimestre 6 (nov-dic) 2027").fecha == c.recibo_2593("900000011", 2027, 6).fecha == date(2028, 1, 12)
    assert _v(s, c.F300, "Año gravable 2026").fecha == date(2027, 2, 15)  # la sembrada quedó «calculada»
    assert _v(s, c.EXOGENA, "Año gravable 2026").fecha == date(2027, 5, 18)


def test_actualizar_no_cambia_fechas(cliente_web, s):
    _limpiar(s)
    f260 = _v(s, c.F260, "Año gravable 2026")
    f260.estado, f260.norma, f260.fecha = "oficial", None, date(2027, 4, 15)  # editada antes de actualizar
    f300 = _v(s, c.F300, "Año gravable 2026")
    f300.estado = "oficial"
    s.commit()
    c.marcar_calculadas(s)
    assert (f260.estado, f260.fecha) == ("oficial", date(2027, 4, 15))
    assert (f300.estado, f300.fecha) == ("calculada", date(2027, 2, 18))


def test_pantalla_confirmar_y_editar(cliente_web, s):
    _limpiar(s)
    c.generar(s, date(2026, 12, 1))
    s.commit()
    t = cliente_web.get("/impuestos/calendario").data.decode()
    assert "NIT terminado en 7" in t and "Calculada: confirme en el calendario de la DIAN" in t
    assert c.PRIMA not in t and c.MATRICULA in t  # sin empleados no hay fechas laborales
    f260, b1 = _v(s, c.F260, "Año gravable 2026"), _v(s, c.RECIBO, "Bimestre 1 (ene-feb) 2027")
    ids = f260.id, b1.id
    cliente_web.post("/impuestos/calendario", data={"confirmar": ids[0], f"fecha_{ids[0]}": "2027-04-21",
                                                    f"fecha_{ids[1]}": "2027-05-19"})
    s.expire_all()
    f260, b1 = s.get(Vencimiento, ids[0]), s.get(Vencimiento, ids[1])
    assert (f260.estado, f260.fecha, f260.notas) == ("oficial", date(2027, 4, 21), None)
    assert (b1.estado, b1.fecha) == ("usuario", date(2027, 5, 19))


def test_dia_civico_se_puede_apagar(cliente_web, s):
    _limpiar(s)
    v = _v(s, c.F260, "Año gravable 2026")
    v.estado, v.cumplido, v.fecha = "calculada", False, date(2027, 4, 20)
    s.commit()
    cliente_web.post("/impuestos/calendario", data={"accion": "dia_civico"})
    s.expire_all()
    v = _v(s, c.F260, "Año gravable 2026")
    assert v.fecha == date(2027, 4, 20) and v.notas is None
    cliente_web.post("/impuestos/calendario", data={"accion": "dia_civico", "dia_civico": "on"})
    s.expire_all()
    assert "21 de abril" in _v(s, c.F260, "Año gravable 2026").notas


def test_alertas_laborales_y_pila(cliente_web, s):
    _limpiar(s)
    c.generar(s, date(2026, 12, 1))
    s.commit()

    def textos(hoy):
        return " | ".join(t for _, t, _, _ in alertas(s, hoy))
    assert "cesantías" not in textos(date(2027, 1, 15)) and "PILA" not in textos(date(2027, 1, 15))
    _empleado(s, date(2027, 1, 10))  # ingresó en enero: ni cesantías de 2026 ni PILA de diciembre
    assert "cesantías" not in textos(date(2027, 1, 15)) and "PILA" not in textos(date(2027, 1, 15))
    assert "PILA de enero de 2027: vence el 17/02/2027" in textos(date(2027, 2, 10))
    s.query(Empleado).one().fecha_ingreso = date(2025, 3, 1)
    s.commit()
    assert "Vence el 29/01/2027: Intereses sobre las cesantías" in textos(date(2027, 1, 15))
    assert "PILA de diciembre de 2026: vence el 21/01/2027" in textos(date(2027, 1, 15))
    assert "PILA" not in textos(date(2027, 1, 10)) and "venció el 21/01/2027" in textos(date(2027, 1, 22))
    s.add(PlanillaPila(numero="99990000", periodo_salud="2027-01", periodo_pension="2026-12", fecha=date(2027, 1, 14),
                       banco_id=1, total=1000))
    s.commit()
    assert "PILA" not in textos(date(2027, 1, 22))


def test_flujo_de_caja_solo_con_impuestos(cliente_web, s):
    from app import planeacion
    _limpiar(s)
    c.generar(s, date(2026, 12, 1))
    _empleado(s)
    detalle = [o for f in planeacion.flujo_de_caja(s, 12, date(2026, 12, 3))[0] for o, _, _ in f.detalle_impuestos]
    assert any("2593" in o for o in detalle) and not any(x in o for o in detalle for x in ("cesantías", "Prima", "mercantil", "exógena"))
