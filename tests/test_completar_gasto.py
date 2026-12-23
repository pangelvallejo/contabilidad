"""Un gasto, un registro: la factura electrónica que llega después completa el gasto ya registrado desde el banco."""
from datetime import date
from decimal import Decimal as D

import pytest
from test_adjuntar import PROV, Vivo, adjuntar, bloquear, documento, resolver
from ubl import factura_compra


@pytest.fixture()
def pagado(cliente_web, s):
    """Gasto de $119.000 creado desde la línea del extracto del 5 de marzo, sin proveedor ni IVA."""
    from app.models import Banco, CategoriaGasto, Gasto, MovimientoBanco
    banco = s.query(Banco).filter_by(activo=True).first()
    m = MovimientoBanco(banco_id=banco.id, fecha=date(2026, 3, 5), descripcion="PAGO PSE", valor=D(-119000), huella="h1")
    s.add(m)
    s.commit()
    cat = s.query(CategoriaGasto).filter(CategoriaGasto.iva_descontable_def.is_(True),
                                         CategoriaGasto.cuenta.like("51%")).first()
    cliente_web.post(f"/bancos/movimiento/{m.id}", data={"accion": "gasto", "categoria_id": cat.id})
    s.expire_all()
    g = s.query(Gasto).one()
    assert g.total == 119000 and m.creado_aqui and (m.origen_tipo, m.origen_id) == ("gasto", g.id)
    return Vivo(s, g)


def linea(s):
    from app.models import MovimientoBanco
    return Vivo(s, s.query(MovimientoBanco).one())


def pendiente(web, s, fecha, numero="F-1", base=100_000, iva=19_000):
    adjuntar(web, ("f.xml", factura_compra(numero, fecha, PROV, base, iva).encode()))
    return documento(s, estado="pendiente")


def saldo(s, cuenta):
    from app.reportes import saldo_cuenta
    return saldo_cuenta(s, cuenta)


def cuadra(s):
    from app.reportes import balance_de_prueba
    s.commit()
    filas = [f for f in balance_de_prueba(s, date(2026, 1, 1), date(2026, 12, 31))[0] if len(f.cuenta.codigo) == 1]
    assert sum(f.debitos for f in filas) == sum(f.creditos for f in filas) > 0


def test_completar_con_factura_de_otra_fecha(cliente_web, s, pagado):
    from app.models import Asiento, Gasto
    p = pendiente(cliente_web, s, "2026-03-02")
    assert p.motivo == "posible_duplicado" and p.gasto_id == pagado.id and s.query(Gasto).count() == 1
    categoria = pagado.categoria_id
    # La comparación se ofrece en Adjuntar y en la ficha del gasto
    for ruta in ("/adjuntar", f"/gastos/{pagado.id}"):
        assert "Es el mismo: completar" in cliente_web.get(ruta).get_data(as_text=True)
    resolver(cliente_web, p.id, accion="completar", gasto_id=pagado.id)
    s.expire_all()
    g = s.query(Gasto).one()
    assert (g.subtotal, g.iva, g.total, g.numero, g.fecha) == (100000, 19000, 119000, "F-1", date(2026, 3, 2))
    assert g.categoria_id == categoria and g.iva_descontable and g.cufe and g.xml_archivo and g.proveedor.nombre == PROV[2]
    assert g.forma_pago == "credito" and [(x.fecha, x.valor) for x in g.pagos] == [(date(2026, 3, 5), 119000)]
    m = linea(s)
    assert (m.estado, m.origen_tipo, m.origen_id, m.creado_aqui) == ("conciliado", "pagogasto", g.pagos[0].id, True)
    assert saldo(s, "2205") == 0 and abs(saldo(s, "240810")) == 19000 and p.estado == "resuelto"
    assert s.query(Asiento).count() == 2
    cuadra(s)
    # El mismo XML otra vez: ya está registrado
    adjuntar(cliente_web, ("f.xml", factura_compra("F-1", "2026-03-02", PROV, 100_000, 19_000).encode()))
    assert s.query(Gasto).count() == 1


def test_completar_con_la_misma_fecha_sigue_de_contado(cliente_web, s, pagado):
    from app import bancos
    from app.models import Asiento, Gasto
    p = pendiente(cliente_web, s, "2026-03-05")
    resolver(cliente_web, p.id, accion="completar", gasto_id=pagado.id)
    s.expire_all()
    g = s.query(Gasto).one()
    assert g.forma_pago == "contado" and not g.pagos and g.iva == 19000 and s.query(Asiento).count() == 1
    assert linea(s).origen_tipo == "gasto" and linea(s).estado == "conciliado"
    # «Deshacer» en la conciliación ya no borra el gasto: ahora es la factura electrónica
    bancos.deshacer(s, linea(s))
    s.commit()
    assert s.query(Gasto).count() == 1


def test_es_otro_se_registra_aparte(cliente_web, s, pagado):
    from app.models import DocumentoPendiente, Gasto
    p = pendiente(cliente_web, s, "2026-03-02")
    resolver(cliente_web, p.id, accion="aparte")
    s.expire_all()
    assert s.query(Gasto).count() == 2 and p.estado == "resuelto" and pagado.cufe is None
    adjuntar(cliente_web, ("f.xml", factura_compra("F-1", "2026-03-02", PROV, 100_000, 19_000).encode()))
    assert s.query(Gasto).count() == 2 and s.query(DocumentoPendiente).filter_by(estado="pendiente").count() == 0


@pytest.mark.parametrize("bloqueo", ["2026-03-31", "2026-03-03"])  # todo marzo, o solo el día de la factura
def test_periodo_bloqueado_pide_permiso(cliente_web, s, pagado, bloqueo):
    from app import contab
    from app.models import Asiento
    p = pendiente(cliente_web, s, "2026-03-02")
    bloquear(s, bloqueo)
    html = resolver(cliente_web, p.id, accion="completar", gasto_id=pagado.id)
    s.expire_all()
    assert "bloquead" in html and pagado.iva == 0 and pagado.cufe is None and p.estado == "pendiente"
    assert s.query(Asiento).count() == 1 and linea(s).origen_tipo == "gasto"
    resolver(cliente_web, p.id, accion="completar", gasto_id=pagado.id, mover_bloqueo="on")
    s.expire_all()
    assert pagado.iva == 19000 and contab.periodo_bloqueado_hasta(s) == date.fromisoformat(bloqueo)


def test_anio_cerrado_no_se_toca_ni_con_permiso(cliente_web, s, pagado):
    from app import contab
    p = pendiente(cliente_web, s, "2026-03-02")
    cerrado = contab.anio_cerrado
    contab.anio_cerrado = lambda session, anio: anio == 2026
    try:
        resolver(cliente_web, p.id, accion="completar", gasto_id=pagado.id, mover_bloqueo="on")
    finally:
        contab.anio_cerrado = cerrado
    s.expire_all()
    assert pagado.cufe is None and p.estado == "pendiente"


@pytest.mark.parametrize("fecha", ["2026-03-02", "2026-03-05"])
def test_separar_devuelve_todo_como_estaba(cliente_web, s, pagado, fecha):
    from app.duplicados import CAMPOS
    from app.models import Asiento, PagoGasto
    antes = {c: getattr(pagado, c) for c in CAMPOS}
    asiento = sorted((m.cuenta, m.debito, m.credito) for a in s.query(Asiento) for m in a.lineas)
    p = pendiente(cliente_web, s, fecha)
    resolver(cliente_web, p.id, accion="completar", gasto_id=pagado.id)
    html = cliente_web.post(f"/gastos/{pagado.id}", data={"accion": "separar"}, follow_redirects=True).get_data(as_text=True)
    assert "volvió a sus datos anteriores" in html
    s.expire_all()
    assert {c: getattr(pagado, c) for c in CAMPOS} == antes and pagado.xml_archivo is None
    assert sorted((m.cuenta, m.debito, m.credito) for a in s.query(Asiento) for m in a.lineas) == asiento
    assert s.query(PagoGasto).count() == 0 and p.estado == "pendiente"
    m = linea(s)
    assert (m.origen_tipo, m.origen_id, m.creado_aqui) == ("gasto", pagado.id, True)
    # y se puede volver a unir
    resolver(cliente_web, p.id, accion="completar", gasto_id=pagado.id)
    s.expire_all()
    assert pagado.iva == 19000


def test_no_se_separa_con_el_periodo_bloqueado(cliente_web, s, pagado):
    p = pendiente(cliente_web, s, "2026-03-02")
    resolver(cliente_web, p.id, accion="completar", gasto_id=pagado.id)
    bloquear(s, "2026-03-31")
    cliente_web.post(f"/gastos/{pagado.id}", data={"accion": "separar"})
    s.expire_all()
    assert pagado.iva == 19000 and p.estado == "resuelto"


def test_solo_se_propone_lo_que_puede_ser_el_mismo(cliente_web, s, pagado):
    from app.models import Gasto
    # Otro valor, o a más de 15 días: se registran normalmente
    adjuntar(cliente_web, ("a.xml", factura_compra("A-1", "2026-03-05", PROV, 100_001, 19_000).encode()),
             ("b.xml", factura_compra("B-1", "2026-03-25", PROV, 100_000, 19_000).encode()))
    assert s.query(Gasto).count() == 3
    # Dos arriendos iguales, cada uno con su XML, no se confunden entre sí
    adjuntar(cliente_web, ("c.xml", factura_compra("C-1", "2026-06-01", PROV, 500_000, 0).encode()),
             ("d.xml", factura_compra("C-2", "2026-06-10", PROV, 500_000, 0).encode()))
    assert s.query(Gasto).count() == 5
    assert "No hay gastos repetidos" in cliente_web.get("/gastos/duplicados").get_data(as_text=True)


def par(web, s, pagado):
    p = pendiente(web, s, "2026-03-02")
    resolver(web, p.id, accion="aparte")
    from app.models import Gasto
    s.expire_all()
    return Vivo(s, s.query(Gasto).filter(Gasto.cufe.isnot(None)).one()), pagado


def test_unir_un_par_ya_registrado(cliente_web, s, pagado):
    from app.models import Gasto
    con, sin = par(cliente_web, s, pagado)
    assert "/gastos/duplicados" in cliente_web.get("/").get_data(as_text=True)
    assert "Es el mismo: unir" in cliente_web.get("/gastos/duplicados").get_data(as_text=True)
    assert s.query(Gasto).count() == 2  # mirar la lista no une nada
    cliente_web.post("/gastos/duplicados", data={"con": con.id, "sin": sin.id, "accion": "unir"})
    s.expire_all()
    g = s.query(Gasto).one()
    m = linea(s)
    assert g.cufe and g.saldo == 0 and [(x.fecha, x.valor) for x in g.pagos] == [(date(2026, 3, 5), 119000)]
    assert (m.estado, m.origen_tipo, m.origen_id) == ("conciliado", "pagogasto", g.pagos[0].id)
    assert saldo(s, "2205") == 0 and saldo(s, "1120") == -119000
    cuadra(s)


def test_no_son_el_mismo_se_recuerda(cliente_web, s, pagado):
    from app.duplicados import pares_repetidos
    con, sin = par(cliente_web, s, pagado)
    cliente_web.post("/gastos/duplicados", data={"con": con.id, "sin": sin.id, "accion": "distintos"})
    assert pares_repetidos(s) == []


def test_unir_en_periodo_bloqueado_pide_permiso(cliente_web, s, pagado):
    from app.models import Gasto
    con, sin = par(cliente_web, s, pagado)
    bloquear(s, "2026-03-31")
    cliente_web.post("/gastos/duplicados", data={"con": con.id, "sin": sin.id, "accion": "unir"})
    assert s.query(Gasto).count() == 2


def test_no_une_dos_salidas_distintas_del_banco(cliente_web, s, pagado):
    from app.models import Gasto, MovimientoBanco
    con, sin = par(cliente_web, s, pagado)
    s.add(MovimientoBanco(banco_id=linea(s).banco_id, fecha=date(2026, 3, 2), descripcion="OTRO PAGO", valor=D(-119000),
                          huella="h2", estado="conciliado", origen_tipo="gasto", origen_id=con.id))
    s.commit()
    cliente_web.post("/gastos/duplicados", data={"con": con.id, "sin": sin.id, "accion": "unir"})
    assert s.query(Gasto).count() == 2


def test_registro_a_mano_avisa_si_ya_hay_uno_igual(cliente_web, s, pagado):
    from app.models import Gasto
    datos = {"tipo_soporte": "OT", "fecha": "2026-03-05", "categoria_id": pagado.categoria_id, "subtotal": "119.000",
             "iva": "0", "otros_impuestos": "0", "forma_pago": "contado", "cuenta_pago": pagado.cuenta_pago}
    html = cliente_web.post("/gastos/nuevo", data=datos).get_data(as_text=True)
    assert 'name="otro_gasto"' in html and s.query(Gasto).count() == 1
    cliente_web.post("/gastos/nuevo", data=datos | {"otro_gasto": "1"})
    assert s.query(Gasto).count() == 2


def test_banco_habitual_del_proveedor(cliente_web, s):
    from app.models import Banco, Gasto
    primero, otro = s.query(Banco).filter_by(activo=True).order_by(Banco.id).limit(2)
    primero, otro = primero.cuenta, otro.cuenta
    adjuntar(cliente_web, ("1.xml", factura_compra("F-1", "2026-03-02", PROV, 100_000, 0, forma_pago="1").encode()))
    g = s.query(Gasto).one()
    assert g.forma_pago == "contado"
    assert g.cuenta_pago == primero
    g.cuenta_pago = otro
    s.commit()
    gid = g.id
    adjuntar(cliente_web, ("2.xml", factura_compra("F-2", "2026-04-02", PROV, 100_000, 0, forma_pago="1").encode()))
    assert s.query(Gasto).filter_by(numero="F-2").one().cuenta_pago == primero  # aún sin revisar no cuenta
    s.get(Gasto, gid).revisado = True
    s.commit()
    adjuntar(cliente_web, ("3.xml", factura_compra("F-3", "2026-05-02", PROV, 100_000, 0, forma_pago="1").encode()))
    assert s.query(Gasto).filter_by(numero="F-3").one().cuenta_pago == otro
