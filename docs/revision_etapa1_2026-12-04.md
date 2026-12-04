# Etapa 1: diagnóstico de E1 e integración con E2

> Documento histórico del código base. Las correcciones posteriores y su validación
> están en [el estado de la implementación](estado_implementacion.md).

Revisión del **4 de diciembre de 2026**. Etapa 1 completada; las correcciones operativas
de las etapas 2–6 quedan propuestas, sin cambiar todavía los contratos de captura.

## Versiones, protección y alcance

- E1: [`5a5ae09`](https://github.com/PackIA-Coquimbo/estacion1/commit/5a5ae09f82993f82fdf17776b347c3317dd069e3), «modelo YOLO de naranjas artificiales, rotación 3 cámaras y top 3 por ángulo».
- E2: [`1901d1e`](https://github.com/PackIA-Coquimbo/estacion2/commit/1901d1ea6407c75146ceab6a97467b4c385d2c94).
- Nueva copia E1: `C:\Users\javic\Desktop\CámaraIA\estacion1`, rama local `revision/etapa1-2026-12-04`.
- La copia se creó porque las antiguas carpetas del escritorio ya no estaban en sus rutas anteriores. La búsqueda en las ubicaciones habituales no encontró otra copia de `paired_capture.py`. El ZIP de Descargas se conservó intacto.
- Git estaba limpio antes de la revisión. La revisión no hizo push, no modificó E2 y no cambió archivos de `src/`, `tests/`, modelos ni fotos existentes.
- El prompt usa supuestos de versiones anteriores. Se contrastaron con el código actual: E1 tiene tres cámaras y pesos propios; E2 tiene un canal agrupado además del canal individual.

La responsabilidad de E1 sigue siendo localizar una naranja y obtener imágenes utilizables.
Ninguna prueba de esta revisión demuestra clasificación de madurez o defectos.

## Verificación ejecutada

Entorno aislado de revisión: `..\.venv_revision`, Python 3.14.5, OpenCV 4.14.0.94,
NumPy 2.5.5, Pillow 12.3.0, Ultralytics 8.4.216 y PyTorch 2.15.0. `pip check` no
encontró dependencias rotas. La lista resuelta está en `..\revision\dependencias_revision.txt`.
Este entorno está separado de la `.venv` que buscan los lanzadores del producto.

| Comprobación | Resultado y alcance |
| --- | --- |
| Sintaxis del código existente | 31 archivos Python de src, tests y logica se analizaron sin error |
| Suite original, antes de cambios en archivos versionados | **42 pruebas aprobadas**, 26.152 s informados por unittest |
| Diagnóstico del protocolo E2 | Clases reales del commit indicado, aisladas por AST; clasificador simulado, E5 deshabilitada |
| Reenvío por el canal individual | Tres imágenes procesadas, segundo envío de la misma bandeja: cero; las respuestas pierden lote/fruta |
| Canal agrupado configurado para tres | Una naranja, tres fotos, un resultado completo con el ID de fruta correcto |
| Ciclo con detección lenta | **8.166 s** medidos en un bucle de tres cámaras simuladas, ráfaga de 2.4 s y demora artificial de 0.65 s por detección |
| Modelos incluidos | Diagnóstico con seis vistas positivas versionadas; no dataset independiente ni medición de falsos positivos |
| Prueba física de 30 naranjas nuevas, señal de cinta y red real | **No realizada** |

Los tiempos simulados sirven para reproducir el problema del control del plazo; no
son una medición de tus tres cámaras. El objetivo de 95 % de capturas completas en
cuatro segundos no se ha validado. Las 42 pruebas actuales verifican el comportamiento
existente, que incluye explícitamente conservar nueve fotos por defecto; no equivalen
a cumplir los requisitos nuevos.

## Qué existe y qué falta

| Área | Estado observado en código | Trabajo pendiente |
| --- | --- | --- |
| Cámaras | Selección de 1–3 cámaras, índices distintos, preview y orden manual | Lectura independiente y tolerancia a una cámara desconectada |
| Windows/Linux | Adaptadores OpenCV, lanzador Windows y rutas V4L2 en Linux | Prueba física en los equipos definitivos; Linux no se probó en esta revisión |
| Orientación | Rotación fija, teclas 1/2/3 y búsqueda automática de orientación | Fijarla durante preparación; no gastar el plazo de captura buscando rotaciones |
| Modos | Manual C/R, automático visual y recolección T/N | Mantenerlos al añadir el ciclo sincronizado con la cinta |
| Detección | YOLO de una clase orange/naranja y reintentos de recorte | Medir por cámara, falsos positivos y casos nuevos; no prometer detección de manos tapando la naranja |
| Calidad | Filtros absolutos de foco, contraste, brillo, tamaño y bordes | Calibración por cámara y ranking acotado que no premie excesivamente una métrica |
| Ráfaga | Hasta 10 candidatas por cámara, 100 ms, 1.6 s, ranking independiente | Configuración inicial 15/100 ms/2.4 s/una final; estabilización de 0.4 s y plazo total de 4 s |
| Captura completa | Registra cámaras esperadas y bandera de vistas incompletas | Exigir las tres para READY; conservar parciales fuera de la bandeja de capturas completas |
| Identidad | Lote, fruta, captura y ráfaga; cambios visuales/manuales de ID | Identidad del ciclo físico independiente de pérdidas momentáneas de YOLO |
| Archivos | JPG 480×640 con proporción conservada, hashes y JSON al final | Nombres Camara1naranjaN dentro de intentos únicos y adaptador del nombre de transporte |
| Entrega | Canal individual con ACK, comprobantes y pendientes | Lote/fruta visibles para E2; entrega agrupada, recuperación e idempotencia probadas |
| Entrenamiento | Recolección, etiquetas manuales, negativos, exportación agrupada, train/evaluate | Nuevas naranjas de tres cámaras, revisor de etiquetas existentes y parámetros de entrenamiento configurables |
| E6/cinta | No existe contrato operativo ni result_payload del flujo multicámara | Señal de parada, estados del ciclo, latencias reales y salida JSON; transporte pendiente del acuerdo |
| Almacenamiento | .gitignore cubre datasets, evidencias, salidas, pesos y entornos | Hay archivos de salida ya versionados: ignorarlos no los retira del historial ni de la bandeja |

El recolector actual ejecuta YOLO y guarda PNG de forma síncrona en el mismo bucle
de interfaz. No contiene el lector paralelo de la sesión local anterior. Recuperar
una captura fluida es parte de la etapa 2, sin dejar de poder guardar fallos de detección.

## Hallazgos prioritarios y corrección propuesta

### 1. Alta: una captura incompleta se publica como aceptada

En [`paired_capture.py:136–160`](../src/paired_capture.py#L136), la aceptación solo depende
de las cámaras presentes; `vistas_incompletas` no altera `estado_captura`. La prueba
entregó dos cámaras, declaró tres esperadas y obtuvo `aceptada` en la bandeja de salida.
Tres manifiestos incluidos en el repositorio ya muestran capturas aceptadas con una o
dos vistas. `save_burst()` también avanza el ID si acepta algún evento parcial.

**Propuesta:** mantener un acumulador por ciclo y cámara. Solo tres vistas válidas
producen READY; dos vistas producen INCOMPLETE con cámara y motivo faltantes, conservando
las imágenes válidas para recuperación. Reintentar la faltante dentro del tiempo
disponible. Separar un intento fallido del inicio de la siguiente naranja física.

### 2. Alta: los IDs del canal individual no llegan a E2

[`send_e2.py:64–103`](../src/send_e2.py#L64) guarda los IDs en `estacion1_pending.json` y
escribe solo una hora en el trigger. E2 busca `estacion_manifest.json` o JSON dentro
del trigger, en
[`station_listener.py:291–305`](https://github.com/PackIA-Coquimbo/estacion2/blob/1901d1ea6407c75146ceab6a97467b4c385d2c94/src/station_listener.py#L291-L305).
En el diagnóstico, E2 procesó las tres imágenes pero sus tres respuestas carecieron de
`id_lote` e `id_fruta`. Los comprobantes locales de E1 sí conservan los IDs, lo que oculta
el problema en el fixture simplificado de la suite actual.

**Propuesta:** mantener el canal individual como compatibilidad y publicar los IDs
en el campo que el receptor real ya entiende. Verificar respuesta e identidad. Para
el ciclo nuevo, preferir el canal agrupado existente si comparten carpeta, tras acordar
su configuración. No crear un HTTP definitivo antes de conocer el contrato de red.

### 3. Alta: los formatos y la cantidad predeterminada de E2 no coinciden con el prompt

E2 ya agrupa y promedia vistas, pero
[`oranges.py:33–41`](https://github.com/PackIA-Coquimbo/estacion2/blob/1901d1ea6407c75146ceab6a97467b4c385d2c94/src/inf_erence/oranges.py#L33-L41)
lee `<uid>-<naranja>.<foto>.jpg` y espera **dos** fotos por defecto. Los nombres
`Camara1naranja1.jpg` no se reconocen. Si llegan dos fotos y E2 las procesa antes de
recibir la tercera, la primera naranja queda resuelta y la foto tardía genera otro
resultado incompleto para el mismo ID; el diagnóstico reprodujo esa secuencia.

**Propuesta compatible:** conservar los nombres solicitados en el archivo local y
usar un adaptador para el canal: p. ej. `Camara1naranja1.jpg` → `uidCaptura-1.1.jpg`.
El manifiesto registra ambos nombres y la cámara física. El equipo E2 debe iniciar su
servicio con `--expected-photos 3`. La prueba de control con esa configuración sí
produjo un resultado completo de tres vistas. E1 debe preparar el grupo entero antes
de exponerlo y reconciliar resultados antes de reintentar. E2 vuelve a procesar un
grupo subido otra vez con el mismo UID: no asumir deduplicación remota.

### 4. Alta: el plazo total no está controlado

[`camera_loop()`](../src/paired_capture.py#L447) lee y detecta secuencialmente las cámaras,
consulta el reloj después de las inferencias y vuelve a detectar las fotos elegidas
en `process_capture()`. El archivo de descartes también ocurre en ese camino.
No hay estabilización de 0.4 s, señal de parada ni deadline global. La demostración
controlada superó cuatro segundos aun publicando solo tres JPG. La opción de
auto-orientación puede añadir otras cuatro búsquedas por cámara fallida.

**Propuesta:** reloj monotónico desde el evento de cinta; lectores independientes,
colas limitadas y resultados asociados a un fotograma inmutable. Reutilizar detección
y calidad en selección/guardado. Medir inferencia por lotes frente a inferencia simple,
sin asumir que siempre será más rápida. Separar auditoría y envío del camino de
captura. Si no alcanza el tiempo para preparar tres imágenes, registrar timeout e
INCOMPLETE; no afirmar éxito dentro del plazo. READY exige archivos preparados, no
solo una escritura puesta en cola.

### 5. Alta: la recuperación del bloqueo permite dos emisores

En [`send_e2.py:36–54`](../src/send_e2.py#L36), dos emisores pueden leer el mismo PID
muerto; uno crea un bloqueo nuevo y el otro lo borra usando su observación anterior.
La prueba coordinada permitió adquirir el bloqueo a ambos sin que el primero lo
liberara. Esto puede mezclar imágenes y resultados en el canal único.

**Propuesta:** exclusión del sistema operativo mantenida mediante un descriptor
durante todo el intercambio y liberada al cerrarlo, con implementaciones Windows y
Linux. No usar la eliminación de un archivo basada únicamente en PID como garantía.

### 6. Media: se omite el umbral relativo para la primera seleccionada

En [`burst.py:145–158`](../src/burst.py#L145), la primera candidata por puntaje se
acepta antes de comprobar la nitidez relativa. Con nitideces 100 y 200 y ratio 0.7,
el mínimo es 140 pero se eligió la foto de nitidez 100. Ambas pasaban los requisitos
absolutos simulados. La suma sin normalizar permite que el contraste compense esa
diferencia.

**Propuesta:** aplicar todas las condiciones obligatorias antes del ranking,
incluida la relativa para cualquier candidata. Calibrar métricas acotadas por cámara
y un puntaje normalizado, evitando castigar una superficie naturalmente oscura o
deteriorada como si fuera automáticamente una imagen mala. Conservar el índice y
las métricas del fotograma elegido, sin repetir la inferencia para obtenerlas.

### 7. Media: la identidad depende de pérdidas visuales

[`AutoBurst.observe()`](../src/burst.py#L223) considera salida varias observaciones sin
recuadro. Una prueba mantuvo el ciclo físico simulado, produjo dos fallos de YOLO y
observó el cierre y comienzo de otro ciclo visual. Con el valor predeterminado ocurre
tras tres fallos. En el bucle, un guardado aceptado adelanta el identificador.
Además, si una cámara deja de leer, se descartan los fotogramas leídos de las otras
antes de evaluar, por [`raw_frames.clear()`](../src/paired_capture.py#L449).

**Propuesta:** una señal nueva de cinta o el disparo manual asignan el ID; una
pérdida de YOLO no lo cambia. Mantener intentos con capture_id distintos y fruit_id
estable. La cámara fallida no debe invalidar la lectura ni la evidencia de las otras.

### 8. Media: hay salidas operativas históricas versionadas

Hay seis manifiestos aceptados y catorce JPG en `salidas_estacion2/Prueba_001`, además
de evidencias. Un clon nuevo carece de comprobantes locales y el emisor los considera
pendientes si se usa la bandeja predeterminada. `.gitignore` ya ignora esas rutas, pero
no deja de seguir archivos que se añadieron previamente.

**Propuesta:** usar una bandeja de operación nueva y vacía. En una etapa de limpieza
revisada, archivar los ejemplos como fixtures explícitos o retirarlos del índice sin
borrar las copias locales. Mantener los pesos de referencia y definir cómo distribuir
el modelo validado; no eliminar indiscriminadamente los modelos existentes.

## Diagnóstico del detector incluido

El repositorio ya trae `models/naranjas_artificiales.pt`; `default_yolo_model()` lo
prefiere automáticamente. Su checkpoint indica entrenamiento CPU con dataset v2,
50 épocas solicitadas, imagen 640, batch 8 y backbone congelado. Es información del
archivo, no un nuevo entrenamiento realizado en esta revisión. Sus métricas guardadas
incluyen mAP50 0.995 y mAP50-95 0.28385: no presentarlas como métricas de prueba
independiente ni como demostración del objetivo de captura.

Se ejecutó el pipeline actual con seis vistas versionadas, tres originales y tres
ya rotadas. La muestra no tiene anotaciones independientes, ejemplos negativos ni
diversidad de frutas identificada.

| Umbral | Genérico: vistas aceptadas | Modelo incluido: vistas aceptadas |
| --- | ---: | ---: |
| 0.55 | 1/6 | 4/6 |
| 0.50 | 1/6 | 4/6 |
| 0.45 | 1/6 | 5/6 |

En los dos fallos del modelo incluido a 0.55, el motivo fue `confianza_yolo_baja`, con
mejores confianzas 0.4956 y 0.3936. No hubo rechazo de imagen en esas muestras. Si no
hay recuadro, la calidad se calcula en la ROI: que esa ROI pase calidad no demuestra
que la superficie de la fruta esté bien enfocada.

**Decisión:** conservar 0.55 hasta evaluar negativos y ejemplares nuevos. 0.45 recupera
una vista conocida, pero no se midió el costo en falsos positivos. A umbral 0.55 la
mediana de detección más calidad fue 73.87 ms por imagen para el modelo incluido y
220.72 ms para el genérico, con cuatro hilos CPU y calentamiento previo. No incluye
lectura USB, selección, escritura ni E2. Las dos llamadas por lotes de tres imágenes
del modelo propio tardaron 183.75 y 297.21 ms; las formas distintas de las imágenes y
solo dos mediciones impiden afirmar una mejora general del batching.

El PC detectado tiene cuatro núcleos físicos, ocho lógicos, 7.81 GiB de RAM y no
dispone de CUDA en este entorno. No se inició otro entrenamiento sin dataset nuevo.
En la etapa 4 conviene exponer batch/imgsz/patience y empezar con batch pequeño
medido, un solo modelo orange, separación por ejemplar y negativos revisados. Sesenta
épocas es un presupuesto inicial, no garantía de convergencia; usar curvas de validación
y parada temprana. Los valores de batch y paciencia están fijados hoy en el código.
También falta permitir revisar etiquetas ya confirmadas y respetar exclusiones
explícitas de entrenamiento si se recupera el dataset anterior.

## Propuesta para las siguientes etapas

1. **Etapa 2:** añadir un modo de ciclo explícito sin eliminar los modos existentes.
   Estabilización 0.4 s, ráfaga nominal 2.4 s, hasta 15 candidatas, separación mínima
   de 100 ms y cambio visual mínimo cero. Selección independiente de una vista válida
   por cámara; reloj, latencias y pruebas de sobrepaso desde el principio.
2. **Etapa 3:** exactamente tres fotos para READY, acumulación de parciales y causas
   faltantes. IDs persistidos del ciclo físico. Estructura local propuesta:
   `salidas_estacion2/<lote>/naranja1/<capture_id>/Camara1naranja1.jpg`, las otras dos
   cámaras y `naranja1.json`. Cada intento tiene su carpeta y nunca pisa el anterior.
3. **Etapa 4:** recolector fluido; objetivo de 50–100 ejemplares diferentes, cinco
   posiciones y tres cámaras más negativos. Etiquetado manual y comparación con el
   genérico conservado. Validar sobre naranjas distintas de las de entrenamiento.
4. **Etapa 5:** señal de cinta desacoplada de YOLO y simulador manual de parada.
   READY/INCOMPLETE son estados de captura; SENDING/COMPLETED pertenecen al envío
   independiente. Preparar result_payload E6 con tipos y latencias reales, sin añadir
   clasificación de estado. Conectar transporte solo al contrato acordado.
5. **Etapa 6:** ensayos integrales de reintentos, integridad, cámaras desconectadas,
   pérdidas visuales y naranjas consecutivas; después ensayo físico de 30 ejemplares
   nuevos, con conteo independiente de entradas, duplicados, pérdidas y tiempos.

Antes de cambiar contratos se proponen estas compatibilidades: nombres legibles en
archivo local y adaptador en transporte; flujo estricto de tres cámaras separado del
modo legado de una/dos; canal individual conservado y canal agrupado preparado para
tres mediante configuración del equipo E2. No se cambió el repositorio de E2 ni se
implementó una API HTTP supuesta.

Para el montaje, empezar con las mismas cámaras: fondo fijo, luz difusa, soporte
estable y fruta completa con tamaño suficiente. Fijar orientación antes del ciclo.
Probar enfoque/exposición/balance de blancos y comprobar qué cambios acepta cada
dispositivo, antes de fijarlos o considerar compras. Las propiedades dependen del
hardware, controlador y backend, como explica la [documentación OpenCV](https://docs.opencv.org/4.x/d4/d15/group__videoio__flags__base.html).
La API de [predicción por lotes](https://docs.ultralytics.com/modes/predict/) y los
[parámetros de entrenamiento](https://docs.ultralytics.com/modes/train/) sirven como
referencia; el proyecto mantiene Ultralytics 8.4.216 y debe comprobarse con esa versión.

## Cómo repetir la revisión

Desde la raíz de esta copia, con el entorno aislado ya preparado:

```powershell
..\.venv_revision\Scripts\python.exe -B -m unittest discover -s tests -v
..\.venv_revision\Scripts\python.exe -B tools\audit_stage1.py --e2-source ..\revision\estacion2
..\.venv_revision\Scripts\python.exe -B tools\diagnose_models.py
```

La segunda orden necesita las fuentes de E2 del commit indicado, ya guardadas en
`..\revision\estacion2`; no modifica ese equipo ni inicia servicios remotos. Su
clasificador es simulado. La tercera utiliza únicamente pesos e imágenes locales
versionadas. Ninguna orden abre cámaras físicas, envía a E2/E5/E6 ni entrena un modelo.
Los dos diagnósticos guardan resultados en `logs/revision_etapa1/`, ignorada por Git.

Evidencias originales de esta revisión en `..\revision/`: `baseline_git.json`,
`pruebas_baseline.json`, `pruebas_baseline.log`, `diagnosticos_etapa1.json`,
`diagnostico_modelos.json`, `fuentes_e2.json` y `dependencias_revision.txt`.
La comparación final de hashes confirma la conservación del código original.

Archivos añadidos en la rama: este informe, `tools/audit_stage1.py` y
`tools/diagnose_models.py`; README enlaza la evaluación. No hay cambios funcionales
aplicados a la captura en esta etapa.
