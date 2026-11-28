"""Regresiones de la segunda ronda de auditoría: saldo a favor de IVA en los estados financieros, orden de los 2593
del bimestre 6 pagados en enero y borrador del F300. Cifras ficticias."""
import io
import re
from datetime import date
from decimal import Decimal as D

from openpyxl import load_workbook
from recibo_2593_sintetico import pdf_2593
from test_auditoria_160_impuestos import _banco, _cliente, _gasto, _saldo, _venta

from app import contab, impuestos, informes, reportes
from app.models import CategoriaGasto, Gasto, PagoImpuesto


def _texto(r):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r.get_data(as_text=True)))


# ------------------------------------------------------------------ hallazgo 0: saldo a favor de IVA en el balance

def _anio_con_iva_a_favor(cliente_web, s):
    """Capital de 20 millones; FV de 1.000.000 + IVA 190.000; gasto de contado de 5.000.000 + IVA 950.000 descontable
    y un gasto a crédito sin IVA de 2.000.000. La 2408 queda con saldo débito de 760.000 (saldo a favor)."""
    r = cliente_web.post("/contabilidad/asiento/nuevo", data={
        "fecha": "2026-01-02", "descripcion": "Aporte de capital", "cuenta": [_banco(s).cuenta, "310505"],
        "tercero": ["", ""], "detalle": ["", ""], "debito": ["20.000.000", ""], "credito": ["", "20.000.000"]})
    assert r.status_code == 302
    c = _cliente(s)
    _venta(s, c, "FV-1", D("1000000"), date(2026, 1, 15))
    _gasto(s, D("5000000"), D("950000"), date(2026, 2, 10))
    prov = _cliente(s, "900777888")
    cat = s.query(CategoriaGasto).filter(CategoriaGasto.cuenta.like("51%")).first()
    g = Gasto(tipo_soporte="FE", numero="P-CRED", fecha=date(2026, 2, 12), vencimiento=date(2026, 3, 12),
              categoria=cat, proveedor=prov, subtotal=D("2000000"), iva=D(0), total=D("2000000"),
              forma_pago="credito")
    s.add(g)
    s.flush()
    contab.contabilizar_gasto(s, g)
    s.commit()
    assert impuestos.declaracion_iva(s, 2026).saldo == D("-760000")
    assert _saldo(s, "2408") == D("760000")  # saldo débito en la cuenta del pasivo


def test_saldo_debito_de_iva_se_presenta_en_el_activo(cliente_web, s):
    _anio_con_iva_a_favor(cliente_web, s)
    bg = reportes.balance_general(s, date(2026, 3, 31))
    assert bg["cuadre"] == 0
    assert all(v > 0 for _, v in bg["det_pasivo"])  # ningún pasivo negativo
    assert bg["pasivo"] == D("2000000")
    lineas = {c.codigo: (c.nombre, v) for c, v in bg["det_activo"]}
    assert lineas["2408"][1] == D("760000") and "saldo a favor" in lineas["2408"][0].lower()
    assert bg["activo"] == D("14050000") + D("1190000") + D("760000")
    assert bg["activo"] == bg["pasivo"] + bg["total_patrimonio"]
    t = _texto(cliente_web.get("/contabilidad/balance?corte=2026-03-31"))
    activo, pasivo = t.split("PASIVO", 1)
    pasivo = pasivo.split("PATRIMONIO", 1)[0]
    assert "Saldo a favor de IVA" in activo and "760.000" in activo
    assert "2408" not in pasivo and "-$" not in pasivo and "−$" not in pasivo


def test_indicadores_no_usan_pasivo_negativo_por_iva_a_favor(cliente_web, s):
    _anio_con_iva_a_favor(cliente_web, s)
    ind = {i["nombre"]: i["valor"] for i in informes.indicadores(s, 2026, date(2026, 3, 31))}
    # activo corriente 16.000.000 (bancos, cartera y el saldo a favor) sobre pasivo corriente 2.000.000
    assert ind["Razón corriente"] == D("8.00")
    assert ind["Endeudamiento"] == D("12.5")


def test_paquete_presenta_el_saldo_a_favor_de_iva_en_el_activo(cliente_web, s):
    _anio_con_iva_a_favor(cliente_web, s)
    r = cliente_web.get("/contabilidad/paquete?desde=2026-01-01&hasta=2026-03-31")
    assert r.status_code == 200
    ws = load_workbook(io.BytesIO(r.data))["Balance general"]
    filas = [(str(a.value or "").strip(), b.value) for a, b in ws.iter_rows(min_row=2, max_col=2)]
    i_pasivo = next(i for i, (k, _) in enumerate(filas) if k == "PASIVO")
    assert dict(filas)["PASIVO"] == 2000000
    assert any(k.startswith("2408") and v == 760000 for k, v in filas[:i_pasivo])
    assert not any(k.startswith("2408") for k, _ in filas[i_pasivo:])


def test_comparativo_balance_no_muestra_pasivo_negativo(cliente_web, s):
    _anio_con_iva_a_favor(cliente_web, s)
    filas = informes.comparativo_balance(s, date(2026, 3, 31))["filas"]
    pasivo = next(f for f in filas if f["concepto"] == "PASIVO")
    assert pasivo["actual"] == D("2000000")


# ------------------------------------------------------------------ hallazgo 8: orden de los 2593 de enero

def _simple_causado_2025(s):
    _venta(s, _cliente(s), "FV-1", D("100000000"), date(2025, 6, 10), iva=False)
    s.commit()
    impuestos.causar_simple_anual(s, 2025)
    s.commit()
    assert _saldo(s, "240405") == D("-5900000")


def _post_pago(cliente_web, s, fecha, valor, numero=""):
    r = cliente_web.post("/impuestos/pago", data={
        "formulario": "2593", "anio": "2025", "bimestre": "6", "fecha": fecha, "valor_simple": valor,
        "valor_iva": "0", "banco_id": str(_banco(s).id), "numero_formulario": numero})
    assert r.status_code == 302


def test_2593_de_enero_con_fecha_anterior_registrado_despues(cliente_web, s):
    _simple_causado_2025(s)
    _post_pago(cliente_web, s, "2026-01-20", "3.540.000")
    _post_pago(cliente_web, s, "2026-01-10", "3.540.000")
    s.expire_all()
    assert s.query(PagoImpuesto).count() == 2
    assert _saldo(s, "240405") == 0
    assert _saldo(s, "135595") == D("1180000")


def test_2593_de_enero_importado_con_fecha_anterior(cliente_web, s):
    from test_participacion import _leer
    _simple_causado_2025(s)
    _post_pago(cliente_web, s, "2026-01-20", "3.540.000", numero="25930000000099")
    pdf = pdf_2593(anio=2025, bimestre=6, numero="25930000000061", ingresos=60_000_000, tarifa="5.9", ica=900_000,
                   pension=0, recibo_490="4911000000061", fecha_pago="20260110")
    _, filas, fechas, _ = _leer(cliente_web, [pdf])
    assert len(filas) == 1
    i, archivo = filas[0]
    assert fechas.get(i) == "2026-01-10"
    form = {"accion": "registrar", "banco_id": str(_banco(s).id), "contrato_id": "", "fila": [i],
            f"archivo_{i}": archivo, f"fecha_{i}": fechas[i], f"pagar_{i}": "on", f"ingreso_{i}": "0"}
    cliente_web.post("/impuestos/recibos", data=form, follow_redirects=True)
    s.expire_all()
    assert s.query(PagoImpuesto).count() == 2
    assert _saldo(s, "240405") == 0
    assert _saldo(s, "135595") == D("1180000")


# ------------------------------------------------------------------ hallazgo 2: base bruta y devoluciones en el F300

def test_f300_muestra_base_bruta_junto_al_iva_generado(cliente_web, s):
    c = _cliente(s)
    fv = _venta(s, c, "FV-1", D("10000000"), date(2026, 1, 15))
    _venta(s, c, "NC-1", D("4000000"), date(2026, 2, 10), tipo="NC", referencia=fv)
    s.commit()
    r = impuestos.resumen_iva(s, date(2026, 1, 1), date(2026, 12, 31))
    assert r.ingresos_gravados == D("6000000")  # neto, como antes
    assert r.ingresos_gravados_brutos == D("10000000") and r.devoluciones_gravadas == D("4000000")
    assert r.iva_generado == D("1900000") and r.iva_devoluciones == D("760000")
    t = _texto(cliente_web.get("/impuestos/f300?anio=2026"))
    assert re.search(r"Ingresos por servicios gravados a la tarifa general \$\s?10\.000\.000", t)
    assert re.search(r"Devoluciones en ventas gravadas[^$]*\$\s?4\.000\.000", t)
    t = _texto(cliente_web.get("/impuestos/iva/2026/1"))
    assert re.search(r"Ingresos gravados \(base\) \$\s?10\.000\.000", t)
    assert re.search(r"Devoluciones en ventas gravadas[^$]*\$\s?4\.000\.000", t)
