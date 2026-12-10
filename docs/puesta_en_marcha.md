# Puesta en marcha de la Estación 1

Orden a seguir el día de la prueba, desde enchufar las cámaras hasta que las
tres fotos salgan hacia E5, que es quien reparte a E2. Cada paso depende del anterior: si uno falla, no sirve saltar al siguiente.

**Montaje:** la cinta trae **una naranja a la vez**, se detiene **4 segundos** y
pasa la siguiente. En esos 4 segundos la estación debe conseguir una vista válida
de cada una de las tres cámaras y entregar la mejor de cada una.

---

## 0. Cómo ejecutar

El intérprete del proyecto está en `..\.venv_revision\Scripts\python.exe`, una
ruta **relativa**: solo funciona si la consola está parada en la carpeta del
proyecto. Para evitar ese tropiezo hay lanzadores `.bat` que se ubican solos:

```
escanear_camaras.bat --hasta 5
preparar_estacion.bat --camera 1 --camera-2 2 --camera-3 3 --ciclos 0
verificar_red.bat --host 192.168.0.10:8000
```

Se pueden ejecutar desde cualquier carpeta o con doble clic. Si prefieres la
consola, primero `cd` a la carpeta del proyecto:

```powershell
cd "C:\Users\javic\Desktop\CámaraIA\estacion1"
..\.venv_revision\Scripts\python.exe -B -m src.escanear_camaras --hasta 5
```

## 1. Identificar los índices de las cámaras

Los índices de Windows cambian al reconectar, y **la webcam integrada del notebook
ocupa uno**. Cuando una cámara no entrega imagen, OpenCV dice siempre lo mismo
(`can't grab frame`) para causas muy distintas, así que primero hay que separarlas:

```
escanear_camaras.bat --hasta 5 --informe logs/escaneo.json
```

Prueba cada índice **de a uno** —sin competencia por el USB— con DirectShow, MSMF
y automático, con y sin MJPG. Por cada índice dice una de estas:

| Resultado | Qué significa |
|---|---|
| `SIRVE con dshow+mjpg` | Esa cámara está bien con ese backend |
| `abre pero NO entrega fotogramas` | Ese índice no es una cámara real; MSMF abre dispositivos fantasma |
| `entrega solo fotogramas NEGROS` | Tapa puesta, falta de luz, o la toma otra aplicación |
| `no abre con ningún backend` | No hay nada en ese índice |

Termina indicando qué pasarle a la estación, por ejemplo `--backend dshow
--sin-mjpg`. Si una cámara funciona sola pero las tres juntas no, eso es ancho de
banda USB y se ve en el paso siguiente.

Después, para confirmar cuál índice es cuál posición física, el ensayo guarda una
foto de cada cámara en `logs/muestras`: la que vea la sala en vez de la pista es la
del notebook. Anótalo antes de seguir — si los confundes, las vistas quedan
etiquetadas con la cámara equivocada y E2 recibe datos cruzados sin que nada falle
visiblemente.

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

## 4. La red: router, no solo switch

Según la [guía de integración de E5](https://github.com/PackIA-Coquimbo/estacion5/blob/main/docs/integracion/guia-api-e5.md),
la línea usa un router TP-Link en `192.168.0.1`; el switch solo agrega puertos y
no se configura. Direcciones planificadas:

| Equipo | IP | Estado |
|---|---|---|
| Router | `192.168.0.1` | Configurado |
| E5 (Raspberry Pi) | `192.168.0.10` | Reserva DHCP anotada |
| **E1 (este PC)** | **`192.168.0.11`** | **Planificada; falta registrar la MAC en el router** |
| E2 | `192.168.0.12` | Planificada |

Deja el equipo en DHCP y pide que reserven `192.168.0.11` por MAC en el router.
No fijes una IP manual que pueda estar ocupada. Después comprueba:

```powershell
ping 192.168.0.10
.\.venv\Scripts\python.exe -B -m src.verificar_red --host 192.168.0.10:8000
```

E5 avisa en su propia guía que su Pi puede no estar operativa: al 27 de noviembre
tenían la microSD dañada y la instalación pendiente de repetir. Que su API
funcione en un computador de desarrollo no prueba que la Pi responda.

## 5. Dos destinos distintos, no uno

Esto es lo que más confusión causa, así que conviene tenerlo claro:

| Destino | Qué va | Cómo | Obligatorio |
|---|---|---|---|
| **E5** | El JSON de la lectura, y **opcionalmente** una imagen | HTTP | Sí, el JSON |
| **E2** | **Las tres fotos** | Carpeta compartida | Sí |

**E5 no reenvía las fotos a E2.** Su guía lo dice explícitamente: *«los flujos
propios entre estaciones (por ejemplo, imagen E1→E2) se mantienen aparte»* y *«este
flujo adicional a E5 no reemplaza el mecanismo que E1 use para compartir la imagen
con E2»*. En su código no hay ninguna lógica de reenvío. E5 es trazabilidad:
consolida lecturas por fruta para que E4 decida y para su panel.

### 5.1 Lectura a E5 (HTTP)

```powershell
.\.venv\Scripts\python.exe -m src.send_e5 --watch --lot Prueba_001 --base-url http://192.168.0.10:8000
```

Sube el JSON v3 de cada captura completa y **una** imagen de trazabilidad (la más
nítida). `--vistas todas` sube una por cámara, pero no hace falta: E5 conserva
solo las 500 imágenes más recientes —con tres por fruta se agota tres veces más
rápido— y no guarda de qué cámara viene cada archivo.

Respuestas de E5: `201` con `duplicado: false` es entrega nueva; `duplicado: true`
es un reintento exacto, no un error. `422` es estructura o timestamp inválido,
`409` es `id_fruta` ya asociado a otro lote, `404` al subir imagen significa que
la fruta no se registró antes.

### 5.2 Las tres fotos a E2 (carpeta compartida)

**Esto ya funciona sin cambiar código en ninguna de las dos estaciones.** El
listener de E2 (`src/station_listener.py`) acepta `--shm-dir` para leer de
cualquier carpeta, y `--expected-photos` ya viene en **3**. Su convención de
nombres, `<uid>-<naranja>.<foto>.jpg`, es exactamente la que escribe el protocolo
agrupado de aquí. E2 deja el resultado en `estacion2_results/`, que es lo que este
emisor espera.

Lo único que falta es que **ambos equipos vean la misma carpeta**. Como E2 corre
en una Raspberry Pi que está siempre encendida, lo natural es que la comparta
ella (Samba) y que este PC la monte:

```powershell
net use Z: \\192.168.0.12\canal /persistent:yes
.\.venv\Scripts\python.exe -B -m src.verificar_red --canal Z:\
```

En E2, en `/etc/default/estacion2`:

```
E2_ARGS=--shm-dir /ruta/compartida --expected-photos 3
```

Y aquí, el emisor:

```powershell
.\.venv\Scripts\python.exe -m src.send_e2 --watch --protocol grouped --channel Z:\
```

El `verificar_red --canal` del paso anterior no es opcional: el protocolo depende
de `os.replace` atómico, y sobre un recurso de red eso **no está garantizado**. Si
falla, E2 puede leer una imagen a medio escribir, que es peor que no entregar.

## 6. Comprobar que el paquete salió completo

Revisa en `salidas_estacion2/` que cada manifiesto traiga `capture_complete: true`
y las tres vistas. Con menos de tres, el emisor no lo sube: E5 solo recibe
capturas completas, y una naranja a medio fotografiar es peor que una ausente.

### Si en vez de E5 terminan entregando directo a E2

Existe `src/send_e2.py --protocol grouped`, pero su transporte es una **carpeta
compartida**: E1 escribe en `estacion2_inbox` y espera la respuesta de E2 en
`estacion2_results`. Funciona en el mismo equipo. Sobre un recurso de red hay que
comprobar antes que el reemplazo atómico aguante, porque si no E2 puede leer un
archivo a medio escribir:

```powershell
.\.venv\Scripts\python.exe -B -m src.verificar_red --canal \\192.168.0.20\packia\canal
```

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
