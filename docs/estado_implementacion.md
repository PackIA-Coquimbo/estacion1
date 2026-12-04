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
| Suite final | 72 pruebas aprobadas en 16,725 s | Windows, Python 3.14.5, sin cámaras |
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

Faltan cámaras, piezas y cinta para calibrar exposición, enfoque, orientación,
umbrales y cantidad efectiva de candidatas. Falta ensayar negativos y al menos
30 ejemplares independientes del entrenamiento. La entrega con el modelo real
E2 y la sincronización E6 necesitan una sesión conjunta. Si las estaciones usan
equipos distintos, todavía debe acordarse el transporte.

El modo temporizado es optativo mediante `--timed-cycle`; no se atribuyen sus
garantías a la captura clásica. El sello y la telemetría final se escriben después
del punto de preparación medido. El presupuesto local no constituye una garantía
de tiempo real estricto desde la parada física. Véanse
[integración](integracion.md) y [validación física](validacion_fisica.md).

Las salidas y evidencias antiguas dejaron de estar versionadas para que una
instalación nueva no envíe ejemplos históricos. Se conservaron físicamente en
este puesto y se verificó su contenido contra la copia inicial. Los dos modelos
también se conservaron sin cambios. La auditoría de etapa 1 es un documento
histórico del comportamiento anterior.
