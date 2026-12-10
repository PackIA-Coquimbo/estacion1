# PackIA: Estación 1

E1 localiza una naranja y prepara **una imagen válida de cada una de tres cámaras**.
[E2](https://github.com/PackIA-Coquimbo/estacion2) evalúa el estado de la fruta.
La calidad que revisa E1 corresponde a la fotografía: una pieza manchada puede
producir una foto válida. El modelo propio disponible se entrenó con piezas
artificiales; no se ha demostrado su rendimiento sobre naranjas naturales.

El modo recomendado es `--timed-cycle`: lectura independiente de cámaras,
inferencia fuera de la interfaz, selección por cámara e identidad estable de la
fruta. El presupuesto es de cuatro segundos desde el inicio local del ciclo hasta
la preparación de imágenes y manifiesto. Se ensayó con dos USB en la cinta:
cinco piezas dieron dos vistas válidas en unos 3,03 s de promedio. **No hay
entrega de tres vistas** hasta incorporar la tercera cámara o acordar otro
contrato con E2. E2, E3, E5 y E6 todavía requieren una prueba conjunta.

**Montaje actual:** hay dos webcams USB conectadas. El ciclo de entrega de tres
vistas todavía requiere una tercera entrada o un acuerdo explícito con E2 para
operar con dos. Para medir el montaje actual sin publicar imágenes:

```powershell
.\.venv\Scripts\python.exe -B tools/calibrar_dos_camaras.py --camera 1 --camera-2 2 --output logs/calibracion_nueva
```

Usa una carpeta de salida nueva en cada ejecución. La herramienta espera que
ambas cámaras superen la imagen negra inicial, guarda originales locales y mide
YOLO y calidad fotográfica. Si YOLO no encuentra la fruta, las métricas de calidad
corresponden al cuadro entero. Los [resultados medidos](docs/estado_implementacion.md)
explican la diferencia de confianza entre las dos vistas. La interfaz del ciclo
muestra fruta actual, cámaras listas, tiempo restante y conteos de capturas
listas o incompletas durante la sesión.

## Instalación

Desde la raíz del repositorio, con Python instalado:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\iniciar_ciclo_cuatro_segundos.bat
```

El lanzador permite elegir las tres cámaras USB. Usa `.venv` y, en este puesto,
también reconoce el entorno de revisión situado en `..\.venv_revision`.
El modelo debe estar en disco; la captura no descarga pesos automáticamente.
La revisión sin cámaras se ejecutó en Windows con Python 3.14.5 y CPU, sin CUDA.

En Linux se puede crear `.venv` con `python3 -m venv .venv` y ejecutar
`bash iniciar_estacion1_tres_camaras.sh --timed-cycle`. La selección USB requiere
`udevadm`. La compatibilidad física en Linux está pendiente de verificar.

## Uso con las tres cámaras

```powershell
.\.venv\Scripts\python.exe -m src.probe_cameras 0 1 2
.\.venv\Scripts\python.exe -m src.paired_capture --timed-cycle --lot Ensayo_001 --camera 0 --camera-2 1 --camera-3 2
```

Adapta los índices a los dispositivos detectados. No repitas una cámara.
El detector se prepara antes de habilitar los ciclos para evitar que la primera
inferencia consuma el tiempo disponible para la naranja.

| Tecla | Acción en el modo de cuatro segundos |
|---|---|
| C | Iniciar el ciclo o reintentar la misma naranja si quedó incompleta |
| N | Cambiar el ID después de cambiar físicamente de naranja |
| Q / Esc | Conservar los datos pendientes y salir |

El ID no cambia si YOLO pierde la detección. Una fruta que ya tiene un paquete
`READY` no vuelve a capturarse con el mismo lote e ID, incluso tras reiniciar.
El ID manual se guarda en `evidencia_estacion1/sesiones/`. Para empezar una sesión
distinta usa otro lote; `--fruit N001` permite indicar explícitamente el ID inicial.
No pulses N para reintentar una captura fallida.

| Fase | Configuración inicial |
|---|---|
| Estabilización | 0,4 s |
| Ventana de adquisición | 2,4 s |
| Muestreo | Intervalo mínimo de 100 ms, hasta 15 candidatas por cámara |
| Selección y preparación | Dentro del presupuesto total de 4 s |
| Salida válida | Exactamente 3 JPG, uno por cámara, de 480 × 640 píxeles |

El máximo de candidatas es un límite, no una cantidad garantizada. Depende del
equipo, las cámaras y el tiempo de inferencia. Los fotogramas antiguos, repetidos
o recibidos fuera de la ventana no completan una vista. La selección rechaza
problemas de posición y calidad antes de comparar nitidez, contraste, exposición
y confianza. La ponderación del puntaje es inicial y necesita calibración física.

Cada intento conserva su propio `capture_id`. Los paquetes completos se publican
en `salidas_estacion2/<lote>/naranja1/<capture_id>/`. Contienen
`Camara1naranja1.jpg`, `Camara2naranja1.jpg`, `Camara3naranja1.jpg`, `naranja1.json`,
`naranja1.ready` y `result_e6.json`. El número del nombre sigue la identidad de la
fruta; no siempre será 1. El sello `.ready` vincula el manifiesto mediante SHA-256.

Si falta una vista o se excede el plazo, el intento queda `INCOMPLETE`, sin sello
de entrega. Las imágenes aprovechables y los motivos se conservan en
`evidencia_estacion1/ciclos/`. No se completa una naranja usando fotos de otra.
La ráfaga tampoco proporciona 360° de cobertura si la fruta permanece inmóvil.

## Puesta en marcha en la cinta

La cinta trae **una naranja a la vez**, se detiene **4 segundos** y pasa la
siguiente. En esos 4 segundos la estación debe conseguir una vista válida de cada
cámara y entregar la mejor de cada una a E2. El orden a seguir el día de la prueba
está en [la guía de puesta en marcha](docs/puesta_en_marcha.md).

Antes de nada, el ensayo completo: abre las tres cámaras, las mide y corre ciclos
reales de 4 segundos con el modelo verdadero, sin publicar nada.

```powershell
.\.venv\Scripts\python.exe -B -m src.preparar_estacion --camera 0 --camera-2 1 --camera-3 2 --ciclos 3 --informe logs/ensayo.json
```

Termina en **ESTACIÓN LISTA** o **NO LISTA**, con qué cambiar en cada caso.
Distingue las causas que OpenCV confunde en un solo error: índice equivocado,
ancho de banda USB insuficiente para tres flujos, flujo sin comprimir, fotogramas
negros por falta de luz, o ciclo que no cabe en 4 segundos. Si las tres cámaras no
entran a 1280×720, baja la resolución y lo avisa en vez de seguir con dos.

### Entrega: E1 → E5 (hub) → E2

Las estaciones están unidas por un switch y la Estación 5 hace de hub: recibe y
reparte. La captura y el envío corren en **procesos separados**, para que la
captura nunca se quede esperando la red y pierda la ventana de 4 segundos.

```powershell
# Terminal 1: captura, escribe en salidas_estacion2/
.\.venv\Scripts\python.exe -m src.paired_capture --timed-cycle --lot Prueba_001 --camera 0 --camera-2 1 --camera-3 2 --multi-fruta

# Terminal 2: sube cada naranja completa a E5
.\.venv\Scripts\python.exe -m src.send_e5 --watch --lot Prueba_001 --base-url http://192.168.0.10:8000 --vistas todas
```

`--vistas todas` sube **una foto por cámara**, cada una con el campo `camara` para
que E2 las distinga. Antes el emisor subía solo la más nítida, suficiente cuando
E5 solo alimentaba su panel de trazabilidad y no reenviaba a E2. Hay comprobantes
por vista: un corte a mitad reintenta solo lo que faltaba y nunca registra la
misma fruta dos veces. E5 confirma recepción (200, 201 o 202); no devuelve
clasificación.

Antes de la primera entrega real conviene comprobar el alcance:

```powershell
.\.venv\Scripts\python.exe -B -m src.verificar_red --host 192.168.0.10:8000
```

La ruta alternativa, entregar directo a E2, usa `src/send_e2.py --protocol grouped`
sobre una carpeta compartida; ahí hay que verificar además que el reemplazo
atómico aguante sobre el recurso de red (`--canal` de `verificar_red`).

### Si la fruta pasara sin detenerse

Hay soporte para ese montaje (seguimiento por fruta con predicción de velocidad y
desenfoque de movimiento sintético), descrito en
[la guía de cinta en movimiento](docs/cinta_en_movimiento.md). **No se usa en el
montaje actual**, donde la naranja se detiene. Nada de eso está medido con la
cinta real.

| Problema | Síntoma | Opción |
|---|---|---|
| Varias naranjas en la zona | `varias_frutas_en_zona` y se descarta el fotograma | `--multi-fruta` |
| Fruta arrastrada por el movimiento | `imagen_borrosa` o sin detección | `--exposicion` corta + luz |
| Fotograma atrasado respecto a la fruta | La caja no coincide con la fruta visible | `--buffer 1` |
| La cámara busca foco en cada fruta | Nitidez irregular sin causa | `--sin-autofoco --foco` |
| Color de la fruta cambia entre tomas | Confianza irregular entre cámaras | `--sin-balance-auto` |
| Umbral elegido a mano | Fruta perdida o falsos positivos | `train_detector evaluate --barrido` |

Con `--multi-fruta` se fotografía la mejor candidata de la zona —fruta completa en
el cuadro, luego cercanía al centro, luego confianza— en vez de rechazar el
fotograma. Sin la opción, el flujo de una naranja a la vez no cambia.

Los ajustes de cámara (exposición manual, ganancia, foco fijo, balance fijo, FPS y
buffer de un fotograma) se piden por CLI y la estación informa al abrir **qué
aceptó realmente el driver**: muchas cámaras USB ignoran estas propiedades en
silencio. Las unidades de exposición dependen del driver (Windows log2 de
segundos, Linux V4L2 unidades de 100 µs), así que hay que medirlas.

### Medir la cinta con un video grabado

Antes de ajustar parámetros en la máquina, graba un video de la pista con la cámara
en su montaje definitivo. Así se prueban umbral, exposición y ROI muchas veces sin
estar en la estación:

```powershell
.\.venv\Scripts\python.exe -B -m src.diagnostico_cinta --video logs/cinta_prueba.mp4 --guardar-vistas logs/diagnostico/vistas --informe logs/diagnostico/cinta.json
```

Reporta **fotogramas por fruta** —el número que condiciona todo lo demás—, tasa de
detección, motivos de rechazo, frutas seguidas y vistas ambiguas, con avisos de qué
revisar. Si el paso dura menos de unos 5 fotogramas, no hay configuración del
detector que lo compense: hay que subir FPS, ampliar la zona o bajar la velocidad.

Compara `frutas_seguidas` con el número de naranjas que realmente pusiste en la
cinta: si cuenta más, duplica; si cuenta menos, pierde. **Ese conteo es la medición
del propio sistema, no la verdad.**

El seguimiento (`src/cinta.py`) sigue cada fruta con su velocidad estimada y cierra
el evento cuando esa naranja sale de la zona. Resuelve los duplicados dentro de una
cámara, **no** la asociación entre cámaras: cuando pasan dos naranjas juntas en el
mismo fotograma no se sabe qué caja de las cámaras secundarias corresponde a cuál
fruta, y esas vistas quedan marcadas en `vistas_ambiguas`. El ciclo `--timed-cycle`
todavía no usa este seguimiento; se valida primero sobre video grabado.

## Enviar las imágenes a E2

El envío corre en otro proceso y conserva los pendientes. El modo agrupado se
contrastó con E2 en el commit `1901d1e`. **El equipo E2 debe iniciar su receptor
con `--expected-photos 3`**; su valor predeterminado es 2. Mantén también su
directorio de canal apuntando a la misma ubicación que `--channel` en E1.

```powershell
.\.venv\Scripts\python.exe -m src.send_e2 --protocol grouped --channel C:\PackIA\canal --watch
```

Este modo entrega las tres vistas con un identificador común a
`estacion2_inbox/` y espera un único resultado completo en `estacion2_results/`.
Valida lote, fruta y nombres de las tres fotos antes de confirmar. Si E2 recibe
solo dos, la entrega no se confirma. Un timeout conserva el estado; al volver a
ejecutarse se busca el resultado pendiente sin subir otra vez las mismas fotos.
Una interrupción ambigua requiere revisión y no se resuelve reenviando a ciegas.
No borres las carpetas `.e2_*`, los comprobantes ni los resultados para reiniciar
el emisor: contienen la información que evita entregas repetidas.

El protocolo `legacy`, predeterminado por compatibilidad, mantiene el canal
JPEG → trigger → resultado → ACK y envía cada vista por separado. No equivale a
una clasificación agrupada de la naranja. El emisor impide mezclar protocolos
para una misma fruta ya reservada. Los bloqueos usan el sistema operativo y se
liberan si el proceso termina; su archivo persistente no debe borrarse en uso.

La integración implementada requiere acceso a **la misma carpeta**. Si E1 y E2
corren en computadores distintos, falta acordar y probar el transporte. No hay
un servidor HTTP implementado ni una integración de red validada.

## Registrar la fruta en E5 para su seguimiento en E3

E3 mide el diámetro y clasifica el calibre. Para asociar esa medida con la
fruta correcta consulta en E5 el `id_fruta` que asigna E1. El emisor opcional
de E1 registra cada paquete `READY` en E5 con su contrato v3, en orden, y
después sube una fotografía seleccionada. Se inicia aparte del emisor E2,
cuando E5 esté accesible:

```powershell
.\.venv\Scripts\python.exe -m src.send_e5 --lot LOTE-2026-12-A --base-url http://192.168.0.10:8000 --watch
```

La URL es la prevista por E5, no una conexión física validada. E1 guarda el
mensaje y su hora para reintentar sin duplicar identidades. El proceso **no
publica capturas incompletas**. Si una captura falla, conservar la misma fruta
y repetir con `C` antes de que avance a E3. Usar un ID inicial de ancho fijo y
único entre lotes mediante `--fruit`; avanzar con `N` solo tras cambiar la
pieza. El [flujo E1→E5→E3 y sus límites](docs/integracion.md#registro-en-e5-para-que-e3-conserve-la-identidad)
detalla el contrato y los acuerdos pendientes.

## Recopilar datos y entrenar

Se entrena el software, no las cámaras. E1 necesita detectar y encuadrar la
naranja; la clasificación de condición pertenece a E2. YOLO ya es un detector
neuronal entrenable, por lo que no hace falta añadir otra CNN para justificar IA.

```powershell
.\.venv\Scripts\python.exe -m src.paired_capture --collect-training --lot Datos_002 --fruit N001 --camera 0 --camera-2 1 --camera-3 2
```

En este modo, **T** guarda los originales disponibles, **N** cambia de naranja
física y **Q** sale. No ejecuta YOLO: permite guardar también casos que el modelo
no detecta y fondos vacíos. El guardado va a una cola acotada; espera confirmación
y revisa cuántas cámaras se guardaron. Estas imágenes no se envían a E2.

El [procedimiento de dataset y entrenamiento](entrenamiento/GUIA_DATASET.md)
explica cantidades, revisión de recuadros, negativos, separación por naranja,
entrenamiento en CPU y comparación de modelos. Los pesos existentes se conservan.
No se ha entrenado un nuevo modelo durante esta revisión.

### Para fruta distinta a la del dataset

El modelo propio se entrenó con piezas artificiales y quietas. La fruta que va a
pasar por la cinta es otra y va en movimiento, así que hay salto de dominio en
color, textura y arrastre. Dos opciones para eso:

```powershell
.\.venv\Scripts\python.exe -m src.train_detector export --destination dataset_naranjas/v2 --desenfoque-movimiento
.\.venv\Scripts\python.exe -m src.train_detector train --data dataset_naranjas/v2/data.yaml --model models/yolov8n.pt --preset generalizar --horas 6
```

`--desenfoque-movimiento` agrega copias arrastradas con las mismas anotaciones
**solo al conjunto de entrenamiento**: si tocara validación o prueba, la evaluación
mediría imágenes alteradas por nosotros. `--preset generalizar` amplía tono,
saturación, escala y perspectiva y suma mixup/cutmix, conservando `freeze=10` para
no perder los rasgos generales de COCO y `batch=2` para esta CPU. Con 120 épocas en
CPU tarda mucho: `--horas` acota el entrenamiento. `--preset base` reproduce el
entrenamiento validado y es el valor por defecto.

### Elegir el umbral midiendo

El 0,55 es un valor elegido a mano. Los [resultados del 4 de diciembre](docs/estado_implementacion.md)
muestran una vista con confianza 0,335–0,351 y **0/14** detecciones aceptadas
frente a otra con 0,719–0,750 y 14/14. El barrido compara precisión, recall, F1 y
**fotos sin detección** por umbral sobre el conjunto de prueba, con los negativos
ya importados (fondo vacío, herramienta, mano):

```powershell
.\.venv\Scripts\python.exe -m src.train_detector evaluate --data dataset_naranjas/v2/data.yaml --model runs/naranjas/detector/weights/best.pt --barrido --min-recall 0.95 --informe logs/barrido_v2.json
```

`--min-recall` exige no perder fruta y entre los umbrales que lo cumplen toma el de
mayor precisión, que es el criterio útil en cinta: una naranja no detectada no llega
a E2. Falta la revisión humana de los recuadros antes de poder correrlo.

## Pruebas sin hardware

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -B tools/simulate_station.py --output logs/simulacion_integral_30
```

La simulación usa 30 identidades, un detector y reloj sintéticos y una copia
versionada del receptor E2 con clasificador simulado. Inyecta tres fallos de
cámara para comprobar el rechazo de paquetes incompletos. **Sus porcentajes y
tiempos no miden el comportamiento físico.** No necesita cámaras ni fotos.

También se puede repetir una captura sobre archivos guardados con el modelo real:

```powershell
.\.venv\Scripts\python.exe -m src.paired_capture --timed-cycle --lot Replay_001 --image vista1.jpg --image-2 vista2.jpg --image-3 vista3.jpg
```

Esta repetición renueva las marcas de tiempo de las mismas imágenes; no representa
el rendimiento USB. Consulta [resultados y límites](docs/estado_implementacion.md),
el [contrato de integración](docs/integracion.md) y el
[plan de validación física](docs/validacion_fisica.md).

## Modos anteriores y datos locales

La captura clásica sin `--timed-cycle`, el modo automático y las ráfagas siguen
disponibles. El valor predeterminado es ahora **una vista por cámara**;
`--burst-keep 3` solicita expresamente hasta nueve. Esos modos no incorporan el
ciclo temporizado completo y no deben usarse como prueba del presupuesto de 4 s.

Las fotos de funcionamiento, dataset, salidas y registros no se versionan.
Se retiraron del índice Git las capturas históricas de salida y evidencia,
conservándolas en este puesto. Los modelos existentes siguen en el repositorio.
La [auditoría inicial](docs/revision_etapa1_2026-12-04.md) describe el código base
anterior a estos cambios, no el estado actual.
