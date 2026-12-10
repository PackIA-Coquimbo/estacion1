# Puesta en marcha de la Estación 1

Orden a seguir el día de la prueba, desde enchufar las cámaras hasta que las
tres fotos salgan hacia E5, que es quien reparte a E2. Cada paso depende del anterior: si uno falla, no sirve saltar al siguiente.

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

Antes de intentar una entrega real, comprueba que alcanzas a la Estación 5:

```powershell
.\.venv\Scripts\python.exe -B -m src.verificar_red --host 192.168.0.10:8000
```

Si no responde: equipo apagado, fuera de la red del switch, o firewall de Windows
cerrado en ese puerto. El switch en sí no se comprueba ni se configura — solo
transporta paquetes.

## 5. Entregar: dos procesos, no uno

El flujo acordado es **E1 → E5 (hub) → E2**. La captura y el envío corren por
separado a propósito: así la captura nunca se queda esperando la red y pierde la
ventana de 4 segundos.

**Terminal 1 — captura.** Escribe las tres vistas y el manifiesto en
`salidas_estacion2/`:

```powershell
.\.venv\Scripts\python.exe -m src.paired_capture --timed-cycle --lot Prueba_001 ^
  --camera 0 --camera-2 1 --camera-3 2 --multi-fruta ^
  --sin-autofoco --foco 25 --sin-balance-auto --balance-blancos 4600 --buffer 1
```

**Terminal 2 — envío a E5.** Vigila la carpeta y sube cada naranja completa:

```powershell
.\.venv\Scripts\python.exe -m src.send_e5 --watch --lot Prueba_001 ^
  --base-url http://192.168.0.10:8000 --vistas todas
```

`--vistas todas` sube **una foto por cámara**, que es lo que E2 necesita. Antes el
emisor subía solo la más nítida, que alcanzaba cuando E5 solo alimentaba su panel
de trazabilidad y no reenviaba a E2.

Cada imagen viaja con un campo `camara` para que E2 sepa de cuál viene. El envío
lleva comprobantes por vista: si se corta a mitad, al reintentar sube solo lo que
faltaba y nunca registra la misma fruta dos veces.

### Lo que hay que confirmar con la Estación 5

Son dos preguntas concretas, y conviene hacerlas antes de la primera entrega real:

1. **¿Su endpoint acepta tres imágenes para una misma fruta?** El contrato v3 se
   probó con una. Si rechaza la segunda, el emisor falla nombrando la cámara y
   diciendo exactamente esto; nada se pierde, pero el lote se detiene.
2. **¿Reenvían las tres vistas a E2, o solo registran?** Si solo registran, E2 no
   va a recibir nada y hay que acordar la ruta directa.

El emisor acepta como acuse cualquier 200, 201 o 202. Si la respuesta trae
`id_lote` o `id_fruta`, deben coincidir con lo enviado: un acuse que corresponde a
otra fruta se rechaza en vez de darse por bueno.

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
