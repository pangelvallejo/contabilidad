"""Hallazgos de la revisión final de la 1.8: cada prueba reproduce uno. Cifras y nombres ficticios."""
import io
import re
import zipfile
from datetime import date, datetime
from decimal import Decimal as D

import pytest

from pila_sintetica import pdf_pila
from test_adjuntar import PROV, Vivo, adjuntar, bloquear, buzon, documento, pdf_texto, resolver, zip_de
from test_auditoria_170_nomina import UNO, _banco, _empleado, _nominas, _pila
from test_completar_gasto import cuadra, linea, pagado, par, pendiente  # noqa: F401 — pagado es una fixture
from test_prestaciones import _anio, _causado, _cerrar, _pagar, _saldo
from test_tablero_180 import _bancos, _certificar, _contrato, _libre, _lista, _punto, _renglon
from ubl import factura_compra


def _hoy(monkeypatch, hoy, *modulos):
    class Fecha(date):
        @classmethod
        def today(cls):
            return cls(hoy.year, hoy.month, hoy.day)
    for m in modulos:
        monkeypatch.setattr(m, "date", Fecha)


def _alertas(s, hoy):
    from app.routes.inicio import alertas
    s.expire_all()
    return [(texto, enlace) for _, texto, _, enlace in alertas(s, hoy)]


# ------------------------------------------------------------------ prestaciones y libre

def test_vacaciones_del_anio_no_cancelan_lo_que_quedo_del_anterior(cliente_web, s):
    e = _empleado(cliente_web, s, UNO, "2.400.000", fecha_ingreso="2025-01-01", con_auxilio="")
    _anio(cliente_web, 2025)
    _cerrar(cliente_web, 2025)
    assert _saldo(s, "252505", date(2025, 12, 31)) == D("-1200000")
    # Tres meses de 2026: 300.000 más
    vacaciones = [r for r in _calcular(s, e, 2026, date(2026, 3, 31)) if r.concepto == "vacaciones"]
    assert vacaciones[0].causado == D("300000")
    _anio(cliente_web, 2026)
    _pagar(cliente_web, s, e, "vacaciones", "600.000", "2026-03-10", anio=2026)
    assert _saldo(s, "252505", date(2026, 3, 31)) == D("-1200000") and _saldo(s, "510539", date(2026, 3, 31)) == D("600000")
    from app.planeacion import _saldos_personal, Libre, _prestaciones_por_pagar
    res = Libre([], D(0), {})
    s.expire_all()
    _prestaciones_por_pagar(s, date(2026, 3, 31), _saldos_personal(s, date(2026, 3, 31), ("2510", "2515", "2520", "2525")), res)
    otras = sum(r.causado for r in _calcular(s, e, 2026, date(2026, 3, 31)) if r.concepto in ("cesantias", "intereses_cesantias"))
    prima = next(r.causado for r in _calcular(s, e, 2026, date(2026, 3, 31)) if r.concepto == "prima")
    de_2025 = -sum(_saldo(s, c, date(2025, 12, 31)) for c in ("2510", "2515", "2520"))
    assert abs(res.renglones[0].valor - (900_000 + otras + prima / 2 + de_2025)) <= 1
    _cerrar(cliente_web, 2026)
    assert _saldo(s, "252505", date(2026, 12, 31)) == D("-1800000")
    # Lo que sí corresponde al año anterior cancela lo que quedó por pagar
    _pagar(cliente_web, s, e, "vacaciones", "500.000", "2027-01-20", anio=2026)
    assert _saldo(s, "252505") == D("-1300000")


def _calcular(s, e, anio, corte):
    from app import prestaciones
    from app.models import Empleado
    s.expire_all()
    return prestaciones.calcular(s, s.get(Empleado, e.id), anio, corte)[0]


def test_pago_del_31_de_diciembre_despues_de_reabrir(cliente_web, s):
    e = _empleado(cliente_web, s, UNO, "2.400.000", fecha_ingreso="2026-01-01")
    _anio(cliente_web, 2026)
    _cerrar(cliente_web, 2026)
    antes = _causado(s)["252505"]
    cliente_web.post("/contabilidad/cierre", data={"anio": 2026, "accion": "reabrir"})
    bloquear(s, "")
    _pagar(cliente_web, s, e, "vacaciones", "200.000", "2026-12-31", anio=2026)
    _cerrar(cliente_web, 2026)
    assert _causado(s)["252505"] == antes + 200000 and _saldo(s, "252505", date(2026, 12, 31)) == antes + 200000


def test_prestaciones_del_anio_sin_cerrar_siguen_despues_de_febrero(cliente_web, s):
    from app import prestaciones
    _empleado(cliente_web, s, UNO, "2.400.000", fecha_ingreso="2026-01-01")
    _anio(cliente_web, 2026)
    _bancos(s, "90000000")
    febrero, marzo = (_renglon(_libre(s, f), "Prestaciones sociales") for f in (date(2027, 2, 28), date(2027, 3, 1)))
    assert 0 < marzo - febrero < 100_000
    assert {r.anio for r in prestaciones.por_pagar(s, date(2027, 3, 1))} >= {2026}
    # Si el año se cerró sin causarlas, no se reclaman
    _cerrar(cliente_web, 2026, sin_prestaciones="1")


def test_libre_no_resta_dos_veces_el_ultimo_2593(cliente_web, s, monkeypatch):
    from app import calendario, contab, impuestos
    from app.models import PagoImpuesto, Vencimiento
    k = _contrato(s)
    for b in range(1, 7):
        fin = impuestos.rango_bimestre(2026, b)[1].isoformat()
        _certificar(cliente_web, k, f"2026-{2 * b - 1:02d}-01", fin, "100.000.000" if b == 6 else "52.000.000")
    _bancos(s, "200000000")

    def pagar(b, fecha):
        r = impuestos.recibo_2593(s, 2026, b)
        p = PagoImpuesto(formulario="2593", anio=2026, bimestre=b, fecha=fecha, valor_simple=r.anticipo_simple, valor_iva=0,
                         banco_id=_banco(s).id)
        s.add(p)
        s.flush()
        s.refresh(p)
        contab.contabilizar_pago_impuesto(s, p)
        calendario.cumplir_2593(s, 2026, b)
        s.commit()
        return r.anticipo_simple
    for b in range(1, 6):
        pagar(b, date(2026, 12, 1))
    impuestos.causar_simple_anual(s, 2026)
    s.commit()
    if not s.query(Vencimiento).filter_by(obligacion=calendario.F260, periodo="Año 2026").first():
        s.add(Vencimiento(obligacion=calendario.F260, periodo="Año 2026", fecha=date(2027, 4, 20)))
        s.commit()
    _cerrar(cliente_web, 2026)
    assert impuestos.f260_causado(s, 2026) is not None
    antes = _libre(s, date(2027, 1, 10))
    valor = pagar(6, date(2027, 1, 15))
    despues = _libre(s, date(2027, 1, 16))
    f260 = "SIMPLE anual de 2026"
    assert _renglon(antes, f260) == _renglon(despues, f260) and _renglon(antes, f260) > 0
    assert antes.saldo - despues.saldo == valor and antes.total == despues.total


# ------------------------------------------------------------------ unir y completar gastos

def test_no_se_une_si_la_factura_tiene_un_abono_que_no_coincide(cliente_web, s, pagado):
    from app import contab
    from app.models import Gasto, MovimientoBanco, PagoGasto
    con, sin = par(cliente_web, s, pagado)
    m = s.get(MovimientoBanco, linea(s).id)  # el pago de contado no está conciliado con el extracto
    m.estado, m.origen_tipo, m.origen_id = "pendiente", None, None
    g = s.get(Gasto, con.id)
    g.forma_pago, g.cuenta_pago = "credito", None
    g.pagos.append(PagoGasto(fecha=date(2026, 3, 20), valor=D(50000), cuenta_pago=_banco(s).cuenta))
    s.flush()
    contab.contabilizar_gasto(s, g)
    contab.contabilizar_pago_gasto(s, g.pagos[0])
    s.commit()
    html = cliente_web.post("/gastos/duplicados", data={"con": con.id, "sin": sin.id, "accion": "unir"},
                            follow_redirects=True).get_data(as_text=True)
    assert "pagos registrados que no coinciden" in html and s.query(Gasto).count() == 2


def test_soporte_y_concepto_del_gasto_unido_se_conservan(cliente_web, s, pagado):
    from app import archivos
    from app.models import Gasto
    con, sin = par(cliente_web, s, pagado)
    a, b = (archivos.guardar("gastos", n, pdf_texto(n)) for n in ("factura.pdf", "comprobante.pdf"))
    s.get(Gasto, con.id).soporte_archivo, s.get(Gasto, sin.id).soporte_archivo = a, b
    s.get(Gasto, sin.id).descripcion = "Energía de la oficina de marzo"
    s.commit()
    cliente_web.post("/gastos/duplicados", data={"con": con.id, "sin": sin.id, "accion": "unir"})
    s.expire_all()
    g = s.query(Gasto).one()
    assert (g.soporte_archivo, g.soportes_extra) == (a, [b]) and "Energía de la oficina de marzo" in g.notas
    html = cliente_web.get(f"/gastos/{g.id}").get_data(as_text=True)
    assert a in html and b in html
    cuadra(s)


def test_completar_conserva_soporte_y_concepto_y_separar_lo_devuelve(cliente_web, s, pagado):
    from app import archivos
    from app.models import Gasto
    propio = archivos.guardar("gastos", "comprobante.pdf", pdf_texto("Comprobante"))
    g = s.get(Gasto, pagado.id)
    g.soporte_archivo, g.descripcion, g.notas = propio, "Energía de marzo", "Nota del usuario"
    s.commit()
    adjuntar(cliente_web, ("f.zip", zip_de(f_xml=factura_compra("F-1", "2026-03-02", PROV, 100_000, 19_000),
                                           f_pdf=pdf_texto("Factura"))))
    p = documento(s, estado="pendiente")
    resolver(cliente_web, p.id, accion="completar", gasto_id=pagado.id)
    assert pagado.soporte_archivo == propio and len(s.get(Gasto, pagado.id).soportes_extra) == 1
    assert "Energía de marzo" in pagado.notas
    cliente_web.post(f"/gastos/{pagado.id}", data={"accion": "separar"})
    assert (pagado.soporte_archivo, pagado.otros_soportes, pagado.notas, pagado.descripcion) == \
        (propio, None, "Nota del usuario", "Energía de marzo")


@pytest.mark.parametrize("unir", [False, True])
def test_depreciacion_se_vuelve_a_causar(cliente_web, s, pagado, unir):
    from app import planeacion
    from app.models import Asiento, CategoriaGasto, Gasto
    equipo = s.query(CategoriaGasto).filter(CategoriaGasto.cuenta.like("1528%")).first().id
    s.get(Gasto, pagado.id).categoria_id = equipo
    s.commit()

    def cuotas():
        s.expire_all()
        return sorted(a.fecha for a in s.query(Asiento).filter(Asiento.origen.like("depre:%")))
    if unir:
        con, sin = par(cliente_web, s, pagado)
    else:
        p = pendiente(cliente_web, s, "2026-03-02")
    planeacion.causar_depreciaciones(s, date(2026, 8, 31))
    if unir:  # la factura se clasificó como activo después de depreciar el otro
        s.get(Gasto, con.id).categoria_id = equipo
        s.commit()
    antes = cuotas()
    assert len(set(antes)) == 5
    if unir:
        cliente_web.post("/gastos/duplicados", data={"con": con.id, "sin": sin.id, "accion": "unir"})
        assert s.query(Gasto).count() == 1
    else:
        resolver(cliente_web, p.id, accion="completar", gasto_id=pagado.id)
        assert pagado.iva == 19000 and cuotas() == antes
        cliente_web.post(f"/gastos/{pagado.id}", data={"accion": "separar"})
    assert cuotas() == sorted(set(antes))


# ------------------------------------------------------------------ archivos, correo y carpeta

def test_dos_archivos_en_el_mismo_instante_no_se_pisan(app, monkeypatch):
    from app import archivos

    class Reloj(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 3, 5, 10, 0, 0)
    monkeypatch.setattr(archivos, "datetime", Reloj)
    rutas = [archivos.guardar("gastos", "a.pdf", c) for c in (b"uno", b"dos", b"tres")]
    assert [archivos.ruta_absoluta(r).read_bytes() for r in rutas] == [b"uno", b"dos", b"tres"]


def test_releer_un_correo_no_registra_de_nuevo_lo_que_se_elimino(cliente_web, s, monkeypatch):
    from app import _releer_correos_bloqueados, contab, correo
    from app.models import CorreoProcesado, Gasto
    s.add(CorreoProcesado(mensaje_id=correo._clave_mensaje("<m1@prueba>", b"1"), asunto="Mensaje 1", resultado=(
        "OK a.xml: Gasto registrado: PROVEEDOR F-1\nNO b.xml: Error al registrar: El periodo hasta el 30/04/2026 está bloqueado "
        "porque ya se declaró.")))
    contab.set_config(s, "correos_bloqueados_releer", "")
    s.commit()
    _releer_correos_bloqueados(s)
    buzon(monkeypatch, [("a.xml", factura_compra("F-1", "2026-03-05", PROV, 100_000, 19_000).encode()),
                        ("b.xml", factura_compra("F-2", "2026-03-05", PROV, 300_000, 57_000).encode())])
    aviso = documento(s)
    resolver(cliente_web, aviso.id, accion="reintentar")  # pedir que se lea otra vez no olvida lo que ya se sabía
    r = correo.revisar(s)
    assert r.error is None and [g.numero for g in s.query(Gasto)] == ["F-2"]
    p = documento(s, estado="pendiente")
    assert p.motivo == "eliminado"
    html = cliente_web.get("/adjuntar").get_data(as_text=True)
    assert "¿Registrarla de nuevo?" in html and "Registrarla de nuevo" in html
    resolver(cliente_web, p.id, accion="reintentar")
    assert s.query(Gasto).count() == 2 and p.estado == "resuelto"


def test_un_mensaje_con_nombre_mal_codificado_no_detiene_la_lectura(s, monkeypatch):
    from app import correo
    from app.models import CorreoProcesado, Gasto
    buzon(monkeypatch, [("f.xml", factura_compra("F-1", "2026-03-05", PROV, 100_000, 19_000).encode())],
          [("g.xml", factura_compra("F-2", "2026-03-06", PROV, 200_000, 38_000).encode())])
    real = correo._adjuntos
    monkeypatch.setattr(correo, "_adjuntos", lambda msg: [(correo._decodificar("fac\udcf3tura.xml"), c) for _, c in real(msg)])
    r = correo.revisar(s)
    assert r.error is None and s.query(Gasto).count() == 2 and s.query(CorreoProcesado).count() == 2


def test_un_mensaje_que_falla_queda_avisado_y_los_demas_se_leen(s, monkeypatch):
    from app import correo
    from app.models import CorreoProcesado, Gasto
    buzon(monkeypatch, [("f.xml", factura_compra("F-1", "2026-03-05", PROV, 100_000, 19_000).encode())],
          [("g.xml", factura_compra("F-2", "2026-03-06", PROV, 200_000, 38_000).encode())])
    real = correo.importar_archivo

    def importar(session, nombre, *a, **k):
        res = real(session, nombre, *a, **k)
        if nombre == "f.xml":
            raise RuntimeError("mensaje con \udcf3")
        return res
    monkeypatch.setattr(correo, "importar_archivo", importar)
    r = correo.revisar(s)
    assert r.error is None and [g.numero for g in s.query(Gasto)] == ["F-2"]
    assert s.query(CorreoProcesado).count() == 2 and documento(s, tipo="correo").estado == "pendiente"
    assert correo.revisar(s).revisados == 0


def _carpeta(s, tmp_path):
    from app import contab
    carpeta = tmp_path / "vigilada"
    carpeta.mkdir()
    contab.set_config(s, "carpeta_vigilada", str(carpeta))
    s.commit()
    return carpeta


def test_pdf_de_una_factura_ya_importada_es_su_soporte(s, tmp_path):
    from app import vigilancia
    from app.models import DocumentoPendiente, Gasto
    carpeta = _carpeta(s, tmp_path)
    (carpeta / "ad0800111222.xml").write_text(factura_compra("F-1", "2026-03-05", PROV, 100_000, 19_000), encoding="utf-8")
    vigilancia.revisar(s)
    (carpeta / "ad0800111222.pdf").write_bytes(pdf_texto("Factura F-1"))  # la versión anterior lo dejaba en la carpeta
    (res,) = vigilancia.revisar(s)
    assert res[1] and s.query(DocumentoPendiente).count() == 0 and s.query(Gasto).one().soporte_archivo
    assert not (carpeta / "ad0800111222.pdf").exists() and (carpeta / "importados" / "ad0800111222.pdf").exists()


def test_archivo_vacio_espera_en_la_carpeta(s, tmp_path):
    from app import vigilancia
    carpeta = _carpeta(s, tmp_path)
    (carpeta / "pila.pdf").write_bytes(b"")
    assert vigilancia.revisar(s) == [] and (carpeta / "pila.pdf").exists() and not (carpeta / "importados" / "pila.pdf").exists()
    (carpeta / "pila.pdf").write_bytes(pdf_pila()[0])
    vigilancia.revisar(s)
    assert documento(s).tipo == "pila"


# ------------------------------------------------------------------ calendario

def test_recibos_agregados_a_mano_no_se_repiten(cliente_web, s):
    from app import calendario, contab, planeacion
    from app.models import Vencimiento
    s.query(Vencimiento).delete()
    contab.set_config(s, "calendario_generado_2027", "")
    formas = [("Recibo 2593", "Bimestre 1 de 2027"), ("Pago 2593 SIMPLE", "mar-abr 2027"), ("Formulario 2593", "3er bimestre 2027")]
    s.add_all([Vencimiento(obligacion=o, periodo=p, fecha=date(2027, 3, 17)) for o, p in formas])
    s.commit()
    assert set(calendario.fechas_2593(s)) == {(2027, 1), (2027, 2), (2027, 3)}
    calendario.generar(s, date(2026, 12, 2))
    s.commit()
    fechas = calendario.fechas_2593(s)
    assert set(fechas) == {(2027, b) for b in range(1, 7)} and all(len(v) == 1 for v in fechas.values())
    # Con dos fechas del mismo recibo el flujo de caja lo cuenta una vez
    s.add(Vencimiento(obligacion=calendario.RECIBO, periodo="Bimestre 1 (ene-feb) 2027", fecha=date(2027, 3, 17)))
    s.commit()
    _certificar(cliente_web, _contrato(s), "2027-01-01", "2027-02-28", "50.000.000")
    filas, _ = planeacion.flujo_de_caja(s, 5, date(2027, 1, 10))
    assert sum(1 for f in filas for x in f.detalle_impuestos if x[2]) == 1
    calendario.cumplir_2593(s, 2027, 1)
    assert all(v.cumplido for v in calendario.fechas_2593(s)[2027, 1])


# ------------------------------------------------------------------ tablero

def test_nomina_sin_registrar_lleva_a_su_mes(cliente_web, s, monkeypatch):
    from app.routes import nomina
    _empleado(cliente_web, s, fecha_ingreso="2026-01-01")
    _anio(cliente_web, 2026, [10, 11])
    enlace = _punto(_lista(s, 2026, 12, date(2027, 1, 10)), "nomina").partes[0][2]
    assert enlace == "/nomina/?anio=2026&mes=2026-12"
    _hoy(monkeypatch, date(2027, 1, 10), nomina)
    sugerido = lambda ruta: re.search(r'name="periodo" value="([\d-]+)"', cliente_web.get(ruta).get_data(as_text=True))[1]  # noqa: E731
    assert sugerido(enlace) == "2026-12" and sugerido("/nomina/?anio=2026") == "2026-12"
    assert sugerido("/nomina/?anio=2027") == "2027-01" and sugerido("/nomina/?anio=2026&mes=2026-99") == "2026-12"


def test_desde_el_21_se_recuerda_el_mes_anterior(cliente_web, s, monkeypatch):
    from app.routes import inicio
    _empleado(cliente_web, s, fecha_ingreso="2026-01-01")
    _anio(cliente_web, 2026, [1, 2, 3])
    _bancos(s, "5000000", date(2026, 1, 2))
    _hoy(monkeypatch, date(2026, 4, 25), inicio)
    html = cliente_web.get("/").get_data(as_text=True)
    assert re.search(r'href="/\?mes=2026-03">Marzo de 2026: \d+ puntos? por hacer', html)
    assert "Marzo de 2026:" not in cliente_web.get("/?mes=2026-03").get_data(as_text=True)
    _hoy(monkeypatch, date(2026, 4, 15), inicio)  # la lista del mes todavía es la de marzo
    assert "Marzo de 2026:" not in cliente_web.get("/").get_data(as_text=True)


def test_prima_vencida_se_avisa(cliente_web, s):
    from app import calendario
    e = _empleado(cliente_web, s, UNO, "2.400.000", fecha_ingreso="2026-01-01")
    _anio(cliente_web, 2026)

    def primas(hoy):
        return [a for a in _alertas(s, hoy) if "rima" in a[0]]
    assert not [a for a in primas(date(2026, 6, 10)) if "sin registrar" in a[0]]
    (primera, segunda) = primas(date(2026, 12, 28))
    assert "venció el 18/12/2026" in segunda[0] and segunda[1] == "/nomina/prestaciones?anio=2026"
    for semestre, fecha in ((1, "2026-06-26"), (2, "2026-12-18")):
        valor = next(r.causado for r in _calcular(s, e, 2026, date(2026, 12, 31)) if r.semestre == semestre)
        _pagar(cliente_web, s, e, "prima", str(valor), fecha, semestre=semestre)
    assert primas(date(2026, 12, 28)) == []
    # Las de 2027 las avisa el calendario, una sola vez
    calendario.generar(s, date(2026, 12, 28))
    s.commit()
    assert len(primas(date(2027, 7, 5))) == 1


def test_recibo_del_bimestre_anterior_sin_pagar(cliente_web, s, monkeypatch):
    from app import calendario
    from app.routes import inicio
    _certificar(cliente_web, _contrato(s), "2026-11-01", "2026-12-31", "50.000.000")
    _hoy(monkeypatch, date(2027, 1, 5), inicio)
    html = cliente_web.get("/").get_data(as_text=True)
    assert "Bimestre nov-dic 2026" in html and "Vence el 21 de enero de 2027" in html and "/impuestos/simple?anio=2026" in html
    _hoy(monkeypatch, date(2027, 1, 25), inicio)
    html = cliente_web.get("/").get_data(as_text=True)
    assert "Venció el 21 de enero de 2027" in html
    aviso = next(a for a in _alertas(s, date(2027, 1, 25)) if "2593" in a[0])
    assert aviso[0].startswith("Vencido") and aviso[1] == "/impuestos/simple?anio=2026"
    calendario.cumplir_2593(s, 2026, 6)
    s.commit()
    assert "Bimestre ene-feb 2027" in cliente_web.get("/").get_data(as_text=True)


# ------------------------------------------------------------------ certificaciones

def _datos(k, **kw):
    return {"contrato_id": k.id, "periodo_desde": "2026-09-01", "periodo_hasta": "2026-10-31", "fecha": "2026-10-31",
            "valor": "1.000.000"} | kw


def test_un_error_no_pierde_el_pdf_de_la_certificacion(cliente_web, s):
    from app.models import CertificacionParticipacion, DocumentoPendiente
    k, pdf = _contrato(s), pdf_texto("Certificacion")
    html = cliente_web.post("/participacion/certificacion/nueva", data=_datos(k, valor="0", soporte=(io.BytesIO(pdf), "cert.pdf")),
                            content_type="multipart/form-data").get_data(as_text=True)
    p = documento(s)
    assert "No se pudo guardar" in html and f'name="doc" value="{p.id}"' in html and "cert.pdf" in html
    cliente_web.post("/participacion/certificacion/nueva", data=_datos(k, doc=p.id))
    c = s.query(CertificacionParticipacion).one()
    assert c.soporte_archivo == p.archivo and p.estado == "resuelto" and s.query(DocumentoPendiente).count() == 1
    # Al corregir una que ya tiene soporte no se reemplaza solo: se pide elegirlo otra vez
    html = cliente_web.post(f"/participacion/certificacion/{c.id}", data=_datos(k, valor="0", soporte=(io.BytesIO(b"%PDF otro"), "o.pdf")),
                            content_type="multipart/form-data").get_data(as_text=True)
    assert "Vuelva a elegir el PDF" in html and s.query(DocumentoPendiente).count() == 1


def test_formulario_conoce_las_certificaciones_del_periodo(cliente_web, s):
    k = _contrato(s)
    _certificar(cliente_web, k, "2026-09-01", "2026-10-31", "1.234.000")
    html = cliente_web.get("/participacion/certificacion/nueva").get_data(as_text=True)
    assert '"desde": "2026-09-01"' in html and "sep-oct 2026" in html and "$ 1.234.000" in html


def test_certificacion_escaneada(cliente_web, s):
    from app.models import CertificacionParticipacion
    k = _contrato(s)
    adjuntar(cliente_web, ("escaneo.png", b"\x89PNG ficticio"))
    p = documento(s)
    assert p.tipo == "otro"
    ruta, html = f"/participacion/certificacion/nueva?doc={p.id}", cliente_web.get("/adjuntar").get_data(as_text=True)
    assert ruta in html and "Es una certificación" in html and "Reintentar" not in html
    assert "escaneo.png" in cliente_web.get(ruta).get_data(as_text=True)
    cliente_web.post(ruta, data=_datos(k, doc=p.id))
    assert s.query(CertificacionParticipacion).one().soporte_archivo == p.archivo and p.estado == "resuelto"
    assert "ya estaba registrada" in adjuntar(cliente_web, ("escaneo.png", b"\x89PNG ficticio"))


# ------------------------------------------------------------------ otros

def test_excel_con_formato_hasta_la_ultima_fila():
    from openpyxl import Workbook
    from app import bancos
    wb = Workbook()
    wb.active.append(["Fecha", "Descripción", "Valor"])
    wb.active.append([date(2026, 3, 5), "PAGO", -100])
    buf = io.BytesIO()
    wb.save(buf)
    grande = io.BytesIO()
    with zipfile.ZipFile(buf) as a, zipfile.ZipFile(grande, "w", zipfile.ZIP_DEFLATED) as b:
        for n in a.namelist():
            x = a.read(n)
            if n.endswith("sheet1.xml"):
                x = re.sub(rb'<dimension ref="[^"]+"', b'<dimension ref="A1:XFD1048576"', x)
                x = x.replace(b"</sheetData>", b'<row r="1048576"><c r="XFD1048576"/></row></sheetData>')
            b.writestr(n, x)
    filas = bancos.leer_tabla("x.xlsx", grande.getvalue())
    assert len(filas) == 2 and max(map(len, filas)) <= 50
    with pytest.raises(ValueError, match="más de 100.000 filas"):
        bancos.leer_tabla("x.csv", b"a,b\n" * 100_002)


@pytest.mark.parametrize("texto,codigo", [("Bogotá", "11001"), ("BOGOTA D.C.", "11001"), ("Bogotá, D. C.", "11001"),
                                          ("medellin", "05001"), ("Medellín, Antioquia", "05001"), ("Cúcuta", "54001")])
def test_municipios_como_los_escribe_la_gente(texto, codigo):
    from app import municipios
    assert municipios.leer(texto) == municipios.proponer(texto) == codigo


def test_municipio_dudoso_no_se_propone():
    from app import municipios
    assert municipios.proponer("Armenia") == municipios.proponer("") == municipios.proponer("Miami") == ""


def test_nomina_por_debajo_del_minimo_avisa(cliente_web, s, monkeypatch):
    from app import parametros
    from app.routes import ajustes
    _hoy(monkeypatch, date(2027, 1, 10), ajustes)
    _empleado(cliente_web, s, UNO, "1.750.905", fecha_ingreso="2026-01-01")
    parametros.confirmar(s, "smmlv", 2027, D("1900000"))
    parametros.confirmar(s, "auxilio_transporte", 2027, D("260000"))
    s.commit()
    html = cliente_web.post("/nomina/nuevo", data={"periodo": "2027-01"}, follow_redirects=True).get_data(as_text=True)
    assert "por debajo del mínimo de 2027" in html and 'href="/configuracion/anio/2027"' in html


def test_despues_de_registrar_se_vuelve_a_los_que_faltan(cliente_web, s):
    adjuntar(cliente_web, ("cert.pdf", pdf_texto("Se certifica el contrato de cuentas en participacion")),
             ("otra.pdf", pdf_texto("Carta cualquiera")))
    k, p = _contrato(s), documento(s, tipo="certificacion")
    html = cliente_web.get(f"/participacion/certificacion/nueva?doc={p.id}").get_data(as_text=True)
    assert '<a class="btn" href="/adjuntar">Cancelar</a>' in html
    html = cliente_web.post("/participacion/certificacion/nueva", data=_datos(k, doc=p.id), follow_redirects=True).get_data(as_text=True)
    assert "Queda 1 documento por resolver" in html and 'href="/adjuntar#bandeja"' in html


def test_ficha_del_empleado_vuelve_a_prestaciones(cliente_web, s):
    e = _empleado(cliente_web, s)
    volver = "/nomina/prestaciones?anio=2026"
    assert "volver=/nomina/prestaciones%3Fanio%3D2026" in cliente_web.get(volver).get_data(as_text=True)
    datos = {"nombre": UNO[1], "salario": "3.000.000", "activo": "on", "fecha_ingreso": "2026-01-01"}
    r = cliente_web.post(f"/nomina/empleados/{e.id}", query_string={"volver": volver}, data=datos)
    assert r.location == volver
    r = cliente_web.post(f"/nomina/empleados/{e.id}", query_string={"volver": "//otro.sitio"}, data=datos)
    assert "otro.sitio" not in r.location


def test_textos(cliente_web, s):
    html = adjuntar(cliente_web, ("Factura_zip.zip", zip_de(a_xml="<roto", b_xml=factura_compra("F-1", "2026-03-05", PROV, 100, 19))),
                    ("p.pdf", pdf_pila(periodo_pension="2026-11", periodo_salud="2026-12")[0]))
    assert "Factura_zip.zip: a.xml" in html and "El archivo está dañado o incompleto; descárguelo de nuevo." in html
    assert "de noviembre de 2026" in html and "2026-11" not in html.split('id="bandeja"')[1]
