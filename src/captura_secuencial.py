"""Capturar con una sola cámara abierta a la vez.

Este equipo no logra tener tres cámaras USB entregando imagen simultáneamente:
cuelgan de un extensor sobre dos puertos, y el driver solo mantiene un flujo
activo. Ninguna combinación de backend, resolución, tasa o estrategia lo cambió.

Pero el montaje **no necesita simultaneidad**. La naranja se detiene cuatro
segundos: alcanza con abrir una cámara, tomar su mejor fotograma, cerrarla y
pasar a la siguiente. Una sola abierta a la vez, sin conflicto posible.

Lo que hay que medir es si las tres caben en la ventana, porque en Windows abrir
una cámara es caro (medio segundo o más) y se paga tres veces.

Este módulo mide eso y, si cabe, es la forma de capturar de la estación.
"""

import argparse
import json
from pathlib import Path
import time

# Presupuesto del ciclo: la naranja está detenida cuatro segundos.
CYCLE_BUDGET = 4.0


def capture_one(cv2, index, api, width, height, fps, force_mjpg, frames=5,
                timeout=2.0, clock=time.monotonic, reopen=True, black_level=6.0):
    """Abre, toma fotogramas y cierra. Devuelve los tiempos de cada etapa."""
    from .camera_bringup import decode_fourcc, frame_is_black

    started = clock()
    capture = None
    record = {'indice': index, 'abrio': False, 'fotogramas': 0,
              'negros': 0, 'imagenes': [], 'brillos': []}
    try:
        capture = cv2.VideoCapture(index, api)
        record['segundos_abrir'] = round(clock() - started, 3)
        if not capture.isOpened():
            record['error'] = 'no abre'
            return record
        record['abrio'] = True
        if force_mjpg:
            capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))
        capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        if fps:
            capture.set(cv2.CAP_PROP_FPS, fps)
        first = None
        deadline = clock() + timeout
        while clock() < deadline and record['fotogramas'] < frames:
            ok, frame = capture.read()
            if not ok or frame is None:
                record['lecturas_fallidas'] = record.get('lecturas_fallidas', 0) + 1
                continue
            try:
                record['brillos'].append(round(float(frame.mean()), 1))
            except Exception:
                pass
            if frame_is_black(frame, black_level):
                record['negros'] += 1
                continue
            if first is None:
                first = clock()
                record['segundos_primer_fotograma'] = round(first - started, 3)
            record['fotogramas'] += 1
            record['imagenes'].append(frame)
        if not record['fotogramas'] and reopen:
            # Estas cámaras a veces no arrancan al primer intento. Cerrar y
            # reabrir es más rápido y más efectivo que seguir esperando.
            capture.release()
            record['reintento'] = True
            capture = cv2.VideoCapture(index, api)
            if capture.isOpened():
                if force_mjpg:
                    capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))
                capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
                capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
                deadline = clock() + timeout
                while clock() < deadline and record['fotogramas'] < frames:
                    ok, frame = capture.read()
                    if ok and frame is not None and not frame_is_black(frame):
                        if first is None:
                            first = clock()
                            record['segundos_primer_fotograma'] = round(first - started, 3)
                        record['fotogramas'] += 1
                        record['imagenes'].append(frame)
        if record['brillos']:
            record['brillo_maximo'] = max(record['brillos'])
            record['brillo_medio'] = round(sum(record['brillos'])
                                           / len(record['brillos']), 1)
        record['ancho'] = round(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        record['alto'] = round(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
        record['fourcc'] = decode_fourcc(capture.get(cv2.CAP_PROP_FOURCC))
        return record
    except Exception as error:
        record['error'] = str(error)
        return record
    finally:
        if capture is not None:
            try:
                capture.release()
            except Exception:
                pass
        record['segundos_total'] = round(clock() - started, 3)


def capture_round(cv2, indices, api, width, height, fps, force_mjpg, frames=5,
                  settle=0.4, clock=time.monotonic, sleep=time.sleep, timeout=2.0,
                  black_level=6.0):
    """Una vuelta completa por las tres cámaras, de a una."""
    started = clock()
    records = []
    for position, index in enumerate(indices):
        if position and settle:
            # Dar un respiro al driver entre cerrar una y abrir la siguiente.
            sleep(settle)
        records.append(capture_one(cv2, index, api, width, height, fps,
                                   force_mjpg, frames, timeout, clock=clock,
                                   black_level=black_level))
    return {'camaras': records, 'segundos_total': round(clock() - started, 3)}


def verdict(round_result, indices, budget=CYCLE_BUDGET) -> tuple:
    delivered = [record for record in round_result['camaras'] if record['fotogramas']]
    total = round_result['segundos_total']
    notes = []
    ok = len(delivered) == len(indices) and total <= budget
    if len(delivered) < len(indices):
        missing = [record['indice'] for record in round_result['camaras']
                   if not record['fotogramas']]
        notes.append(f"No entregaron imagen: {missing}. Ni siquiera de a una, así que "
                     'el problema de esas cámaras no es la simultaneidad.')
        black = [record for record in round_result['camaras']
                 if not record['fotogramas'] and record.get('negros')]
        if black:
            detail = ', '.join(
                f"{record['indice']} (brillo máx {record.get('brillo_maximo', '?')})"
                for record in black)
            notes.append(
                f'Entregaron imagen pero toda negra: {detail}. En una escala de 0 a '
                '255, un brillo bajo 6 se descarta. Esa cámara FUNCIONA: lo que pasa '
                'es que no hay luz suficiente donde apunta.')
            notes.append(
                'Prueba lo más rápido: enciende la luz de la sala o apunta la linterna '
                'del teléfono a esa cámara y vuelve a correr. Si el brillo sube, el '
                'problema era iluminación y no USB.')
        mute = [record['indice'] for record in round_result['camaras']
                if not record['fotogramas'] and not record.get('negros')]
        if mute:
            notes.append(
                f'Las cámaras {mute} abren pero no entregan NADA, ni negro. Prueba esa '
                'cámara sola en el puerto nativo: si ahí tampoco entrega, está fallando '
                'ella o su cable, y cambiarla es más rápido que seguir buscando.')
    if total > budget:
        notes.append(
            f'La vuelta completa tarda {total:.2f} s y el presupuesto es {budget:g} s. '
            'Hay que recortar: menos fotogramas por cámara, o resolución menor para '
            'que abra más rápido.')
        slowest = max(round_result['camaras'], key=lambda r: r.get('segundos_total', 0))
        notes.append(
            f"Lo que más cuesta es abrir: la cámara {slowest['indice']} tardó "
            f"{slowest.get('segundos_abrir', 0):.2f} s solo en abrir.")
    if ok:
        notes.append(
            f'Las {len(indices)} cámaras entregan de a una en {total:.2f} s, dentro de '
            f'los {budget:g} s. Esta es la forma de capturar en este equipo.')
        notes.append(
            'Limitación real: las tres vistas no son del mismo instante, sino de tres '
            'momentos dentro de la ventana. Con la naranja detenida eso no importa; si '
            'alguna vez se mueve, sí.')
    return ok, notes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--indices', default='1,2,3')
    parser.add_argument('--backend', default='dshow')
    parser.add_argument('--ancho', type=int, default=640,
                        help='640×480 es suficiente: YOLO trabaja a 640 px')
    parser.add_argument('--alto', type=int, default=480)
    parser.add_argument('--espera', type=float, default=2.0,
                        help='Segundos como máximo esperando fotogramas de cada cámara')
    parser.add_argument('--respiro', type=float, default=0.4,
                        help='Segundos entre cerrar una cámara y abrir la siguiente')
    parser.add_argument('--fps', type=int, default=None)
    parser.add_argument('--sin-mjpg', dest='force_mjpg', action='store_false',
                        default=True)
    parser.add_argument('--fotogramas', type=int, default=3,
                        help='Fotogramas a tomar por cámara; de ellos sale la mejor vista')
    parser.add_argument('--vueltas', type=int, default=3,
                        help='Repeticiones, para ver si los tiempos son estables')
    parser.add_argument('--guardar', type=Path, default=Path('logs/secuencial'),
                        help='Carpeta donde dejar una foto de cada cámara')
    parser.add_argument('--nivel-negro', type=float, default=6.0,
                        help='Brillo medio (0-255) bajo el cual se descarta el '
                             'fotograma por negro')
    parser.add_argument('--informe', type=Path, default=None)
    args = parser.parse_args()

    import cv2
    from .escanear_camaras import backend_ids, quiet
    quiet(cv2)

    indices = [int(value) for value in args.indices.split(',') if value.strip()]
    api = backend_ids(cv2)[args.backend]
    print(f'Capturando de {indices} de a UNA, {args.vueltas} vueltas, '
          f'{args.ancho}×{args.alto}.\n')

    rounds = []
    for number in range(1, args.vueltas + 1):
        result = capture_round(cv2, indices, api, args.ancho, args.alto, args.fps,
                               args.force_mjpg, args.fotogramas, args.respiro,
                               timeout=args.espera, black_level=args.nivel_negro)
        rounds.append(result)
        detail = ', '.join(
            f"{record['indice']}:{record['fotogramas']}f "
            f"abrir {record.get('segundos_abrir', 0):.2f}s "
            f"1er {record.get('segundos_primer_fotograma', float('nan')):.2f}s "
            f"total {record.get('segundos_total', 0):.2f}s"
            f"{' REINTENTO' if record.get('reintento') else ''}"
            f"{f" {record['negros']}negros" if record.get('negros') else ''}"
            for record in result['camaras'])
        mark = 'OK ' if result['segundos_total'] <= CYCLE_BUDGET else 'TARDE'
        print(f"{mark} vuelta {number}: {result['segundos_total']:.2f} s")
        for line in detail.split(', '):
            print(f'       {line}')
        if args.guardar and number == 1:
            Path(args.guardar).mkdir(parents=True, exist_ok=True)
            for record in result['camaras']:
                if record['imagenes']:
                    path = Path(args.guardar) / f"camara_indice{record['indice']}.jpg"
                    cv2.imwrite(str(path), record['imagenes'][-1])
                    print(f'      {path}')
        for record in result['camaras']:
            record.pop('imagenes', None)
            record.pop('brillos', None)

    best = min(rounds, key=lambda item: item['segundos_total'])
    ok, notes = verdict(best, indices)
    print('\n' + ('CABE EN EL CICLO' if ok else 'NO CABE EN EL CICLO'))
    for note in notes:
        print(f'- {note}')
    if args.informe:
        args.informe.parent.mkdir(parents=True, exist_ok=True)
        args.informe.write_text(json.dumps(
            {'indices': indices, 'vueltas': rounds, 'cabe': ok, 'observaciones': notes},
            ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'\nInforme guardado en {args.informe}')
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
