"""Pantallas de configuración e historial: índice de secciones, historial agrupado por día y en lenguaje del libro."""
from datetime import datetime

from app.formato import legible
from app.models import Bitacora, Tercero


def test_legible_fechas_pesos_si_no_y_campos():
    assert legible("FE-0037 2026-12-20 1428000", "Gasto") == "FE-0037 20/12/2026 $ 1.428.000"
    assert legible("2026-12-09 -214200 PAGO PSE", "Movimiento bancario") == "09/12/2026 \u2212$ 214.200 PAGO PSE"
    assert legible("2026-03-05 4760000.00", "Recaudo") == "05/03/2026 $ 4.760.000"
    # Solo la cifra en la posición del valor es dinero: el número del gasto, la referencia bancaria y los
    # códigos PUC sueltos se dejan como están
    assert legible("10234 2026-12-20 1428000", "Gasto") == "10234 20/12/2026 $ 1.428.000"
    assert legible("2026-12-09 300000 TRANSFERENCIA REF 4455667788", "Movimiento bancario") == \
        "09/12/2026 $ 300.000 TRANSFERENCIA REF 4455667788"
    assert legible("FV 12345", "Factura de venta") == "FV 12345"
    assert legible("2026-12-20 Ajuste 51359501") == "20/12/2026 Ajuste 51359501"
    # Los NIT entre paréntesis, los números de documento y los años no son pesos
    assert legible("Andinas S.A.S. (900123456)") == "Andinas S.A.S. (900123456)"
    assert legible("FE-12345 2593 2026") == "FE-12345 2593 2026"
    assert legible("cert_recibido: False \u2192 True") == "Certificado recibido: No \u2192 Sí"
    assert legible("valor: 1.000.000 \u2192 \u22122.500,50; nit: 900123 \u2192 900124") == \
        "Valor: $ 1.000.000 \u2192 \u2212$ 2.500,50; NIT: 900123 \u2192 900124"
    # En la configuración el valor no es dinero y la clave se traduce
    assert legible("periodo_bloqueado_hasta", "Configuración") == "Contabilidad bloqueada hasta"
    assert legible("valor: 901913577 \u2192 2026-04-30", "Configuración") == "901913577 \u2192 30/04/2026"
    assert legible("nombre", "Tercero") == "nombre"
    assert legible(None) == "" and legible("") == ""


def test_historial_agrupa_por_dia_y_enlaza_el_registro(cliente_web, s):
    t = Tercero(nit="900123456", nombre="Andinas S.A.S.", es_cliente=True)
    s.add(t)
    s.flush()
    s.add_all([Bitacora(fecha=datetime(2026, 3, 5, 9, 15), accion="editar", entidad="Tercero", entidad_id=t.id,
                        descripcion="Andinas S.A.S. (900123456)", detalle="es_proveedor: False \u2192 True"),
               Bitacora(fecha=datetime(2026, 3, 4, 17, 40), accion="borrar", entidad="Gasto", entidad_id=99,
                        descripcion="FE-9 2026-03-01 1190000")])
    s.commit()
    html = cliente_web.get("/historial").get_data(as_text=True)
    assert '<tr class="grupo"><td colspan="5">5 de marzo de 2026</td></tr>' in html
    assert '<tr class="grupo"><td colspan="5">4 de marzo de 2026</td></tr>' in html
    assert f'<a href="/terceros/{t.id}">Andinas S.A.S. (900123456)</a>' in html
    assert "Es proveedor: No \u2192 Sí" in html and "Modificó" in html
    # Un registro borrado ya no existe: no se enlaza
    assert 'href="/gastos/99"' not in html and "FE-9 01/03/2026 $ 1.190.000" in html


def test_paginacion_conserva_los_filtros(cliente_web, s):
    s.add_all([Bitacora(fecha=datetime(2026, 1, 1, 8, 0), accion="crear", entidad="Gasto", entidad_id=i,
                        descripcion=f"G-{i}") for i in range(130)])
    s.commit()
    html = cliente_web.get("/historial?entidad=Gasto").get_data(as_text=True)
    assert 'class="paginacion"' in html and "Página 1 de 2" in html
    assert 'href="?entidad=Gasto&amp;pagina=2"' in html


def test_configuracion_indice_y_respaldo_vuelve_a_su_seccion(cliente_web):
    html = cliente_web.get("/configuracion/").get_data(as_text=True)
    assert 'class="indice-local"' in html
    for ancla in ("empresa", "simple", "banco", "categoria", "correo", "carpeta", "respaldo", "restaurar", "sistema",
                  "red"):
        assert f'href="#{ancla}"' in html and f'id="{ancla}"' in html
    r = cliente_web.post("/configuracion/", data={"accion": "empresa", "seccion": "respaldo",
                                                   "respaldos_a_conservar": "12"})
    assert r.status_code == 302 and r.headers["Location"].endswith("#respaldo")
    assert "Se conservan los últimos 12" in cliente_web.get("/configuracion/").get_data(as_text=True)
