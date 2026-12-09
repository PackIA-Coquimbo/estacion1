# Puesta en marcha de la Estación 1

Orden a seguir el día de la prueba, desde enchufar las cámaras hasta entregar a
E2. Cada paso depende del anterior: si uno falla, no sirve saltar al siguiente.

**Montaje:** la cinta trae **una naranja a la vez**, se detiene **4 segundos** y
pasa la siguiente. En esos 4 segundos la estación debe conseguir una vista válida
de cada una de las tres cámaras y entregar la mejor de cada una.

---

## 1. Identificar los índices de las cámaras

```powershell
.\.venv\Scripts\python.exe -B -m src.probe_cameras 0 1 2 3
```

Los índices de Windows cambian al reconectar. Anota cuál es cuál **antes** de
seguir; si los confundes, las vistas quedan etiquetadas con la cámara equivocada
y E2 recibe datos cruzados sin que nada falle visiblemente.

## 2. Ensayo completo de la estación

Este es el paso que decide si estás listo. Abre las tres cámaras, mide y corre
ciclos reales de 4 segundos con el modelo verdadero, sin publicar nada:

```powershell
.\.venv\Scripts\python.exe -B -m src.preparar_estacion --camera 0 --camera-2 1 --camera-3 2 --ciclos 3 --informe logs/ensayo.json
```

Termina en **ESTACIÓN LISTA** o **ESTACIÓN NO LISTA**, con qué cambiar en cada
caso. Los problemas típicos y su causa real:

| Lo que dice | Qué pasa de verdad |
|---|---|
| `no abre` | Índice equivocado, o cámara no enchufada |
| `abre pero no entrega fotogramas` | Ancho de banda USB: tres flujos no caben en un controlador |
| `entrega YUYV en vez de MJPG` | Sin compresión el ancho de banda se multiplica; tumba a la tercera |
| `fotogramas negros` | Falta luz, o exposición demasiado corta |
| `se usó 848×480` | No cupieron las tres a 1280×720; funciona, pero con menos resolución |
| ciclo sobre 4 s | La naranja ya se fue cuando terminas |

**Si es ancho de banda USB**, en orden de efectividad: reparte las cámaras entre
controladores distintos (puertos de lados opuestos del equipo, o un hub con
alimentación propia), luego baja la resolución. Dos cámaras en el mismo hub pasivo
casi siempre pelean entre sí.

## 3. Fijar exposición, foco y balance

La naranja está quieta, así que el arrastre no es el problema; lo que importa es
que las tres cámaras vean **el mismo color** y no recalibren entre naranjas. Con
autofoco y balance automáticos, la cámara cambia los dos entre una fruta y otra y
la confianza del modelo se vuelve errática.

```powershell
.\.venv\Scripts\python.exe -m src.paired_capture --timed-cycle --lot Prueba_001 ^
  --camera 0 --camera-2 1 --camera-3 2 --multi-fruta ^
  --sin-autofoco --foco 25 --sin-balance-auto --balance-blancos 4600 --buffer 1
```

Al abrir, cada cámara informa qué aceptó el driver. Si sale `(rechazado)`, esa
propiedad **no quedó fijada**: no sirve de nada anotar el valor.

`--multi-fruta` es una red de seguridad: cuando la naranja siguiente empieza a
asomarse por el borde, sin esa opción el fotograma se rechaza entero con
`varias_frutas_en_zona`. Con ella se queda con la que está completa y centrada.

## 4. Comprobar el transporte por la LAN

Antes de intentar una entrega real:

```powershell
.\.venv\Scripts\python.exe -B -m src.verificar_red --canal \\192.168.0.20\packia\canal --host 192.168.0.10:8000
```

Prueba la ruta real con datos del tamaño real: crea `estacion2_inbox`, escribe,
hace el reemplazo atómico, lee de vuelta, toma el lock y mide cuánto tarda. Sobre
un recurso de red el reemplazo atómico **no está garantizado**; si falla, E2 puede
leer un archivo a medio escribir y eso es peor que no entregar.

Esto solo prueba el transporte. Que E2 acepte el contrato es otra cosa.

### La pregunta que hay que cerrar con los otros equipos

No está definido si las imágenes van **directo a E2** o **a E5 y E5 las reparte**.
Afecta al código, así que conviene preguntarlo temprano:

- **Directo a E2 por carpeta compartida:** E2 comparte una carpeta, tú apuntas
  `--channel` a la ruta UNC. No requiere código nuevo.
- **Vía E5 por HTTP:** ya existe `src/send_e5.py` (POST a `/api/v1/ingest/e1` y
  `/api/v1/ingest/e1/imagen`, contrato v3, con recibos para no duplicar fruta).
  Falta que E5 confirme si acepta reenviar a E2 y con qué contrato.

Lo que no conviene es dejarlo para el momento de la prueba: son dos integraciones
distintas y ninguna está confirmada todavía.

## 5. Entregar a E2

```powershell
.\.venv\Scripts\python.exe -m src.paired_capture --timed-cycle --lot Prueba_001 ^
  --camera 0 --camera-2 1 --camera-3 2 --multi-fruta --channel \\192.168.0.20\packia\canal
```

Revisa que el manifiesto traiga `capture_complete: true` y las tres vistas. Con
menos de tres, el paquete va incompleto y E2 lo rechaza.

---

## Si sobra tiempo: mejorar el modelo

Estas dos cosas no son para el día de la prueba, pero son lo que de verdad mejora
la detección con naranjas distintas a las del entrenamiento.

**Etiquetar el dataset.** Están importadas las vistas de M01–M05 y los negativos
(fondo vacío, herramienta, mano), todas sin revisar. Hasta que no se etiqueten no
se puede entrenar un modelo nuevo ni medir el umbral:

```powershell
.\.venv\Scripts\python.exe -m src.train_detector label
```

**Medir el umbral en vez de elegirlo.** El 0,55 actual es un valor puesto a mano,
y en la medición del 4 de diciembre una vista quedó en 0,335–0,351 con **0/14**
detecciones aceptadas frente a otra con 0,719–0,750 y 14/14:

```powershell
.\.venv\Scripts\python.exe -m src.train_detector evaluate --data dataset_naranjas/v2/data.yaml ^
  --model models/naranjas_artificiales.pt --barrido --min-recall 0.95
```

La columna que decide es `fotos s/det`: una naranja que ninguna cámara detecta no
llega a E2.

---

## Lo que esto no resuelve

* Que E2, E5, E3 y E6 acepten los contratos. Cada integración necesita al otro
  equipo presente.
* La calidad del modelo con naranjas naturales. El modelo propio se entrenó con
  piezas artificiales pintadas y **no hay ningún ejemplar natural medido**.
* Qué pasa si la cinta no respeta los 4 segundos. El ciclo asume ese presupuesto.
