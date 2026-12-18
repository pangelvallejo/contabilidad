"""PDF sintético con la estructura del reporte de la PILA de un operador de información (celda por celda, como lo
extrae pypdf). Cifras, nombres y documentos ficticios."""
from fpdf import FPDF


def _m(v):
    return f"{int(v):,}".replace(",", ".")


def pdf_pila(numero="11112222", periodo_salud="2026-04", periodo_pension="2026-03", fecha_pago="21/04/2026",
             exonerado=True, mora=False, cotizantes=None, total_cuadra=True):
    """cotizantes: lista de (documento, nombre, ibc, afp). Devuelve bytes del PDF."""
    cotizantes = cotizantes or [("10000001", "EMPLEADO UNO FICTICIO", 1_500_000, "230201"),
                                ("10000002", "EMPLEADA DOS FICTICIA", 1_500_000, "230301")]
    redondear = lambda v: -(-int(v) // 100) * 100  # noqa: E731 — los aportes se redondean al múltiplo de 100 superior
    afps = {"230201": ("Fondo de Pensiones Uno", "800000001-1"), "230301": ("Fondo de Pensiones Dos", "800000002-2")}
    salud_t = 0.04 if exonerado else 0.125
    filas, por_afp = [], {}
    for doc, nombre, ibc, afp in cotizantes:
        f = {"pension": redondear(ibc * 0.16), "salud": redondear(ibc * salud_t), "arl": redondear(ibc * 0.00522),
             "ccf": redondear(ibc * 0.04)}
        filas.append((doc, nombre, ibc, afp, f))
        por_afp[afp] = por_afp.get(afp, 0) + f["pension"]
    tot = {k: sum(f[k] for *_, f in filas) for k in ("salud", "arl", "ccf")}
    m = 100 if mora else 0
    t = ["PLANILLA INTEGRADA DE AUTOLIQUIDACION DE APORTES", "TOTALES PARAFISCALES", "Valor Aporte", "Total a Pagar",
         "SENA", "0", "0", "0", "0", "0", "ICBF", "0", "0", "0", "0", "0", "ESAP", "MEN", "TOTALES POR SUBSISTEMA",
         "TOTALES SALUD", "Código EPS", "Nombre", "NIT", "Cotización Obligatoria",
         "EPS001", "EPS Ficticia", "800000003-3", _m(tot["salud"]), "0", "0", "0", "1" if mora else "0", _m(m), "0",
         _m(tot["salud"] + m), str(len(filas)),
         "TOTALES PENSIÓN", "Código AFP", "Nombre", "NIT"]
    total = tot["salud"] + m
    for afp, v in por_afp.items():
        nombre, nit = afps[afp]
        t += [afp, nombre, nit, _m(v), "0", "0", "0", "0", "1" if mora else "0", _m(m), "0", _m(v + m), "1"]
        total += v + m
    t += ["TOTALES RIESGOS LABORALES", "Código ARL", "Nombre", "NIT",
          "14-99", "ARL Ficticia", "800000004-4", _m(tot["arl"]), _m(tot["arl"]), "1" if mora else "0", _m(m),
          _m(tot["arl"] + m), str(tot["arl"] // 100), _m(tot["arl"] + m), str(len(filas)),
          "TOTALES POR SUBSISTEMAS", "TOTALES CAJAS", "Código CCF", "Nombre", "NIT",
          "CCF99", "Caja Ficticia", "800000005-5", _m(tot["ccf"]), "1" if mora else "0", _m(m), _m(tot["ccf"] + m),
          str(len(filas))]
    total += tot["arl"] + m + tot["ccf"] + m
    nomina = sum(c[2] for c in cotizantes)
    cabecera = ["DATOS DEL APORTANTE", "EXONERADO PAGO", "PARAFISCALES Y", "SALUD", "NI", "900000000-1",
                "EMPRESA FICTICIA SAS", "BOGOTÁ, D.C.", "SI" if exonerado else "NO", "CÓDIGO", "TOTAL A PAGAR",
                "PERIODO SALUD", "PERIODO PENSIÓN", periodo_salud, periodo_pension, numero]
    cabecera += [fecha_pago] if fecha_pago else []
    cabecera += ["E", f"${_m(total if total_cuadra else total + 5000)}", "CANTIDAD", "EMPLEADOS", str(len(filas)),
                 "TOTAL NÓMINA", f"${nomina:,}"]
    detalle = ["DETALLE POR COTIZANTE", "Aporte", "ESAP", "Aporte", "MEN"]
    for i, (doc, nombre, ibc, afp, f) in enumerate(filas, 1):
        detalle += [str(i), "CC", doc, nombre, "1", "0", "S", afp, _m(ibc), "30", _m(f["pension"]), "0", "0", "0", "0",
                    "EPS001", _m(ibc), "30", _m(f["salud"]), "14-99", _m(ibc), "30", "1", _m(f["arl"]),
                    "CCF99", _m(ibc), "30", _m(f["ccf"]), "0", "0", "0", "0", "0"]
    detalle += ["Este documento está clasificado como PRIVADO"]
    pdf = FPDF()
    pdf.set_auto_page_break(False)
    pdf.set_font("helvetica", size=5)
    for pagina in (t + ["Este documento está clasificado como PRIVADO"] + cabecera, detalle + cabecera):
        pdf.add_page()
        for x in pagina:
            pdf.cell(0, 2.2, x, new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output()), total
