"""Nómina: salario desde la PILA, pagos adicionales por empleado y pago. Cifras y nombres ficticios."""
from datetime import date
from decimal import Decimal as D

from pila_sintetica import pdf_pila
from test_pila import _leer, _registrar, _saldo


def _con_pila(cliente_web, s, **kw):
    html, filas, fechas = _leer(cliente_web, [pdf_pila(**kw)[0]])
    return _registrar(cliente_web, s, filas, fechas)


def test_la_pila_arma_la_nomina_del_mes_trabajado(cliente_web, s):
    from app.models import Empleado, NominaEmpleado, PlanillaPila
    _con_pila(cliente_web, s)  # salud 2026-04, pensión 2026-03: sueldos de marzo
    p = s.query(PlanillaPila).one()
    nominas = s.query(NominaEmpleado).order_by(NominaEmpleado.id).all()
    assert s.query(Empleado).count() == 2 and len(nominas) == 2
    assert {n.periodo for n in nominas} == {"2026-03"} and all(n.planilla_id == p.id for n in nominas)
    assert [n.salario for n in nominas] == [D("1500000"), D("1500000")]
    # los descuentos de la nómina suman exactamente lo que la PILA pagó por cuenta del trabajador
    assert sum(n.salud for n in nominas) == p.suma("trabajador", "salud")
    assert sum(n.pension for n in nominas) == p.suma("trabajador", "pension")
    assert _saldo(s, "510506", date(2026, 3, 31)) == D("3000000")
    assert _saldo(s, "237005") == 0 and _saldo(s, "238030") == 0
    assert nominas[0].empleado.salario == D("1500000") and nominas[0].empleado.tercero.es_empleado


def test_subsidio_de_transporte_con_un_clic_y_otros_pagos(cliente_web, s):
    from app.models import NominaEmpleado
    _con_pila(cliente_web, s)
    puestos = [(n.id, n.lineas[0].id) for n in s.query(NominaEmpleado)]  # el que agregó el programa se puede quitar
    for nid, lid in puestos:
        cliente_web.post("/nomina/2026-03", data={"accion": "quitar_linea", "nomina_id": nid, "linea_id": lid})
    nid = s.query(NominaEmpleado).order_by(NominaEmpleado.id).first().id
    cliente_web.post("/nomina/2026-03", data={"accion": "auxilio", "nomina_id": nid})
    n = s.get(NominaEmpleado, nid)
    assert [(l.concepto, l.valor) for l in n.lineas] == [("auxilio_transporte", D("249095"))]  # auxilio 2026, 30 días
    cliente_web.post("/nomina/2026-03", data={"accion": "auxilio", "nomina_id": nid})  # no se duplica
    assert len(s.get(NominaEmpleado, nid).lineas) == 1
    for concepto, valor in (("vacaciones", "750.000"), ("cesantias", "1.500.000"), ("intereses_cesantias", "180.000"),
                            ("prima", "1.500.000"), ("bonificacion", "200.000")):
        cliente_web.post("/nomina/2026-03", data={"accion": "agregar", "nomina_id": nid, "concepto": concepto,
                                                  "valor": valor})
    corte = date(2026, 3, 31)
    assert _saldo(s, "510527", corte) == D("249095") and _saldo(s, "510539", corte) == D("750000")
    assert _saldo(s, "510530", corte) == D("1500000") and _saldo(s, "510533", corte) == D("180000")
    assert _saldo(s, "510536", corte) == D("1500000") and _saldo(s, "510548", corte) == D("200000")
    n = s.get(NominaEmpleado, nid)
    assert n.devengado == D("1500000") + D("4379095") and n.neto == n.devengado - n.deducciones
    # quitar un pago adicional recalcula el asiento
    linea = next(l for l in n.lineas if l.concepto == "bonificacion")
    cliente_web.post("/nomina/2026-03", data={"accion": "quitar_linea", "nomina_id": nid, "linea_id": linea.id})
    assert _saldo(s, "510548", corte) == 0


def test_subsidio_proporcional_y_sin_derecho_sobre_dos_minimos(cliente_web, s):
    from app import nomina
    from app.models import NominaEmpleado
    _con_pila(cliente_web, s, cotizantes=[("10000003", "EMPLEADO TRES FICTICIO", 1_000_000, "230201"),
                                          ("10000004", "EMPLEADA CUATRO FICTICIA", 9_000_000, "230201")])
    bajo, alto = s.query(NominaEmpleado).order_by(NominaEmpleado.salario).all()
    bajo.dias = 20
    assert nomina.valor_auxilio(s, bajo) == D("166063")  # 249.095 × 20 / 30
    assert nomina.tiene_derecho_auxilio(s, bajo) and not nomina.tiene_derecho_auxilio(s, alto)


def test_pago_de_la_nomina_y_conciliacion(cliente_web, s):
    from app import bancos
    from app.models import Banco, MovimientoBanco, NominaEmpleado
    _con_pila(cliente_web, s)
    banco = s.query(Banco).order_by(Banco.id).first()
    antes = _saldo(s, banco.cuenta)
    cliente_web.post("/nomina/2026-03", data={"accion": "pagar_todos", "fecha": "2026-03-31", "banco_id": banco.id})
    nominas = s.query(NominaEmpleado).all()
    assert all(n.pago_fecha == date(2026, 3, 31) and n.pago_valor == n.neto for n in nominas)
    assert _saldo(s, "250505") == 0
    assert _saldo(s, banco.cuenta) == antes - sum(n.neto for n in nominas)
    n = nominas[0]
    mov = MovimientoBanco(banco_id=banco.id, fecha=date(2026, 3, 31), descripcion="NOMINA", valor=-n.neto, huella="n1")
    s.add(mov)
    s.commit()
    assert ("pagonomina", n.id) in {(c[0], c[1]) for c in bancos.candidatos(s, mov)}
    cliente_web.post("/nomina/2026-03", data={"accion": "anular_pago", "nomina_id": n.id})
    assert s.get(NominaEmpleado, n.id).pago_fecha is None and _saldo(s, "250505") == -n.neto


def test_nomina_sin_pila_y_luego_la_pila_la_ajusta(cliente_web, s):
    from app.models import NominaEmpleado
    _con_pila(cliente_web, s)  # crea los empleados (marzo)
    cliente_web.post("/nomina/nuevo", data={"periodo": "2026-04"})
    abril = s.query(NominaEmpleado).filter_by(periodo="2026-04").all()
    assert len(abril) == 2 and all(n.planilla_id is None and n.salud == D("60000") for n in abril)
    cliente_web.post("/nomina/2026-04", data={"accion": "auxilio", "nomina_id": abril[0].id})
    _con_pila(cliente_web, s, numero="55556666", periodo_salud="2026-05", periodo_pension="2026-04",
              fecha_pago="20/05/2026", cotizantes=[("10000001", "EMPLEADO UNO FICTICIO", 1_400_000, "230201"),
                                                   ("10000002", "EMPLEADA DOS FICTICIA", 1_500_000, "230301")])
    abril = s.query(NominaEmpleado).filter_by(periodo="2026-04").order_by(NominaEmpleado.id).all()
    assert len(abril) == 2 and all(n.planilla_id for n in abril)
    assert abril[0].salario == D("1400000") and len(abril[0].lineas) == 1  # conserva el subsidio agregado antes
    assert _saldo(s, "237005") == 0 and _saldo(s, "238030") == 0


def test_eliminar_la_pila_quita_las_nominas_sin_movimiento(cliente_web, s):
    from app.models import NominaEmpleado, PlanillaPila
    _con_pila(cliente_web, s)
    n = s.query(NominaEmpleado).order_by(NominaEmpleado.id).first()
    cliente_web.post("/nomina/2026-03", data={"accion": "agregar", "nomina_id": n.id, "concepto": "otro", "valor": "50.000"})
    cliente_web.post(f"/pila/{s.query(PlanillaPila).one().id}/eliminar")
    quedan = s.query(NominaEmpleado).all()
    assert [x.id for x in quedan] == [n.id] and quedan[0].planilla_id is None


def test_meses_bloqueados(cliente_web, s):
    from app import contab
    from app.models import NominaEmpleado, PlanillaPila
    contab.set_config(s, "periodo_bloqueado_hasta", "2026-04-30")
    s.commit()
    html, filas, fechas = _leer(cliente_web, [pdf_pila()[0]])
    assert "Permitir registrar en meses bloqueados" in html
    assert "No se registró nada" in _registrar(cliente_web, s, filas, fechas)
    _registrar(cliente_web, s, filas, fechas, mover_bloqueo="on")
    assert s.query(PlanillaPila).count() == 1 and s.query(NominaEmpleado).count() == 2
    assert contab.periodo_bloqueado_hasta(s) == date(2026, 4, 30)
    n = s.query(NominaEmpleado).first()
    html = cliente_web.get("/nomina/2026-03").get_data(as_text=True)
    assert "periodo declarado y bloqueado" in html
    cliente_web.post("/nomina/2026-03", data={"accion": "auxilio", "nomina_id": n.id, "mover_bloqueo": "1"})
    assert len(s.get(NominaEmpleado, n.id).lineas) == 1 and contab.periodo_bloqueado_hasta(s) == date(2026, 4, 30)


def test_pantallas_y_empleado_manual(cliente_web, s):
    from app.models import Empleado
    _con_pila(cliente_web, s)
    cliente_web.post("/nomina/empleados", data={"documento": "10.000.009", "nombre": "empleada nueva ficticia",
                                                "salario": "2.000.000", "cargo": "Asistente"})
    e = s.query(Empleado).join(Empleado.tercero).filter_by(nit="10000009").one()
    assert e.salario == D("2000000") and e.tercero.nombre == "EMPLEADA NUEVA FICTICIA"
    for ruta in ("/nomina/", "/nomina/?anio=2026", "/nomina/2026-03", "/nomina/empleados", f"/nomina/empleados/{e.id}",
                 "/informes/flujo-efectivo?desde=2026-01-01&hasta=2026-12-31", "/contabilidad/resultados"):
        assert cliente_web.get(ruta).status_code == 200, ruta
    assert cliente_web.get("/nomina/2026-13").status_code == 404


def test_valores_del_anio_editables(cliente_web, s):
    from app import nomina
    cliente_web.post("/nomina/valores", data={"anio": "2027", "smmlv": "1.900.000", "auxilio_transporte": "270.000"})
    assert nomina.smmlv(s, 2027) == D("1900000") and nomina.auxilio_transporte(s, 2027) == D("270000")
    assert nomina.auxilio_transporte(s, 2026) == D("249095")
