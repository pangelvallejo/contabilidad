"""Lo que une el calendario, los valores por año y las prestaciones sociales. Datos ficticios."""
from datetime import date

from test_auditoria_170_nomina import UNO
from test_prestaciones import _ficha, _pagar

HOY = date(2027, 1, 20)


def _avisos(s):
    from app.routes.inicio import alertas
    s.expire_all()
    return {a[1]: a[3] for a in alertas(s, HOY)}


def test_la_fecha_laboral_deja_de_avisarse_al_pagar(cliente_web, s):
    from app import calendario, prestaciones
    from app.models import PagoPrestacion, Vencimiento
    calendario.generar(s, HOY)
    s.commit()
    texto = "Vence el 29/01/2027: Intereses sobre las cesantías — Año 2026"
    assert texto not in _avisos(s)  # sin empleados no hay fecha laboral
    e = _ficha(cliente_web, s)
    assert _avisos(s)[texto] == "/nomina/prestaciones?anio=2026"
    _pagar(cliente_web, s, e, "intereses_cesantias", "100.000", "2027-01-15")
    assert texto in _avisos(s)  # pagado en parte
    _pagar(cliente_web, s, e, "intereses_cesantias", "140.000", "2027-01-18")
    avisos = _avisos(s)
    assert texto not in avisos and any("Consignación de cesantías" in a for a in avisos)
    filas = s.query(Vencimiento).filter_by(obligacion=calendario.INTERESES).all()
    assert prestaciones.fechas_pagadas(s, filas, HOY) and not any(v.cumplido for v in filas)
    p = s.query(PagoPrestacion).first()
    cliente_web.post(f"/nomina/prestaciones/{p.id}/eliminar")
    assert texto in _avisos(s)
    e.fecha_ingreso = None  # sin poder calcularlas no se dan por pagadas
    s.commit()
    assert texto in _avisos(s)


def test_retirado_con_fecha_cuenta_para_lo_que_ya_se_debia(cliente_web, s):
    from app.calendario import hay_empleados
    e = _ficha(cliente_web, s, UNO)
    e.activo, e.fecha_retiro = False, date(2027, 1, 10)
    s.commit()
    assert hay_empleados(s, date(2026, 12, 31)) and not hay_empleados(s, date(2027, 1, 31))
    assert hay_empleados(s, date(2027, 1, 31), date(2027, 1, 1))  # la PILA de enero todavía se paga
    e.fecha_retiro = None
    s.commit()
    assert not hay_empleados(s, date(2026, 12, 31))


def test_valores_del_anio_en_un_solo_lugar(cliente_web, s, sin_2027):
    """La nómina de 2027 creada con los valores de 2026 remite a confirmarlos, y al hacerlo el subsidio usa los nuevos."""
    from app.models import NominaEmpleado
    _ficha(cliente_web, s)
    cliente_web.post("/nomina/nuevo", data={"periodo": "2027-01"})
    assert s.query(NominaEmpleado).count() == 0
    cliente_web.post("/nomina/nuevo", data={"periodo": "2027-01", "usar_provisionales": "on"})
    assert "/configuracion/anio/2027" in cliente_web.get("/nomina/2027-01").get_data(as_text=True)
    cliente_web.post("/configuracion/anio/2027", data={"valor_smmlv": "1.900.000", "ok_smmlv": "on",
                                                       "valor_auxilio_transporte": "290.000", "ok_auxilio_transporte": "on"})
    cliente_web.post("/nomina/nuevo", data={"periodo": "2027-02"})
    febrero = s.query(NominaEmpleado).filter_by(periodo="2027-02").one()
    assert [(l.concepto, l.valor) for l in febrero.lineas] == [("auxilio_transporte", 290_000)]


def test_la_pila_recibida_sin_registrar_lleva_a_adjuntar(cliente_web, s):
    from app.models import DocumentoPendiente
    _ficha(cliente_web, s)
    aviso = "PILA de diciembre de 2026: vence el 21/01/2027 y no se ha registrado"
    assert _avisos(s)[aviso] == "/pila/"
    s.add(DocumentoPendiente(tipo="pila", nombre="pila.pdf", clave="1", huella="x", motivo="por_confirmar"))
    s.commit()
    assert _avisos(s)[aviso] == "/adjuntar"
