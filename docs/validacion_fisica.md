# Validación pendiente con cámaras y cinta

## Preparar el montaje

Usar primero las cámaras disponibles: una vista cenital y dos laterales de la
misma zona pueden aportar perspectivas complementarias. Verificar con una pieza
que las tres vean la naranja completa, sin confundirse con sus soportes. Tres
vistas fijas no aseguran ver toda la superficie. Evitar reflejos con luz difusa
y fondo estable. Fijar distancia y orientación antes del ensayo.

Comprobar resolución y tasa real con `src.probe_cameras`; no asumir que el valor
solicitado al controlador sea el obtenido. Si el controlador lo permite, probar
enfoque, exposición y balance de blancos fijos, comparando imágenes antes de
adoptarlos. Distribuir las cámaras entre puertos USB si compiten por ancho de banda.
No comprar hardware adicional antes de medir qué limita el sistema.

## Ensayo independiente

### Montaje provisional de dos USB

Mientras haya solo dos cámaras USB, se puede medir el ciclo físico sin enviar
ningún paquete a E2. `tools/ensayar_ciclo_dos_usb.py` abre y estabiliza los dos
dispositivos, prepara YOLO y después inicia un ciclo de 4 s sobre la pieza fija:

```powershell
.\.venv\Scripts\python.exe -B tools/ensayar_ciclo_dos_usb.py --camera 1 --camera-2 2 --lot Ensayo_pista --fruit N001 --output logs/ensayo_pista_N001
```

Usar una carpeta nueva por intento. El resultado conserva las vistas reales,
los conteos por cámara y latencias en `trial.json` y evidencia local. La tercera
cámara aparece explícitamente como faltante, por lo que el estado correcto es
`INCOMPLETE`. Esta prueba sirve para medir adquisición y preparación con el
montaje actual; no valida todavía entrega a E2 ni una captura completa de tres.

Para negativos y variedad, usar `tools/calibrar_dos_camaras.py --scene empty`
con la cinta vacía y `--scene orange --fruit-id N001 --lot-id Ensayo_pista`
para cada pieza real. Guardar todas las vistas de una misma pieza con el mismo
ID, aunque se gire. Los datos quedan pendientes de revisión humana antes de
entrenar. No calcular una tasa de generalización usando múltiples fotogramas
de una sola pieza como si fueran naranjas independientes.

Reservar al menos **30 ejemplares físicos que no se usaron para entrenar**.
Si son artificiales, informar ese alcance. No sustituirlos por 30 giros de las
mismas piezas. La disponibilidad actual de unas 20 no satisface todavía ese
ensayo. Registrar de forma independiente la lista de entrada y sus IDs.

1. Preparar el detector y verificar las tres vistas antes de iniciar la cinta.
2. Capturar una pieza por parada, manteniendo su ID aunque haya fallos.
3. Registrar por separado el primer intento y los reintentos. No borrar fallidos.
4. Probar fondo vacío, manos, desenfoque, reflejos, movimiento residual y una
   cámara desconectada. No deben producir un paquete completo incorrecto.
5. Iniciar el receptor E2 real con tres fotos, comprobar un resultado por fruta
   y ensayar un timeout y reinicio sin borrar estados pendientes.
6. Medir además desde la parada física hasta la disponibilidad final. Contrastar
   ese tiempo externo con el reloj local; incluir la señal E6 cuando exista.

Copiar `docs/referencia_fisica_ejemplo.json` a una carpeta local y reemplazar lote
e IDs por los realmente anotados. Cambiar `confirmed_unseen_in_training` a `true`
solo tras comprobar que ningún ejemplar participó en el entrenamiento.

```powershell
.\.venv\Scripts\python.exe -m src.run_metrics --root salidas_estacion2 --reference logs/referencia_fisica.json --output logs/resumen_listas.json
.\.venv\Scripts\python.exe -m src.run_metrics --root evidencia_estacion1 --reference logs/referencia_fisica.json --output logs/resumen_evidencias.json
```

Para el resumen final usar una única raíz que contenga los resultados completos
e incompletos del ensayo. Se puede organizar esa raíz con copias de sus
`result_e6.json` sin renombrar identidades; cada `capture_id` debe aparecer una
sola vez, o en copias idénticas. No mezclar una copia de telemetría anterior al
envío con otra ya actualizada: el analizador rechaza copias divergentes. Si falta
un ID esperado, se contabiliza como perdido, no se reduce el denominador.

Revisar detección por cámara, porcentaje de paquetes completos en primer intento
y dentro de 4 s, recuperación después de reintentos, descartes, IDs perdidos,
duplicados y latencias. El objetivo es **al menos 95 %** de primeros intentos
completos con 30 o más ejemplares independientes y sin duplicados. Es una meta
pendiente. Las simulaciones y las repeticiones de archivos no demuestran su logro.

El indicador automático verifica el reloj local y consistencia de IDs. La
validación del tiempo desde la parada física y del transporte real requiere las
mediciones externas indicadas; no queda certificada por ese indicador.
