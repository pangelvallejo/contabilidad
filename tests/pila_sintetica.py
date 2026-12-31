"""PDF sintético con la estructura del reporte de la PILA de un operador de información (celda por celda, como lo
extrae pypdf). Cifras, nombres y documentos ficticios."""
from fpdf import FPDF


def _m(v):
    return f"{int(v):,}".replace(",", ".")


def pdf_pila(numero="11112222", periodo_salud="2026-04", periodo_pension="2026-03", fecha_pago="21/04/2026",
             exonerado=True, mora=False, cotizantes=None, total_cuadra=True, tipo="E", aportante=("NI", "900000000-1"),
             por_pagina=None, parafiscales=False, cambiar=None):
    """cotizantes: lista de (documento, nombre, ibc, afp[, extras]). `extras` (dict) por registro: dias, tipo_doc, eps,
    fsp, voluntario, tasa_salud, tasa_pension, exonerado ('S'/'N'), marcas (lista de textos entre exonerado y AFP) y
    pension/salud (valores directos). `por_pagina`: cotizantes por página del detalle, con numeración corrida.
    `cambiar`: función que recibe los textos de cada página y los devuelve cambiados. Devuelve (bytes del PDF, total)."""
    cotizantes = cotizantes or [("10000001", "EMPLEADO UNO FICTICIO", 1_500_000, "230201"),
                                ("10000002", "EMPLEADA DOS FICTICIA", 1_500_000, "230301")]
    redondear = lambda v: -(-int(v) // 100) * 100  # noqa: E731 — los aportes se redondean al múltiplo de 100 superior
    afps = {"230201": ("Fondo de Pensiones Uno", "800000001-1"), "230301": ("Fondo de Pensiones Dos", "800000002-2")}
    epss = {"EPS001": ("EPS Ficticia", "800000003-3"), "EPS002": ("EPS Segunda Ficticia", "800000006-6")}
    salud_t = 0.04 if exonerado else 0.125
    filas, por_afp, por_eps, fsp, vol = [], {}, {}, {}, {}
    for doc, nombre, ibc, afp, *extra in cotizantes:
        x = extra[0] if extra else {}
        signo = -1 if "A" in x.get("marcas", ()) else 1
        f = {"pension": x.get("pension", redondear(round(ibc * x.get("tasa_pension", 0.16), 2))),
             "salud": x.get("salud", redondear(round(ibc * x.get("tasa_salud", salud_t), 2))),
             "arl": redondear(ibc * 0.00522), "ccf": redondear(ibc * 0.04),
             "sena": x.get("sena", redondear(ibc * 0.02) if parafiscales else 0),
             "icbf": x.get("icbf", redondear(ibc * 0.03) if parafiscales else 0)}
        filas.append((doc, nombre, ibc, afp, f, x, signo))
        eps = x.get("eps", "EPS001")
        por_afp[afp] = por_afp.get(afp, 0) + signo * f["pension"]
        por_eps[eps] = por_eps.get(eps, 0) + signo * f["salud"]
        fsp[afp] = fsp.get(afp, 0) + signo * x.get("fsp", 0)
        vol[afp] = vol.get(afp, 0) + signo * x.get("voluntario", 0)
    tot = {k: sum(f[-1] * f[4][k] for f in filas) for k in ("arl", "ccf", "sena", "icbf")}
    m = 100 if mora else 0
    t = ["PLANILLA INTEGRADA DE AUTOLIQUIDACION DE APORTES", "TOTALES PARAFISCALES", "Valor Aporte", "Total a Pagar",
         "SENA", _m(tot["sena"]), "0", "0", _m(tot["sena"]), "2", "ICBF", _m(tot["icbf"]), "0", "0", _m(tot["icbf"]),
         "2", "ESAP", "MEN", "TOTALES POR SUBSISTEMA",
         "TOTALES SALUD", "Código EPS", "Nombre", "NIT", "Cotización Obligatoria"]
    total = tot["sena"] + tot["icbf"]
    for eps, v in por_eps.items():
        t += [eps, *epss[eps], _m(v), "0", "0", "0", "1" if mora else "0", _m(m), "0", _m(v + m), str(len(filas))]
        total += v + m
    t += ["TOTALES PENSIÓN", "Código AFP", "Nombre", "NIT"]
    for afp, v in por_afp.items():
        nombre, nit = afps[afp]
        a_pagar = v + m + fsp[afp] + vol[afp]
        t += [afp, nombre, nit, _m(v), _m(vol[afp]), "0", _m(fsp[afp]), "0", "1" if mora else "0", _m(m), "0",
              _m(a_pagar), "1"]
        total += a_pagar
    t += ["TOTALES RIESGOS LABORALES", "Código ARL", "Nombre", "NIT",
          "14-99", "ARL Ficticia", "800000004-4", _m(tot["arl"]), _m(tot["arl"]), "1" if mora else "0", _m(m),
          _m(tot["arl"] + m), str(tot["arl"] // 100), _m(tot["arl"] + m), str(len(filas)),
          "TOTALES POR SUBSISTEMAS", "TOTALES CAJAS", "Código CCF", "Nombre", "NIT",
          "CCF99", "Caja Ficticia", "800000005-5", _m(tot["ccf"]), "1" if mora else "0", _m(m), _m(tot["ccf"] + m),
          str(len(filas))]
    total += tot["arl"] + m + tot["ccf"] + m
    nomina = sum(c[2] for c in cotizantes)
    cabecera = ["DATOS DEL APORTANTE", "EXONERADO PAGO", "PARAFISCALES Y", "SALUD", *aportante,
                "EMPRESA FICTICIA SAS", "BOGOTÁ, D.C.", "SI" if exonerado else "NO", "CÓDIGO", "TOTAL A PAGAR",
                "PERIODO SALUD", "PERIODO PENSIÓN", periodo_salud, periodo_pension, numero]
    cabecera += [fecha_pago] if fecha_pago else []
    cabecera += [tipo, f"${_m(total if total_cuadra else total + 5000)}", "CANTIDAD", "EMPLEADOS", str(len(filas)),
                 "TOTAL NÓMINA", f"${nomina:,}"]
    rotulos = ["DETALLE POR COTIZANTE", "Aporte", "ESAP", "Aporte", "MEN"]
    detalles, por_pagina = [], por_pagina or len(filas)
    for i, (doc, nombre, ibc, afp, f, x, _) in enumerate(filas):
        if i % por_pagina == 0:
            detalles.append(list(rotulos))
        dias = str(x.get("dias", 30))
        detalles[-1] += [str(i + 1), x.get("tipo_doc", "CC"), doc, nombre, "1", "0", x.get("exonerado", "S"),
                         *x.get("marcas", ()), afp, _m(ibc), dias, _m(f["pension"]), _m(x.get("voluntario", 0)), "0",
                         _m(x.get("fsp", 0)), "0", x.get("eps", "EPS001"), _m(ibc), dias, _m(f["salud"]), "14-99", _m(ibc),
                         dias, "1", _m(f["arl"]), "CCF99", _m(ibc), dias, _m(f["ccf"]), _m(ibc) if parafiscales else "0",
                         _m(f["sena"]), _m(f["icbf"]), "0", "0"]
    pie = ["Este documento está clasificado como PRIVADO"]
    resumen = t + pie + cabecera
    pdf = FPDF()
    pdf.set_auto_page_break(False)
    pdf.set_font("helvetica", size=5)
    for pagina in (resumen, *(d + pie + cabecera for d in detalles)):
        pdf.add_page()
        for x in cambiar(pagina) if cambiar else pagina:
            pdf.cell(0, 2.2, x, new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output()), total
