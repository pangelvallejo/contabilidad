"""Tablero: libre después de obligaciones, lista del mes, seguimiento de certificaciones y marca de pensión. Cifras y
nombres ficticios."""
import re
from datetime import date, datetime
from decimal import Decimal as D

import pytest

from test_auditoria_170_nomina import DOS, UNO, _banco, _empleado, _nominas, _pila

HOY = date(2026, 5, 15)


def _asiento(s, fecha, lineas, origen="manual:1"):
    from app import contab
    contab.guardar_asiento(s, origen=origen, tipo="CD", fecha=fecha, descripcion="Prueba", tercero_id=None,
                           lineas=[(c, D(deb), D(cre), None, None) for c, deb, cre in lineas])
    s.commit()


def _bancos(s, valor="10000000", fecha=date(2026, 1, 2)):
    _asiento(s, fecha, [(_banco(s).cuenta, valor, 0), ("310505", 0, valor)], origen="manual:bancos")


def _factura(s, valor, vence, fecha=date(2026, 5, 4)):
    from app import contab
    from app.models import CategoriaGasto, Gasto, Tercero
    g = Gasto(tipo_soporte="FE", numero=f"P-{valor}", fecha=fecha, vencimiento=vence, categoria=s.query(CategoriaGasto).first(),
              subtotal=D(valor), iva=0, iva_descontable=False, total=D(valor), forma_pago="credito",
              proveedor=Tercero(nit=f"9{valor}", nombre="PROVEEDOR DE PRUEBA", tipo_doc="31"))
    s.add(g)
    s.flush()
    contab.contabilizar_gasto(s, g)
    s.commit()


def _contrato(s, inicio=date(2026, 1, 1), nombre="Contrato de prueba", nit="900111222"):
    from app.models import ContratoParticipacion, Tercero
    k = ContratoParticipacion(nombre=nombre, fecha_inicio=inicio, porcentaje=D("40"),
                              gestor=Tercero(nit=nit, nombre="GESTOR DE PRUEBA S.A.S.", tipo_doc="31"))
    s.add(k)
    s.commit()
    return k


def _certificar(cliente_web, k, desde, hasta, valor="1.000.000", fecha=None, **kw):
    return cliente_web.post("/participacion/certificacion/nueva", data={
        "contrato_id": k.id, "fecha": fecha or hasta, "periodo_desde": desde, "periodo_hasta": hasta, "valor": valor, **kw},
        follow_redirects=True).get_data(as_text=True)


def _libre(s, hoy=HOY):
    from app.planeacion import libre_despues_de_obligaciones
    s.expire_all()
    return libre_despues_de_obligaciones(s, hoy)


def _renglon(libre, nombre):
    return next((r.valor for r in libre.renglones if r.nombre.startswith(nombre)), None)


def _lista(s, anio, mes, hoy):
    from app.routes.inicio import lista_del_mes
    s.expire_all()
    return lista_del_mes(s, anio, mes, hoy)


def _punto(lista, clave):
    return next(p for p in lista.puntos if p.clave == clave)


# ------------------------------------------------------------------ libre después de obligaciones

def test_libre_resta_el_2593_y_los_proveedores_a_30_dias(cliente_web, s, monkeypatch):
    from app import contab, impuestos, planeacion
    from app.models import PagoImpuesto, Vencimiento
    _bancos(s)
    for v in s.query(Vencimiento).filter(Vencimiento.periodo.like("Bimestre 2 %2026")):
        v.cumplido = False  # al instalar, lo ya vencido se marca cumplido
    _factura(s, "500000", date(2026, 6, 4))
    _factura(s, "700000", date(2026, 7, 20))  # vence en más de 30 días
    real = impuestos.recibo_2593

    def recibo(session, anio, bim):
        r = real(session, anio, bim)
        if (anio, bim) == (2026, 2):
            r.anticipo_simple = D("1000000")
        return r
    monkeypatch.setattr(planeacion.impuestos, "recibo_2593", recibo)
    libre = _libre(s)
    assert (libre.saldo, libre.comprometido, libre.total) == (D("10000000"), D("1500000"), D("8500000"))
    assert _renglon(libre, "Recibo 2593 de mar-abr 2026") == D("1000000") and _renglon(libre, "Proveedores") == D("500000")
    p = PagoImpuesto(formulario="2593", anio=2026, bimestre=2, fecha=date(2026, 5, 12), valor_simple=D("1000000"), valor_iva=0,
                     banco_id=_banco(s).id)
    s.add(p)
    s.flush()
    contab.contabilizar_pago_impuesto(s, p)
    s.commit()
    libre = _libre(s)
    assert libre.saldo == D("9000000") and libre.total == D("8500000") and _renglon(libre, "Recibo 2593") is None
    assert not any("2593" in a for a in libre.avisos)
    p.valor_simple = D("900000")
    s.commit()
    assert "1 recibo 2593 de 2026 con un pago menor que lo calculado" in _libre(s).avisos


def test_libre_negativo_se_marca_y_no_dice_que_se_puede_retirar(cliente_web, s):
    _bancos(s, "100000", date(2026, 1, 2))
    _asiento(s, date(2026, 1, 3), [(_banco(s).cuenta, "300000", 0), ("280505", 0, "300000")])
    _asiento(s, date(2026, 1, 4), [("310505", "350000", 0), (_banco(s).cuenta, 0, "350000")], origen="manual:2")
    libre = _libre(s)
    assert _renglon(libre, "Anticipos de clientes") == D("300000") and libre.total == D("-250000")
    html = cliente_web.get("/").get_data(as_text=True)
    assert "Libre después de obligaciones" in html and '<b class="neg">' in html and "retirar" not in html
    assert html.count("Saldo en bancos") == 2  # el resumen y el primer renglón del detalle: ya no hay un indicador aparte


def test_pila_estimada_no_suma_otra_vez_lo_descontado_en_la_nomina(cliente_web, s):
    _pila(cliente_web, s, numero="11110001", periodo_salud="2026-04", periodo_pension="2026-03", fecha_pago="21/04/2026")
    cliente_web.post("/nomina/nuevo", data={"periodo": "2026-04", "usar_provisionales": "on"})
    assert len(_nominas(s, "2026-04")) == 2
    libre = _libre(s)
    pila = _renglon(libre, "PILA de abril")
    assert pila > 0 and _renglon(libre, "Aportes a seguridad social por girar") is None
    assert _renglon(libre, "Salarios por pagar") == sum(n.neto for ps in ("2026-03", "2026-04")
                                                        for n in _nominas(s, ps).values() if not n.pago_fecha)
    assert _renglon(libre, "Prestaciones sociales") is None and "faltan datos para calcular las prestaciones" in " ".join(libre.avisos)
    # Al registrar la planilla deja de estimarse: el dinero sale del banco y lo libre cambia lo mismo
    _pila(cliente_web, s, numero="11110002", periodo_salud="2026-05", periodo_pension="2026-04", fecha_pago="14/05/2026")
    despues = _libre(s)
    assert _renglon(despues, "PILA") is None and despues.total == libre.total


def test_prestaciones_del_anio_van_hasta_hoy(cliente_web, s):
    from app import prestaciones
    from app.models import Empleado
    _empleado(cliente_web, s, salario="3.000.000", fecha_ingreso="2025-01-01")
    for m in range(1, 5):
        cliente_web.post("/nomina/nuevo", data={"periodo": f"2026-{m:02d}", "usar_provisionales": "on"})
    valor = _renglon(_libre(s), "Prestaciones sociales")
    renglones, _ = prestaciones.calcular(s, s.query(Empleado).one(), 2026, HOY)
    completo = sum(r.causado for r in renglones)  # la prima en curso viene por el semestre completo
    prima = next(r.causado for r in renglones if r.concepto == "prima" and r.semestre == 1)
    assert 0 < valor < completo
    assert abs(valor - (completo - prima + prima * 135 / 180)) <= 1  # del 1 de enero al 15 de mayo


def test_flujo_de_caja_y_empresa_vacia(cliente_web, s):
    libre = _libre(s)
    assert libre.total == 0 and libre.renglones == [] and libre.avisos == []


# ------------------------------------------------------------------ lista del mes

def test_empresa_vacia_no_tiene_nada_por_hacer(cliente_web, s):
    lista = _lista(s, 2026, 4, HOY)
    assert {p.clave for p in lista.aplican} <= {"documentos", "2593"}
    assert _punto(lista, "documentos").estado == "hecho"
    assert cliente_web.get("/").status_code == 200


def test_mes_por_defecto_es_el_anterior_hasta_el_20():
    from app.routes.inicio import mes_del_tablero
    assert mes_del_tablero(date(2026, 1, 20)) == (2025, 12) and mes_del_tablero(date(2026, 1, 21)) == (2026, 1)


def test_extracto_completo_o_a_medias(cliente_web, s):
    from app.models import MovimientoBanco
    b = _banco(s)

    def linea(fecha, importado, estado="conciliado"):
        s.add(MovimientoBanco(banco_id=b.id, fecha=fecha, descripcion="X", valor=D("1000"), estado=estado, importado=importado,
                              huella=f"{fecha}{importado}"))
        s.commit()
    linea(date(2026, 4, 20), datetime(2026, 4, 21))
    parcial = _punto(_lista(s, 2026, 4, HOY), "extracto")
    assert parcial.estado == "falta" and "hasta el 20 abr" in parcial.partes[0][1]
    assert _punto(_lista(s, 2026, 4, date(2026, 4, 25)), "extracto").estado == "espera"  # el mes no ha terminado
    linea(date(2026, 5, 2), datetime(2026, 5, 3), "pendiente")
    lista = _lista(s, 2026, 4, HOY)
    assert _punto(lista, "extracto").estado == "hecho" and _punto(lista, "conciliacion").estado == "hecho"
    mayo = _punto(_lista(s, 2026, 5, HOY), "conciliacion")
    assert mayo.estado == "falta" and mayo.partes[0][1].endswith("1 línea")
    assert "hay 1 línea del extracto sin conciliar" in _libre(s).avisos


def test_nomina_y_pila_del_mes(cliente_web, s):
    from app import contab
    contab.set_config(s, "empresa_nit", "900000000-1")
    s.commit()
    _pila(cliente_web, s, numero="11110001", periodo_salud="2026-04", periodo_pension="2026-03", fecha_pago="21/04/2026")
    lista = _lista(s, 2026, 4, HOY)
    assert _punto(lista, "nomina").estado == "falta" and _punto(lista, "pila").estado in ("falta", "vencido")
    assert "pila:2026-04" in lista.cubre
    assert _punto(_lista(s, 2026, 2, HOY), "nomina").estado == "no aplica"  # antes de la primera nómina
    assert _punto(_lista(s, 2026, 5, HOY), "nomina").estado == "espera"
    assert _punto(_lista(s, 2026, 3, HOY), "pila").partes[0][1] == "pagada el 21 abr"


def test_lo_que_muestra_la_lista_no_se_repite_en_pendientes(cliente_web, s):
    from app.models import DocumentoPendiente
    from app.routes.inicio import alertas
    s.add(DocumentoPendiente(archivo="x.pdf", nombre="x.pdf", tipo="otro", huella="x", motivo="Prueba", estado="pendiente"))
    s.commit()
    assert any(a[3] == "/adjuntar" for a in alertas(s, date.today()))
    html = cliente_web.get("/").get_data(as_text=True)
    principal = html[html.index("<main"):]
    assert principal.count("por resolver") == 1 and "1 por resolver" in principal
    pasado = cliente_web.get("/?mes=2020-01").get_data(as_text=True)  # en un mes viejo el aviso vuelve a Pendientes
    assert "documento" in pasado[pasado.index("alertas-hoja"):pasado.index("Libre después")]


@pytest.mark.parametrize("mes", ["2099-01", "2026-13", "x", "0000-00"])
def test_mes_invalido_muestra_el_del_tablero(cliente_web, s, mes):
    assert cliente_web.get(f"/?mes={mes}").status_code == 200


# ------------------------------------------------------------------ certificaciones

def test_certificaciones_que_faltan_y_sin_ingresos(cliente_web, s):
    from app import certificaciones
    from app.routes.inicio import alertas
    from app.models import ContratoParticipacion
    k = _contrato(s)
    k_id = k.id
    _certificar(cliente_web, k, "2026-01-01", "2026-02-28")
    assert [p.nombre for p in certificaciones.faltantes(s, HOY)] == ["mar-abr 2026"]
    assert any("mar-abr 2026" in a[1] for a in alertas(s, HOY))
    assert not any("Falta registrar el ingreso" in a[1] for a in alertas(s, HOY, {"certificacion:2026-2"}))
    assert _punto(_lista(s, 2026, 4, HOY), "certificacion").estado == "falta"
    assert _punto(_lista(s, 2026, 3, HOY), "certificacion").estado == "no aplica"
    assert "falta registrar el ingreso en participación de 1 bimestre" in _libre(s).avisos
    datos = {"contrato": k.id, "anio": 2026, "bimestre": 2}
    html = cliente_web.post("/participacion/sin-ingresos", data=datos, follow_redirects=True).get_data(as_text=True)
    assert "sin ingresos</span>" in html and "Deshacer" in html
    assert certificaciones.faltantes(s, HOY) == [] and not any("mar-abr" in a[1] for a in alertas(s, HOY))
    assert _punto(_lista(s, 2026, 4, HOY), "certificacion").partes[0][:2] == ("hecho", "sin ingresos")
    # La certificación siguiente se propone después del periodo sin ingresos
    assert certificaciones.periodo_siguiente(s, s.get(ContratoParticipacion, k_id), HOY) == (date(2026, 5, 1), date(2026, 6, 30))
    cliente_web.post("/participacion/sin-ingresos", data={**datos, "accion": "deshacer"})
    assert [p.nombre for p in certificaciones.faltantes(s, HOY)] == ["mar-abr 2026"]
    assert cliente_web.post("/participacion/sin-ingresos", data={**datos, "bimestre": 9}).status_code == 404
    bitacora = cliente_web.get("/bitacora").get_data(as_text=True)
    assert "participacion_sin_ingresos" not in bitacora


def test_el_formulario_propone_el_periodo_siguiente(cliente_web, s):
    k = _contrato(s)
    _certificar(cliente_web, k, "2026-01-01", "2026-02-28")

    def propuesto(url):
        html = cliente_web.get(url).get_data(as_text=True)
        return [re.search(rf'name="{n}"[^>]*value="([^"]*)"', html)[1] for n in ("periodo_desde", "periodo_hasta", "fecha")]
    assert propuesto("/participacion/certificacion/nueva") == ["2026-03-01", "2026-04-30", "2026-04-30"]
    assert propuesto(f"/participacion/certificacion/nueva?contrato={k.id}&periodo=2026-3") == ["2026-05-01", "2026-06-30", "2026-06-30"]
    _certificar(cliente_web, k, "2026-03-01", "2026-03-31")  # si la última fue mensual, la siguiente también
    assert propuesto("/participacion/certificacion/nueva") == ["2026-04-01", "2026-04-30", "2026-04-30"]


def test_no_se_piden_certificaciones_anteriores_al_programa_ni_de_anios_cerrados(cliente_web, s):
    from app import certificaciones, planeacion
    _contrato(s, inicio=date(2024, 1, 1))
    _bancos(s, fecha=date(2025, 12, 31))  # saldos iniciales
    assert [p.nombre for p in certificaciones.faltantes(s, HOY)] == ["ene-feb 2026", "mar-abr 2026"]
    assert [p.nombre for p in certificaciones.faltantes(s, date(2026, 4, 30))] == ["ene-feb 2026"]
    _factura(s, "1000", date(2026, 6, 4))
    planeacion.cerrar_anio(s, 2026)
    s.commit()
    assert certificaciones.faltantes(s, date(2027, 1, 15)) == []


def test_avisos_de_una_certificacion(cliente_web, s):
    k = _contrato(s, inicio=date(2025, 11, 1))
    html = _certificar(cliente_web, k, "2025-11-01", "2025-12-31", fecha="2026-01-10", reconocer_en_fecha="on")
    assert "nov-dic 2025" in html and "ene-feb 2026" in html and "años distintos" in html
    html = _certificar(cliente_web, k, "2025-12-01", "2026-01-31", reconocer_en_fecha="on")
    assert "se cruza con el de la certificación" in html
    lista = cliente_web.get("/participacion/?anio=2026").get_data(as_text=True)
    assert "reconocido en ene-feb 2026" in lista


def test_retencion_del_gestor_se_propone_y_no_se_resta(cliente_web, s):
    from app import impuestos
    from app.models import CertificacionParticipacion
    k = _contrato(s)
    _certificar(cliente_web, k, "2026-03-01", "2026-04-30", valor="10.000.000")
    antes = impuestos.recibo_2593(s, 2026, 2).total
    c = s.query(CertificacionParticipacion).one()
    base = {"contrato_id": k.id, "fecha": "2026-04-30", "periodo_desde": "2026-03-01", "periodo_hasta": "2026-04-30", "valor": "10.000.000"}
    assert "No se pudo guardar" in cliente_web.post(f"/participacion/certificacion/{c.id}", data={**base, "retencion": "11.000.000"},
                                                    follow_redirects=True).get_data(as_text=True)
    cliente_web.post(f"/participacion/certificacion/{c.id}", data={**base, "retencion": "1.100.000"})
    s.expire_all()
    assert s.query(CertificacionParticipacion).one().retencion == D("1100000")
    assert impuestos.recibo_2593(s, 2026, 2).total == antes
    html = cliente_web.get("/impuestos/simple?anio=2026").get_data(as_text=True)
    assert "$ 1.100.000" in html and "renglón 50" in html and "no se resta" in html


def test_borrar_un_contrato_borra_sus_marcas(cliente_web, s):
    from app.models import Config
    k = _contrato(s)
    cliente_web.post("/participacion/sin-ingresos", data={"contrato": k.id, "anio": 2026, "bimestre": 1})
    cliente_web.post(f"/participacion/contrato/{k.id}", data={"accion": "borrar"})
    assert s.query(Config).filter(Config.clave.like("participacion_sin_ingresos%"), Config.valor == "si").count() == 0


# ------------------------------------------------------------------ pensión de quien participa en la actividad

def test_la_marca_de_participa_decide_el_descuento_de_pension(cliente_web, s):
    from app import impuestos
    from app.models import Empleado
    from app.routes.pila import _bimestres
    _pila(cliente_web, s, cotizantes=[(*UNO, 1_500_000, "230201"), (*DOS, 3_000_000, "230301")])
    rango = (date(2026, 3, 1), date(2026, 4, 30))
    assert all(e.participa_actividad for e in s.query(Empleado))  # nadie pierde el descuento al actualizar
    assert impuestos.pension_empleador_pagada(s, *rango) == D("540000")  # el 12 % de ambos salarios

    def marcar(doc, participa):
        e = next(e for e in s.query(Empleado) if e.documento == doc[0])
        cliente_web.post(f"/nomina/empleados/{e.id}", data={"nombre": e.nombre, "salario": str(int(e.salario)), "activo": "on",
                                                           **({"participa_actividad": "on"} if participa else {})})
        s.expire_all()
    marcar(DOS, False)
    assert impuestos.pension_empleador_pagada(s, *rango) == D("180000") == _bimestres(s, 2026)[1]["pagado"]
    html = cliente_web.get("/pila/?anio=2026").get_data(as_text=True)
    assert f"No se cuenta la pensión de {DOS[1]}" in html
    marcar(UNO, False)
    assert impuestos.pension_empleador_pagada(s, *rango) == 0
    marcar(UNO, True)
    marcar(DOS, True)
    assert impuestos.pension_empleador_pagada(s, *rango) == D("540000")
