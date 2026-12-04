# Dataset y entrenamiento del detector E1

## Qué necesitamos aprender

La única clase del detector propio es `orange`. Una naranja artificial clara,
oscura o con manchas sigue siendo esa clase. E1 no etiqueta sana, mala o madura.
E2 recibe las imágenes y resuelve esa clasificación con sus propios datos.

Las aproximadamente 20 piezas disponibles sirven para preparar el montaje y
ampliar un primer dataset. Fotografiar una misma pieza muchas veces no equivale
a tener muchos ejemplares independientes. Como siguiente etapa, reunir entre
50 y 100 piezas físicas diferentes, con unas cinco posiciones o giros y tres
cámaras por posición, daría aproximadamente 750–1500 imágenes positivas.
Es una meta de recolección, no una garantía de precisión. Si el uso final será
con fruta natural, hará falta incluirla y reservar ejemplares naturales de prueba.

## Capturar y revisar

1. Fijar fondo, luz, altura y enfoque. Identificar cada pieza antes de capturar.
2. Abrir `--collect-training` como indica el README. Con T guardar unas cinco
   posiciones distintas de la misma pieza, esperando la confirmación de escritura.
3. Girar físicamente la pieza, variar moderadamente la posición y conservar
   ejemplos difíciles representativos. Pulsar N solo después de cambiar de pieza.
4. Añadir fondos sin naranja y escenas con manos u objetos que puedan confundirse.
   Usar IDs distintos para sesiones negativas. Una escena con varias naranjas
   requiere anotar todas y se evaluará aparte: operación espera una sola fruta.
5. Revisar cada imagen. No aceptar automáticamente los recuadros de YOLO.

Los registros en `dataset_naranjas/raw` empiezan sin revisar. El guardado puede
tener menos de tres cámaras si falta señal; no confundirlo con un paquete válido
para E2. No mover fotos entre identidades para completar una captura.

Si se tomaron ráfagas con `tools/calibrar_dos_camaras.py`, importar una selección
pequeña por posición física después de verificar visualmente la escena:

```powershell
.\.venv\Scripts\python.exe -B tools/importar_calibracion_dataset.py --source logs/muestras_M01 --lot Ensayo_pista --fruit M01 --scene orange --per-camera 3
```

Para una escena vacía usar otro ID de grupo y `--scene empty`. El importador
deja las cajas sin revisar; conserva las fotos originales de diagnóstico.
Varias imágenes consecutivas de la misma pieza comparten grupo, por lo que no
aumentan la cantidad de frutas independientes del conjunto de prueba.

```powershell
.\.venv\Scripts\python.exe -m src.train_detector label --raw dataset_naranjas/raw --review-all
```

El revisor muestra las instrucciones de selección en pantalla. Confirmar el
recuadro de toda la naranja en cada imagen positiva; confirmar explícitamente
la ausencia de naranjas en las negativas. Excluir las imágenes inutilizables
mediante `training_exclusion` en su registro, preservando el motivo y el original.
Si una pieza se capturó con un ID incorrecto, corregir su grupo físico antes de
exportar; no etiquetarla como un nuevo ejemplar solo por tener otro nombre.

## Separación por ejemplar

```powershell
.\.venv\Scripts\python.exe -m src.train_detector export --raw dataset_naranjas/raw --destination dataset_naranjas/v3
```

La exportación admite solo registros revisados y no excluidos. Todas las cámaras,
giros y sesiones de **la misma pieza** deben compartir `fruit_group`, y permanecer
en un único conjunto. La división inicial es aproximadamente 70 % entrenamiento,
15 % validación y 15 % prueba. Se guarda en `group_splits.json`; no borrarla para
buscar una división que dé mejores resultados. Usar un destino nuevo por versión.

El mínimo técnico de tres grupos solo prueba la herramienta. No permite medir
generalización. Revisar `provenance.json`, las cajas, el balance de negativos y
que no aparezca el mismo ejemplar con distintos grupos. Reservar además al menos
30 ejemplares no usados en entrenamiento para la prueba final de la estación.

## Entrenamiento inicial en CPU

```powershell
.\.venv\Scripts\python.exe -m src.train_detector train --data dataset_naranjas/v3/data.yaml --model models/yolov8n.pt --device cpu --epochs 60 --batch 2 --imgsz 640 --patience 15 --freeze 10 --workers 0 --project runs/naranjas_v3
```

Son parámetros iniciales conservadores para un equipo de 8 GB, no una duración
prometida. Si falta memoria, bajar `--batch` a 1. Registrar versión de datos,
hardware, parámetros, tiempo y pesos obtenidos. Ajustar la variación de color y
rotación solo si representa el montaje; cambios artificiales extremos pueden
empeorar los casos reales. El entrenamiento crea archivos en `runs/` y no
reemplaza automáticamente `models/naranjas_artificiales.pt`.

```powershell
.\.venv\Scripts\python.exe -m src.train_detector evaluate --data dataset_naranjas/v3/data.yaml --model runs/naranjas_v3/detector/weights/best.pt --device cpu
.\.venv\Scripts\python.exe -m src.compare_detectors --dataset dataset_naranjas/v3 --baseline models/yolov8n.pt --candidate runs/naranjas_v3/detector/weights/best.pt --thresholds 0.45 0.5 0.55 --output logs/comparacion_v3.json
```

Si Ultralytics asignó otro nombre al directorio de ejecución, usar la ruta real.
La comparación usa el conjunto de prueba, valida que no haya grupos compartidos
y mide detección con IoU ≥ 0,5, aceptación de imagen, falsos positivos sobre fondos
y latencia. Las escenas con varias naranjas se informan por separado.

No bajar la confianza solo para recuperar positivos conocidos. Comprobar cuánto
aumentan los falsos positivos sobre fondos vacíos, manos y objetos. Sin negativos
no puede evaluarse ese costo. Conservar el modelo anterior y promover un candidato
solo después de revisar errores y ejecutar la validación física completa.

## Alcance del modelo actual

Se conservaron `models/yolov8n.pt` y `models/naranjas_artificiales.pt`. Los metadatos
del modelo propio corresponden a piezas artificiales. Sus métricas guardadas de
entrenamiento no sustituyen una evaluación independiente. La revisión actual no
recibió nuevas fotos ni entrenó pesos nuevos. Los números obtenidos sobre vistas
históricas se documentan con esa limitación en `docs/estado_implementacion.md`.
