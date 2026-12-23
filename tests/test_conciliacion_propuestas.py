"""Conciliación que propone lo pendiente: documentos abiertos, traslados entre bancos, categoría aprendida y aceptación en
lote. Cifras y nombres ficticios."""
from datetime import date
from decimal import Decimal as D

import pytest
from test_adjuntar import Vivo, bloquear
from test_auditoria_170_nomina import DOS, UNO, _empleado, _nominas

from app import bancos, conciliacion, contab, informes, reportes
from app.models import (Asiento, Banco, CategoriaGasto, CertificacionParticipacion, ContratoParticipacion, DocumentoVenta,
                        Gasto, MovimientoBanco, OtroIngreso, PagoGasto, PagoParticipacion, PagoPrestacion, Recaudo, Tercero)


@pytest.fixture()
def b(s):
    """Los dos primeros bancos: (id, cuenta)."""
    return [(x.id, x.cuenta) for x in s.query(Banco).order_by(Banco.id).limit(2)]


def linea(s, banco, fecha, valor, descripcion="MOVIMIENTO", **kw):
    n = s.query(MovimientoBanco).count()
    m = MovimientoBanco(banco_id=banco[0], fecha=date.fromisoformat(fecha), descripcion=descripcion, valor=D(valor),
                        huella=f"p{n}", **kw)
    s.add(m)
    s.commit()
    return Vivo(s, m)


def props(s, m):
    s.expire_all()
    return conciliacion.propuestas(s, s.get(MovimientoBanco, m.id))


def post(web, m, **datos):
    return web.post(f"/bancos/movimiento/{m.id}", data=datos, follow_redirects=True).get_data(as_text=True)


def aceptar(web, s, m, n=0, **kw):
    return post(web, m, propuesta=props(s, m)[n].clave, **kw)


def lote(s, banco):
    s.expire_all()
    return conciliacion.seguras(s, banco[0])


def confirmar(web, banco, lista):
    return web.post("/bancos/conciliacion/seguras", data={"banco": banco[0], "aceptar": [f"{m.id}|{p.clave}" for m, p in lista]},
                    follow_redirects=True).get_data(as_text=True)


def saldo(s, cuenta):
    s.expire_all()
    return reportes.saldo_cuenta(s, cuenta)


def tercero(s, nombre="PROVEEDOR FICTICIO SAS", nit="900000101", **kw):
    t = s.query(Tercero).filter_by(nit=nit).first() or Tercero(nit=nit, nombre=nombre, tipo_doc="31", **kw)
    s.add(t)
    s.flush()
    return t


def gasto(s, fecha, total, cuenta=None, numero=None, categoria=None):
    """De contado con esa cuenta o, sin ella, a crédito."""
    c = s.query(CategoriaGasto).filter_by(nombre=categoria).one() if categoria else s.query(CategoriaGasto).first()
    g = Gasto(tipo_soporte="FE" if numero else "RE", numero=numero, fecha=date.fromisoformat(fecha), categoria=c, subtotal=D(total),
              iva=D(0), total=D(total), forma_pago="contado" if cuenta else "credito", cuenta_pago=cuenta, proveedor=tercero(s))
    s.add(g)
    s.flush()
    contab.contabilizar_gasto(s, g)
    s.commit()
    return Vivo(s, g)


def venta(s, numero, fecha, total):
    v = DocumentoVenta(tipo="FV", numero=numero, fecha=date.fromisoformat(fecha), subtotal=D(total), base_gravada=D(0),
                       total=D(total), cliente=tercero(s, "CLIENTE FICTICIO SAS", "900000202", es_cliente=True))
    s.add(v)
    s.flush()
    contab.contabilizar_venta(s, v)
    s.commit()
    return Vivo(s, v)


def certificacion(s, fecha, valor):
    k = s.query(ContratoParticipacion).first() or ContratoParticipacion(
        nombre="Contrato ficticio", gestor=tercero(s, "GESTORA EJEMPLAR ABOGADOS SAS", "900000303"))
    c = CertificacionParticipacion(contrato=k, fecha=date.fromisoformat(fecha), valor=D(valor))
    s.add(c)
    s.flush()
    contab.contabilizar_certificacion_participacion(s, c)
    s.commit()
    return Vivo(s, c)


# ------------------------------------------------------------------ traslados

def test_traslado_un_asiento_y_dos_lineas(cliente_web, s, b):
    uno, dos = b
    sale, entra = linea(s, uno, "2026-05-04", -500_000, "TRANSF"), linea(s, dos, "2026-05-06", 500_000, "ABONO")
    assert [p.accion for p in props(s, sale)] == [p.accion for p in props(s, entra)] == ["traslado"]
    aceptar(cliente_web, s, entra)  # desde la entrada también queda con la fecha de la salida
    a = s.query(Asiento).one()
    assert a.fecha == date(2026, 5, 4) and a.manual
    assert (sale.origen_id, entra.origen_id) == (a.id, a.id) and sale.estado == entra.estado == "conciliado"
    assert (saldo(s, uno[1]), saldo(s, dos[1])) == (-500_000, 500_000)
    for banco, esperado in ((uno, -500_000), (dos, 500_000)):
        inf = informes.informe_conciliacion(s, s.get(Banco, banco[0]), date(2026, 5, 31), D(esperado))
        assert inf["diferencia"] == 0 and not inf["en_libros"] and not inf["pendientes"]
    html = cliente_web.get(f"/bancos/conciliacion?banco={uno[0]}&estado=conciliado").get_data(as_text=True)
    assert f"Traslado de {s.get(Banco, uno[0]).nombre} a" in html
    html = post(cliente_web, sale, accion="pendiente")
    assert "también quedó pendiente su línea en" in html
    assert sale.estado == entra.estado == "pendiente" and entra.origen_id is None and s.query(Asiento).count() == 0


def test_traslado_con_el_corte_entre_las_dos_fechas(cliente_web, s, b):
    uno, dos = b
    linea(s, dos, "2026-05-02", 10, "INTERESES", estado="ignorado")  # el segundo extracto ya venía de antes
    sale = linea(s, uno, "2026-05-31", -500_000)
    linea(s, dos, "2026-06-02", 500_000)
    aceptar(cliente_web, s, sale)
    s.expire_all()
    corte = date(2026, 5, 31)
    assert informes.informe_conciliacion(s, s.get(Banco, uno[0]), corte, D(-500_000))["diferencia"] == 0
    inf = informes.informe_conciliacion(s, s.get(Banco, dos[0]), corte, D(0))
    assert inf["diferencia"] == 0 and [v for _, v in inf["en_libros"]] == [500_000]  # en tránsito
    inf = informes.informe_conciliacion(s, s.get(Banco, dos[0]), date(2026, 6, 30), D(500_000))
    assert inf["diferencia"] == 0 and not inf["en_libros"]


def test_traslado_antes_de_importar_el_otro_extracto(cliente_web, s, b):
    uno, dos = b
    sale = linea(s, uno, "2026-05-04", -500_000)
    assert "Elija el otro banco" in post(cliente_web, sale, accion="traslado")
    assert "queda por vincular" in post(cliente_web, sale, accion="traslado", banco_traslado=dos[0])
    entra = linea(s, dos, "2026-05-06", 500_000)
    assert [(p.accion, p.tipo) for p in props(s, entra)] == [("vincular", "asiento")]
    assert bancos.conciliar_automatico(s, dos[0]) == 1 and entra.origen_id == sale.origen_id
    # Soltar la segunda no borra el traslado; deshacer la que lo creó suelta las dos
    post(cliente_web, entra, accion="pendiente")
    assert sale.estado == "conciliado" and s.query(Asiento).count() == 1
    aceptar(cliente_web, s, entra)
    post(cliente_web, sale, accion="pendiente")
    assert entra.estado == "pendiente" and s.query(Asiento).count() == 0


def test_traslado_con_dos_posibles_se_elige_y_no_entra_en_el_lote(cliente_web, s, b):
    uno, dos = b
    sale = linea(s, uno, "2026-05-04", -500_000)
    entradas = [linea(s, dos, f, 500_000) for f in ("2026-05-04", "2026-05-06")]
    assert len(props(s, sale)) == 2 and not lote(s, uno) and not lote(s, dos)
    aceptar(cliente_web, s, sale, 1)
    assert [m.estado for m in entradas] == ["pendiente", "conciliado"]
    # Un asiento ya usado en un banco no respalda otra línea del mismo banco
    assert not [p for p in props(s, entradas[0]) if p.accion == "vincular"]


def test_editar_un_traslado_revisa_las_dos_lineas(cliente_web, s, b):
    uno, dos = b
    sale, entra = linea(s, uno, "2026-05-04", -500_000), linea(s, dos, "2026-05-04", 500_000)
    aceptar(cliente_web, s, sale)
    a = s.query(Asiento).one()
    a.lineas[0].cuenta = contab.CTA_CAJA  # la línea del segundo banco dejaría de coincidir; la del primero, no
    s.flush()
    with pytest.raises(ValueError, match="dejaría de coincidir"):
        bancos.exigir_sin_conciliar(s, "asiento", a.id, 1, 2)
    s.rollback()


# ------------------------------------------------------------------ salidas

def test_paga_la_nomina_del_mes_o_del_anterior(cliente_web, s, b):
    _empleado(cliente_web, s)
    for mes in ("2026-02", "2026-03", "2026-04"):
        cliente_web.post("/nomina/nuevo", data={"periodo": mes})
    n = _nominas(s)[UNO[0]]
    nid, neto = n.id, n.neto
    m = linea(s, b[0], "2026-04-02", -neto, "PAGO NOMINA")
    opciones = props(s, m)
    assert [p.objeto.periodo for p in opciones] == ["2026-03", "2026-04"]
    assert opciones[0].texto.startswith("Pagar nómina de marzo, EMPLEADO UNO FICTICIO, $")
    html = post(cliente_web, m, accion="gasto", categoria_id=s.query(CategoriaGasto).first().id)
    assert "Es otro gasto" in html and s.query(Gasto).count() == 0  # no la deja pasar como gasto nuevo
    aceptar(cliente_web, s, m)
    n = _nominas(s)[UNO[0]]
    assert (n.pago_fecha, n.pago_banco_id, n.pago_valor) == (date(2026, 4, 2), b[0][0], neto)
    assert (m.origen_tipo, m.origen_id, m.creado_aqui) == ("pagonomina", nid, True) and saldo(s, b[0][1]) == -neto
    post(cliente_web, m, accion="pendiente")
    assert _nominas(s)[UNO[0]].pago_fecha is None and m.estado == "pendiente" and saldo(s, b[0][1]) == 0


def test_paga_la_prima_y_las_cesantias(cliente_web, s, b):
    e = _empleado(cliente_web, s, UNO, "6.000.000", fecha_ingreso="2020-01-15")  # sin subsidio de transporte
    m = linea(s, b[0], "2026-06-26", -3_000_000, "PRIMA")
    assert "prima de servicios, 1.º semestre de 2026" in props(s, m)[0].texto
    aceptar(cliente_web, s, m)
    p = s.query(PagoPrestacion).one()
    assert (p.concepto, p.semestre, p.valor, m.origen_tipo) == ("prima", 1, 3_000_000, "pagoprestacion")
    assert saldo(s, b[0][1]) == -3_000_000
    post(cliente_web, m, accion="pendiente")
    assert s.query(PagoPrestacion).count() == 0 and saldo(s, b[0][1]) == 0
    # Las cesantías necesitan el fondo: la primera vez se completa en su pantalla y después se propone el mismo
    m = linea(s, b[0], "2026-02-10", -6_000_000, "CESANTIAS")
    q = props(s, m)[0]
    assert m.id not in [x.id for x, _ in lote(s, b[0])]
    assert "falta el fondo" in q.texto and cliente_web.get(q.enlace).status_code == 200
    assert "ya no corresponde" in post(cliente_web, m, propuesta=q.clave)
    fondo = tercero(s, "FONDO FICTICIO", "900000404")
    s.add(PagoPrestacion(empleado_id=e.id, concepto="cesantias", anio=2024, fecha=date(2025, 2, 10), banco_id=b[0][0],
                         valor=D(1), fondo=fondo))
    s.commit()
    assert "al fondo FONDO FICTICIO" in props(s, m)[0].texto
    aceptar(cliente_web, s, m)
    p = s.query(PagoPrestacion).filter_by(anio=2025).one()
    assert p.valor == 6_000_000 and p.fondo.nombre == "FONDO FICTICIO"


def test_paga_la_factura_y_dos_iguales_no_entran_en_el_lote(cliente_web, s, b):
    una = gasto(s, "2026-03-01", 238_000, numero="F-1")
    m = linea(s, b[0], "2026-03-10", -238_000, "PAGO PSE")
    assert [(x.id, p.accion) for x, p in lote(s, b[0])] == [(m.id, "factura")]
    otra = gasto(s, "2026-03-05", 238_000, numero="F-2")
    assert [p.objeto.id for p in props(s, m)] == [una.id, otra.id] and not lote(s, b[0])
    html = cliente_web.get(f"/bancos/conciliacion?banco={b[0][0]}").get_data(as_text=True)
    assert "Pagar factura F-1 de" in html and "Pagar factura F-2 de" in html and "Hay 2 posibilidades" in html
    aceptar(cliente_web, s, m, 1)
    s.expire_all()
    assert [s.get(Gasto, x.id).saldo for x in (una, otra)] == [238_000, 0]


def test_dos_lineas_para_un_documento_no_entran_en_el_lote(cliente_web, s, b):
    gasto(s, "2026-03-01", 238_000, numero="F-1")
    m = linea(s, b[0], "2026-03-10", -238_000)
    linea(s, b[1], "2026-03-25", -238_000)  # la reclama una línea de otro banco
    assert len(props(s, m)) == 1 and not lote(s, b[0]) and not lote(s, b[1])


def test_cambiar_el_banco_de_un_gasto_mueve_el_saldo(cliente_web, s, b):
    uno, dos = b
    g = gasto(s, "2026-03-09", 80_000, cuenta=dos[1])
    m = linea(s, uno, "2026-03-10", -80_000)
    assert props(s, m)[0].accion == "cambiar_banco"
    aceptar(cliente_web, s, m)
    assert g.cuenta_pago == uno[1] and (saldo(s, uno[1]), saldo(s, dos[1])) == (-80_000, 0)
    assert (m.origen_tipo, m.origen_id, m.creado_aqui) == ("gasto", g.id, False)
    post(cliente_web, m, accion="pendiente")  # vuelve al banco que tenía y no se borra
    assert g.cuenta_pago == dos[1] and (saldo(s, uno[1]), saldo(s, dos[1])) == (0, -80_000) and m.cuenta_anterior is None


def test_gasto_de_otro_banco_que_tambien_esta_en_su_extracto(cliente_web, s, b):
    uno, dos = b
    gasto(s, "2026-03-09", 80_000, cuenta=dos[1])
    linea(s, uno, "2026-03-10", -80_000)
    linea(s, dos, "2026-03-09", -80_000)
    assert not lote(s, uno) and not lote(s, dos)
    bancos.conciliar_automatico(s, dos[0])  # la suya se queda con el gasto y a la otra ya no se le propone
    assert props(s, Vivo(s, s.query(MovimientoBanco).filter_by(banco_id=uno[0]).one())) == []


def test_crear_gasto_exige_categoria_y_avisa_del_documento_abierto(cliente_web, s, b):
    m = linea(s, b[0], "2026-03-10", -238_000)
    assert "Elija la categoría" in post(cliente_web, m, accion="gasto", categoria_id="")
    assert m.estado == "pendiente" and s.query(Gasto).count() == 0
    gasto(s, "2026-03-01", 238_000, numero="F-1")
    cat = s.query(CategoriaGasto).first().id
    assert "marque «Es otro gasto»" in post(cliente_web, m, accion="gasto", categoria_id=cat)
    assert s.query(Gasto).count() == 1
    post(cliente_web, m, accion="gasto", categoria_id=cat, otro_gasto="on")
    assert s.query(Gasto).count() == 2 and m.origen_tipo == "gasto" and s.query(PagoGasto).count() == 0


# ------------------------------------------------------------------ entradas

def test_cobra_la_certificacion_y_la_factura(cliente_web, s, b):
    c = certificacion(s, "2026-03-31", 4_000_000)
    justa = linea(s, b[0], "2026-04-08", 4_000_000, "ABONO")
    parte = linea(s, b[0], "2026-04-09", 1_500_000, "TRANSF GESTORA EJEMPLAR ABOGA")
    ajena = linea(s, b[0], "2026-04-09", 1_600_000, "TRANSF OTROS ABOGADOS SAS")
    assert [(p.accion, p.exacta) for p in props(s, justa)] == [("certificacion", True)]
    assert [(p.accion, p.exacta) for p in props(s, parte)] == [("certificacion", False)] and props(s, ajena) == []
    aceptar(cliente_web, s, parte)
    assert c.saldo == 2_500_000 and s.query(PagoParticipacion).count() == 1 and props(s, justa) == []
    # De dos facturas del mismo cliente se cobra la elegida, no la más antigua
    vieja, nueva = venta(s, "V-1", "2026-01-10", 900_000), venta(s, "V-2", "2026-03-10", 700_000)
    m = linea(s, b[0], "2026-04-10", 700_000, "PAGO")
    aceptar(cliente_web, s, m)
    rec = s.query(Recaudo).one()
    assert [a.documento_id for a in rec.aplicaciones] == [nueva.id] and vieja.id != nueva.id
    venta(s, "V-3", "2026-04-30", 650_000)
    assert props(s, linea(s, b[0], "2026-04-10", 650_000)) == []  # la factura todavía no existía


def test_intereses_se_proponen_pero_no_entran_en_el_lote(cliente_web, s, b):
    m = linea(s, b[0], "2026-04-30", 5_000, "ABONO INTERESES AHORROS")
    assert [p.accion for p in props(s, m)] == ["intereses"] and not lote(s, b[0])
    aceptar(cliente_web, s, m)
    assert s.query(OtroIngreso).one().cuenta == "421005" and saldo(s, "421005") == -5_000


# ------------------------------------------------------------------ lote

def test_lote_acepta_las_seguras_y_omite_las_que_cambiaron(cliente_web, s, b):
    f1, f2 = gasto(s, "2026-03-01", 100_000, numero="F-1"), gasto(s, "2026-03-01", 200_000, numero="F-2")
    m1, m2 = linea(s, b[0], "2026-03-10", -100_000, "UNO"), linea(s, b[0], "2026-03-10", -200_000, "DOS")
    sale, _ = linea(s, b[0], "2026-03-11", -300_000), linea(s, b[1], "2026-03-11", 300_000)
    html = cliente_web.get(f"/bancos/conciliacion?banco={b[0][0]}").get_data(as_text=True)
    assert "Aceptar las sugerencias seguras (3)" in html
    html = cliente_web.get(f"/bancos/conciliacion/seguras?banco={b[0][0]}").get_data(as_text=True)
    assert html.count('name="aceptar"') == 3 and s.query(PagoGasto).count() == 0
    lista = [(Vivo(s, m), p) for m, p in lote(s, b[0])]
    cliente_web.post(f"/gastos/{f2.id}", data={"accion": "pago", "pago_fecha": "2026-03-02", "pago_cuenta": "110505",
                                               "pago_valor": "200000"})  # mientras tanto se pagó de otra forma
    html = confirmar(cliente_web, b[0], lista)
    assert "2 sugerencias aceptadas" in html and "10/03 DOS, $ 200.000: ya no coincide" in html
    assert (m1.estado, m2.estado, sale.estado) == ("conciliado", "pendiente", "conciliado")
    s.expire_all()
    assert s.get(Gasto, f1.id).saldo == 0 and s.query(PagoGasto).count() == 2
    assert "No hay sugerencias seguras" in cliente_web.get(f"/bancos/conciliacion/seguras?banco={b[0][0]}",
                                                           follow_redirects=True).get_data(as_text=True)


def test_lote_no_toma_nominas_iguales(cliente_web, s, b):
    _empleado(cliente_web, s, UNO)
    _empleado(cliente_web, s, DOS)
    cliente_web.post("/nomina/nuevo", data={"periodo": "2026-03"})
    neto = _nominas(s)[UNO[0]].neto
    lineas = [linea(s, b[0], "2026-03-31", -neto) for _ in range(2)]
    assert all(len(props(s, m)) == 2 for m in lineas) and not lote(s, b[0])
    aceptar(cliente_web, s, lineas[0])
    assert len(lote(s, b[0])) == 1  # resuelta la primera, la otra ya no tiene dudas


def test_mes_bloqueado_muestra_la_propuesta_y_pide_permiso(cliente_web, s, b):
    g = gasto(s, "2026-03-01", 100_000, numero="F-1")
    m = linea(s, b[0], "2026-03-10", -100_000)
    bloquear(s, "2026-04-30")
    assert len(props(s, m)) == 1 and not lote(s, b[0])
    html = aceptar(cliente_web, s, m)
    assert "Permitir meses bloqueados" in html and m.estado == "pendiente" and g.pagos == []
    aceptar(cliente_web, s, m, mover_bloqueo="on")
    assert m.estado == "conciliado" and contab.periodo_bloqueado_hasta(s) == date(2026, 4, 30)
    assert "bloqueado" in post(cliente_web, m, accion="pendiente") and m.estado == "conciliado"
    post(cliente_web, m, accion="pendiente", mover_bloqueo="on")
    assert m.estado == "pendiente" and g.pagos == [] and contab.periodo_bloqueado_hasta(s) == date(2026, 4, 30)


def test_anio_cerrado_no_se_toca_ni_con_permiso(cliente_web, s, b, monkeypatch):
    gasto(s, "2026-03-01", 100_000, numero="F-1")
    m = linea(s, b[0], "2026-03-10", -100_000)
    monkeypatch.setattr(contab, "anio_cerrado", lambda session, anio: anio == 2026)
    assert not lote(s, b[0])
    assert "ya está cerrado" in aceptar(cliente_web, s, m, mover_bloqueo="on") and m.estado == "pendiente"


# ------------------------------------------------------------------ categoría aprendida

@pytest.mark.parametrize("descripcion, clave", [
    ("Pago PSE Papelería 123  Central", "PAGO PSE PAPELERIA CENTRAL"), ("TRANSFERENCIA 0045", ""), ("PAGO PSE", ""),
    ("COMPRA EN 2231", ""), ("DEBITO AUTOMATICO", ""), ("4X1000", ""), ("COMCEL 3001234567", "COMCEL")])
def test_clave_de_la_descripcion(descripcion, clave):
    assert conciliacion.clave_descripcion(descripcion) == clave


def test_categoria_aprendida(cliente_web, s, b):
    papeleria, aseo = s.query(CategoriaGasto).filter(CategoriaGasto.cuenta.like("51%")).order_by(CategoriaGasto.id)[:2]
    ids, nombres = (papeleria.id, aseo.id), (papeleria.nombre, aseo.nombre)
    for i, (fecha, cat) in enumerate([("2026-01-10", ids[0]), ("2026-02-10", ids[1])]):
        post(cliente_web, linea(s, b[0], fecha, -1_000 - i, f"PAPELERIA CENTRAL {i}{i}"), accion="gasto", categoria_id=cat)
        post(cliente_web, linea(s, b[0], fecha, -2_000 - i, f"PAGO PSE {i}"), accion="gasto", categoria_id=cat)
    igual, generica = linea(s, b[1], "2026-03-10", -3_000, "Papelería Central 987"), linea(s, b[1], "2026-03-10", -4_000, "PAGO PSE 5")
    s.expire_all()
    movs = [s.get(MovimientoBanco, m.id) for m in (igual, generica)]
    assert {k: c.nombre for k, c in conciliacion.categorias_aprendidas(s, movs).items()} == {igual.id: nombres[1]}
    html = cliente_web.get(f"/bancos/conciliacion?banco={b[1][0]}").get_data(as_text=True)
    assert html.count("usada la última vez") == 1 and html.count("Elija la categoría…") == 2
    s.get(CategoriaGasto, ids[1]).activa = False
    s.commit()
    assert conciliacion.categorias_aprendidas(s, [s.get(MovimientoBanco, igual.id)]) == {}
