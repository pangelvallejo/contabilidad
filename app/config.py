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

# UVT: resoluciones DIAN 000187 de 2023, 000193 de 2024 y 000238 de 2025.
UVT = {2024: 47065, 2025: 49799, 2026: 52374}
# Salario mínimo y auxilio de transporte por año (2026: decretos 1469 y 1470 de 2025). El auxilio se paga a quien
# devenga hasta dos salarios mínimos (Ley 15 de 1959). Se pueden cambiar en la pantalla de nómina.
SMMLV = {2024: 1300000, 2025: 1423500, 2026: 1750905}
AUXILIO_TRANSPORTE = {2024: 162000, 2025: 200000, 2026: 249095}
# Valores anunciados que aún no tienen norma publicada: (valor, fuente). Solo se muestran en la pantalla «Preparar
# <año>»; ningún cálculo los lee.
PROPUESTOS = {2027: {
    "uvt": (55673, "Proyecto de resolución de la DIAN del 25 de noviembre de 2026"),
    "smmlv": (1927746, "Acuerdo de concertación; falta el decreto"),
    "auxilio_transporte": (294254, "Acuerdo de concertación; falta el decreto"),
}}

# Tarifa de reteIVA que practican los clientes agentes de retención (15% del IVA).
TARIFA_RETEIVA = 0.15
TARIFA_IVA = 0.19

# SIMPLE — art. 908 E.T. numeral 3 (servicios profesionales y de consultoría), según la Ley 2155 de 2021, vigente
# de nuevo por la Sentencia C-540 de 2023 (que declaró inexequibles las tarifas y el tope de 12.000 UVT de la Ley
# 2277 de 2022 para este grupo). Límite general para permanecer en el SIMPLE: 100.000 UVT (art. 905 E.T.).
# Las tablas y el límite van por año de inicio de vigencia: rige la entrada del mayor año que no pase del consultado.
SIMPLE_TABLA_ANUAL = {2024: [  # (hasta UVT, tarifa consolidada)
    (6000, 0.059),
    (15000, 0.073),
    (30000, 0.12),
    (100000, 0.145),
]}
SIMPLE_TABLA_BIMESTRAL = {2024: [  # (hasta UVT de ingresos del bimestre, tarifa)
    (1000, 0.059),
    (2500, 0.073),
    (5000, 0.12),
    (16666, 0.145),
]}
SIMPLE_LIMITE = {2024: 100000}
# Nombres anteriores, para quien los importe
SIMPLE_TARIFA_ANUAL, SIMPLE_TARIFA_BIMESTRAL = SIMPLE_TABLA_ANUAL[2024], SIMPLE_TABLA_BIMESTRAL[2024]
SIMPLE_LIMITE_UVT = SIMPLE_LIMITE[2024]
# Reforma aprobada por el Congreso el 21 de diciembre de 2026, sin sanción conocida al 23. INACTIVA: ningún cálculo la
# usa mientras «activa» y «verificada» no sean verdaderas, y eso solo lo cambia una versión nueva del programa después
# de cotejar estas tablas (numeral de servicios profesionales) con la ley publicada.
REFORMA_2026 = {
    "activa": False, "verificada": False, "desde": 2027, "limite": 130000,
    "anual": [(6000, 0.059), (15000, 0.073), (30000, 0.12), (100000, 0.145), (130000, 0.16)],
    "bimestral": [(1000, 0.059), (2500, 0.073), (5000, 0.12), (16666, 0.145), (21666, 0.16)],
    "fuente": "Texto conciliado aprobado por el Congreso, sin sanción",
}
# Descuento art. 912 E.T.: 0,5% de los ingresos recibidos por tarjetas y otros medios electrónicos.
SIMPLE_DESCUENTO_MEDIOS_ELECTRONICOS = 0.005

BIMESTRES = {
    1: ("Enero", "Febrero"),
    2: ("Marzo", "Abril"),
    3: ("Mayo", "Junio"),
    4: ("Julio", "Agosto"),
    5: ("Septiembre", "Octubre"),
    6: ("Noviembre", "Diciembre"),
}
