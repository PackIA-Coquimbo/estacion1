# Calibrar la estación 1 con la cinta en marcha

Guía para pasar del montaje con una naranja quieta al montaje con fruta pasando
por la pista. El orden importa: cada paso depende de que el anterior esté medido.

Nada de esto está validado todavía con la cinta real. Son los parámetros que hay
que medir, no valores recomendados.

## 1. Qué cambia respecto al montaje con fruta quieta

| Problema en cinta | Síntoma en la estación | Qué lo corrige |
|---|---|---|
| Varias naranjas en la zona | `varias_frutas_en_zona` y se descarta todo el fotograma | `--multi-fruta` |
| Fruta arrastrada por el movimiento | `imagen_borrosa`, o YOLO no la detecta | `--exposicion` corta + luz |
| Fotograma atrasado respecto a la fruta | La caja no coincide con la fruta visible | `--buffer 1`, `--descartar-fotogramas` |
| La cámara busca foco al entrar cada fruta | Nitidez que sube y baja sin razón | `--sin-autofoco --foco` |
| El color de la fruta cambia entre tomas | Confianza irregular entre cámaras | `--sin-balance-auto --balance-blancos` |
| Fruta entrando o saliendo del cuadro | `fruta_cortada_en_borde` | `--multi-fruta` elige la completa |
| Umbral de confianza elegido a mano | Fruta perdida o falsos positivos | `evaluate --barrido` |
| Una fruta contada varias veces | Más eventos que naranjas puestas en la cinta | seguimiento de `BeltSelector` |

## 2. Medir cuántos fotogramas dura el paso de una fruta

Es el número que condiciona todo lo demás. Con la cinta a la velocidad de
producción, cronometra cuánto tarda una naranja en cruzar la zona de inspección
y multiplícalo por los FPS reales de la cámara:

```powershell
.\.venv\Scripts\python.exe -m src.probe_cameras 0 1 2
```

Si el paso dura menos de unos 5 fotogramas, no hay margen para elegir la mejor
vista: sube los FPS, amplía la zona (`--roi`) o baja la velocidad de la cinta
antes de seguir. Ninguna configuración del detector compensa no tener fotogramas.

Más rápido que cronometrar: graba un video de la pista con la cámara en su montaje
definitivo y mídelo. El diagnóstico lo calcula solo, y además te deja probar umbral,
exposición y ROI muchas veces sin estar parado en la estación:

```powershell
.\.venv\Scripts\python.exe -m src.diagnostico_cinta --video cinta_prueba.mp4 ^
  --guardar-vistas runs/diagnostico/vistas --informe runs/diagnostico/cinta.json
```

Mira `fotogramas_por_fruta` y `frutas_seguidas`. Compara `frutas_seguidas` con el
número de naranjas que realmente pusiste en la cinta: si el sistema cuenta más, está
duplicando fruta; si cuenta menos, la está perdiendo. Ese conteo es la medición del
propio sistema, no la verdad.

## 3. Fijar la exposición

Con exposición automática la cámara alarga el obturador en interiores y la fruta
sale arrastrada. Las unidades **dependen del driver**:

* Windows (DSHOW/MSMF): log2 de segundos. `-6` ≈ 1/64 s, `-7` ≈ 1/128 s, `-8` ≈ 1/256 s.
* Linux (V4L2): unidades de 100 µs. `80` ≈ 1/125 s, `40` ≈ 1/250 s.

Baja la exposición hasta que la fruta en movimiento se vea con borde definido, y
recupera el brillo perdido **con más luz sobre la cinta**, no con ganancia: la
ganancia alta mete ruido y el ruido también baja la confianza del detector.

```powershell
.\.venv\Scripts\python.exe -m src.paired_capture --lot Cinta_001 ^
  --camera 0 --camera-2 1 --camera-3 2 --auto --multi-fruta ^
  --exposicion -7 --sin-autofoco --foco 25 --sin-balance-auto --balance-blancos 4600 ^
  --fps 30 --buffer 1
```

Al abrir, la estación imprime por cámara lo que el driver aceptó realmente. Si
sale `(rechazado)`, esa propiedad **no quedó fijada**: muchas cámaras USB las
ignoran en silencio. Prueba el otro backend, otro valor, o acepta que esa cámara
no la soporta y compénsalo con iluminación.

Si el brillo medido queda bajo el mínimo tras acortar la exposición, ajusta
`--min-brightness` solo después de haber agregado toda la luz posible: bajarlo
acepta fotos oscuras que E2 tendrá que clasificar igual.

## 4. Revisar que el fotograma analizado sea el actual

Con `--buffer 1` basta en la mayoría de los drivers. Si ves que la caja de
detección queda detrás de la fruta de la imagen, el driver está ignorando el
tamaño de buffer: agrega `--descartar-fotogramas 2` y vuelve a mirar.

## 5. Elegir el umbral de confianza con números

El `0.55` por defecto es un valor elegido a mano. Con fruta distinta a la de
entrenamiento el umbral correcto cambia. Con el dataset exportado y los pesos
candidatos:

```powershell
.\.venv\Scripts\python.exe -m src.train_detector evaluate ^
  --data dataset_naranjas/v2/data.yaml --model runs/naranjas/detector/weights/best.pt ^
  --barrido --min-recall 0.95 --informe runs/naranjas/barrido_v2.json
```

La columna que decide en cinta es **`fotos s/det`**: una fruta que no se detecta
en ninguna cámara no llega a E2. `--min-recall` exige no perder fruta y entre los
umbrales que lo cumplen toma el de mayor precisión. Pasa el valor propuesto como
`--yolo-confidence`.

Un barrido sobre pocas frutas no demuestra precisión. Sirve para elegir el punto
de operación, no para dar por validado el modelo.

## 6. Entrenar para la fruta que va a pasar, no la que se usó de muestra

El modelo actual se entrenó con naranjas artificiales pintadas y quietas. Para
fruta real en movimiento:

```powershell
.\.venv\Scripts\python.exe -m src.train_detector export ^
  --destination dataset_naranjas/v2 --desenfoque-movimiento

.\.venv\Scripts\python.exe -m src.train_detector train ^
  --data dataset_naranjas/v2/data.yaml --model models/yolov8n.pt --preset generalizar
```

* `--desenfoque-movimiento` agrega copias arrastradas **solo al conjunto de
  entrenamiento**, con las mismas anotaciones. Ajusta `--arrastre-largos` al
  arrastre que midas en el paso 3; si tus fotos arrastradas salen con 20 px de
  estela, entrenar con 9 px no sirve de mucho.
* `--preset generalizar` amplía tono, saturación, escala y perspectiva, y suma
  mixup/cutmix. Está pensado para que el detector no se apoye en el color exacto
  de las naranjas pintadas ni en la distancia exacta de este montaje.

Lo que ningún aumento sustituye: **fotos de las naranjas que realmente van a
pasar**, de las tres cámaras, con la cinta andando, incluidos los casos en que
YOLO falla y fotogramas sin fruta como negativos.

## 7. Qué queda sin resolver

* Asociación entre cámaras. El seguimiento de `BeltSelector` ocurre en la cámara
  principal y resuelve los duplicados ahí, pero cuando pasan dos naranjas juntas en
  el mismo fotograma no se sabe qué caja de las cámaras secundarias corresponde a
  cuál fruta: esas vistas quedan marcadas en `vistas_ambiguas`.
* El flujo en vivo de `paired_capture` sigue usando el modo de ráfaga anterior.
  `BeltSelector` se valida primero con `src.diagnostico_cinta` sobre video grabado;
  cambiar la captura en vivo sin esa medición es ir a ciegas.
* Conteo de pérdidas y duplicados a distintas velocidades de cinta.
* Medición en Raspberry Pi (FPS, latencia, RAM, temperatura).
* El contrato con E2 sigue siendo de una imagen por turno y no combina las
  vistas de una misma fruta.
