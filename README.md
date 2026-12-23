# Contabilidad Angel Lecompte S.A.S.

Programa local de contabilidad para una firma de abogados en el **Régimen Simple de Tributación**,
responsable de IVA. Corre en el computador (Windows) y se usa desde el navegador; los datos no salen
del equipo, salvo las copias de seguridad en OneDrive.

## Qué hace

| Módulo | Funciones |
|---|---|
| **Facturas de venta** | Importa el XML (o ZIP con XML y PDF) del sistema gratuito de facturación de la DIAN: CUFE, cliente, base, IVA y total. Crea el cliente automáticamente. Facturas, notas crédito y notas débito. Registro manual si no hay XML. |
| **ReteIVA 15%** | Por factura se marca si el cliente practicó o no la retención (si viene en el XML se toma de ahí). Se puede recordar por cliente. Control de certificados con adjunto y alerta de pendientes. |
| **Recaudos y cartera** | Pagos totales, abonos parciales y un pago aplicado a varias facturas (reparto automático por antigüedad); un anticipo se cruza después con la factura como documento propio, con la fecha del cruce, sin modificar el recaudo ni los periodos ya declarados. Cartera por edades, estado de cuenta en PDF por cliente. Marca de pagos con tarjeta/pasarela para el descuento del art. 912 E.T. |
| **Gastos** | Importa XML/ZIP de proveedores y propone la categoría (aprende de la última usada por el proveedor). Registro manual con foto o PDF del soporte. IVA descontable o no, contado o crédito, pagos a proveedores, reembolsos al socio. |
| **IVA** | Liquidación por bimestre: IVA generado − IVA descontable − reteIVA, con detalle exportable. |
| **SIMPLE** | Recibo 2593 por bimestre (anticipo SIMPLE + IVA) con las tarifas de actividades profesionales y de consultoría, registro de pagos, borrador de la declaración anual (F260) con descuento por medios electrónicos y por aportes a pensión, saldo a favor del año anterior y causación del impuesto (los anticipos pagados van al gasto 540505 durante el año). Borrador de la declaración anual de IVA (F300). |
| **Calendario** | Vencimientos 2026 para NIT terminado en 7 (editable) con alertas 30 días antes. |
| **Exógena** | Formatos 1001, 1005, 1006, 1007, 1008 y 1009 en Excel, con aviso de terceros a los que les faltan datos. |
| **Contabilidad** | Partida doble con PUC: asientos automáticos por cada documento, asientos manuales, libro diario, libro mayor, balance de prueba, estado de resultados y balance general. Exportación a Excel. |
| **Respaldo** | Copia automática diaria (base de datos y soportes) a OneDrive; se conservan las últimas 30. Restauración desde el programa. |
| **Entradas automáticas** | Lectura del buzón de correo (IMAP, p. ej. Gmail con contraseña de aplicación) y carpeta vigilada: los XML/ZIP se importan solos. Revisión en lote de lo importado. |
| **Bancos** | Importación de extractos (CSV o Excel de cualquier banco) y conciliación: cruce automático con recaudos y pagos; 4x1000, comisiones y pagos faltantes se registran con un clic. |
| **Planeación** | Flujo de caja proyectado a 6 meses, proyección del impuesto anual, aviso de gastos mensuales no registrados y de clientes con honorarios fijos sin facturar. |
| **Control** | Bloqueo automático de periodos declarados, historial de todos los cambios, búsqueda global, cierre formal del año, depreciación automática de activos. |
| **Documentos** | Estados financieros, recibo de caja y estado de cuenta en PDF; ventas por cliente y por mes; paquete en Excel con todos los libros para el contador. |
| **Informes** | Centro de informes con todo en un lugar: flujo de efectivo, cambios en el patrimonio, estado de resultados comparativo (año anterior o periodo anterior, análisis vertical y horizontal), balance comparativo, resultados mes a mes, indicadores (márgenes, liquidez, días de cobro, carga tributaria), cuentas por pagar por edades y estado de cuenta de proveedor, gastos por proveedor y por categoría mes a mes, presupuesto vs. real, informe de conciliación bancaria y comparación SIMPLE vs. régimen ordinario. |
| **Gestión del despacho** | Asuntos o casos por cliente con rentabilidad (ingresos menos gastos imputados), gastos reembolsables pendientes de cobrar, cotizaciones o propuestas de honorarios en PDF con seguimiento (enviada, aceptada, facturada). |
| **Correo saliente** | Con el correo configurado el programa envía estados de cuenta y recordatorios de cobro a los clientes, propuestas de honorarios y un resumen mensual del despacho. |
| **Instalación** | Paquete portable con Python incluido, actualizaciones con un clic desde GitHub y acceso opcional desde el celular en la red local con contraseña. |

## Instalación en Windows

**Opción A, sin instalar Python (recomendada):** descargue `Contabilidad-<versión>-windows.zip` desde la
página de *Releases* del repositorio, descomprímalo en una carpeta que no sincronice OneDrive (por ejemplo
`C:\Contabilidad`) y abra **`Contabilidad.bat`** una vez: crea el acceso directo del escritorio y abre el
programa. El paquete trae su propio Python.

**Opción B, con Python instalado:**
1. Instale Python 3.11 o superior desde <https://www.python.org/downloads/>. En el instalador, marque
   **“Add python.exe to PATH”**.
2. Descargue esta carpeta (botón *Code → Download ZIP* en GitHub) y descomprímala, por ejemplo en
   `Documentos\Contabilidad`.
3. Doble clic en **`iniciar.bat`**. La primera vez prepara las librerías (1–2 minutos), crea el acceso directo
   y abre el programa en el navegador en `http://127.0.0.1:5050`.

### Uso diario, como cualquier aplicación

La primera vez que se abre (con `Contabilidad.bat` o `iniciar.bat`) el programa crea el acceso directo
**Contabilidad Angel Lecompte** en el escritorio y en el menú Inicio. Desde entonces:

- Doble clic en el acceso directo abre el programa en el navegador, sin ventana negra. Si ya estaba abierto,
  solo muestra el navegador.
- Cerrar la pestaña del navegador no cierra el programa: sigue en segundo plano (revisa el correo y hace los
  respaldos). Para cerrarlo del todo use el menú **Otros → Cerrar el programa**.
- Si algo falla al arrancar aparece un cuadro de diálogo con la causa; el detalle queda en `programa.log` dentro
  de la carpeta de datos.

Si el acceso directo no se creó (por ejemplo, PowerShell está restringido), clic derecho en
`crear_acceso_directo.ps1` → *Ejecutar con PowerShell*.

### Si Windows bloquea el programa al abrirlo

Si la ventana muestra `DLL load failed ... An Application Control policy has blocked this file`, es el
"Control de aplicaciones inteligente" de Windows 11 (o una política de la empresa) que impide cargar componentes
sin firma de algunas librerías. Desde la versión 1.2.2 el programa lo detecta solo, retira esos componentes y
sigue con su versión en Python puro (la primera vez muestra un aviso). Si usa una versión anterior, actualícela
o borre los archivos `.pyd` de las carpetas `sqlalchemy`, `markupsafe` y `fontTools` dentro de
`.venv\Lib\site-packages` (o `python\Lib\site-packages` en el paquete portable) y vuelva a abrirlo.

Conviene instalar el programa fuera de OneDrive (por ejemplo en `C:\Contabilidad`): OneDrive sincroniza miles
de archivos de las librerías sin necesidad, y los respaldos ya se copian solos a la carpeta que usted elija.

### Dónde quedan los datos

En `C:\Users\<usuario>\ContabilidadAngelLecompte\` (base de datos `contabilidad.db` y carpeta
`adjuntos`). Esa carpeta es independiente del código: puede actualizar el programa sin perder datos.
Los respaldos van a `OneDrive\Respaldos Contabilidad Angel Lecompte\` (configurable). Para restaurar, use
*Configuración → Restaurar respaldo* (verifica el archivo y lo aplica al reiniciar). Si lo hace a mano, cierre
el programa, borre `contabilidad.db-wal` y `contabilidad.db-shm` si existen y descomprima el respaldo en la
carpeta de datos.

### Actualizar

En *Configuración → Versión y actualizaciones*, **Buscar actualizaciones** consulta la última versión
publicada en GitHub y **Actualizar** hace un respaldo, descarga el paquete, lo aplica y reinicia el
programa. También puede reemplazar los archivos a mano. Las tablas y campos nuevos se agregan solos a la
base de datos existente.

Para publicar una versión nueva (desarrollador): suba la etiqueta `vX.Y.Z`; GitHub Actions corre las
pruebas, construye el paquete portable con Windows y lo adjunta al lanzamiento
(`.github/workflows/paquete.yml`, `herramientas/crear_paquete.py`).

## Uso diario

1. **Emitió una factura en la DIAN** → deje el ZIP en la carpeta vigilada o súbalo en *Importar XML de
   facturas*. Revise si el cliente le practicó reteIVA.
2. **Le pagaron** → en la factura, *Marcar como pagada* (pago total) o *Recaudos → Registrar recaudo*
   para abonos y pagos de varias facturas. Con el extracto del banco, *Conciliación bancaria* lo hace
   por usted.
3. **Facturas de proveedores** → llegan solas desde el correo configurado (o la carpeta vigilada).
   Confírmelas en *Revisar importados*.
4. **Gasto sin factura electrónica** (taxi, parqueadero, cuenta de cobro) → *Registrar gasto* y adjunte
   la foto. Para los que se repiten cada mes, márquelos como recurrentes o use *Duplicar*.
5. **Fin de mes** → importe el extracto en *Conciliación bancaria* y registre con un clic 4x1000 y
   comisiones. En *Bancos y saldos* vea cuánto hay en cada cuenta y el detalle de movimientos. Los
   intereses que abona el banco u otros ingresos sin factura se registran en *Ingresos sin factura*
   (o con el botón *Otro ingreso* de la conciliación): entran a los ingresos brutos del SIMPLE, no
   generan IVA y van a la exógena con el tercero que indique. Mire *Flujo de caja y proyección*.
6. **Cuentas en participación** → cuando el socio gestor (quien factura al cliente) le certifica su parte,
   regístrela en *Cuentas en participación*: el ingreso se reconoce sin factura de venta (arts. 507 a 514
   del Código de Comercio y art. 18 del E.T.), no genera IVA (lo factura y declara el gestor) y sí suma a
   los ingresos brutos del SIMPLE. Asiento: débito 138010 (por cobrar al gestor), crédito 415510. Las
   transferencias del gestor se aplican en la certificación o con el botón *Pago cuentas en participación*
   de la conciliación. En la exógena se reportan en el 1007, concepto 4001, a nombre del gestor.
7. **Cada mes, la planilla de seguridad social (PILA) y la nómina** → descargue en PDF la planilla pagada en el
   operador y adjúntela en *Gastos → Seguridad social (PILA)* (se pueden subir varias a la vez). El programa lee los
   aportes por administradora (EPS, fondo de pensiones, ARL, caja de compensación, SENA, ICBF), verifica que sumen el
   total pagado y que la planilla sea de la empresa. Los aportes del empleador quedan como gasto de personal (5105) el
   último día del mes trabajado (el periodo de pensión), contra lo que se debe a cada administradora: salud 237005,
   riesgos laborales 237006, caja, SENA e ICBF 237010 y pensión 238030. El pago cancela esas cuentas, y los intereses
   de mora van a gasto financiero. Si el año del mes trabajado ya está cerrado, no se toca: el gasto queda en la fecha
   del pago y el programa lo avisa. Con la misma planilla se arma la *Nómina* de ese mes: por empleado, el salario es su
   IBC (salvo salario integral, tope de 25 mínimos o licencia no remunerada), se descuentan salud y pensión y queda
   el neto por pagar (250505). En *Gastos → Nómina* se agregan los pagos adicionales de cada empleado (el subsidio de
   transporte del año con un clic, proporcional a los días; vacaciones compensadas en dinero, prima, cesantías,
   intereses sobre cesantías, bonificaciones no salariales) y otros descuentos (retención en la fuente, préstamos,
   libranzas), y se registra el pago desde el banco. El salario mínimo y el subsidio de transporte de cada año se
   ajustan en la misma pantalla. Cada administradora queda como tercero para la exógena (1001, conceptos 5010, 5011 y
   5012). La PILA compara, bimestre a bimestre, la pensión a cargo del empleador con el descuento tomado en el
   recibo 2593 (casilla 45, art. 903 par. 4 E.T.); lo que no se alcance a descontar pasa a los recibos siguientes del mismo año.
   La causación de cesantías, prima y vacaciones no es automática: regístrelas como pago adicional.
8. **Antes del vencimiento del 2593** → *Recibo 2593*: copie los valores al portal de la DIAN y pague.
   Luego descargue el formulario pagado y adjúntelo en *Adjuntar formularios 2593* (se pueden subir varios
   a la vez): el programa lee el bimestre, los ingresos declarados, el anticipo, el ICA consolidado, el
   descuento por aportes a pensión y el número y la fecha del recibo 490, registra el pago con su gasto por
   impuesto (540505) y, si los ingresos del bimestre vienen de cuentas en participación, los reconoce en
   el mismo paso. El bimestre queda bloqueado contra cambios accidentales.
9. **Cierre del año** → *Declaración SIMPLE (F260)*, *Declaración IVA (F300)*, *Exógena* y
   *Cierre del año*. Entregue al contador el *Paquete para el contador*.

## Informes y gestión

- **Informes → Todos los informes** reúne cada informe con su descripción; casi todos se descargan en PDF o Excel.
- **Asuntos y casos**: cree un asunto por proceso o contrato y elíjalo al registrar facturas y gastos. *Rentabilidad
  por cliente* muestra ingresos, gastos imputados y margen por cliente y asunto. Un gasto marcado como *reembolsable*
  queda en *Gastos reembolsables pendientes* hasta que se incluya en una factura.
- **Cotizaciones**: propuesta de honorarios con varias líneas, PDF con las condiciones, envío por correo y estados
  (borrador, enviada, aceptada, rechazada, facturada). Al facturarla se vincula con la factura emitida en la DIAN.
- **Presupuesto vs. real**: defina el ingreso anual esperado y el gasto por categoría; el informe prorratea el
  presupuesto a los meses transcurridos y muestra la ejecución.
- **SIMPLE vs. ordinario**: con las cifras proyectadas del año estima cuánto pagaría en cada régimen (renta del 35 %
  sobre la utilidad, con el ICA deducible, más el ICA) para decidir en enero si conviene permanecer en el SIMPLE.
- **Informe de conciliación bancaria**: escriba el saldo del extracto y el informe explica la diferencia con libros
  (partidas en libros sin extracto y partidas del extracto sin registrar).
- **Correo saliente**: con la misma cuenta del buzón (Configuración → Correo) se envían estados de cuenta,
  recordatorios a todos los clientes con facturas vencidas (botón en *Cartera por cobrar*), cotizaciones y, si se
  activa, un resumen el primer día de cada mes.

## Parámetros tributarios

Están en `app/config.py` y se actualizan con nuevas versiones del programa:

- UVT 2026: $52.374. La UVT de años siguientes se registra en *Configuración* sin cambiar el programa.
- SIMPLE, servicios profesionales y de consultoría (art. 908 E.T. numeral 3, Ley 2155 de 2021, vigente de
  nuevo por la Sentencia C-540 de 2023): tarifas anuales 5,9% / 7,3% / 12% / 14,5% y bimestrales 5,9% hasta
  1.000 UVT, 7,3% hasta 2.500, 12% hasta 5.000 y 14,5% hasta 16.666. El tope de 12.000 UVT para profesiones
  liberales fue declarado inexequible; rige el límite general de 100.000 UVT.
- ReteIVA: 15% del IVA. IVA: 19%.
- Base de ingresos del SIMPLE: por causación (fecha de factura) o por caja (fecha de recaudo), según
  *Configuración*.

Los borradores de F260, F300 y exógena se presentan por conceptos; verifíquelos contra los formularios
y resoluciones vigentes antes de declarar.

## Desarrollo

```bash
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest          # pruebas
.venv/bin/python -m app             # abre la app (datos en ~/ContabilidadAngelLecompte o $CONTA_DATOS)
```

Estructura de `app/`: `models.py` (tablas), `contab.py` (asientos automáticos y periodos), `cartera.py`
(saldos de clientes), `dian_xml.py` (lector UBL), `importacion.py` (XML → venta o gasto), `correo.py` (IMAP y
SMTP), `vigilancia.py` (carpeta vigilada), `bancos.py` (extractos y conciliación), `impuestos.py` (IVA, 2593,
F260, F300), `planeacion.py` (proyección, depreciación, cierre), `reportes.py` (libros y estados), `informes.py`
(flujo de efectivo, comparativos, indicadores, presupuesto), `exogena.py`, `exportar.py` (PDF y Excel),
`respaldo.py`, `sistema.py` (actualizaciones, restauración, acceso en red), `tareas.py` (segundo plano),
`bitacora.py` (historial), `entorno.py` (Windows), `seed.py` (PUC y datos iniciales), `routes/` (pantallas).

## Configuración del correo (facturas de proveedores)

1. Cree o use una cuenta de Gmail para recibir las facturas y active la verificación en dos pasos.
2. En *Cuenta de Google → Seguridad → Contraseñas de aplicaciones*, cree una para "Contabilidad".
3. En *Configuración → Facturas de proveedores por correo*, escriba el correo y esa contraseña, pruebe
   la conexión y guarde. El programa revisa el buzón cada 15 minutos mientras está abierto.
