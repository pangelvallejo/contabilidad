"""Hallazgos de la auditoría de la 1.6.0: núcleo contable (cierre, depreciación, PUC y flujo de caja)."""
from datetime import date
from decimal import Decimal

import pytest

from app import contab, informes, planeacion, reportes
from app.models import Asiento, Banco, CategoriaGasto, Cuenta, Gasto, Tercero
from tests.test_informes import _cliente, _factura, _gasto

D = Decimal


def _categoria_computo(s):
    return s.query(CategoriaGasto).filter_by(cuenta="152805").first()


def _activo(s, total, fecha, vida=None):
    g = _gasto(s, _categoria_computo(s), total, fecha, banco=s.query(Banco).first())
    g.vida_util_meses = vida
    s.commit()
    return g


# ------------------------------------------------------------------ depreciación en años cerrados

def test_depreciacion_automatica_no_entra_en_un_anio_cerrado(cliente_web, s):
    c = _cliente(s)
    _factura(s, c, "FV-1", D("10000000"), date(2025, 6, 15))
    s.commit()
    r = cliente_web.post("/contabilidad/cierre", data={"anio": "2025"}, follow_redirects=True)
    assert "cerrado" in r.get_data(as_text=True)
    assert reportes.balance_general(s, date(2025, 12, 31))["cuadre"] == 0
    # El usuario baja el bloqueo para registrar un computador olvidado de 2024 (año abierto)
    contab.set_config(s, "periodo_bloqueado_hasta", "2023-12-31")
    s.commit()
    g = _activo(s, D("3000000"), date(2024, 3, 10))
    creados, omitidos = planeacion.causar_depreciaciones(s, date(2026, 1, 31), forzar=True)
    assert omitidos == 12  # las doce cuotas de 2025
    assert creados == 10  # abr-dic 2024 y ene 2026
    en_2025 = (s.query(Asiento).filter(Asiento.origen.like(f"depre:{g.id}:2025%")).count())
    assert en_2025 == 0
    assert reportes.balance_general(s, date(2025, 12, 31))["cuadre"] == 0
    # La ruta avisa de las cuotas omitidas
    r = cliente_web.post("/contabilidad/depreciaciones", follow_redirects=True)
    assert "quedaron sin causar" in r.get_data(as_text=True)


def test_forzar_no_salta_la_proteccion_del_anio_cerrado(s):
    c = _cliente(s)
    _factura(s, c, "FV-1", D("1000000"), date(2025, 5, 1))
    s.commit()
    planeacion.cerrar_anio(s, 2025)
    lineas = [("519595", D("1000"), 0, None, None), (contab.CTA_CAJA, 0, D("1000"), None, None)]
    with pytest.raises(contab.ErrorContable, match="ya está cerrado"):
        contab.guardar_asiento(s, origen="prueba:1", tipo="AJ", fecha=date(2025, 12, 1), descripcion="x",
                               tercero_id=None, lineas=lineas, forzar=True)
    s.rollback()
    # forzar sí salta el bloqueo por declaración en un año abierto
    contab.set_config(s, "periodo_bloqueado_hasta", "2026-06-30")
    contab.guardar_asiento(s, origen="prueba:2", tipo="AJ", fecha=date(2026, 3, 1), descripcion="x",
                           tercero_id=None, lineas=lineas, forzar=True)
    s.commit()
    # cerrar y reabrir siguen funcionando
    planeacion.reabrir_anio(s, 2025)
    assert not planeacion.anio_cerrado(s, 2025)
    planeacion.cerrar_anio(s, 2025)
    assert planeacion.anio_cerrado(s, 2025)


# ------------------------------------------------------------------ vida útil reducida

def test_vida_util_menor_que_lo_depreciado_causa_el_saldo(s):
    g = _activo(s, D("3000000"), date(2025, 1, 10))
    assert planeacion.causar_depreciaciones(s, date(2025, 12, 31)) == (11, 0)
    assert planeacion.depreciacion_acumulada(s, g) == D("550000")
    g.vida_util_meses = 6
    s.commit()
    creados, _ = planeacion.causar_depreciaciones(s, date(2026, 11, 28))
    assert creados == 1
    assert planeacion.depreciacion_acumulada(s, g) == D("3000000")
    assert s.query(Asiento).filter_by(origen=f"depre:{g.id}:202601").one() is not None
    assert planeacion.causar_depreciaciones(s, date(2026, 11, 28)) == (0, 0)  # ya no queda nada


# ------------------------------------------------------------------ subcuentas de cuentas automáticas

@pytest.mark.parametrize("padre", ["11200501", "130505", "513535"])
def test_no_se_crean_subcuentas_de_cuentas_automaticas(cliente_web, s, padre):
    r = cliente_web.post("/contabilidad/puc", data={"codigo": padre + "01", "nombre": "Subcuenta de prueba"},
                         follow_redirects=True)
    assert "asientos automáticos" in r.get_data(as_text=True)
    s.expire_all()
    assert s.get(Cuenta, padre + "01") is None and s.get(Cuenta, padre).movimiento


def test_banco_sigue_sirviendo_para_pagar_tras_intentar_subcuenta(cliente_web, s):
    banco = s.query(Banco).first()
    cliente_web.post("/contabilidad/puc", data={"codigo": banco.cuenta + "01", "nombre": "x"})
    from app.routes.gastos import _cuenta_de_pago
    s.expire_all()
    assert _cuenta_de_pago(s, banco.cuenta) == banco.cuenta


def test_subcuenta_de_cuenta_libre_se_sigue_creando(cliente_web, s):
    r = cliente_web.post("/contabilidad/puc", data={"codigo": "13809501", "nombre": "Deudor de prueba"},
                         follow_redirects=True)
    assert "Cuenta creada" in r.get_data(as_text=True)
    s.expire_all()
    assert s.get(Cuenta, "13809501").movimiento and not s.get(Cuenta, "138095").movimiento


# ------------------------------------------------------------------ flujo de caja

def test_flujo_de_caja_concilia_con_cuentas_por_pagar_y_participacion(s):
    from app.models import CertificacionParticipacion, ContratoParticipacion
    cat = s.query(CategoriaGasto).filter_by(cuenta="519595").first()
    prov = Tercero(nit="800777666", nombre="Proveedor de prueba", es_proveedor=True)
    s.add(prov)
    s.flush()
    hoy = date(2026, 11, 28)
    _gasto(s, cat, D("1490000"), date(2026, 11, 20), forma="credito", proveedor=prov)
    nc = Gasto(tipo_soporte="NC", numero="NC-1", fecha=date(2026, 11, 22), vencimiento=date(2026, 11, 22),
               categoria=cat, proveedor=prov, subtotal=D("119000"), iva=0, iva_descontable=False, total=D("119000"),
               forma_pago="credito")
    s.add(nc)
    s.flush()
    contab.contabilizar_gasto(s, nc)
    gestor = Tercero(nit="900555444", nombre="Gestor de prueba", tipo_doc="31")
    s.add(gestor)
    s.flush()
    k = ContratoParticipacion(nombre="Contrato de prueba", gestor=gestor)
    s.add(k)
    s.flush()
    cert = CertificacionParticipacion(contrato=k, fecha=date(2026, 10, 31), valor=D("2000000"))
    s.add(cert)
    s.flush()
    contab.contabilizar_certificacion_participacion(s, cert)
    s.commit()
    filas, _ = planeacion.flujo_de_caja(s, 3, hoy=hoy)
    _, totales = informes.cuentas_por_pagar_edades(s, hoy)
    assert totales["total"] == D("1371000")
    assert sum((f.pagos_proveedores for f in filas), D(0)) == D("1371000")
    assert sum((f.entradas for f in filas), D(0)) == reportes.saldo_cuenta(s, contab.CTA_PARTICIPACION_POR_COBRAR, hoy)


def test_reparacion_de_reteiva_sigue_funcionando_en_un_anio_cerrado(s):
    """La reparación solo mueve cuentas de balance: puede aplicarse aunque el año ya esté cerrado."""
    from app.models import Movimiento, PagoImpuesto
    from tests.test_contabilidad import _escenario, cuadra
    _escenario(s)
    banco = s.query(Banco).first()
    pagos = []
    for fecha, simple in ((date(2026, 11, 19), D("885000")), (date(2026, 11, 25), D("10000"))):
        p = PagoImpuesto(formulario="2593", anio=2026, bimestre=5, fecha=fecha, valor_simple=simple, valor_iva=D("0"),
                         banco=banco)
        s.add(p)
        s.flush()
        contab.contabilizar_pago_impuesto(s, p)
        pagos.append(p)
    a2 = s.query(Asiento).filter_by(origen=f"impuesto:{pagos[1].id}").one()
    a2.lineas.append(Movimiento(cuenta=contab.CTA_IVA_GENERADO, debito=D("142500"), credito=0))
    a2.lineas.append(Movimiento(cuenta=contab.CTA_RETEIVA, debito=0, credito=D("142500")))
    s.commit()
    planeacion.cerrar_anio(s, 2026)
    assert contab.reparar_reteiva_duplicada(s) == [(2026, 5)]
    s.commit()
    assert reportes.saldo_cuenta(s, contab.CTA_RETEIVA) == 0
    assert reportes.balance_general(s, date(2026, 12, 31))["cuadre"] == 0
    cuadra(s)
