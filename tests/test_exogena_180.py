"""Exógena: concepto de las cuentas en participación, DV, datos para el 2276, tope de ingresos y terceros por completar.
Cifras y nombres ficticios."""
import io
import re
from datetime import date
from decimal import Decimal as D

import pytest

from app import contab, exogena
from app.dian_xml import digito_verificacion
from app.models import (Asiento, CertificacionParticipacion, DocumentoVenta, OtroIngreso,
                        Tercero)
from app.reportes import estado_resultados
from test_auditoria_170_nomina import UNO, _empleado, _nominas
from test_participacion import _banco, _contrato

GESTOR = "900111222"


def _filas(hojas, nombre):
    enc, filas = hojas[nombre]
    return [dict(zip(enc, f)) for f in filas]


def _ingresos(s, anio=2026):
    return {(f["Concepto"], f["Número identificación"]): f["Ingresos brutos recibidos"] - f["Devoluciones, rebajas y descuentos"]
            for f in _filas(exogena.generar(s, anio)[0], "1007 Ingresos")}


def _avisos(s, anio=2026):
    return [t.nombre for t, _ in exogena.generar(s, anio)[1] if t.id is None]


def _cert(s, k, fecha, valor, **kw):
    c = CertificacionParticipacion(contrato=k, fecha=fecha, valor=D(valor), **kw)
    s.add(c)
    s.flush()
    contab.contabilizar_certificacion_participacion(s, c)
    s.commit()
    return c


def _venta(s, cliente, numero, fecha, base, tipo="FV"):
    v = DocumentoVenta(tipo=tipo, numero=numero, fecha=fecha, cliente=cliente, subtotal=D(base), base_gravada=D(base),
                       iva=D(base) * 19 / 100, total=D(base) * 119 / 100)
    s.add(v)
    s.flush()
    contab.contabilizar_venta(s, v)
    s.commit()
    return v


def _contables(s, anio=2026):
    er = estado_resultados(s, date(anio, 1, 1), date(anio, 12, 31))
    return er["ingresos_op"] + er["ingresos_no_op"]


# ------------------------------------------------------------------ 1007

def test_participacion_en_4012_y_no_en_4001(s):
    _cert(s, _contrato(s), date(2026, 2, 28), 30_000_000)
    assert _ingresos(s) == {("4012", GESTOR): D("30000000")}


def test_gestor_que_tambien_es_cliente_sale_en_dos_filas(s):
    k = _contrato(s)
    _cert(s, k, date(2026, 2, 28), 30_000_000)
    _venta(s, k.gestor, "FV-1", date(2026, 3, 1), 5_000_000)
    assert _ingresos(s) == {("4012", GESTOR): D("30000000"), ("4001", GESTOR): D("5000000")}


def test_1007_suma_los_ingresos_contables(s):
    k = _contrato(s)
    cliente = Tercero(nit="800555777", nombre="CLIENTE FICTICIO S.A.S.", es_cliente=True)
    s.add(cliente)
    s.commit()
    _venta(s, cliente, "FV-1", date(2026, 3, 1), 12_000_000)
    _venta(s, cliente, "NC-1", date(2026, 3, 20), 2_000_000, tipo="NC")
    _cert(s, k, date(2026, 2, 28), 8_000_000, referencia="Formulario 2593 1", declarada_2593=True)
    _cert(s, k, date(2026, 4, 30), 30_000_000, referencia="CERT-1")
    oi = OtroIngreso(fecha=date(2026, 6, 30), banco=_banco(s), concepto="Intereses", valor=D("1000"), tercero=cliente)
    s.add(oi)
    s.flush()
    contab.contabilizar_otro_ingreso(s, oi)
    s.commit()
    assert sum(_ingresos(s).values()) == _contables(s) == D("48001000")
    assert not [a for a in _avisos(s) if "asientos hechos a mano" in a]
    # Un asiento a mano en una cuenta de ingresos no sale en el formato: se avisa con su valor
    contab.guardar_asiento(s, origen="manual:prueba", tipo="CD", fecha=date(2026, 7, 1), descripcion="Ajuste", tercero_id=None,
                           lineas=[(_banco(s).cuenta, D("700"), 0, None, None), ("429595", 0, D("700"), None, None)])
    s.commit()
    assert [a for a in _avisos(s) if "hay $ 700 de asientos hechos a mano" in a]


def test_ingreso_del_2593_pide_la_certificacion_del_gestor(s):
    k = _contrato(s)
    c = _cert(s, k, date(2026, 4, 30), 8_000_000, referencia="Formulario 2593 1", declarada_2593=True)
    aviso = [a for a in _avisos(s) if "Falta la certificación del gestor" in a]
    assert len(aviso) == 1 and "bimestre 2 (" in aviso[0] and "$ 8.000.000" in aviso[0]
    # Con su soporte ya no se pide
    c.soporte_archivo = "participacion/cert.pdf"
    s.commit()
    assert not [a for a in _avisos(s) if "certificación" in a]


def test_certificacion_registrada_aparte_despues_del_2593_se_avisa(s):
    k = _contrato(s)
    _cert(s, k, date(2026, 4, 30), 8_000_000, referencia="Formulario 2593 1", declarada_2593=True)
    _cert(s, k, date(2026, 4, 30), 8_000_000, referencia="CERT-9")
    avisos = _avisos(s)
    assert [a for a in avisos if "elimine una de las dos" in a] and not [a for a in avisos if "Falta la certificación" in a]
    assert _ingresos(s) == {("4012", GESTOR): _contables(s)}  # el informe sigue a la contabilidad


def test_certificacion_negativa_resta_y_el_total_en_cero_va_a_avisos(s):
    k = _contrato(s)
    _cert(s, k, date(2026, 2, 28), 10_000_000)
    c = CertificacionParticipacion(contrato=k, fecha=date(2026, 3, 1), valor=D("-4000000"))
    s.add(c)
    s.commit()
    assert _ingresos(s) == {("4012", GESTOR): D("6000000")}
    c.valor = D("-10000000")
    s.commit()
    assert _ingresos(s) == {}
    assert [a for a in _avisos(s) if "no se incluyeron en el 1007" in a and GESTOR in a]


# ------------------------------------------------------------------ DV

def test_dv_se_calcula_y_solo_se_pide_si_no_corresponde(s):
    dv = digito_verificacion(GESTOR)
    t = Tercero(nit=GESTOR, nombre="A S.A.S.", tipo_doc="31", direccion="CL 1", cod_municipio="11001")
    assert exogena.faltantes(t) == [] and exogena._datos_tercero(t)[2] == dv
    t.dv = str((int(dv) + 1) % 10)
    assert exogena.faltantes(t) == [f"DV correcto (tiene {t.dv} y a ese NIT le corresponde {dv})"]
    assert exogena._datos_tercero(t)[2] == t.dv  # el que tiene no se cambia
    t.nit, t.dv = GESTOR + dv, None
    assert "NIT sin el DV" in exogena.faltantes(t)[0] and exogena._datos_tercero(t)[2] == ""
    t.nit = "AB-12"
    assert exogena.faltantes(t) == ["NIT solo con números"]
    t.tipo_doc, t.nit, t.primer_nombre, t.primer_apellido = "13", "52111333", "ANA", "PEREZ"
    assert exogena.faltantes(t) == [] and exogena._datos_tercero(t)[2] == ""


def test_reparacion_llena_los_dv_vacios_una_sola_vez(s):
    from app import _reparaciones_al_actualizar
    vacio, malo = Tercero(nit=GESTOR, nombre="A"), Tercero(nit="800555777", nombre="B", dv="0")
    cedula = Tercero(nit="52111333", nombre="C", tipo_doc="13")
    s.add_all([vacio, malo, cedula])
    contab.set_config(s, "dv_calculados", "")
    s.commit()
    _reparaciones_al_actualizar(s)
    assert (vacio.dv, malo.dv, cedula.dv) == (digito_verificacion(GESTOR), "0", None)
    vacio.dv = None
    s.commit()
    _reparaciones_al_actualizar(s)
    assert vacio.dv is None


# ------------------------------------------------------------------ 2276

def _pagar_nominas(cliente_web, s, periodo, fecha):
    for n in _nominas(s, periodo).values():
        n.pago_fecha, n.pago_banco_id, n.pago_valor = date.fromisoformat(fecha), _banco(s).id, n.neto
        contab.contabilizar_pago_nomina(s, n)
    s.commit()


def test_2276_iguala_la_nomina_pagada_y_separa_las_cesantias(cliente_web, s):
    from app.models import DescuentoNomina, LineaNomina, PagoPrestacion
    e = _empleado(cliente_web, s, UNO, "2.000.000", fecha_ingreso="2025-01-15")
    for periodo in ("2026-01", "2026-02", "2026-12"):
        cliente_web.post("/nomina/nuevo", data={"periodo": periodo})
    n = _nominas(s, "2026-02")[UNO[0]]
    n.lineas += [LineaNomina(concepto="prima", valor=D("300000")), LineaNomina(concepto="intereses_cesantias", valor=D("120000")),
                 LineaNomina(concepto="bonificacion", valor=D("50000"))]
    n.descuentos.append(DescuentoNomina(concepto="retencion", valor=D("10000")))
    contab.contabilizar_nomina(s, n)
    s.commit()
    _pagar_nominas(cliente_web, s, "2026-01", "2026-01-30")
    _pagar_nominas(cliente_web, s, "2026-02", "2026-02-28")
    _pagar_nominas(cliente_web, s, "2026-12", "2027-01-02")  # se paga en enero: va en el año siguiente
    fondo = Tercero(nit="800222444", nombre="FONDO FICTICIO")
    s.add(fondo)
    s.flush()
    for fondo_id, valor in ((fondo.id, "900000"), (None, "100000")):
        s.add(PagoPrestacion(empleado_id=e.id, concepto="cesantias", anio=2025, fecha=date(2026, 2, 13), banco_id=_banco(s).id,
                             valor=D(valor), fondo_id=fondo_id))
    s.commit()
    hojas, _ = exogena.generar(s, 2026)
    fila, = _filas(hojas, exogena.HOJA_2276)
    pagadas = [_nominas(s, p)[UNO[0]] for p in ("2026-01", "2026-02")]
    auxilio = sum(l.valor for x in pagadas for l in x.lineas if l.concepto == "auxilio_transporte")
    assert auxilio > 0
    assert (fila["Tipo de documento"], fila["Número identificación"], fila["Nombre completo"]) == ("13", UNO[0], e.nombre)
    assert [fila[c] for c in exogena.VALORES_2276] == [
        sum(x.salario for x in pagadas), auxilio, D("300000"), D("220000"), D("900000"), D("50000"),
        sum(x.salud for x in pagadas), sum(x.pension for x in pagadas), D("10000")]
    assert sum(fila[c] for c in exogena.VALORES_2276[:6]) == sum(x.devengado for x in pagadas) + D("1000000")
    assert [a for a in _avisos(s) if a.startswith("1 nómina de 2026 sin pago") and "12/2026" in a]
    assert _filas(exogena.generar(s, 2027)[0], exogena.HOJA_2276)[0]["Salarios"] == D("2000000")
    # En pantalla y en el Excel dice que es por lo pagado y que se confirme con la resolución
    html = cliente_web.get("/impuestos/exogena?anio=2026").get_data(as_text=True)
    assert exogena.TITULO_2276 in html and "con lo pagado en el año" in html
    from openpyxl import load_workbook
    libro = load_workbook(io.BytesIO(cliente_web.get("/impuestos/exogena?anio=2026&xlsx=1").data))
    textos = [c.value for c in libro[exogena.HOJA_2276]["A"]]
    assert exogena.TITULO_2276 in textos and exogena.NOTA_2276 in textos


def test_2276_iguala_lo_descontado_en_la_pila(cliente_web, s):
    from test_auditoria_170_nomina import _pila
    from app.models import PlanillaPila
    _pila(cliente_web, s)
    p = s.query(PlanillaPila).one()
    _pagar_nominas(cliente_web, s, p.periodo_pension, f"{p.periodo_pension}-28")
    filas = _filas(exogena.generar(s, int(p.periodo_pension[:4]))[0], exogena.HOJA_2276)
    assert sum(f["Aporte de salud del trabajador"] for f in filas) == p.suma("trabajador", "salud") > 0
    assert sum(f["Aporte de pensión del trabajador"] for f in filas) == p.suma("trabajador", "pension") > 0


def test_2276_empleado_retirado_aparece_y_sin_empleados_no_hay_hoja(cliente_web, s):
    assert exogena.HOJA_2276 not in exogena.generar(s, 2026)[0]
    e = _empleado(cliente_web, s, UNO, "2.000.000", fecha_ingreso="2025-01-15")
    cliente_web.post("/nomina/nuevo", data={"periodo": "2026-01"})
    _pagar_nominas(cliente_web, s, "2026-01", "2026-01-30")
    e.activo, e.fecha_retiro = False, date(2026, 1, 31)
    s.commit()
    assert len(exogena.generar(s, 2026)[0][exogena.HOJA_2276][1]) == 1


# ------------------------------------------------------------------ tope de ingresos

def _con_ingresos(s, y2025, y2026):
    k = _contrato(s)
    _cert(s, k, date(2025, 6, 30), y2025)
    _cert(s, k, date(2026, 6, 30), y2026)


def _pantalla(cliente_web, anio=2026):
    return re.sub(r"\s+", " ", cliente_web.get(f"/impuestos/exogena?anio={anio}").get_data(as_text=True))


@pytest.mark.parametrize("y2025, y2026, resultado", [
    (1_000_000, 125_697_600, "no_supera"),   # 2.400 × 52.374: el tope se supera, no se iguala
    (1_000_000, 125_697_601, "supera"),
    (119_517_601, 1_000_000, "supera"),      # basta el año anterior
])
def test_tope_de_ingresos(cliente_web, s, y2025, y2026, resultado):
    _con_ingresos(s, y2025, y2026)
    assert exogena.obligacion(s, 2026)[1] == resultado
    html = _pantalla(cliente_web)
    assert ("en principio debe presentar" in html) == (resultado == "supera")
    assert ("No supera el tope de ingresos, pero puede estar obligado como agente de retención, por ejemplo por pagos "
            "laborales: confírmelo con el contador." in html) == (resultado == "no_supera")
    assert "Confírmelo con la resolución vigente" in html and "no está obligad" not in html.lower()


def test_tope_no_concluye_sin_uvt_confirmada_o_sin_el_anio_anterior(cliente_web, s):
    k = _contrato(s)
    _cert(s, k, date(2026, 6, 30), 1_000_000)
    assert exogena.obligacion(s, 2026)[1] is None and "Sin contabilidad de 2025" in _pantalla(cliente_web)
    _cert(s, k, date(2025, 6, 30), 1_000_000)
    assert exogena.obligacion(s, 2026)[1] == "no_supera"
    contab.set_config(s, "uvt_2025_provisional", "2026")
    s.commit()
    assert exogena.obligacion(s, 2026)[1] is None
    html = _pantalla(cliente_web)
    assert "no se puede concluir" in html and '<a href="/configuracion/anio/2025">Falta confirmar la UVT de 2025</a>' in html


# ------------------------------------------------------------------ concepto 5103

def test_costos_del_participe_son_opcionales_y_no_tocan_la_contabilidad(cliente_web, s):
    k = _contrato(s)
    _cert(s, k, date(2025, 6, 30), 1_000_000)
    _cert(s, k, date(2026, 6, 30), 30_000_000)
    asientos, campo = s.query(Asiento).count(), f"costos_{k.gestor_id}"
    assert campo not in _pantalla(cliente_web, 2025) and not [a for a in _avisos(s, 2025) if "5103" in a]
    assert campo in _pantalla(cliente_web) and [a for a in _avisos(s) if "5103" in a and "Confirme en la resolución" in a]

    def guardar(valor):
        r = cliente_web.post("/impuestos/exogena?anio=2026", data={campo: valor}, follow_redirects=True).get_data(as_text=True)
        s.expire_all()
        return r, [f for f in _filas(exogena.generar(s, 2026)[0], "1001 Pagos") if f["Concepto"] == "5103"]
    html, filas = guardar("12.000.000")
    assert "guardados" in html and len(filas) == 1
    assert filas[0]["Número identificación"] == GESTOR and filas[0]["Pago o abono en cuenta deducible"] == D("12000000")
    assert filas[0]["IVA mayor valor del costo deducible"] == 0 and not [a for a in _avisos(s) if "5103" in a]
    assert "No se guardó nada" in guardar("-5")[0] and len(guardar("0")[1]) == 0
    assert not [a for a in _avisos(s) if "5103" in a]  # cero es una respuesta; vacío, no
    guardar("")
    assert [a for a in _avisos(s) if "5103" in a] and s.query(Asiento).count() == asientos


# ------------------------------------------------------------------ completar datos de terceros

def test_completar_terceros_de_una_vez(cliente_web, s):
    k = _contrato(s)
    _cert(s, k, date(2026, 2, 28), 1_000_000)
    otro = Tercero(nit="800555777", nombre="OTRO FICTICIO", ciudad="Medellín")
    listo = Tercero(nit="800222333", nombre="COMPLETO FICTICIO", direccion="CL 1", cod_municipio="11001")
    exterior = Tercero(nit="X-99", nombre="FOREIGN CO", tipo_doc="42", pais="249")
    s.add_all([otro, listo, exterior])
    s.commit()
    url = "/impuestos/exogena/terceros?anio=2026"
    html = cliente_web.get(url).get_data(as_text=True)
    g, o, x = k.gestor_id, otro.id, exterior.id
    assert f"direccion_{g}" in html and f"direccion_{o}" in html and f"direccion_{listo.id}" not in html
    assert f"municipio_{x}" not in html and "05001 Medellín (Antioquia)" in html
    assert html.index("Con movimientos en 2026") < html.index(f"direccion_{g}") < html.index("Los demás") < html.index(f"direccion_{o}")
    datos = {f"tipo_{g}": "31", f"direccion_{g}": "CR 7 # 1-2", f"municipio_{g}": "05001 Medellín (Antioquia)",
             f"tipo_{o}": "13", f"direccion_{o}": "", f"municipio_{o}": "NO EXISTE", f"tipo_{x}": "42", f"direccion_{x}": ""}
    html = cliente_web.post(url, data=datos).get_data(as_text=True)
    s.expire_all()
    assert "No se guardó nada" in html and "NO EXISTE" in html and "CR 7 # 1-2" in html  # lo escrito no se pierde
    assert s.get(Tercero, g).direccion is None
    datos[f"municipio_{o}"] = "envigado"
    html = cliente_web.post(url, data=datos, follow_redirects=True).get_data(as_text=True)
    s.expire_all()
    assert "2 terceros actualizados" in html
    gestor, otro = s.get(Tercero, g), s.get(Tercero, o)
    assert (gestor.direccion, gestor.cod_municipio, gestor.tipo_doc) == ("CR 7 # 1-2", "05001", "31")
    assert (otro.cod_municipio, otro.tipo_doc, otro.direccion) == ("05266", "13", None)
    assert exogena._datos_tercero(gestor)[9:11] == ["05", "001"]
    assert "No había cambios" in cliente_web.post(url, data={f"tipo_{o}": "13", f"direccion_{o}": "",
                                                             f"municipio_{o}": "05266 Envigado (Antioquia)"},
                                                  follow_redirects=True).get_data(as_text=True)


def test_municipios():
    from app import municipios
    assert len(municipios.MUNICIPIOS) == 1122 and all(re.fullmatch(r"\d{5}", c) for c in municipios.MUNICIPIOS)
    assert municipios.leer("76001") == "76001" and municipios.leer(" ") == "" and municipios.rotulo("99") == "99"
    for texto in ("Armenia", "12345"):  # hay dos Armenia; el código no existe
        with pytest.raises(ValueError):
            municipios.leer(texto)
