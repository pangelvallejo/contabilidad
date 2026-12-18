"""Hallazgos de la auditoría de la 1.6.0: informes, tablero y reportes (cifras ficticias)."""
from datetime import date
from decimal import Decimal

from app import contab, informes, planeacion, reportes
from app.models import (Banco, CategoriaGasto, CertificacionParticipacion, ContratoParticipacion, Cuenta, Gasto,
                        OtroIngreso, PagoParticipacion, Tercero)
from tests.test_informes import _cliente, _factura, _gasto

D = Decimal


def _categoria(s, cuenta):
    return s.query(CategoriaGasto).filter(CategoriaGasto.cuenta == cuenta).first()


# ------------------------------------------------------------------ 2: libro mayor con cierre implícito

def test_libro_mayor_aplica_cierre_implicito_como_el_balance(s):
    c = _cliente(s)
    _factura(s, c, "FV-2025", D("10000000"), date(2025, 6, 10))  # 2025 no se cierra
    _factura(s, c, "FV-2026", D("2000000"), date(2026, 2, 10))
    s.commit()
    filas, _, _ = reportes.balance_de_prueba(s, date(2026, 1, 1), date(2026, 12, 31))
    bp = {f.cuenta.codigo: f for f in filas}
    assert bp["415595"].saldo_inicial == 0 and bp["370505"].saldo_inicial == D("10000000")
    # El mayor de las cuentas de resultado arranca en cero el 1 de enero
    _, inicial, _, final = reportes.libro_mayor(s, "415595", date(2026, 1, 1), date(2026, 12, 31))
    assert inicial == bp["415595"].saldo_inicial == 0 and final == D("2000000")
    _, inicial, _, _ = reportes.libro_mayor(s, "41", date(2026, 1, 1), date(2026, 12, 31))
    assert inicial == 0
    # Con un periodo que empieza a mitad de año solo cuenta lo corrido del año
    _, inicial, _, _ = reportes.libro_mayor(s, "415595", date(2026, 3, 1), date(2026, 12, 31))
    assert inicial == D("2000000")
    # La 370505 (y sus prefijos) muestra el resultado de los años no cerrados
    for prefijo in ("370505", "3705", "3"):
        _, inicial, _, final = reportes.libro_mayor(s, prefijo, date(2026, 1, 1), date(2026, 12, 31))
        assert inicial == final == D("10000000"), prefijo
    # En un periodo de 2025 no hay años anteriores
    _, inicial, _, _ = reportes.libro_mayor(s, "370505", date(2025, 1, 1), date(2025, 12, 31))
    assert inicial == 0


def test_libro_mayor_con_anio_cerrado_no_duplica(s):
    c = _cliente(s)
    _factura(s, c, "FV-2025", D("10000000"), date(2025, 6, 10))
    s.commit()
    planeacion.cerrar_anio(s, 2025)
    s.commit()
    _, inicial, _, _ = reportes.libro_mayor(s, "370505", date(2026, 1, 1), date(2026, 12, 31))
    filas, _, _ = reportes.balance_de_prueba(s, date(2026, 1, 1), date(2026, 12, 31))
    bp = {f.cuenta.codigo: f for f in filas}
    assert inicial == bp["370505"].saldo_inicial
    _, inicial, _, _ = reportes.libro_mayor(s, "415595", date(2026, 1, 1), date(2026, 12, 31))
    assert inicial == 0


# ------------------------------------------------------------------ 3: auxiliares de 10 dígitos

def test_balance_de_prueba_muestra_auxiliares_de_10_digitos(cliente_web, s):
    s.add(Cuenta(codigo="1120050101", nombre="Subcuenta de prueba", naturaleza="D", movimiento=True))
    s.flush()
    contab.guardar_asiento(s, origen=None, tipo="AJ", fecha=date(2026, 3, 1), descripcion="Ajuste de prueba",
                           tercero_id=None, lineas=[("1120050101", D("1000"), 0, None, ""),
                                                    ("310505", 0, D("1000"), None, "")])
    s.commit()
    filas, tot_d, tot_c = reportes.balance_de_prueba(s, date(2026, 1, 1), date(2026, 12, 31), nivel_max=10)
    codigos = [f.cuenta.codigo for f in filas]
    assert "1120050101" in codigos and "11200501" in codigos
    fila = next(f for f in filas if f.cuenta.codigo == "1120050101")
    assert fila.debitos == D("1000")
    assert tot_d == tot_c == D("1000")  # el total sigue saliendo del nivel 1
    # Con el nivel por defecto (8) no aparece, pero se suma en su auxiliar de 8 dígitos
    filas, _, _ = reportes.balance_de_prueba(s, date(2026, 1, 1), date(2026, 12, 31))
    assert "1120050101" not in [f.cuenta.codigo for f in filas]
    html = cliente_web.get("/contabilidad/balance-prueba?desde=2026-01-01&hasta=2026-12-31&nivel=10").get_data(as_text=True)
    assert "1120050101" in html


# ------------------------------------------------------------------ 17: presupuesto vs. real

def test_presupuesto_excluye_activos_y_cuadra_con_el_er(s):
    banco = s.query(Banco).first()
    c = _cliente(s)
    _factura(s, c, "FV-1", D("10000000"), date(2026, 2, 10))
    activo = _gasto(s, _categoria(s, "152805"), D("5000000"), date(2026, 3, 15), banco=banco)
    activo.vida_util_meses = 36
    _gasto(s, _categoria(s, "513505"), D("1000000"), date(2026, 4, 1), banco=banco)
    s.commit()
    planeacion.causar_depreciaciones(s, date(2026, 10, 31))
    contab.set_config(s, "simple_base", "caja")  # sin recaudos: la base del SIMPLE sería cero
    s.commit()
    pr = informes.presupuesto_vs_real(s, 2026, date(2026, 10, 31))
    er = reportes.estado_resultados(s, date(2026, 1, 1), date(2026, 10, 31))
    ingresos = next(f for f in pr["filas"] if f["clave"] == "ingresos")
    assert ingresos["real"] == D("10000000")
    assert pr["utilidad_real"] == er["antes_impuestos"]
    gastos_er = er["gastos_admin"] + er["gastos_ventas"] + er["gastos_no_op"]
    assert pr["total_gastos_real"] == gastos_er
    assert pr["total_inversion_real"] == D("5000000")
    fila_activo = next(f for f in pr["filas"] if f["concepto"] == "Equipo de cómputo (activo)")
    assert fila_activo["inversion"] is True


def test_presupuesto_pagina_y_excel(cliente_web, s):
    banco = s.query(Banco).first()
    _gasto(s, _categoria(s, "152805"), D("5000000"), date(2026, 3, 15), banco=banco)
    s.commit()
    html = cliente_web.get("/informes/presupuesto?anio=2026&corte=2026-10-31").get_data(as_text=True)
    assert "Inversión en activos" in html
    assert cliente_web.get("/informes/presupuesto?anio=2026&corte=2026-10-31&xlsx=1").status_code == 200


# ------------------------------------------------------------------ 18: orden del detalle en ER mensual y comparativo

def _posiciones(conceptos):
    i_ing = conceptos.index("Ingresos operacionales")
    i_adm = conceptos.index("(−) Gastos de administración")
    i_uop = conceptos.index("Utilidad operacional")
    i_neta = conceptos.index("Utilidad neta")
    return i_ing, i_adm, i_uop, i_neta


def test_detalle_queda_bajo_su_grupo(s):
    banco = s.query(Banco).first()
    c = _cliente(s)
    _factura(s, c, "FV-1", D("3000000"), date(2025, 3, 10))  # sin movimientos en enero
    _gasto(s, _categoria(s, "513505"), D("400000"), date(2025, 3, 15), banco=banco)
    s.commit()
    for conceptos in ([f["concepto"] for f in informes.resultados_mensuales(s, 2025)],
                      [f["concepto"] for f in informes.comparativo_resultados(s, date(2026, 1, 1),
                                                                               date(2026, 12, 31))["filas"]]):
        i_ing, i_adm, i_uop, i_neta = _posiciones(conceptos)
        i_4155 = next(i for i, k in enumerate(conceptos) if k.strip().startswith("4155"))
        i_5135 = next(i for i, k in enumerate(conceptos) if k.strip().startswith("5135"))
        assert i_ing < i_4155 < i_adm < i_5135 < i_uop < i_neta, conceptos
        assert conceptos[-1] == "Utilidad neta"


# ------------------------------------------------------------------ 21 y 41: NC de proveedor sin factura asociada

def _proveedor_con_nc_suelta(s):
    prov = Tercero(nit="800123456", nombre="Proveedor de prueba", es_proveedor=True)
    s.add(prov)
    s.flush()
    cat = _categoria(s, "513505")
    g = _gasto(s, cat, D("1490000"), date(2026, 1, 10), forma="credito", proveedor=prov)
    nc = Gasto(tipo_soporte="NC", numero="NC-1", fecha=date(2026, 4, 1), categoria=cat, subtotal=D("119000"), iva=0,
               iva_descontable=False, total=D("119000"), forma_pago="credito", proveedor=prov)
    s.add(nc)
    s.flush()
    contab.contabilizar_gasto(s, nc)
    s.commit()
    return prov, g


def test_cxp_por_edades_aplica_nc_suelta_al_tramo_mas_antiguo(cliente_web, s):
    prov, g = _proveedor_con_nc_suelta(s)
    filas, tot = informes.cuentas_por_pagar_edades(s, date(2026, 6, 30))
    assert len(filas) == 1
    f = filas[0]
    assert f["total"] == D("1371000") and f["+90"] == D("1371000") and f["Por vencer"] == 0
    assert tot["Por vencer"] == 0 and tot["+90"] == D("1371000") and tot["total"] == D("1371000")
    assert -reportes.saldo_cuenta(s, contab.CTA_PROVEEDORES, date(2026, 6, 30)) == D("1371000")


def test_estado_cuenta_proveedor_y_flujo_restan_nc_suelta(cliente_web, s):
    prov, g = _proveedor_con_nc_suelta(s)
    filas = informes.facturas_por_pagar(s, date(2026, 6, 30), prov.id)
    assert [(x.id, saldo) for x, saldo in filas] == [(g.id, D("1371000"))]
    html = cliente_web.get(f"/informes/proveedor/{prov.id}?corte=2026-06-30").get_data(as_text=True)
    assert "1.371.000" in html and "1.490.000" in html
    # Antes de la fecha de la NC el saldo es el de la factura
    assert informes.facturas_por_pagar(s, date(2026, 3, 31), prov.id)[0][1] == D("1490000")
    flujo, _ = planeacion.flujo_de_caja(s, hoy=date(2026, 6, 30))
    assert sum((f.pagos_proveedores for f in flujo), D(0)) == D("1371000")


def test_nc_suelta_mayor_que_la_deuda_no_deja_saldos_negativos(s):
    prov, g = _proveedor_con_nc_suelta(s)
    nc2 = Gasto(tipo_soporte="NC", numero="NC-2", fecha=date(2026, 5, 1), categoria=g.categoria, subtotal=D("2000000"),
                iva=0, iva_descontable=False, total=D("2000000"), forma_pago="credito", proveedor=prov)
    s.add(nc2)
    s.commit()
    assert informes.facturas_por_pagar(s, date(2026, 6, 30), prov.id) == []
    filas, tot = informes.cuentas_por_pagar_edades(s, date(2026, 6, 30))
    assert filas == [] and tot["total"] == 0


# ------------------------------------------------------------------ 42: compras de activos fuera de los gastos

def test_activos_fijos_no_cuentan_como_gasto(cliente_web, s):
    banco = s.query(Banco).first()
    prov = Tercero(nit="800654321", nombre="Tienda de computadores", es_proveedor=True)
    s.add(prov)
    s.flush()
    _gasto(s, _categoria(s, "152805"), D("7140000"), date(2026, 5, 10), banco=banco, proveedor=prov)
    _gasto(s, _categoria(s, "513505"), D("300000"), date(2026, 5, 12), banco=banco, proveedor=prov)
    s.commit()
    assert reportes.gastos_por_categoria(s, date(2026, 5, 1), date(2026, 5, 31)) == [("Aseo y vigilancia", D("300000"))]
    serie = dict((m, g) for m, _, g in reportes.serie_mensual(s, 2026))
    assert serie[5] == D("300000")
    filas, totales, total = informes.gastos_por_categoria_mensual(s, 2026)
    assert total == D("300000") and [f[0] for f in filas] == ["Aseo y vigilancia"]
    filas, total = informes.gastos_por_proveedor(s, date(2026, 1, 1), date(2026, 12, 31))
    assert total == D("300000") and filas[0]["n"] == 1


# ------------------------------------------------------------------ 44: enlaces de las alertas del tablero

def test_alertas_enlazan_a_listas_sin_limite_de_anio(cliente_web, s):
    from app.routes.inicio import alertas
    cat = _categoria(s, "513505")
    g = Gasto(tipo_soporte="FE", numero="DIC-1", fecha=date(2025, 12, 20), categoria=cat, subtotal=D("80000"),
              iva=0, iva_descontable=False, total=D("80000"), forma_pago="credito", revisado=False,
              descripcion="DIC-1 servicio de diciembre")
    s.add(g)
    s.flush()
    contab.contabilizar_gasto(s, g)
    s.commit()
    enlaces = {texto.split(" gasto")[0] + texto.split(")")[-1]: enlace for _, texto, _, enlace in alertas(s, date(2026, 1, 5))
               if "gasto(s) importado(s)" in texto or "sin soporte adjunto" in texto}
    assert len(enlaces) == 2
    for enlace in enlaces.values():
        html = cliente_web.get(enlace).get_data(as_text=True)
        assert "DIC-1" in html, enlace
    # La lista por pagar de todos los años también muestra la factura de diciembre
    html = cliente_web.get("/gastos?por_pagar=1&anio=todos").get_data(as_text=True)
    assert "DIC-1" in html and "todos los años" in html
    # Con un año explícito sigue filtrando
    assert "DIC-1" not in cliente_web.get("/gastos?sin_soporte=1&anio=2026").get_data(as_text=True)


# ------------------------------------------------------------------ 50: KPIs de participación con filtro de contrato

def test_kpis_participacion_respetan_el_contrato(cliente_web, s):
    banco = s.query(Banco).first()
    g = Tercero(nit="900333444", nombre="GESTOR FICTICIO S.A.S.", tipo_doc="31")
    s.add(g)
    s.flush()
    k1 = ContratoParticipacion(nombre="Contrato uno", gestor=g, porcentaje=D("40"))
    k2 = ContratoParticipacion(nombre="Contrato dos", gestor=g, porcentaje=D("30"))
    s.add_all([k1, k2])
    s.flush()
    for k, valor in ((k1, D("10000000")), (k2, D("50000000"))):
        cert = CertificacionParticipacion(contrato=k, fecha=date(2026, 4, 30), valor=valor)
        s.add(cert)
        s.flush()
        contab.contabilizar_certificacion_participacion(s, cert)
    p = PagoParticipacion(certificacion=s.query(CertificacionParticipacion).filter_by(contrato_id=k2.id).one(),
                          fecha=date(2026, 5, 15), banco=banco, valor=D("20000000"))
    s.add(p)
    s.flush()
    contab.contabilizar_pago_participacion(s, p)
    s.commit()
    from app.routes.participacion import resumen
    tot = resumen(s, date(2026, 1, 1), date(2026, 12, 31), k1.id)
    assert tot == {"reconocido": D("10000000"), "cobrado": 0, "por_cobrar": D("10000000")}
    tot = resumen(s, date(2026, 1, 1), date(2026, 12, 31), k2.id)
    assert tot == {"reconocido": D("50000000"), "cobrado": D("20000000"), "por_cobrar": D("30000000")}
    tot = resumen(s, date(2026, 1, 1), date(2026, 12, 31))
    assert tot == {"reconocido": D("60000000"), "cobrado": D("20000000"), "por_cobrar": D("40000000")}
    html = cliente_web.get(f"/participacion/?anio=2026&contrato={k1.id}").get_data(as_text=True)
    assert "60.000.000" not in html and "10.000.000" in html


# ------------------------------------------------------------------ 64: ingresos del año en el tablero

def test_tablero_ingresos_incluyen_otros_ingresos(cliente_web, s, monkeypatch):
    import app.routes.inicio as inicio
    banco = s.query(Banco).first()
    c = _cliente(s)
    hoy = date.today()
    _factura(s, c, "FV-1", D("4300000"), hoy)
    oi = OtroIngreso(fecha=hoy, banco=banco, cuenta="421005", concepto="Intereses de prueba", valor=D("150000"))
    s.add(oi)
    s.flush()
    contab.contabilizar_otro_ingreso(s, oi)
    s.commit()
    capturado = {}
    original = inicio.render_template

    def espia(plantilla, **ctx):
        capturado.update(ctx)
        return original(plantilla, **ctx)
    monkeypatch.setattr(inicio, "render_template", espia)
    html = cliente_web.get("/").get_data(as_text=True)
    assert capturado["otros_anio"] == D("150000") and capturado["otros_mes"] == D("150000")
    er = reportes.estado_resultados(s, date(hoy.year, 1, 1), hoy)
    assert er["ingresos_op"] + er["ingresos_no_op"] == D("4450000")
    assert "4.450.000" in html and "otros ingresos" in html
