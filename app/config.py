"""Rutas y parámetros fijos de la aplicación."""
import os
from pathlib import Path

# Carpeta de datos fuera del código, para que actualizar el programa no toque la información.
DATOS_DIR = Path(os.environ.get("CONTA_DATOS", Path.home() / "ContabilidadAngelLecompte"))
DB_PATH = DATOS_DIR / "contabilidad.db"
ADJUNTOS_DIR = DATOS_DIR / "adjuntos"

PUERTO = int(os.environ.get("CONTA_PUERTO", "5050"))

# --- Parámetros tributarios (fijos por decisión del usuario; se actualizan con una nueva versión) ---
# Los que cambian cada año se leen con app/parametros.py, que dice si el valor es del año o provisional.

# UVT: resoluciones DIAN 000187 de 2023, 000193 de 2024, 000238 de 2025 y 000045 de 2026.
UVT = {2024: 47065, 2025: 49799, 2026: 52374, 2027: 55673}
# Salario mínimo y auxilio de transporte por año (2026: decretos 1469 y 1470 de 2025; 2027: decretos 1985 y 1986 de
# 2026). El auxilio se paga a quien devenga hasta dos salarios mínimos (Ley 15 de 1959). Se pueden cambiar en la pantalla
# de nómina.
SMMLV = {2024: 1300000, 2025: 1423500, 2026: 1750905, 2027: 1927746}
AUXILIO_TRANSPORTE = {2024: 162000, 2025: 200000, 2026: 249095, 2027: 294254}
# Valores anunciados que aún no tienen norma publicada: {año: {"uvt": (valor, fuente)}}. Solo se muestran en la pantalla
# «Preparar <año>»; ningún cálculo los lee.
PROPUESTOS = {}

# Retención por salarios: pago mensual gravable, en UVT, desde el que hay retención (art. 383 E.T., modificado por el art. 53
# de la Ley 2646 de 2026).
RETENCION_SALARIOS_DESDE = {2024: 95, 2027: 65}

# Tarifa de reteIVA que practican los clientes agentes de retención (15% del IVA).
TARIFA_RETEIVA = 0.15
TARIFA_IVA = 0.19

# SIMPLE — art. 908 E.T. numeral 3 (servicios profesionales y de consultoría) y límite de ingresos del art. 905 E.T.
# Las tablas y el límite van por año de inicio de vigencia: rige la entrada del mayor año que no pase del consultado.
# - Hasta 2026: Ley 2155 de 2021, vigente de nuevo por la Sentencia C-540 de 2023 (que declaró inexequibles las tarifas y
#   el tope de 12.000 UVT de la Ley 2277 de 2022 para este grupo). Límite: 100.000 UVT.
# - Desde 2027: arts. 72 y 75 de la Ley 2646 de 2026. Los tramos anteriores no cambian; se agrega el del 16 % y el
#   límite pasa a 130.000 UVT.
SIMPLE_TABLA_ANUAL = {  # (hasta UVT, tarifa consolidada)
    2024: [(6000, 0.059), (15000, 0.073), (30000, 0.12), (100000, 0.145)],
    2027: [(6000, 0.059), (15000, 0.073), (30000, 0.12), (100000, 0.145), (130000, 0.16)],
}
SIMPLE_TABLA_BIMESTRAL = {  # (hasta UVT de ingresos del bimestre, tarifa)
    2024: [(1000, 0.059), (2500, 0.073), (5000, 0.12), (16666, 0.145)],
    2027: [(1000, 0.059), (2500, 0.073), (5000, 0.12), (16666, 0.145), (21666, 0.16)],
}
SIMPLE_LIMITE = {2024: 100000, 2027: 130000}
SIMPLE_NORMA = {
    2024: "Art. 908 E.T., numeral 3, Ley 2155 de 2021 (vigente por la Sentencia C-540 de 2023)",
    2027: "Art. 908 E.T., numeral 3, modificado por el art. 75 de la Ley 2646 de 2026",
}
# Nombres anteriores, para quien los importe
SIMPLE_TARIFA_ANUAL, SIMPLE_TARIFA_BIMESTRAL = SIMPLE_TABLA_ANUAL[2024], SIMPLE_TABLA_BIMESTRAL[2024]
SIMPLE_LIMITE_UVT = SIMPLE_LIMITE[2024]
# Descuento art. 912 E.T., inciso 1: 0,5% de los ingresos recibidos por tarjetas y otros medios electrónicos. Sigue en
# 2027: la Ley 2646 de 2026 (art. 166, num. 8) solo derogó el inciso 2, la opción de descontar el GMF.
SIMPLE_DESCUENTO_MEDIOS_ELECTRONICOS = 0.005

BIMESTRES = {
    1: ("Enero", "Febrero"),
    2: ("Marzo", "Abril"),
    3: ("Mayo", "Junio"),
    4: ("Julio", "Agosto"),
    5: ("Septiembre", "Octubre"),
    6: ("Noviembre", "Diciembre"),
}
