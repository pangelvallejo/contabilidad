"""Pulido final de la interfaz: formularios DIAN que cuadran en miles y cifras que no se contradicen."""
from datetime import date
from decimal import Decimal as D

from app.impuestos import DeclaracionIVA, DeclaracionSimple, ResumenIVA


def _simple(**k):
    base = dict(anio=2026, ingresos=D("0"), ingresos_uvt=D("0"), tarifa=D("0.059"), impuesto=D("0"),
                ingresos_medios_electronicos=D("0"), descuento_medios_electronicos=D("0"), anticipos=D("0"),
                supera_limite=False)
    base.update(k)
    return DeclaracionSimple(**base)


def test_f260_saldo_es_la_resta_de_los_renglones_redondeados():
    # Neto exacto 25.933.400 y anticipos 16.320.600: el saldo exacto (9.612.800) redondeado daría 9.613.000,
    # pero el formulario resta los renglones ya redondeados: 25.933.000 − 16.321.000 = 9.612.000.
    dec = _simple(impuesto=D("25933400"), anticipos=D("16320600"))
    fm = dec.formulario
    assert fm["impuesto_neto"] == D("25933000") and fm["anticipos"] == D("16321000")
    assert fm["saldo"] == fm["impuesto_neto"] - fm["anticipos"] - fm["saldo_favor_anterior"] == D("9612000")
    # La contabilidad conserva el valor exacto
    assert dec.saldo == D("9612800")


def test_f260_neto_con_descuentos_redondeados():
    dec = _simple(impuesto=D("10000400"), descuento_medios_electronicos=D("40600"), descuento_pension=D("1200400"),
                  anticipos=D("5000000"), saldo_favor_anterior=D("300499"))
    fm = dec.formulario
    assert fm["impuesto_neto"] == D("10000000") - D("41000") - D("1200000")
    assert fm["saldo"] == fm["impuesto_neto"] - D("5000000") - D("300000")


def test_f300_totales_con_renglones_redondeados():
    r = ResumenIVA(date(2026, 1, 1), date(2026, 12, 31))
    r.iva_generado, r.iva_devoluciones = D("10000600"), D("200600")
    r.iva_descontable, r.reteiva = D("1500600"), D("300600")
    dec = DeclaracionIVA(2026, r, pagos_bimestrales=D("6000600"))
    fm = dec.formulario
    assert fm["iva_generado_neto"] == D("10001000") - D("201000")
    assert fm["neto"] == fm["iva_generado_neto"] - D("1501000") - D("301000")
    assert fm["saldo"] == fm["neto"] - D("6001000")


def test_macro_copiable_usa_el_valor_ya_redondeado(app):
    with app.app_context():
        m = app.jinja_env.get_template("impuestos/_macros.html").module
        celda = str(m.copiable(D("9612800"), abs=True, redondeado=D("9612000")))
        assert 'data-copiar="9612000"' in celda and ">9.612.000<" in celda and "9.612.800" in celda
        assert 'data-copiar="9613000"' in str(m.copiable(D("9612800")))
        assert ">1.000<" in str(m.copiable(D("-1200"), abs=True, redondeado=D("-1000")))


def test_asiento_manual_acepta_el_nombre_de_la_cuenta(cliente_web, s):
    from app.models import Asiento, Cuenta
    banco = s.query(Cuenta).filter_by(codigo="11200501").one()
    r = cliente_web.post("/contabilidad/asiento/nuevo", data={
        "fecha": "2026-12-02", "descripcion": "Aporte del socio", "cuenta": [banco.nombre, "310505 Capital"],
        "tercero": ["", ""], "detalle": ["", ""], "debito": ["1.000.000", ""], "credito": ["", "1.000.000"]})
    assert r.status_code == 302
    a = s.query(Asiento).filter_by(descripcion="Aporte del socio").one()
    assert sorted(m.cuenta for m in a.lineas) == ["11200501", "310505"]
    # Un texto que no corresponde a una sola cuenta sigue rechazándose
    r = cliente_web.post("/contabilidad/asiento/nuevo", data={
        "fecha": "2026-12-02", "descripcion": "x", "cuenta": ["Cuenta que no existe", "310505"],
        "tercero": ["", ""], "detalle": ["", ""], "debito": ["1", ""], "credito": ["", "1"]})
    assert r.status_code == 200 and "no existe" in r.data.decode()
