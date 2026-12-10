"""Probar cada índice de cámara por separado, con cada backend de Windows.

Cuando OpenCV dice «can't grab frame» no distingue tres causas muy distintas:

1. El índice no existe. MSMF abre igual un dispositivo fantasma, `isOpened()`
   devuelve True y después no llega ningún fotograma.
2. El ancho de banda USB no alcanza para varias cámaras a la vez. Cada una
   funciona sola, pero juntas fallan.
3. Forzar MJPG rompe el stream. MSMF negocia el tipo de medio al abrir, y fijar
   `CAP_PROP_FOURCC` después puede invalidarlo.

Este escaneo las separa: abre **una cámara a la vez**, con cada backend, con y sin
MJPG. Si una cámara sola funciona y en grupo no, es ancho de banda. Si no funciona
ni sola con ningún backend, ese índice no sirve.

Se corre antes que nada cuando las cámaras no entregan imagen.
"""

import argparse
import json
from pathlib import Path

# Nombres de backend tal como se piden en la línea de comandos.
BACKENDS = ('dshow', 'msmf', 'any')


def backend_ids(cv2):
    return {'dshow': cv2.CAP_DSHOW, 'msmf': cv2.CAP_MSMF, 'any': cv2.CAP_ANY}


def quiet(cv2) -> None:
    """Silencia el diluvio de advertencias de OpenCV para poder leer la salida."""
    try:
        cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
    except Exception:
        pass


def try_open(cv2, index, api, width, height, force_mjpg, frames=3):
    """Abre un índice con un backend y mide si entrega fotogramas de verdad."""
    from .camera_bringup import decode_fourcc, frame_is_black

    result = {'abre': False, 'fotogramas': 0, 'negros': 0, 'ancho': 0, 'alto': 0,
              'fourcc': '', 'error': None}
    capture = None
    try:
        capture = cv2.VideoCapture(index, api)
        if not capture.isOpened():
            return result
        result['abre'] = True
        if force_mjpg:
            capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))
        capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        for _ in range(frames * 4):
            ok, frame = capture.read()
            if not ok or frame is None:
                continue
            if frame_is_black(frame):
                result['negros'] += 1
                continue
            result['fotogramas'] += 1
            if result['fotogramas'] >= frames:
                break
        result['ancho'] = round(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        result['alto'] = round(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
        result['fourcc'] = decode_fourcc(capture.get(cv2.CAP_PROP_FOURCC))
    except Exception as error:
        result['error'] = str(error)
    finally:
        if capture is not None:
            try:
                capture.release()
            except Exception:
                pass
    return result


def scan(cv2, indices, width, height, backends=BACKENDS, frames=3):
    """Prueba cada índice con cada backend, con y sin MJPG, de a uno."""
    ids = backend_ids(cv2)
    findings = {}
    for index in indices:
        attempts = {}
        for name in backends:
            for force_mjpg in (True, False):
                key = f'{name}{"+mjpg" if force_mjpg else ""}'
                attempts[key] = try_open(cv2, index, ids[name], width, height,
                                         force_mjpg, frames)
                if attempts[key]['fotogramas']:
                    break          # ese backend ya sirve; no hace falta la variante
        findings[index] = attempts
    return findings


def working(findings) -> dict:
    """Índice -> primera combinación que entregó fotogramas."""
    chosen = {}
    for index, attempts in findings.items():
        for key, result in attempts.items():
            if result['fotogramas']:
                chosen[index] = key
                break
    return chosen


def summarise(findings) -> list:
    """Líneas legibles, una por índice, con la causa cuando no sirve."""
    lines = []
    for index, attempts in findings.items():
        good = [(key, result) for key, result in attempts.items() if result['fotogramas']]
        if good:
            key, result = good[0]
            extra = f", {result['negros']} negros" if result['negros'] else ''
            lines.append(f'Índice {index}: SIRVE con {key} — '
                         f"{result['ancho']}×{result['alto']} {result['fourcc'] or '?'}{extra}")
            continue
        opened = [key for key, result in attempts.items() if result['abre']]
        only_black = any(result['negros'] and not result['fotogramas']
                         for result in attempts.values())
        if only_black:
            lines.append(f'Índice {index}: abre y entrega solo fotogramas NEGROS. '
                         'Falta luz, o la tapa está puesta, o la cámara está tomada '
                         'por otra aplicación.')
        elif opened:
            lines.append(f'Índice {index}: abre pero NO entrega fotogramas con ningún '
                         f"backend ({', '.join(opened)}). Lo más probable es que ese "
                         'índice no corresponda a una cámara real: MSMF abre igual un '
                         'dispositivo fantasma.')
        else:
            lines.append(f'Índice {index}: no abre con ningún backend. No hay cámara ahí.')
    return lines


def advice(findings, wanted) -> list:
    usable = working(findings)
    notes = []
    if not usable:
        notes.append(
            'Ningún índice entregó imagen ni estando solo. Revisa que las cámaras '
            'aparezcan en el Administrador de dispositivos, que ninguna otra '
            'aplicación las tenga tomadas (Cámara de Windows, Teams, Zoom, OBS), y '
            'que en Configuración → Privacidad → Cámara esté permitido el acceso a '
            'aplicaciones de escritorio.')
        return notes
    notes.append(f"Índices utilizables: {', '.join(str(index) for index in usable)}.")
    if len(usable) < wanted:
        notes.append(
            f'Se necesitan {wanted} cámaras y solo {len(usable)} responden. Prueba los '
            'índices que faltan en otro puerto USB, o amplía el rango con --hasta.')
    backends_used = set(usable.values())
    if len(backends_used) == 1:
        único = next(iter(backends_used))
        base = único.split('+')[0]
        flag = '' if único.endswith('+mjpg') else ' --sin-mjpg'
        notes.append(f'Todas funcionan con «{único}». Pásalo a la estación: '
                     f'--backend {base}{flag}')
    elif backends_used:
        notes.append('Cada cámara responde a un backend distinto: '
                     + ', '.join(f'{index}→{key}' for index, key in usable.items())
                     + '. Usa el que sirva para las tres, o prueba otro puerto.')
    if any(not key.endswith('+mjpg') for key in usable.values()):
        notes.append(
            'Alguna cámara solo funciona SIN MJPG. Eso significa más ancho de banda '
            'por cámara: puede que las tres juntas no entren. Corre el ensayo con '
            '--sin-mjpg y, si falla en grupo, baja la resolución.')
    return notes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hasta', type=int, default=5,
                        help='Último índice a probar (se prueban 0..hasta)')
    parser.add_argument('--indices', type=int, nargs='*', default=None,
                        help='Índices concretos, en vez del rango')
    parser.add_argument('--ancho', type=int, default=1280)
    parser.add_argument('--alto', type=int, default=720)
    parser.add_argument('--camaras', type=int, default=3,
                        help='Cuántas cámaras necesita la estación')
    parser.add_argument('--informe', type=Path, default=None)
    args = parser.parse_args()

    import cv2
    quiet(cv2)
    indices = args.indices if args.indices else list(range(args.hasta + 1))
    print(f'Probando los índices {indices} de a uno, con cada backend. '
          'Esto tarda: cada combinación que falla espera su tiempo.\n')
    findings = scan(cv2, indices, args.ancho, args.alto)
    for line in summarise(findings):
        print(line)
    print()
    notes = advice(findings, args.camaras)
    for note in notes:
        print(f'- {note}')
    if args.informe:
        args.informe.parent.mkdir(parents=True, exist_ok=True)
        args.informe.write_text(json.dumps(
            {'hallazgos': {str(k): v for k, v in findings.items()},
             'utilizables': {str(k): v for k, v in working(findings).items()},
             'observaciones': notes}, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'\nInforme guardado en {args.informe}')
    return 0 if len(working(findings)) >= args.camaras else 1


if __name__ == '__main__':
    raise SystemExit(main())
