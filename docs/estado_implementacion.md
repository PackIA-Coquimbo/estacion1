# Estado de E1 al 4 de diciembre de 2026

## Cambios implementados

El ciclo nuevo prepara el detector antes de recibir una fruta y utiliza tres
lectores independientes, una cola de inferencia acotada y escritura en segundo
plano. Selecciona una imagen por cámara, conserva el ID en reintentos y solo sella
paquetes completos preparados dentro del presupuesto local. Un intento fallido
guarda evidencias. La pérdida momentánea de detección no crea otra fruta.

La recolección de datos no ejecuta YOLO. Permite guardar originales, incluidos
fondos vacíos, con revisión humana posterior. La exportación separa por ejemplar
y el entrenamiento incorpora opciones conservadoras para CPU. No se promovió
un nuevo modelo ni se modificaron los dos pesos existentes.

La entrega agrupada usa el protocolo presente en E2, conserva identidades y
comprueba su resultado completo. El bloqueo del canal usa el sistema operativo.
La señal de cinta es un adaptador local de prueba; el JSON para E6 se prepara en
disco, sin transmisión real. No se modificaron repositorios de otras estaciones.

## Evidencia disponible

| Verificación | Resultado | Alcance |
|---|---|---|
| Suite original antes de cambios | 42 pruebas aprobadas | Base E1 `5a5ae09` |
| Suite actual | 79 pruebas aprobadas en 29,788 s | Windows, Python 3.14.5 |
| Dependencias | `pip check` sin incompatibilidades | Entorno de revisión CPU |
| Simulación integral | 30 identidades, 27 paquetes completos, 3 fallos inyectados | Detector, reloj y clasificador sintéticos |
| Entrega simulada E2 | 27 resultados agrupados, 0 reenvíos en segundo barrido | Copia del receptor E2 `1901d1e`, configurado para 3 fotos |
| Repetición real de tres imágenes guardadas, confianza 0,55 | 2 vistas válidas, `INCOMPLETE`, 3494,106 ms | Primera cámara rechazada por confianza baja |
| Repetición de esas imágenes, confianza 0,45 de prueba | 3 vistas, `READY`, 3291,815 ms | Detector real, sin adquisición USB |

Los registros completos permanecen fuera de Git en la carpeta de revisión local
y en `logs/`. El resumen reproducible de la simulación se conserva en
[`resultados_simulacion.json`](resultados_simulacion.json). Las 30 identidades de
esa prueba son artificiales: **cero ejemplares físicos medidos**. Los tres fallos
se introdujeron deliberadamente cada diez ciclos. No interpretar 27/30 como tasa
de detección real ni como cumplimiento de la meta física del 95 %.

En la repetición con archivos, preparar el detector tomó 3,09–3,18 s antes de
iniciar el reloj del ciclo. Una prueba inicial sin esa preparación agotó la
ventana de inferencia; motivó el calentamiento previo implementado. Los tiempos
de repetición incluyen procesamiento y preparación locales, no lectura USB,
señal de parada física, transporte ni inferencia del modelo real E2.

La confianza predeterminada permanece en **0,55**. La prueba con 0,45 recuperó una
vista conocida, pero no había negativos para medir falsos positivos. No justifica
bajar el umbral de producción. También se probaron seis vistas históricas
conocidas: el detector genérico aceptó 1/6 y el propio 4/6 con confianza 0,55.
Es un diagnóstico sobre ejemplos conocidos, no una estimación de precisión.

## Límites y siguiente validación

El 4 de diciembre se probaron **dos webcams USB** en el montaje final de la
estación 6, índices 1 y 2. Ambas entregan 1280 × 720, pero pueden mostrar negro
durante los primeros 3–5 segundos de apertura. La apertura concurrente falló de
forma intermitente; al estabilizar la primera antes de iniciar la segunda se
obtuvieron 14 fotogramas por cámara en dos segundos, aproximadamente 6,5–6,9
fotogramas muestreados por segundo. Es una sola pieza artificial inmóvil, no una
validación estadística.

Con el modelo propio y umbral 0,55, la primera vista tuvo confianza entre 0,335
y 0,351 y **0/14** detecciones aceptadas; la segunda, entre 0,719 y 0,750 y
**14/14**. Cuando no hay detección, el filtro calcula métricas sobre el cuadro
completo; no debe interpretarse como aprobación del recorte de fruta. En una
imagen de control, al probar temporalmente el umbral 0,30, el modelo localizó
la pieza de la primera cámara con confianza 0,335 y el recorte pasó nitidez,
brillo y contraste. El problema observado apunta a la confianza del detector
en esa vista. No se redujo el umbral operativo por falta de negativos. El
diagnóstico se reproduce con `tools/calibrar_dos_camaras.py`; sus fotografías
y reporte detallado quedan en `logs/`, fuera de Git.

El modo temporizado de entrega sigue exigiendo tres vistas y el receptor E2
agrupado debe configurarse para tres. Con solo dos puertos USB disponibles,
falta acordar si el equipo añadirá un concentrador alimentado y una tercera
cámara o si E2 aceptará dos vistas. La herramienta diagnóstica de dos cámaras
no publica paquetes para E2 ni afirma cumplimiento del ciclo de producción.

En la sesión siguiente, la cinta vacía, una herramienta de mango rojo y una
mano dentro de la zona produjeron **0 falsas detecciones en 84 fotogramas**
(28 por escena) con un umbral exploratorio de 0,30. Las tres escenas se
comprobaron visualmente. Es una muestra breve con una luz y un montaje; no
demuestra ausencia general de falsos positivos.

Una pieza fija identificada como M01 se ensayó con las dos USB y el umbral
operativo 0,55. El ciclo recibió ocho candidatas por cámara, seleccionó una
foto válida por cada una y preparó dos JPG de 480 × 640 con SHA-256 correcto
en **3034,75 ms**. Sus confianzas elegidas fueron 0,8853 y 0,9169. Una ráfaga
adicional de dos segundos aprobó 14/14 fotogramas por cámara. El paquete quedó
`INCOMPLETE` por ausencia deliberada de la tercera cámara; no se publicó a E2.
Son medidas de **una sola pieza física** en esta sesión, no una tasa de éxito
generalizable. El script `tools/ensayar_ciclo_dos_usb.py` reproduce el ensayo.

Como prueba de carga de tres entradas, se repitió el ciclo con tres archivos
de M01: dos vistas reales y una **segunda toma de la primera webcam**. El modelo
preparado seleccionó 7, 6 y 6 candidatas por cámara lógica y produjo `READY`
en **3233,995 ms**. Comprueba procesamiento y escritura de tres entradas bajo
ese escenario; no demuestra velocidad de una tercera cámara USB ni tres ángulos
independientes. No se envió ese paquete de ensayo a E2.

En cinco piezas físicas distintas (M01–M05), cada intento de cuatro segundos
produjo **una vista válida por webcam**, sin rechazos entre las 111 candidatas
evaluadas. El promedio de preparación fue **3033,088 ms**, con máximo
**3080,893 ms**. Las ráfagas de control aportaron 14/14 vistas válidas por
cámara para cada pieza. La confianza seleccionada más baja fue 0,6207 en M04;
M03 obtuvo 0,6618 en su ángulo más difícil. Las cinco capturas permanecen
`INCOMPLETE` por la tercera webcam ausente y **0/5 paquetes** se entregaron a
E2. No se utiliza 5/5 para afirmar la meta de 95 %: hacen falta 30 naranjas
independientes del entrenamiento y la tercera cámara o un nuevo contrato E2.

En diez fotogramas representativos de M01–M05, el detector genérico
`yolov8n.pt` localizó 3/10 y el propio 10/10 al umbral 0,55. Es una
comparación exploratoria con cinco piezas de prueba, no una evaluación
independiente de modelos ni una medida para fruta natural.

Se importaron 6 vistas de cada una de M01–M05, más 6 del fondo vacío, 6 de
la herramienta y 6 de la mano en `dataset_naranjas/raw/`,
con grupos distintos y `reviewed: false`. Ninguna se ha etiquetado, exportado
ni utilizado para entrenar. El exportador ahora reserva imágenes positivas en
los conjuntos de entrenamiento, validación y prueba aunque existan grupos
que solo contienen negativos. Falta revisión humana de todos los recuadros.

Para la vista débil de la pieza anterior, bajar experimentalmente el umbral a
0,30 recuperó 14/14 fotogramas guardados, pero ese contraste utiliza el mismo
ejemplar y el fondo vacío anterior. No justifica cambiar el valor de producción.

Faltan la tercera cámara y más piezas para calibrar exposición, enfoque,
orientación, umbrales y cantidad efectiva de candidatas. Faltan negativos más
variados y al menos
30 ejemplares independientes del entrenamiento. La entrega con el modelo real
E2 y la sincronización E6 necesitan una sesión conjunta. Si las estaciones usan
equipos distintos, todavía debe acordarse el transporte.

El modo temporizado es optativo mediante `--timed-cycle`; no se atribuyen sus
garantías a la captura clásica. El sello y la telemetría final se escriben después
del punto de preparación medido. El presupuesto local no constituye una garantía
de tiempo real estricto desde la parada física. Véanse
[integración](integracion.md) y [validación física](validacion_fisica.md).

## Relación con el calibre de E3 y trazabilidad E5

Las fotos aportadas por el equipo muestran en E3 la fruta en la cinta, un
diámetro de **61,2 mm**, calibre **mediano** y contadores por tamaño. El
[repositorio de E3](https://github.com/PackIA-Coquimbo/estacion3) confirma
que ellos detectan el contorno, calibran píxeles a milímetros y deciden el
calibre. E1 no debe copiar ese resultado desde su propio recorte: sus vistas
no están calibradas para medir diámetro físico.
E3 combina varias mediciones por fruta con una mediana; en E1 la operación
equivalente es evaluar una ráfaga y conservar una foto por cámara, ya
implementada. El modelo de segmentación de E3 podría estudiarse como
comparador futuro, pero sus pesos responden a otra cámara, otra vista y otra
tarea. No se sustituyeron los pesos de E1 sin una prueba sobre el montaje E1.

La integración más importante es conservar la identidad. Según la
[propuesta de E3](https://github.com/PackIA-Coquimbo/estacion3/blob/main/docs/cambios_e5_y_estaciones.md),
E3 busca en E5 la fruta más antigua registrada por E1 que todavía no tiene
lectura E3. E1 ya mantenía el mismo `id_fruta` durante reintentos y lo incluía
en el paquete E2; faltaba registrar la lectura en E5. Se añadió
`src.send_e5`, un proceso optativo que toma solo capturas `READY`, envía el
JSON v3 de E1 y después una fotografía a E5. Congela el mensaje, verifica
la respuesta y guarda recibos para reintentar en orden. Sus pruebas son
locales con emisores simulados: **no se ha contactado la API física de E5**.
En la interfaz E1 se separó el panel de estado de las vistas de cámara y se
muestran la fruta, el lote, el tiempo del ciclo y conteos de esta sesión.

Las salidas y evidencias antiguas dejaron de estar versionadas para que una
instalación nueva no envíe ejemplos históricos. Se conservaron físicamente en
este puesto y se verificó su contenido contra la copia inicial. Los dos modelos
también se conservaron sin cambios. La auditoría de etapa 1 es un documento
histórico del comportamiento anterior.
