"""Pantallas de gastos y bancos: resumen y cortes por mes de Gastos, conciliación por pestañas e ingresos sin factura."""
from datetime import date
from decimal import Decimal as D

from app import contab
from app.models import Banco, CategoriaGasto, Gasto, MovimientoBanco, OtroIngreso, Tercero


def _gasto(s, numero, fecha, subtotal, forma="contado", banco=None):
    cat = s.query(CategoriaGasto).filter_by(cuenta="519530").one()
    prov = s.query(Tercero).filter_by(nit="800111222").one_or_none()
    if prov is None:
        prov = Tercero(nit="800111222", nombre="Papelería La Pluma", es_proveedor=True)
        s.add(prov)
        s.flush()
    g = Gasto(tipo_soporte="FE", numero=numero, fecha=fecha, proveedor=prov, categoria=cat, subtotal=D(subtotal),
              iva=D("0"), iva_descontable=False, total=D(subtotal), forma_pago=forma,
              cuenta_pago=banco.cuenta if forma == "contado" else None, origen="manual", revisado=True)
    s.add(g)
    s.flush()
    s.refresh(g)
    contab.contabilizar_gasto(s, g)
    return g


def test_gastos_resumen_y_cortes_por_mes(cliente_web, s):
    banco = s.query(Banco).first()
    _gasto(s, "PL-1", date(2026, 3, 5), "100000", banco=banco)
    _gasto(s, "PL-2", date(2026, 3, 20), "50000", forma="credito")
    _gasto(s, "PL-3", date(2026, 5, 2), "20000", banco=banco)
    s.commit()
    html = cliente_web.get("/gastos?anio=2026").get_data(as_text=True)
    # Un corte por mes con su número de gastos y su total
    assert "Marzo 2026 · 2 gastos" in html and "Mayo 2026 · 1 gasto" in html
    assert "$ 150.000" in html  # base de marzo
    # Franja: lo que queda por pagar enlaza al filtro, con su conteo
    assert "por_pagar=1" in html and "1 factura a crédito con saldo" in html
    # La lista filtrada conserva el título y el año
    html = cliente_web.get("/gastos?anio=2026&por_pagar=1").get_data(as_text=True)
    assert "Cuentas por pagar 2026" in html and "PL-2" in html and "PL-1" not in html


def test_gastos_vacio_con_salida(cliente_web, s):
    html = cliente_web.get("/gastos?anio=2019").get_data(as_text=True)
    assert "No hay gastos registrados en 2019" in html
    html = cliente_web.get("/gastos?anio=2019&revisar=1").get_data(as_text=True)
    assert "No hay gastos con estos filtros" in html and "Quitar filtros" in html


def test_conciliacion_pestanas_y_una_accion_por_linea(cliente_web, s):
    b1, b2 = s.query(Banco).order_by(Banco.id).limit(2).all()
    s.add_all([MovimientoBanco(banco_id=b1.id, fecha=date(2026, 6, 1), descripcion="COMISION MANEJO", valor=D("-14900"),
                               huella="i1"),
               MovimientoBanco(banco_id=b2.id, fecha=date(2026, 6, 2), descripcion="ABONO", valor=D("5000"), huella="i2")])
    s.commit()
    html = cliente_web.get(f"/bancos/conciliacion?banco={b1.id}").get_data(as_text=True)
    # Pestañas por banco y por estado; la salida sin sugerencia ofrece Crear gasto y el resto queda plegado
    assert f"banco={b2.id}" in html and "Conciliados" in html and "Ignorados" in html
    assert 'value="gasto"' in html and "Otras opciones" in html and 'value="ignorar"' in html
    assert '<td class="n"></td>\n      <td class="n">$ 14.900</td>' in html  # Salida con el valor absoluto
    html = cliente_web.get(f"/bancos/conciliacion?banco={b2.id}").get_data(as_text=True)
    assert 'value="recaudo"' in html and 'value="ingreso"' in html


def test_ingreso_sin_factura_no_muestra_none(cliente_web, s):
    b = s.query(Banco).first()
    oi = OtroIngreso(fecha=date(2026, 4, 30), banco_id=b.id, cuenta="421005", valor=D("9000"), descuentos=D("0"),
                     concepto="Intereses abril")
    s.add(oi)
    s.flush()
    contab.contabilizar_otro_ingreso(s, oi)
    s.commit()
    html = cliente_web.get(f"/bancos/ingresos/{oi.id}").get_data(as_text=True)
    assert 'value="None"' not in html and ">None</textarea>" not in html
    html = cliente_web.get("/bancos/ingresos?anio=2026").get_data(as_text=True)
    # Sin descuentos no se dibujan las columnas de descuentos y neto; el aviso de tercero es uno solo
    assert "Neto al banco" not in html and "1 ingreso no tiene tercero" in html
