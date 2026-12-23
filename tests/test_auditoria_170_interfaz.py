"""Auditoría de la 1.7.0, interfaz: lectura de cifras, asiento manual, pagos F260/F300, filtros, conciliación y
enlaces a los documentos de origen. Datos ficticios."""
import html as h
import io
import json
import re
import shutil
import subprocess
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
BASE = (RAIZ / "app/templates/base.html").read_text(encoding="utf-8")
CSS = (RAIZ / "app/static/estilos.css").read_text(encoding="utf-8")
NODE = shutil.which("node")

# texto escrito -> valor en pesos; None: no se puede leer con seguridad y se rechaza
CIFRAS = {"4.711.000": "4711000", "4711000": "4711000", "$ 4.711.000": "4711000", "1.234,50": "1234.50",
          "1234,5": "1234.5", "4711000,5": "4711000.5", "250.000": "250000", "1234.5": "1234.5", "1000.00": "1000",
          "4,711,000": "4711000", "1,500,000.00": "1500000", "6,000.00": "6000", "12,345,678.90": "12345678.90",
          "0,004": "0.004", "-1.500": "-1500", "\u22121.500": "-1500", "1.234,567": "1234.567", "1234,567": "1234.567",
          "0": "0", "19": "19", ",5": "0.5",
          "1,500": None, "$ 150,000": None, "-1,500": None, "1.500,000.00": None, "1,50,000": None, "1.50.000": None,
          "abc": None, "1.2.3": None, "NaN": None, "1.5E+9": "1500000000", "12 a": None}


# ------------------------------------------------------------------ 34 y 44: una sola regla para leer pesos

@pytest.mark.parametrize("texto,esperado", CIFRAS.items())
def test_leer_pesos(texto, esperado):
    from app.formato import leer_pesos
    if esperado is None:
        with pytest.raises(ValueError):
            leer_pesos(texto)
    else:
        assert leer_pesos(texto) == D(esperado)


def test_leer_pesos_vacio_y_mensaje_del_ambiguo():
    from app.formato import leer_pesos
    assert leer_pesos("") == 0 and leer_pesos(None) == 0 and leer_pesos(D("12.5")) == D("12.5")
    with pytest.raises(ValueError, match=r"1\.500.*1,5"):
        leer_pesos("1,500")


def _js(expresion):
    """Evalúa con node las funciones de lectura de base.html (el bloque marcado) y devuelve el JSON."""
    bloque = BASE[BASE.index("// <lectura de cifras>"):BASE.index("// </lectura de cifras>")]
    r = subprocess.run([NODE, "-e", f"const window = globalThis;\n{bloque}\nconsole.log(JSON.stringify({expresion}))"],
                       capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.mark.skipif(not NODE, reason="node no está instalado")
def test_el_navegador_lee_las_cifras_igual_que_el_servidor():
    textos = list(CIFRAS)
    leidos = _js(f"{json.dumps(textos)}.map(t => [Number.isNaN(leerPesos(t)) ? null : leerPesos(t), num(t)])")
    for texto, (valor, para_totales) in zip(textos, leidos):
        esperado = None if CIFRAS[texto] is None else float(CIFRAS[texto])
        assert valor == esperado, texto
        assert para_totales == (esperado or 0), texto
    assert _js("['33.333', '33,333', '40 %', '19', '', 'x'].map(tasa)") == [33.333, 33.333, 40, 19, 0, 0]


def test_servidor_lee_miles_en_ingles_y_rechaza_el_ambiguo(cliente_web, s):
    from app.models import Banco, OtroIngreso
    b = s.query(Banco).first()
    datos = {"fecha": "2026-04-30", "banco_id": b.id, "cuenta": "421005", "concepto": "Intereses"}
    cliente_web.post("/bancos/ingresos/nuevo", data={**datos, "valor": "1,500,000.00"})
    assert s.query(OtroIngreso).one().valor == D("1500000")
    t = h.unescape(cliente_web.post("/bancos/ingresos/nuevo", data={**datos, "valor": "1,500"},
                                    follow_redirects=True).data.decode())
    assert s.query(OtroIngreso).count() == 1
    assert "1.500" in t and "dos maneras" in t and 'value="1,500"' in t  # se conserva lo escrito


def test_tarifa_ica_con_tres_decimales_no_se_lee_como_miles(cliente_web, s):
    from app import contab
    cliente_web.post("/informes/regimenes", data={"ica_por_mil": "9.660"})
    assert D(contab.config(s, "ica_por_mil")) == D("9.66")


# ------------------------------------------------------------------ 45: porcentaje de participación

def test_porcentaje_de_participacion_con_su_propia_lectura(cliente_web, s):
    from app.formato import leer_porcentaje
    from app.models import CertificacionParticipacion, ContratoParticipacion, Tercero
    assert leer_porcentaje("33.333") == leer_porcentaje("33,333 %") == D("33.333")
    with pytest.raises(ValueError):
        leer_porcentaje("1.234,5")
    t = Tercero(nit="900300400", nombre="Gestora Ficticia S.A.S.", tipo_doc="31", es_cliente=True)
    k = ContratoParticipacion(nombre="Contrato K", gestor=t, porcentaje=D("33.333"))
    s.add_all([t, k])
    s.commit()
    cliente_web.post("/participacion/certificacion/nueva", data={
        "contrato_id": k.id, "fecha": "2026-03-31", "periodo_desde": "2026-03-01", "periodo_hasta": "2026-03-31", "ingresos_contrato": "60.000.000", "porcentaje": "33.333",
        "valor": "19.999.800"})
    c = s.query(CertificacionParticipacion).one()
    assert (c.porcentaje, c.valor) == (D("33.333"), D("19999800"))
    pagina = cliente_web.get(f"/participacion/certificacion/{c.id}").data.decode()
    assert 'value="33,333"' in pagina and "num(pct.value)" not in pagina and "tasa(pct.value)" in pagina
    assert 'value="33,333"' in cliente_web.get(f"/participacion/contrato/{k.id}").data.decode()
    assert "33.333" not in cliente_web.get("/participacion/?anio=2026").data.decode().split("<script>")[0]


# ------------------------------------------------------------------ 35 y 36: asiento manual

def _asiento(web, cuentas, terceros=("", ""), textos=None, debito=("100.000", ""), credito=("", "100.000"), url="/contabilidad/asiento/nuevo", **otros):
    datos = {"fecha": "2026-03-10", "descripcion": "Ajuste de prueba", "cuenta": list(cuentas),
             "tercero": list(terceros), "detalle": ["uno", "dos"], "debito": list(debito), "credito": list(credito)}
    if textos:
        datos["tercero_txt"] = list(textos)
    datos.update(otros)
    return h.unescape(web.post(url, data=datos, follow_redirects=True).data.decode())


def _homonimos(s):
    from app.models import Tercero
    a = Tercero(nit="700111", nombre="Persona Homónima", tipo_doc="13")
    b = Tercero(nit="700222", nombre="Persona Homónima", tipo_doc="31")
    s.add_all([a, b])
    s.commit()
    return a.id, b.id


def test_terceros_homonimos_se_distinguen_por_el_nit(cliente_web, s):
    from app.models import Asiento
    a, b = _homonimos(s)
    _asiento(cliente_web, ["530505", "110505"], [a, a])
    asiento = s.query(Asiento).filter_by(tipo="AJ").one()
    assert [m.tercero_id for m in asiento.lineas] == [a, a]
    pagina = h.unescape(cliente_web.get(f"/contabilidad/asiento/{asiento.id}").data.decode())
    assert "Persona Homónima · 700111" in pagina and "Persona Homónima · 700222" in pagina
    # cada opción lleva su propio id y la línea conserva el suyo
    assert re.search(rf'name="tercero" value="{a}"', pagina)
    # El navegador recalcula el tercero solo cuando cambia ese campo, no con cualquier dato de la fila
    assert "e.target.matches('.tercero-txt')" in pagina


def test_tercero_escrito_sin_elegir_de_la_lista(cliente_web, s):
    from app.models import Asiento
    a, b = _homonimos(s)
    t = _asiento(cliente_web, ["530505", "110505"], textos=["Persona Homónima", ""])
    assert "más de un tercero" in t and s.query(Asiento).filter_by(tipo="AJ").count() == 0
    t = _asiento(cliente_web, ["530505", "110505"], textos=["Nadie Conocido", ""])
    assert "línea 1" in t and "de la lista" in t and 'value="Nadie Conocido"' in t
    _asiento(cliente_web, ["530505", "110505"], textos=["700222", "Persona Homónima · 700111"])
    assert [m.tercero_id for m in s.query(Asiento).filter_by(tipo="AJ").one().lineas] == [b, a]


def test_cuenta_por_nombre_exacto_y_nombre_ambiguo(cliente_web, s):
    from app.models import Asiento, Cuenta
    t = _asiento(cliente_web, ["Cesantías", "250505"])
    assert "Asiento guardado." in t
    assert s.query(Asiento).filter_by(tipo="AJ").one().lineas[0].cuenta == "510530"
    # Todas las cuentas de movimiento con nombre único se pueden elegir por él
    from app.routes.contabilidad import _cuenta_escrita
    cuentas = s.query(Cuenta).filter_by(movimiento=True, activa=True).all()
    nombres = [c.nombre.lower() for c in cuentas]
    for c in cuentas:
        if nombres.count(c.nombre.lower()) == 1:
            assert _cuenta_escrita(s, c.nombre) == c.codigo
    t = _asiento(cliente_web, ["cesantías sobre", "250505"])
    assert "no existe" in t
    t = _asiento(cliente_web, ["depreciación", "250505"])
    assert "varias cuentas" in t and "código" in t and "1592" in t


def test_error_en_el_asiento_no_borra_lo_escrito(cliente_web, s):
    a, _ = _homonimos(s)
    t = _asiento(cliente_web, ["530505", "110505"], [a, ""], ["Persona Homónima · 700111", ""], credito=("", "90.000"))
    assert "no cuadra" in t
    for texto in ('value="Ajuste de prueba"', 'value="530505"', 'value="110505"', 'value="100.000"', 'value="90.000"',
                  'value="uno"', 'value="dos"', 'value="2026-03-10"', 'value="Persona Homónima · 700111"',
                  f'name="tercero" value="{a}"'):
        assert texto in t, texto
    # Una línea con valor y sin cuenta se avisa en vez de descartarse en silencio
    t = _asiento(cliente_web, ["530505", "110505", ""], ["", "", ""], debito=("100.000", "", "5.000"),
                 credito=("", "100.000", ""), detalle=["", "", ""])
    assert "línea 3" in t and 'value="5.000"' in t
    t = _asiento(cliente_web, ["530505", "110505"], debito=("1,500", ""), credito=("", "1,500"))
    assert "línea 1" in t and "dos maneras" in t and 'value="1,500"' in t


def test_editar_un_asiento_con_error_repinta_lo_escrito(cliente_web, s):
    from app.models import Asiento
    _asiento(cliente_web, ["530505", "110505"])
    a = s.query(Asiento).filter_by(tipo="AJ").one()
    t = _asiento(cliente_web, ["530505", "110505"], debito=("777.000", ""), url=f"/contabilidad/asiento/{a.id}")
    assert 'value="777.000"' in t and s.get(Asiento, a.id).lineas[0].debito == D("100000")


# ------------------------------------------------------------------ 37 y 48: pagos del F260 y del F300

@pytest.mark.parametrize("formulario,campo,pantalla", [("260", "valor_simple", "f260"), ("300", "valor_iva", "f300")])
def test_pago_de_declaracion_anual_se_ve_y_se_elimina(cliente_web, s, formulario, campo, pantalla):
    from app.models import Asiento, Banco, PagoImpuesto
    url = f"/impuestos/{pantalla}?anio=2025"
    cliente_web.post("/impuestos/pago", content_type="multipart/form-data", data={
        "formulario": formulario, "anio": "2025", "fecha": "2026-04-20", campo: "1.000.000", "volver": url,
        "banco_id": s.query(Banco).first().id, "archivo": (io.BytesIO(b"%PDF-1.4 ficticio"), "declaracion.pdf")})
    p = s.query(PagoImpuesto).one()
    a = s.query(Asiento).filter_by(origen=f"impuesto:{p.id}").one()
    t = cliente_web.get(url).data.decode()
    assert f'href="/archivo/{p.archivo}"' in t and f"/contabilidad/asiento/{a.id}" in t
    assert f'action="/impuestos/pago/{p.id}/eliminar"' in t and 'enctype="multipart/form-data"' in t
    assert f'name="volver" value="{url}"' in t and 'type="file" name="archivo"' in t
    r = cliente_web.post(f"/impuestos/pago/{p.id}/eliminar", data={"volver": url})
    assert r.headers["Location"].endswith(url) and s.query(PagoImpuesto).count() == 0


def test_f300_sugiere_el_saldo_del_formulario(cliente_web, s, monkeypatch):
    from app import impuestos
    r = impuestos.ResumenIVA(date(2025, 1, 1), date(2025, 12, 31))
    r.iva_generado, r.iva_descontable, r.reteiva = D("10000400"), D("1000600"), D("1500060")
    monkeypatch.setattr(impuestos, "declaracion_iva", lambda s, a: impuestos.DeclaracionIVA(a, r, pagos_bimestrales=D("0")))
    t = cliente_web.get("/impuestos/f300?anio=2025").data.decode()
    assert re.search(r'name="valor_iva" value="7\.499\.000"', t)
    assert "Valor exacto $ 7.499.740" in t and "Valor exacto $ 7.500.000" not in t


# ------------------------------------------------------------------ 38: calendario

def test_enter_en_el_calendario_guarda_y_no_elimina(cliente_web, s):
    from app.models import Vencimiento
    t = cliente_web.get("/impuestos/calendario").data.decode()
    formulario = t[t.index('<form class="tarjeta tabla-scroll"'):]
    primero = re.search(r"<button[^>]*>", formulario).group()
    assert 'value="guardar"' in primero and "eliminar" not in primero
    # Eliminar una fila conserva las fechas editadas en las demás
    v1, v2, v3 = s.query(Vencimiento).order_by(Vencimiento.fecha).limit(3).all()
    ids, cumplido3 = (v1.id, v2.id, v3.id), v3.cumplido
    cliente_web.post("/impuestos/calendario", data={"eliminar": ids[0], f"fecha_{ids[1]}": "2026-08-14",
                                                    f"cumplido_{ids[1]}": "on"})
    assert s.get(Vencimiento, ids[0]) is None
    v2, v3 = s.get(Vencimiento, ids[1]), s.get(Vencimiento, ids[2])
    assert v2.fecha == date(2026, 8, 14) and v2.cumplido and v3.cumplido == cumplido3


# ------------------------------------------------------------------ 42: conciliación conserva página y corte

def test_conciliacion_conserva_pagina_y_corte(cliente_web, s):
    from app.models import Banco, MovimientoBanco
    b = s.query(Banco).first()
    for i in range(130):
        s.add(MovimientoBanco(banco_id=b.id, fecha=date(2026, 11, 1), descripcion=f"MOV {i}", valor=D(-1000 - i), huella=f"h{i}"))
    s.commit()
    t = cliente_web.get(f"/bancos/conciliacion?banco={b.id}&estado=pendiente&corte=2026-11-30&pagina=2").data.decode()
    mid = int(re.search(r'action="/bancos/movimiento/(\d+)"', t).group(1))
    fila = t[t.index(f'action="/bancos/movimiento/{mid}"'):]
    campos = dict(re.findall(r'<input type="hidden" name="(volver_\w+)" value="([^"]*)">', fila[:fila.index("</form>")]))
    assert campos == {"volver_estado": "pendiente", "volver_pagina": "2", "volver_corte": "2026-11-30"}
    for accion in ("ignorar", "pendiente", "nada"):
        destino = cliente_web.post(f"/bancos/movimiento/{mid}", data={"accion": accion, **campos}).headers["Location"]
        assert "pagina=2" in destino and "corte=2026-11-30" in destino and "estado=pendiente" in destino
    # Sin fecha elegida no se agrega un corte que el usuario no pidió
    destino = cliente_web.post(f"/bancos/movimiento/{mid}", data={"accion": "ignorar", "volver_corte": "x"}).headers["Location"]
    assert "corte" not in destino and "pagina" not in destino


# ------------------------------------------------------------------ 41, 56, 65 y 66: documento de origen

def test_origen_de_pila_y_nomina_con_nombre_y_enlace(cliente_web, s):
    from app.models import Asiento, MovimientoBanco, NominaEmpleado, PlanillaPila
    from test_nomina import _con_pila
    _con_pila(cliente_web, s)
    from app.models import Banco
    banco = s.query(Banco).order_by(Banco.id).first()
    cliente_web.post("/nomina/2026-03", data={"accion": "pagar_todos", "fecha": "2026-03-31", "banco_id": banco.id})
    p, n = s.query(PlanillaPila).one(), s.query(NominaEmpleado).order_by(NominaEmpleado.id).first()
    for origen, enlace, nombre in ((f"pila:{p.id}", f"/pila/{p.id}", f"Planilla PILA {p.numero}"),
                                   (f"nomina:{n.id}", "/nomina/2026-03", "Nómina de"),
                                   (f"pagonomina:{n.id}", "/nomina/2026-03", "Pago de la nómina de")):
        a = s.query(Asiento).filter_by(origen=origen).first()
        t = h.unescape(cliente_web.get(f"/contabilidad/asiento/{a.id}").data.decode())
        assert f'<a href="{enlace}">{nombre}' in t and origen not in t
    for i, (tipo, oid, valor) in enumerate((("pila", p.id, p.total), ("pagonomina", n.id, n.pago_valor))):
        s.add(MovimientoBanco(banco_id=banco.id, fecha=date(2026, 3, 31), descripcion=f"D{i}", valor=-valor, huella=f"o{i}",
                              estado="conciliado", origen_tipo=tipo, origen_id=oid))
    s.commit()
    t = h.unescape(cliente_web.get(f"/bancos/conciliacion?banco={banco.id}&estado=todos").data.decode())
    assert f'href="/pila/{p.id}"' in t and 'href="/nomina/2026-03"' in t
    assert ">pila<" not in t and ">pagonomina<" not in t


def test_documento_origen_de_todos_los_tipos(app, cliente_web, s):
    """Un solo lugar da el nombre y el enlace de cada origen; un documento borrado o un tipo nuevo no rompe la página."""
    from app.models import (Banco, CategoriaGasto, CertificacionParticipacion, ContratoParticipacion, CruceAnticipo,
                            DocumentoVenta, Gasto, OtroIngreso, PagoGasto, PagoImpuesto, PagoParticipacion, Recaudo, Tercero)
    from app.routes import documento_origen
    f, b = date(2026, 2, 3), s.query(Banco).first()
    t = Tercero(nit="900300400", nombre="Cliente Ficticio S.A.S.", tipo_doc="31", es_cliente=True, es_proveedor=True)
    s.add(t)
    s.flush()
    v = DocumentoVenta(tipo="FV", numero="ALC-1", fecha=f, cliente=t, subtotal=D(100), base_gravada=D(0), iva=D(0), total=D(100))
    r = Recaudo(fecha=f, cliente=t, banco=b, valor=D(100))
    g = Gasto(tipo_soporte="FE", numero="FE-9", fecha=f, proveedor=t, categoria=s.query(CategoriaGasto).first(), subtotal=D(100),
              iva=D(0), total=D(100), forma_pago="credito", cuenta_pago=b.cuenta)
    k = ContratoParticipacion(nombre="K", gestor=t)
    c = CertificacionParticipacion(contrato=k, fecha=f, valor=D(100))
    s.add_all([v, r, g, c])
    s.flush()
    cr = CruceAnticipo(fecha=f, recaudo=r, documento=v, valor=D(1))
    pg = PagoGasto(gasto=g, fecha=f, cuenta_pago=b.cuenta, valor=D(1))
    pp = PagoParticipacion(certificacion=c, fecha=f, banco=b, valor=D(1))
    oi = OtroIngreso(fecha=f, banco_id=b.id, cuenta="421005", valor=D(1), descuentos=D(0), concepto="Intereses")
    i1 = PagoImpuesto(formulario="2593", anio=2026, bimestre=1, fecha=f, valor_simple=D(1), valor_iva=D(0), banco_id=b.id)
    i2 = PagoImpuesto(formulario="260", anio=2025, fecha=f, valor_simple=D(1), valor_iva=D(0), banco_id=b.id)
    i3 = PagoImpuesto(formulario="300", anio=2025, fecha=f, valor_simple=D(0), valor_iva=D(1), banco_id=b.id)
    s.add_all([cr, pg, pp, oi, i1, i2, i3])
    s.commit()
    esperado = {f"venta:{v.id}": ("Factura de venta ALC-1", f"/ventas/{v.id}"),
                f"recaudo:{r.id}": ("Recaudo de Cliente Ficticio S.A.S.", f"/recaudos/{r.id}"),
                f"gasto:{g.id}": ("Gasto FE-9", f"/gastos/{g.id}"),
                f"pagogasto:{pg.id}": ("Pago a proveedor del gasto FE-9", f"/gastos/{g.id}"),
                f"cruce:{cr.id}": ("Cruce de anticipo con la factura ALC-1", f"/ventas/{v.id}"),
                f"otroingreso:{oi.id}": ("Ingreso sin factura: Intereses", f"/bancos/ingresos/{oi.id}"),
                f"participacion:{c.id}": ("Certificación de cuentas en participación", f"/participacion/certificacion/{c.id}"),
                f"pagoparticipacion:{pp.id}": ("Pago de cuentas en participación", f"/participacion/certificacion/{c.id}"),
                f"impuesto:{i1.id}": ("Pago del recibo 2593, bimestre 1 de 2026", "/impuestos/simple?anio=2026"),
                f"impuesto:{i2.id}": ("Pago del F260 de 2025", "/impuestos/f260?anio=2025"),
                f"impuesto:{i3.id}": ("Pago del F300 de 2025", "/impuestos/f300?anio=2025"),
                "simple:2025": ("Causación del impuesto SIMPLE 2025", "/impuestos/f260?anio=2025"),
                "cierre:2025": ("Cierre del año 2025", "/contabilidad/cierre?anio=2025"),
                f"depre:{g.id}:202603": ("Depreciación del gasto FE-9", f"/gastos/{g.id}"),
                "pila:999": ("Planilla PILA", ""), "pilacausa:999": ("Planilla PILA", ""), "gasto:999": ("Gasto", ""),
                "nuevotipo:3": ("Documento automático", "")}
    with app.test_request_context():
        for origen, (nombre, enlace) in esperado.items():
            assert documento_origen(s, origen) == (nombre, enlace), origen
    for _, enlace in esperado.values():
        if enlace:
            assert cliente_web.get(enlace).status_code == 200, enlace


# ------------------------------------------------------------------ 43: cotización

def test_cotizacion_conserva_las_lineas_si_falla(cliente_web, s):
    from app.models import Cotizacion, Tercero
    t = Tercero(nit="900300400", nombre="Cliente Ficticio S.A.S.", tipo_doc="31", es_cliente=True)
    s.add(t)
    s.commit()
    datos = {"fecha": "2026-05-04", "cliente_id": t.id, "titulo": "Propuesta X", "descripcion": ["Etapa uno", "Etapa dos"],
             "valor": ["4.000.000", "2.500.000"], "iva_pct": ["19", "16"], "accion": "guardar"}
    p = h.unescape(cliente_web.post("/cotizaciones/nueva", data=datos).data.decode())
    assert "debe ser 0, 5 o 19" in p and s.query(Cotizacion).count() == 0
    for texto in ("Etapa uno", "Etapa dos", "4.000.000", "2.500.000"):
        assert f'value="{texto}"' in p
    assert '<select name="iva_pct"' in p
    p = h.unescape(cliente_web.post("/cotizaciones/nueva", data={**datos, "iva_pct": ["19", "0"], "valor": ["4,000", "2.500.000"]}).data.decode())
    assert "línea 1" in p and 'value="4,000"' in p and s.query(Cotizacion).count() == 0
    cliente_web.post("/cotizaciones/nueva", data={**datos, "iva_pct": ["19", "5"]})
    c = s.query(Cotizacion).one()
    p = h.unescape(cliente_web.post(f"/cotizaciones/{c.id}", data={**datos, "descripcion": ["Etapa nueva", ""]}).data.decode())
    assert 'value="Etapa nueva"' in p and 'value="Etapa dos"' not in p
    assert re.search(r'<option value="5" selected', h.unescape(cliente_web.get(f"/cotizaciones/{c.id}").data.decode()))


# ------------------------------------------------------------------ 47: UVT

def test_uvt_debe_ser_mayor_que_cero_y_se_puede_quitar(cliente_web, s):
    from app import contab, impuestos
    anio = date.today().year
    fija = impuestos.uvt(anio, s)
    def guardar(valor):
        t = cliente_web.post("/configuracion/", data={"accion": "empresa", "uvt_anio": anio, "uvt_valor": valor},
                             follow_redirects=True).data.decode()
        s.expire_all()
        return h.unescape(t)
    for malo in ("0", "-5", "abc", "52,374"):
        t = guardar(malo)
        assert "UVT" in t and "No se cambió" in t, malo
        assert not contab.config(s, f"uvt_{anio}")
    guardar("60.123,456")
    assert impuestos.uvt(anio, s) == D("60123.46")
    guardar("")  # vacío: el campo siempre llega vacío, no cambia nada
    assert impuestos.uvt(anio, s) == D("60123.46")
    t = guardar("fija")
    assert "valor fijo del programa" in t and impuestos.uvt(anio, s) == fija
    assert cliente_web.get("/").status_code == 200


# ------------------------------------------------------------------ 39, 82, 86, 88, 90 y 91: base y hoja de estilos

def test_filtro_de_fechas_espera_a_salir_de_las_fechas():
    assert "setTimeout(() => f.requestSubmit(), 700)" not in BASE
    bloque = BASE[BASE.index("// Filtros (formularios GET)"):BASE.index("// Copiar con un clic")]
    assert "focusout" in bloque and "defaultValue" in bloque


def test_saldos_del_banco_y_del_mayor_con_un_solo_formato_de_negativos(cliente_web, s):
    from app.models import Banco
    b = s.query(Banco).order_by(Banco.id).first()
    _asiento(cliente_web, ["530505", b.cuenta], fecha="2026-02-10")
    _asiento(cliente_web, ["530505", b.cuenta], fecha="2026-03-10")
    for url in (f"/bancos/movimientos?banco={b.id}&desde=2026-03-01&hasta=2026-03-31",
                f"/contabilidad/mayor?cuenta={b.cuenta}&desde=2026-03-01&hasta=2026-03-31"):
        t = cliente_web.get(url).data.decode()
        tabla = t[t.index("<tbody>"):t.index("</tbody>")]
        assert "\u2212$" not in tabla and tabla.count('class="neg"') == 3, url


def test_monto_con_cero_visible():
    from app.formato import monto
    assert "—" in monto(0) and monto(0, cero="$ 0") == "$ 0" and "(" in monto(-5, cero="$ 0")


def test_hoja_de_estilos():
    assert "details:not([open]) > summary:has(.cuenta)::after" in CSS
    assert not re.search(r"^nav\.lateral summary:has\(\.cuenta\)::after", CSS, re.M)
    assert re.search(r"^\.nota\.adv \{[^}]*var\(--adv\)", CSS, re.M)
    assert "size: landscape" in CSS and "table.cxp td.nombre { max-width: none; }" not in CSS
