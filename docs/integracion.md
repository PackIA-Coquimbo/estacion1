# Contrato E1, E2 y señal de cinta

## Lo implementado con E2

Referencia revisada: [E2 `1901d1e`](https://github.com/PackIA-Coquimbo/estacion2/commit/1901d1ea6407c75146ceab6a97467b4c385d2c94).
La fixture `tests/fixtures/e2_current_reference.py` conserva las clases y funciones
relevantes de ese receptor, con dependencias de modelo y estaciones externas
sustituidas para pruebas locales. No ejecuta el modelo real E2 ni mueve servos.

`src.send_e2 --protocol grouped` publica en la misma carpeta que usa el receptor:

```text
canal/
  estacion2_inbox/
    <capture_id>-1.json
    <capture_id>-1.1.jpg
    <capture_id>-1.2.jpg
    <capture_id>-1.3.jpg
  estacion2_results/
    <capture_id>-1.json
```

El primer número representa la fruta y el segundo, la vista. El JSON auxiliar
incluye `id_lote` e `id_fruta`. El receptor E2 debe esperar **tres** imágenes
(`--expected-photos 3`); su configuración original espera dos. Las fotos se
preparan primero en una zona temporal y se renombran individualmente al inbox.
La disponibilidad conjunta depende de que el receptor espere las tres.

E1 verifica las huellas locales de imágenes y el sello del paquete antes de
publicar. Para confirmar exige `station_id: 2`, el `orange_id` esperado, lote y
fruta correctos, `complete: true`, `photos_count: 3`, `expected_photos: 3` y los
tres nombres esperados. La respuesta actual de E2 no incluye hashes: no es una
confirmación criptográfica extremo a extremo.

Los comprobantes, reservas por fruta y estados pendientes se guardan bajo
`salidas_estacion2/.e2_*`. Impiden cambiar de captura o protocolo silenciosamente
para una misma fruta. Tras un timeout se reconcilia el resultado pendiente sin
volver a publicar las fotos. Si una caída deja una publicación ambigua y no hay
resultado verificable, se conserva para revisión manual. E2 no ofrece deduplicación
persistente propia; por eso no se promete entrega exactamente una vez ante
cualquier caída. No eliminar sus resultados antes de la confirmación E1.

El protocolo anterior `legacy` sigue disponible por compatibilidad y usa
`estacion_frame.jpg`, `estacion_manifest.json`, `estacion_trigger.txt`,
`estacion_result.json` y `estacion_ack.txt`. La identidad ahora se escribe en el
manifiesto que E2 sí lee. Procesa las vistas individualmente, no como un único
conjunto. No usarlo para demostrar clasificación agrupada.

## Señal de cinta: adaptador local de prueba

No se inventó una API E6 ni se modificó su repositorio. Se puede ensayar la
orquestación con un evento local de cinta detenida:

```powershell
.\.venv\Scripts\python.exe -m src.cycle_trigger --directory logs/eventos_prueba --lot Ensayo_001 --fruit N001 --event-id parada_001
.\.venv\Scripts\python.exe -m src.paired_capture --timed-cycle --lot Ensayo_001 --camera 0 --camera-2 1 --camera-3 2 --trigger-dir logs/eventos_prueba
```

El evento declara `simulation_only: true`, versión 1, tipo `conveyor_stopped`,
`event_id`, `lot_id` y `fruit_id`. Un registro durable evita repetir el mismo
evento; reintentar una fruta fallida requiere otro `event_id`, conservando
`fruit_id`. No iniciar dos consumidores sobre la misma bandeja de eventos.
La señal no debe llegar hasta que el detector esté preparado.

El reloj de cuatro segundos empieza cuando E1 consume el evento, no en el flanco
físico del motor. Hay que acordar con E6 confirmación de cinta detenida, latencia
de transporte, identificación de la fruta y qué hacer al expirar el plazo.
No asumir que la cinta puede reanudarse solo porque terminó la ráfaga.

## Resultado preparado para E6

Cada intento escribe `result_e6.json`. Es un archivo local, **no un mensaje
enviado a E6**. `src.telemetry.validate_result` valida su estructura.

| Campos | Tipo y significado |
|---|---|
| `station_id`, `timestamp` | Entero 1 y fecha ISO UTC |
| `lot_id`, `fruit_id`, `capture_id` | Identidad estable del lote y fruta; intento único |
| `capture_status`, `capture_complete` | `READY` o `INCOMPLETE`, y booleano de paquete válido dentro del presupuesto |
| `camera_count`, `expected_images`, `valid_images` | 3 configuradas, 3 esperadas, de 0 a 3 válidas |
| `images` | Una entrada por cámara, incluso si falta su imagen |
| `missing_cameras`, `rejection_reasons` | Cámaras sin vista seleccionada y conteos de motivos |
| `latency_*_ms` | Milisegundos de adquisición, detección acumulada, selección, guardado y total |
| `delivery_status` | `not_ready`, `pending`, `sending`, `delivered` o `needs_review` |
| `model_version` | Nombre de pesos y prefijo de su SHA-256 |

Cada entrada de `images` informa `camera_id`, número externo, nombre, validez,
posición, dimensiones, candidatas, descartes, índice seleccionado, confianza,
nitidez, brillo, contraste y puntaje. Los valores no disponibles son `null`.
La confianza está entre 0 y 1, el puntaje de calidad entre 0 y 100, dimensiones
en píxeles y brillo en escala 0–255. La nitidez depende del Laplaciano y no es
un porcentaje de calidad. No se incluyen etiquetas de condición de la naranja.

Las fases se solapan: **no sumar** los tiempos parciales para obtener el total.
El total abarca desde el inicio local hasta preparar y publicar JPG y manifiesto.
La escritura del sello final y del archivo de telemetría ocurre después de ese
punto medido. Por eso no se afirma tiempo real estricto ni entrega E2 en cuatro
segundos. El envío E2 transcurre aparte.

## Acuerdos pendientes

Confirmar tres vistas por naranja con E2, montaje y resolución, configuración
real del receptor y ubicación de procesos. Si se separan equipos, acordar un
transporte explícito con identidad, imágenes, confirmación, deduplicación y
recuperación. HTTP multipart sería una opción a evaluar, no código existente.
Con E6 falta fijar la señal real de parada, el contrato de resultado y el
comportamiento de la cinta ante un intento incompleto.

## Registro en E5 para que E3 conserve la identidad

La [interfaz de E3](https://github.com/PackIA-Coquimbo/estacion3) muestra la
medida en milímetros, el calibre y los conteos por categoría. Esa medida es
responsabilidad de E3: E1 selecciona fotos nítidas y mantiene la identidad de
la pieza, pero no convierte píxeles de sus webcams a milímetros.

E3 consulta a E5 la siguiente fruta registrada por E1 que aún no tiene medida
de E3. Su [acuerdo de integración](https://github.com/PackIA-Coquimbo/estacion3/blob/main/docs/cambios_e5_y_estaciones.md)
requiere un `id_fruta` por pieza física, registros en orden y cambio de lote
solo con la cinta vacía. Una captura repetida conserva `id_fruta` y cambia
`id_captura`. La interfaz de E1 ahora muestra lote, fruta, estado del ciclo,
cámaras utilizables y conteos de capturas listas e incompletas **de esta
sesión**; no muestra el calibre de E3 ni afirma que E2/E5 ya recibieron algo.

`src.send_e5` publica, por separado del envío a E2, el
[contrato v3 de E5 para E1](https://github.com/PackIA-Coquimbo/estacion5/blob/main/docs/formato_datos/E1.json):
`POST /api/v1/ingest/e1` con `id_lote`, `id_fruta`, `estacion`, `timestamp`
con zona y tres datos (`validez_imagen`, `estado_captura`, `posicion_correcta`).
Después sube a `/api/v1/ingest/e1/imagen` la vista seleccionada de mayor
nitidez. No envía capturas incompletas; comprueba el sello READY de tres
vistas, la huella SHA-256 y la identidad de la respuesta. Congela el mismo
JSON con su `timestamp` antes del primer POST, deja constancia local de cada
etapa y lo reintenta sin inventar otro `id_fruta`. Procesa las capturas por
fecha del manifiesto; un error detiene la cola para no adelantar otra fruta.

Para iniciarlo **solo cuando E5 esté disponible** y el lote esté limpio:

```powershell
.\.venv\Scripts\python.exe -m src.send_e5 --lot LOTE-2026-12-A --base-url http://192.168.0.10:8000 --watch
```

La URL es un ejemplo de la guía de E5, no una dirección comprobada en la red
actual. El proceso no se inicia automáticamente. Debe permanecer activo junto
al capturador; E2 conserva su emisor aparte. Si solo se desea comprobar el
registro JSON, `--without-image` omite la foto del dashboard E5. Los recibos
quedan en `salidas_estacion2/.e5_receipts/`, fuera de Git. Los ID iniciales
`N001` o `M-0001` son ejemplos: para una ejecución real el equipo debe usar
un ID único también respecto de otros lotes, con número de ancho fijo, y
pasarlo con `--fruit`. E5 rechaza el mismo ID en dos lotes diferentes.

Una fruta con captura `INCOMPLETE` no se registra en E5. Hasta acordar un
protocolo de fallas con E6 y E3, la pieza debe permanecer detenida para
reintentar con el mismo `id_fruta`; si la cinta la deja pasar, E3 podría
asignar su medida a la siguiente fruta. Falta probar físicamente E1→E5→E3
con la API real, la cinta y relojes sincronizados. E3 ha probado su asociación
con E5 mediante simulación, no con este emisor de E1.
