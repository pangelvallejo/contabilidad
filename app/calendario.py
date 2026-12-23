"""Calendario calculado con el NIT: impuestos, PILA, fechas laborales y societarias.

Las fechas de la DIAN van por días hábiles según el último dígito del NIT (sin DV) y nacen 'calculada': el usuario las
confirma cuando la DIAN publica su calendario. La primera parte es solo aritmética de fechas; la segunda guarda los
vencimientos en la base."""
import re
from dataclasses import dataclass
from datetime import date, timedelta

RECIBO = "Recibo 2593: anticipo SIMPLE + IVA"
F300 = "Declaración anual consolidada de IVA (F300)"
F260 = "Declaración anual SIMPLE (F260)"
EXOGENA = "Información exógena"
INTERESES, CESANTIAS, PRIMA = "Intereses sobre las cesantías", "Consignación de cesantías al fondo", "Prima de servicios"
MATRICULA, ASAMBLEA = "Renovación de la matrícula mercantil", "Asamblea ordinaria de accionistas"
LABORALES, SOCIETARIAS = (INTERESES, CESANTIAS, PRIMA), (MATRICULA, ASAMBLEA)
MESES_BIMESTRE = ("ene-feb", "mar-abr", "may-jun", "jul-ago", "sep-oct", "nov-dic")
# PILA: día hábil del mes según los dos últimos dígitos del NIT, (hasta, día) (Decreto 1990 de 2016)
DIAS_PILA = ((7, 2), (14, 3), (21, 4), (28, 5), (35, 6), (42, 7), (49, 8), (56, 9), (63, 10), (69, 11), (75, 12),
             (81, 13), (87, 14), (93, 15), (99, 16))
MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre",
         "diciembre")


def dia_y_mes(f):
    return f"{f.day} de {MESES[f.month - 1]}"


# ------------------------------------------------------------------ días hábiles

def pascua(anio):
    """Domingo de Pascua (calendario gregoriano, algoritmo de Butcher)."""
    a, b, c = anio % 19, anio // 100, anio % 100
    h = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    x = (32 + 2 * (b % 4) + 2 * (c // 4) - h - c % 4) % 7
    m = (a + 11 * h + 22 * x) // 451
    mes, dia = divmod(h + x - 7 * m + 114, 31)
    return date(anio, mes, dia + 1)


def _al_lunes(f):
    return f + timedelta(days=-f.weekday() % 7)


def festivos(anio, nueve_de_julio=True):
    """Festivos de Colombia. El 9 de julio (Ley 2578 de 2026) está demandado: `nueve_de_julio=False` da las fechas que
    resultarían sin él."""
    fijos = [(1, 1), (5, 1), (7, 20), (8, 7), (12, 8), (12, 25)]
    trasladados = [(1, 6), (3, 19), (6, 29), (8, 15), (10, 12), (11, 1), (11, 11)]
    if anio >= 2026 and nueve_de_julio:
        trasladados.append((7, 9))
    return ({date(anio, m, d) for m, d in fijos} | {_al_lunes(date(anio, m, d)) for m, d in trasladados}
            | {pascua(anio) + timedelta(days=n) for n in (-3, -2, 43, 64, 71)})


def dia_civico(anio):
    """Tercer viernes de abril (Decreto 500 de 2024). La DIAN no lo contó como hábil en 2026. No cuenta para la PILA ni
    para las fechas laborales."""
    primero = date(anio, 4, 1)
    return primero + timedelta(days=(4 - primero.weekday()) % 7 + 14) if anio >= 2024 else None


def dia_habil(anio, mes, n, civico=False, nueve_de_julio=True):
    """El n-ésimo día hábil del mes. `civico`: descontar el día cívico de abril."""
    no_habiles = festivos(anio, nueve_de_julio) | ({dia_civico(anio)} if civico else set())
    f = date(anio, mes, 1)
    while True:
        if f.weekday() < 5 and f not in no_habiles:
            n -= 1
            if n == 0:
                return f
        f += timedelta(days=1)


def habil_anterior(f):
    """La misma fecha si es hábil o, si no, el día hábil anterior."""
    while f.weekday() >= 5 or f in festivos(f.year):
        f -= timedelta(days=1)
    return f


# ------------------------------------------------------------------ vencimientos de un año

@dataclass
class Plazo:
    obligacion: str
    periodo: str
    fecha: date          # la que conviene seguir: si hay duda, la más temprana
    norma: str
    nota: str | None = None


def _digitos(nit):
    return re.sub(r"\D", "", str(nit or "").split("-")[0])


def _ultimo(nit):
    return int(_digitos(nit)[-1]) or 10  # el cero va de último


def recibo_2593(nit, anio, bimestre):
    """Anticipo bimestral: del séptimo al décimo sexto día hábil."""
    mes = (5, 6, 7, 9, 11, 1)[bimestre - 1]
    anio_pago, n = anio + (bimestre == 6), _ultimo(nit) + 6
    fecha, nota = dia_habil(anio_pago, mes, n), None
    sin_festivo = dia_habil(anio_pago, mes, n, nueve_de_julio=False)
    if fecha != sin_festivo:
        nota = (f"Fecha calculada con el festivo del 9 de julio (Ley 2578 de 2026), que está demandado: sin él sería el "
                f"{dia_y_mes(sin_festivo)}.")
    return Plazo(RECIBO, f"Bimestre {bimestre} ({MESES_BIMESTRE[bimestre - 1]}) {anio}", fecha, "Decreto 2229 de 2023", nota)


def _dia_declaracion_anual(nit):
    return 11 + (_ultimo(nit) - 1) // 2  # del undécimo al decimoquinto día hábil, por parejas: 1-2, 3-4…


def f300(nit, anio):
    return Plazo(F300, f"Año gravable {anio - 1}", dia_habil(anio, 2, _dia_declaracion_anual(nit)), "Decreto 2229 de 2023")


def f260(nit, anio, civico=True):
    n = _dia_declaracion_anual(nit)
    calculada, fecha, nota = dia_habil(anio, 4, n, civico=civico), dia_habil(anio, 4, n), None
    if calculada != fecha:
        nota = (f"Fecha calculada. Sería el {dia_y_mes(calculada)} si la DIAN no cuenta como hábil el día cívico del "
                f"{dia_civico(anio).day}, como en 2026: presente a más tardar el {fecha.day} hasta que publique el calendario.")
    return Plazo(F260, f"Año gravable {anio - 1}", fecha, "Decreto 2229 de 2023", nota)


def exogena(nit, anio):
    """Personas jurídicas: por los dos últimos dígitos en grupos de cinco, del noveno día hábil de mayo (01-05) al
    noveno de junio (96-00)."""
    grupo = ((int(_digitos(nit)[-2:]) or 100) - 1) // 5 + 1
    fecha = dia_habil(anio, 5, 8 + grupo) if grupo <= 11 else dia_habil(anio, 6, grupo - 11)
    return Plazo(EXOGENA, f"Año gravable {anio - 1}", fecha, "Resolución DIAN 000227 de 2025",
                 "Confirme con el contador si está obligado y qué formatos presenta.")


def _con_habil_anterior(obligacion, periodo, limite, norma, nota=None):
    fecha = habil_anterior(limite)
    if fecha != limite:
        nota = f"El plazo es el {dia_y_mes(limite)}, que no es hábil: hágalo a más tardar el {fecha.day}." + (f" {nota}" if nota else "")
    return Plazo(obligacion, periodo, fecha, norma, nota)


def vencimientos_del_anio(nit, anio, civico=True):
    """Vencimientos de un año para ese NIT (sin DV): los seis 2593 del año, y lo que se declara, paga o renueva en él."""
    if not _digitos(nit):
        return []
    return ([f300(nit, anio), f260(nit, anio, civico), exogena(nit, anio)]
            + [recibo_2593(nit, anio, b) for b in range(1, 7)]
            + [_con_habil_anterior(INTERESES, f"Año {anio - 1}", date(anio, 1, 31), "Ley 52 de 1975"),
               _con_habil_anterior(CESANTIAS, f"Año {anio - 1}", date(anio, 2, 14), "Ley 50 de 1990, art. 99"),
               _con_habil_anterior(PRIMA, f"Primer semestre {anio}", date(anio, 6, 30), "Código Sustantivo del Trabajo, art. 306"),
               _con_habil_anterior(PRIMA, f"Segundo semestre {anio}", date(anio, 12, 20), "Código Sustantivo del Trabajo, art. 306"),
               _con_habil_anterior(MATRICULA, f"Año {anio}", date(anio, 3, 31), "Código de Comercio"),
               _con_habil_anterior(ASAMBLEA, f"Ejercicio {anio - 1}", date(anio, 3, 31), "Código de Comercio",
                                   "Confirme el plazo en los estatutos.")])


def fecha_pila(nit, anio, mes):
    """Último día para pagar la PILA en ese mes (la que liquida el mes trabajado anterior)."""
    dos = int(_digitos(nit)[-2:])
    return dia_habil(anio, mes, next(dia for hasta, dia in DIAS_PILA if dos <= hasta))


# ------------------------------------------------------------------ en la base de datos

PRIMER_ANIO = 2027  # el calendario de 2026 lo siembra seed.py


def grupo(v):
    return "laboral" if v.obligacion in LABORALES else "societaria" if v.obligacion in SOCIETARIAS else "impuestos"


def recibo_de(v):
    """(año, bimestre) del recibo 2593 al que corresponde una fecha del calendario, o None. También las que el usuario
    agregó con otras palabras («Recibo 2593», «Bimestre 1 de 2027»)."""
    if "2593" not in (v.obligacion or ""):
        return None
    texto = f"{v.periodo or ''} {v.obligacion.replace('2593', '')}".lower()
    numero, anio = re.search(r"bim\w*\.? *([1-6])\b|\b([1-6])\S{0,3} *bim", texto), re.search(r"\b20\d\d\b", texto)
    bimestre = int(numero[1] or numero[2]) if numero else \
        next((i for i, m in enumerate(MESES_BIMESTRE, 1) if m in texto.replace(" ", "").replace("–", "-")), None)
    if bimestre is None:
        return None
    return int(anio[0]) if anio else v.fecha.year - (bimestre == 6 and v.fecha.month < 7), bimestre


def fechas_2593(session):
    """{(año, bimestre): [fechas del calendario]} de los recibos 2593; la que calculó el programa va de primera."""
    from .models import Vencimiento
    res = {}
    for v in sorted(session.query(Vencimiento).filter(Vencimiento.obligacion.like("%2593%")),
                    key=lambda v: (v.obligacion != RECIBO, v.id)):
        if clave := recibo_de(v):
            res.setdefault(clave, []).append(v)
    return res


def cumplir_2593(session, anio, bimestre, cumplido=True):
    for v in fechas_2593(session).get((anio, bimestre), ()):
        v.cumplido = cumplido


def es_pago_de_impuesto(v):
    """Para el flujo de caja: la nómina se proyecta aparte, y la exógena y lo societario no son impuestos por pagar."""
    return grupo(v) == "impuestos" and v.obligacion != EXOGENA


def empleados_en(session, hasta, desde=None):
    """Empleados que trabajaban entre esas fechas (o en `hasta`). Sin fecha de ingreso en la ficha se supone que sí; de un
    retirado sin fecha de retiro, que no."""
    from .models import Empleado
    return [e for e in session.query(Empleado) if (e.fecha_ingreso is None or e.fecha_ingreso <= hasta)
            and (e.fecha_retiro >= (desde or hasta) if e.fecha_retiro else e.activo)]


def hay_empleados(session, hasta, desde=None):
    return bool(empleados_en(session, hasta, desde))


def aplicables(session, vencimientos):
    """Sin las fechas laborales que no corresponden: solo cuentan si había empleados en el periodo que se paga."""
    def aplica(v):
        if grupo(v) != "laboral":
            return True
        return hay_empleados(session, v.fecha if v.obligacion == PRIMA else date(v.fecha.year - 1, 12, 31))
    return [v for v in vencimientos if aplica(v)]


def _parametros(session):
    from . import contab
    return contab.config(session, "empresa_nit", ""), contab.config(session, "dia_civico_dian", "si") == "si"


def generar(session, hoy=None):
    """Agrega los vencimientos de cada año desde diciembre del anterior. Cada año se genera una sola vez: lo que el
    usuario borre no vuelve. Devuelve cuántos agregó."""
    from . import contab, seed
    from .models import Asiento, PagoImpuesto, Vencimiento
    hoy, (nit, civico) = hoy or date.today(), _parametros(session)
    if not _digitos(nit):
        return 0
    nuevos = 0
    sembrados = {(o, p) for o, p, _ in seed.VENCIMIENTOS}  # los trajo la instalación: si no están, se borraron
    for anio in range(PRIMER_ANIO, hoy.year + 1 + (hoy.month == 12)):
        if contab.config(session, f"calendario_generado_{anio}") == "si":
            continue
        existentes = sembrados | {(v.obligacion, v.periodo) for v in session.query(Vencimiento)}
        recibos = fechas_2593(session)  # el usuario pudo agregarlos a mano: no se repiten
        base_nueva = session.query(Asiento.id).first() is None
        pagados = {p.bimestre for p in session.query(PagoImpuesto).filter_by(formulario="2593", anio=anio)}
        for p in vencimientos_del_anio(nit, anio, civico):
            if (p.obligacion, p.periodo) in existentes or \
                    p.obligacion == RECIBO and (anio, int(p.periodo.split()[1])) in recibos:
                continue
            v = Vencimiento(obligacion=p.obligacion, periodo=p.periodo, fecha=p.fecha, notas=p.nota, norma=p.norma,
                            estado="calculada", cumplido=p.obligacion == RECIBO and int(p.periodo.split()[1]) in pagados)
            # Lo que ya pasó no se avisa como vencido, salvo un impuesto de una contabilidad en uso: ese sí se revisa
            if p.fecha < hoy and not v.cumplido and (base_nueva or grupo(v) != "impuestos"):
                v.cumplido, v.notas = True, "Ya había pasado al calcular el calendario; marcado como cumplido. Verifique."
            session.add(v)
            nuevos += 1
        contab.set_config(session, f"calendario_generado_{anio}", "si")
        session.flush()
    return nuevos


def marcar_calculadas(session):
    """Una sola vez: las fechas de 2027 que sembró el programa pasan a 'calculada' si siguen iguales a la regla. No
    cambia ninguna fecha."""
    from .models import Vencimiento
    nit, civico = _parametros(session)
    plazos = {(p.obligacion, p.periodo): p for anio in (2026, 2027) for p in vencimientos_del_anio(nit, anio, civico)}
    for v in session.query(Vencimiento).filter(Vencimiento.cumplido.is_(False), Vencimiento.fecha >= date(2027, 1, 1)):
        p = plazos.get((v.obligacion, v.periodo))
        if p and v.fecha == p.fecha:
            v.estado, v.norma = "calculada", p.norma
            if (v.notas or "").startswith("Fecha calculada"):
                v.notas = p.nota


def recalcular(session):
    """Cambió el NIT o el criterio del día cívico: vuelve a calcular lo que sigue 'calculada' y sin cumplir. Lo que el
    usuario confirmó o editó no se toca. Devuelve cuántas fechas cambiaron."""
    from .models import Vencimiento
    (nit, civico), plazos, cambios = _parametros(session), {}, 0
    if not _digitos(nit):
        return 0
    for v in session.query(Vencimiento).filter_by(estado="calculada", cumplido=False):
        for anio in (v.fecha.year, v.fecha.year - 1):  # el sexto bimestre vence en enero del año siguiente
            if anio not in plazos:
                plazos[anio] = {(p.obligacion, p.periodo): p for p in vencimientos_del_anio(nit, anio, civico)}
            p = plazos[anio].get((v.obligacion, v.periodo))
            if p:
                cambios += v.fecha != p.fecha
                v.fecha, v.notas = p.fecha, p.nota
                break
    return cambios


def fijar_estado(v, estado):
    """Confirmada o cambiada por el usuario: la nota de «fecha calculada» deja de ser cierta."""
    v.estado = estado
    if (v.notas or "").startswith("Fecha calculada"):
        v.notas = None


def pila_por_pagar(session, hoy):
    """(fecha límite, mes trabajado) si la PILA de este mes no se ha registrado y faltan diez días o menos; o None."""
    from .models import PlanillaPila
    nit, _ = _parametros(session)
    mes_anterior = hoy.replace(day=1) - timedelta(days=1)
    if not _digitos(nit) or not hay_empleados(session, mes_anterior, mes_anterior.replace(day=1)):
        return None
    limite = fecha_pila(nit, hoy.year, hoy.month)
    if hoy < limite - timedelta(days=10) or \
            session.query(PlanillaPila.id).filter_by(periodo_pension=f"{mes_anterior:%Y-%m}").first():
        return None
    return limite, f"{MESES[mes_anterior.month - 1]} de {mes_anterior.year}"
