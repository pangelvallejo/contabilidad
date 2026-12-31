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
| **Calendario** | Vencimientos calculados cada año con el NIT (2593, F300, F260, exógena, fechas laborales y societarias, PILA), editables, con alertas 30 días antes. |
| **Nómina** | Salario de cada empleado tomado de la PILA, subsidio de transporte, prestaciones sociales con fecha límite y registro de pagos, desprendible en PDF. |
| **Exógena** | Formatos 1001, 1005, 1006, 1007, 1008 y 1009 en Excel, y los datos de la nómina para el 2276. Compara los ingresos con el tope de 2.400 UVT, calcula el DV de los NIT y permite completar de una vez los datos de los terceros. |
| **Contabilidad** | Partida doble con PUC: asientos automáticos por cada documento, asientos manuales, libro diario, libro mayor, balance de prueba, estado de resultados y balance general. Exportación a Excel. |
| **Respaldo** | Copia automática diaria (base de datos y soportes) a OneDrive; se conservan las últimas 30. Restauración desde el programa. |
| **Entradas automáticas** | Lectura del buzón de correo (IMAP, p. ej. Gmail con contraseña de aplicación) y carpeta vigilada: los XML/ZIP se importan solos. El botón *Buscar en el correo* del Tablero lo revisa en el momento. Revisión en lote de lo importado. |
| **Adjuntar documentos** | Un solo lugar para facturas electrónicas, PILA, 2593, certificaciones y extractos: el programa reconoce cada archivo. Lo que no se puede registrar solo (periodo bloqueado, posible duplicado, falta el banco) queda en una lista con su motivo, también lo que llega por correo o a la carpeta vigilada. |
| **Bancos** | Importación de extractos (CSV o Excel de cualquier banco) y conciliación: cruce automático con recaudos y pagos; cada línea propone la nómina, la factura, la certificación o el traslado entre bancos propios que le corresponde; 4x1000, comisiones y pagos faltantes se registran con un clic. |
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
   Confírmelas en *Revisar importados*. Si el pago ya estaba registrado desde el extracto, la factura queda en
   *Adjuntar documentos* para completarlo sin duplicarlo; los repetidos de antes se unen en *Gastos → Buscar gastos
   repetidos*. Cualquier otro documento (PILA, 2593, certificación, extracto) se sube en *Adjuntar documentos*.
4. **Gasto sin factura electrónica** (taxi, parqueadero, cuenta de cobro) → suba el PDF o la foto en *Adjuntar
   documentos* y pulse *Registrar gasto*: el formulario abre con el documento al lado. Con la lectura de Claude activa,
   *Leer con Claude* lo deja diligenciado para confirmarlo. Para los que se repiten cada mes, márquelos como recurrentes o use *Duplicar*.
5. **Fin de mes** → importe el extracto en *Conciliación bancaria* y registre con un clic 4x1000 y
   comisiones. Cada línea propone lo que paga o cobra (nómina, factura, certificación, traslado entre sus bancos);
   *Aceptar las sugerencias seguras* muestra primero la lista. En *Bancos y saldos* vea cuánto hay en cada cuenta y el detalle de movimientos. Los
   intereses que abona el banco u otros ingresos sin factura se registran en *Ingresos sin factura*
   (o con el botón *Otro ingreso* de la conciliación): entran a los ingresos brutos del SIMPLE, no
   generan IVA y van a la exógena con el tercero que indique. Mire *Flujo de caja y proyección*. La lista del mes
   del *Tablero* dice qué falta (extractos, PILA, nómina, certificación, documentos, 2593) y *Libre después de
   obligaciones* cuánto queda en los bancos después de lo que ya se debe.
6. **Cuentas en participación** → al cerrar cada bimestre, escriba en *Cuentas en participación* la parte
   que le corresponde según la contabilidad del socio gestor (quien factura al cliente); no hace falta un documento: el ingreso se reconoce sin factura de venta (arts. 507 a 514
   del Código de Comercio y art. 18 del E.T.), no genera IVA (lo factura y declara el gestor) y sí suma a
   los ingresos brutos del SIMPLE. Asiento: débito 138010 (por cobrar al gestor), crédito 415510. Las
   transferencias del gestor se aplican en la certificación o con el botón *Pago cuentas en participación*
   de la conciliación. En la exógena se reportan en el 1007, concepto 4012
   (ingresos por cuentas en participación), con el NIT del gestor, y no se repiten en el 4001. Si un ingreso se
   reconoció con el 2593, el soporte firmado se adjunta en ese mismo registro. En *Exógena* puede anotar los
   costos del contrato que le corresponden a la firma (concepto 5103 del 1001, desde 2026): consulte con el contador si
   debe reportarlos.
   Con *Certificaciones* genera la de cada gestor (parágrafo 1 del art. 18 del E.T.) de un bimestre o de un año completo,
   también de años anteriores, con los ingresos ya registrados. Es un borrador para que el gestor lo revise y lo firme:
   lo que no se ha escrito sale en blanco.
   El ingreso queda en el **bimestre certificado**, aunque el documento llegue después: la fecha de emisión se anota
   aparte. Si el periodo abarca varios bimestres, el programa propone una certificación por cada uno. Si el 2593 de ese
   bimestre ya se pagó, pide permiso y dice cuánto cambia el anticipo; no toca el pago registrado, así que revise con el
   contador si debe corregirlo. En un año cerrado no se registra. Las que quedaron antes en otro bimestre no se mueven
   solas: aparecen en *Reconocidas en un bimestre distinto al certificado*, con un botón para pasarlas. Si declara por
   caja, el 2593 cuenta el ingreso cuando el gestor se lo transfiere.
   Al abrir cada ingreso, *Soporte para firma (PDF)* descarga el borrador de la certificación con los datos registrados
   (ingresos, costos y gastos del contrato y la parte que le corresponde), para que el gestor lo compare con su
   contabilidad y lo firme. Lo que no se escribió queda en blanco. Adjúntelo firmado en el mismo ingreso.
   La pantalla propone el periodo siguiente y muestra los bimestres sin registrar; si no hubo ingresos, márquelo. La
   retención que le traslade el gestor se anota y se propone para el renglón 50 del 2593, sin restarla.
7. **Cada mes, la planilla de seguridad social (PILA) y la nómina** → descargue en PDF la planilla pagada en el
   operador y adjúntela en *Adjuntar documentos* o en *Gastos → Seguridad social (PILA)* (se pueden subir varias a la vez). El programa lee los
   aportes por administradora (EPS, fondo de pensiones, ARL, caja de compensación, SENA, ICBF), verifica que sumen el
   total pagado y que la planilla sea de la empresa. Los aportes del empleador quedan como gasto de personal (5105) el
   último día del mes trabajado (el periodo de pensión), contra lo que se debe a cada administradora: salud 237005,
   riesgos laborales 237006, caja, SENA e ICBF 237010 y pensión 238030. El pago cancela esas cuentas, y los intereses
   de mora van a gasto financiero. Si el año del mes trabajado ya está cerrado, no se toca: el gasto queda en la fecha
   del pago y el programa lo avisa. Con la misma planilla se arma la *Nómina* de ese mes: por empleado, el salario es su
   IBC (salvo salario integral, tope de 25 mínimos o licencia no remunerada), se descuentan salud y pensión y queda
   el neto por pagar (250505). A cada nómina nueva se le agrega el subsidio de transporte si el empleado gana hasta
   dos salarios mínimos, por los días trabajados (se puede quitar en el mes o en la ficha); las que ya existían no
   cambian. En *Gastos → Nómina* se agregan los demás pagos (vacaciones compensadas en dinero, prima, bonificaciones no
   salariales) y otros descuentos (retención en la fuente, préstamos,
   libranzas), y se registra el pago desde el banco. El salario mínimo y el subsidio de transporte de cada año se
   confirman en la misma pantalla o en *Configuración → Preparar <año>*; sin confirmarlos, crear una nómina pide permiso
   para usar los del año anterior. Cada administradora queda como tercero para la exógena (1001, conceptos 5010, 5011 y
   5012). La PILA compara, bimestre a bimestre, la pensión a cargo del empleador con el descuento tomado en el
   recibo 2593 (casilla 45, art. 903 par. 4 E.T.); lo que no se alcance a descontar pasa a los recibos siguientes del mismo año.
   Si un empleado no participa directamente en la actividad, quítele esa marca en su ficha y su pensión deja de contarse.
   *Nómina → Prestaciones sociales* calcula cesantías, intereses, prima y vacaciones de cada empleado con su fecha
   límite (pide la fecha de ingreso en la ficha) y registra su pago; lo que quede debiendo al 31 de diciembre lo deja
   por pagar el cierre del año. Cada nómina tiene su desprendible en PDF.
8. **Antes del vencimiento del 2593** → *Recibo 2593*: copie los valores al portal de la DIAN y pague.
   Luego descargue el formulario pagado y adjúntelo en *Adjuntar formularios 2593* (se pueden subir varios
   a la vez): el programa lee el bimestre, los ingresos declarados, el anticipo, el ICA consolidado, el
   descuento por aportes a pensión y el número y la fecha del recibo 490, registra el pago con su gasto por
   impuesto (540505) y, si los ingresos del bimestre vienen de cuentas en participación, los reconoce en
   el mismo paso. El bimestre queda bloqueado contra cambios accidentales.
9. **Cierre del año** → *Declaración SIMPLE (F260)*, *Declaración IVA (F300)*, *Exógena* y
   *Cierre del año*. Entregue al contador el *Paquete para el contador*.
10. **En diciembre y enero** → el tablero avisa si faltan los valores del año nuevo o si alguien gana menos del nuevo
    mínimo: abra *Configuración → Preparar <año>*, compare la UVT, el salario mínimo y el subsidio con la norma publicada,
    marque los que confirma y suba los salarios que falten después de crear la nómina de diciembre. El *Calendario* ya
    trae las fechas del año, calculadas con el NIT: confírmelas cuando la DIAN publique las suyas. Las fechas laborales
    (intereses, cesantías y prima) dejan de avisarse cuando el pago queda registrado en *Prestaciones sociales*.

Al actualizar desde una versión anterior no cambian los asientos, las nóminas ni los recibos ya registrados. Si hay
contabilidad de años anteriores a 2026, esos años siguen con la UVT que se venía usando, con un aviso, hasta que acepte la
correcta en *Valores de <año>*.

## Lectura de soportes con Claude (opcional)

Está apagada hasta que se guarde una clave en *Configuración → Lectura con Claude*.

1. Cree una cuenta en Claude Console (`platform.claude.com`), cargue saldo y cree una clave de API. Se paga por uso,
   aparte de la suscripción a Claude.
2. Pegue la clave en *Configuración → Lectura con Claude* y pulse *Guardar y probar*: lee un recibo inventado.
3. En *Adjuntar documentos*, pulse *Leer con Claude* en el soporte. El gasto se registra solo cuando usted lo guarda.

- **Qué se envía**: el documento en el que pulse el botón y los nombres de las categorías de gasto. Lo que otros manden a su
  correo nunca sale solo. Anthropic lo conserva 30 días.
- **Desde el celular**: en *Configuración → Correo*, escriba los correos desde los que usted envía soportes. Después mande a
  su buzón una captura de pantalla, una foto (JPG) o un PDF: Claude lo lee en la siguiente revisión del correo y queda en
  *Adjuntar documentos* para confirmarlo. Solo cuenta si usted lo envía a ese buzón y a nadie más; lo que
  su correo reenvíe solo, por una regla, no se lee. Cada imagen es un documento aparte.
- **Qué comprueba el programa**: que las cifras sumen, el dígito de verificación del NIT, la fecha, a nombre de quién está
  y si ya hay un gasto con ese número. Lo que no se leyó queda vacío. Lo que está en otra moneda no se convierte.
- **Costo**: la pantalla muestra el gasto estimado del mes, y hay un tope mensual (10 dólares si no se cambia).
- **La clave** queda en `clave_claude.txt`, en la carpeta de datos, y no va en los respaldos: al cambiar de computador hay
  que escribirla de nuevo.
- Con *PDF que lleguen sin XML* (*Configuración → Correo*) también se conservan en *Adjuntar documentos* los PDF del buzón
  que no traen factura electrónica.

## Informes y gestión

- **Informes → Todos los informes** reúne cada informe con su descripción; casi todos se descargan en PDF o Excel.
- **Estados financieros para firma**: al descargar en PDF un estado financiero, un comparativo o el balance de prueba,
  el programa pregunta si es para firma. Si lo es, agrega al final los espacios del representante legal y del contador
  con su nombre, documento y tarjeta profesional, que quedan guardados para las siguientes descargas.
  Con una casilla se incluye además la certificación del artículo 37 de la Ley 222 de 1995 (no en el balance de prueba,
  ni cuando el programa sabe que algo falta: informes que no cuadran, fechas futuras, nómina del mes por causar o un año
  sin cerrar).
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

- UVT 2024 a 2027 ($47.065, $49.799, $52.374 y $55.673), salario mínimo y subsidio de transporte (2027: Resolución DIAN
  000045 y decretos 1985 y 1986 de 2026). Los de años siguientes se confirman en *Configuración → Preparar <año>*;
  mientras tanto se usan los del último año conocido, con aviso. Lo anunciado sin norma publicada solo se muestra como
  propuesta.
- SIMPLE, servicios profesionales y de consultoría (art. 908 E.T. numeral 3): tarifas anuales 5,9% / 7,3% / 12% / 14,5%
  y bimestrales 5,9% hasta 1.000 UVT, 7,3% hasta 2.500, 12% hasta 5.000 y 14,5% hasta 16.666. Hasta 2026 rige la Ley
  2155 de 2021 (de nuevo vigente por la Sentencia C-540 de 2023), con límite de 100.000 UVT. Desde 2027, por la Ley 2646
  de 2026, el límite es de 130.000 UVT y hay un tramo del 16% desde 100.000 UVT al año o 16.666 en el bimestre.
- Desde 2027 la nómina y la lectura de la PILA aplican los aportes nuevos de quien devenga más de tres salarios mínimos
  (Ley 2646 de 2026, arts. 23 y 25): entre 4,5 % y 6,5 % de salud a cargo del trabajador y, del empleador exonerado, 15 % de
  salud sobre lo que pase de tres mínimos. El SENA (3 %) y el ICBF (5 %) se toman de la planilla. Si la salud no coincide con
  la ley, o el SENA o el ICBF se apartan más del 10 %, lo avisa al adjuntarla. Los tramos se miran con todas las planillas
  del mes: registre la ordinaria antes que sus correcciones.
- La nómina avisa desde cuándo puede haber retención por salarios (95 UVT, y 65 desde 2027), sin calcularla.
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
(saldos de clientes), `dian_xml.py` (lector UBL), `importacion.py` (XML → venta o gasto), `clasificador.py`
(qué documento es un archivo), `bandeja.py` (documentos por resolver), `duplicados.py` (un gasto, un registro), `correo.py` (IMAP y
SMTP), `vigilancia.py` (carpeta vigilada), `bancos.py` (extractos y conciliación), `conciliacion.py` (propuestas para cada línea), `impuestos.py` (IVA, 2593,
F260, F300), `parametros.py` (valores de cada año), `calendario.py` (días hábiles y vencimientos), `pila.py`, `nomina.py`,
`prestaciones.py`, `planeacion.py` (proyección, depreciación, cierre), `reportes.py` (libros y estados), `informes.py`
(flujo de efectivo, comparativos, indicadores, presupuesto), `exogena.py`, `exportar.py` (PDF y Excel),
`respaldo.py`, `sistema.py` (actualizaciones, restauración, acceso en red), `tareas.py` (segundo plano),
`bitacora.py` (historial), `entorno.py` (Windows), `seed.py` (PUC y datos iniciales), `routes/` (pantallas).

## Configuración del correo (facturas de proveedores)

1. Cree o use una cuenta de Gmail para recibir las facturas y active la verificación en dos pasos.
2. En *Cuenta de Google → Seguridad → Contraseñas de aplicaciones*, cree una para "Contabilidad".
3. En *Configuración → Facturas de proveedores por correo*, escriba el correo y esa contraseña, pruebe
   la conexión y guarde. El programa revisa el buzón cada 15 minutos mientras está abierto.
