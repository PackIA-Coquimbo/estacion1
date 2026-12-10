"""Probar todas las formas de abrir varias cámaras a la vez, en una sola corrida.

Cuando dos cámaras no conviven, el orden de las operaciones importa más que los
parámetros, y cada combinación falla distinto. Probarlas de a una, pidiéndole al
operador que pegue la salida cada vez, cuesta horas.

Este script prueba de una vez todas las estrategias que sabemos que cambian el
resultado, y dice cuál funciona:

* **abrir-todas-luego-leer**: abre todos los dispositivos antes de leer de
  ninguno. Es lo que hace `probe_cameras`, que sí llegó a funcionar con dos.
* **abrir-configurar-leer**: abre, fija formato y lee de cada una antes de pasar
  a la siguiente. Arranca el flujo antes, y eso puede bloquear a la siguiente.
* **configurar-al-final**: abre todas, fija el formato a todas y recién entonces
  lee.

Cruza eso con backends (DirectShow, MSMF), resoluciones y pausas entre aperturas.
Al final imprime la primera combinación que funcionó, lista para copiar.
"""

import argparse
import itertools
import json
from pathlib import Path
import time

STRATEGIES = ('abrir-todas-luego-leer', 'configurar-al-final', 'abrir-configurar-leer')


def _release(captures):
    for capture in captures:
        try:
            capture.release()
        except Exception:
            pass


def _configure(cv2, capture, width, height, force_mjpg):
    if force_mjpg:
        capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))
    capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)


def _read_ok(cv2, capture, attempts=12):
    from .camera_bringup import frame_is_black

    for _ in range(attempts):
        try:
            ok, frame = capture.read()
        except Exception:
            return False
        if ok and frame is not None and not frame_is_black(frame):
            return True
    return False


def attempt(cv2, indices, api, width, height, force_mjpg, strategy, stagger,
            sleep=time.sleep):
    """Una combinación completa. Devuelve qué pasó, sin lanzar excepción."""
    captures = []
    result = {'abiertas': [], 'entregan': [], 'fallo_al_abrir': None}
    try:
        for position, index in enumerate(indices):
            if position and stagger:
                sleep(stagger)
            capture = cv2.VideoCapture(index, api)
            if not capture.isOpened():
                try:
                    capture.release()
                except Exception:
                    pass
                result['fallo_al_abrir'] = index
                return result
            captures.append(capture)
            result['abiertas'].append(index)
            if strategy == 'abrir-configurar-leer':
                _configure(cv2, capture, width, height, force_mjpg)
                _read_ok(cv2, capture)
        if strategy == 'configurar-al-final':
            for capture in captures:
                _configure(cv2, capture, width, height, force_mjpg)
        for index, capture in zip(indices, captures):
            if _read_ok(cv2, capture):
                result['entregan'].append(index)
        result['todas'] = len(result['entregan']) == len(indices)
        if result['todas']:
            first = captures[0]
            result['formato'] = {
                'ancho': round(first.get(cv2.CAP_PROP_FRAME_WIDTH)),
                'alto': round(first.get(cv2.CAP_PROP_FRAME_HEIGHT))}
        return result
    except Exception as error:
        result['error'] = str(error)
        return result
    finally:
        _release(captures)
        sleep(0.4)      # dar tiempo al driver a soltar los dispositivos


def sweep(cv2, indices, backends, resolutions, staggers, strategies=STRATEGIES,
          sleep=time.sleep, report=None):
    """Prueba todas las combinaciones y se detiene en la primera que sirve."""
    from .escanear_camaras import backend_ids

    ids = backend_ids(cv2)
    rows = []
    for strategy, backend, (width, height), stagger, force_mjpg in itertools.product(
            strategies, backends, resolutions, staggers, (True, False)):
        outcome = attempt(cv2, indices, ids[backend], width, height, force_mjpg,
                          strategy, stagger, sleep)
        row = {'estrategia': strategy, 'backend': backend, 'ancho': width,
               'alto': height, 'pausa': stagger, 'mjpg': force_mjpg,
               'abiertas': len(outcome['abiertas']),
               'entregan': len(outcome['entregan']),
               'fallo_al_abrir': outcome.get('fallo_al_abrir'),
               'todas': bool(outcome.get('todas'))}
        rows.append(row)
        if report:
            report(row)
        if row['todas']:
            break
    return rows


def recipe(rows, indices) -> list:
    """La combinación ganadora, traducida a opciones de la estación."""
    winners = [row for row in rows if row['todas']]
    if not winners:
        opened = max((row['abiertas'] for row in rows), default=0)
        notes = [f'Ninguna combinación logró que las {len(indices)} cámaras entregaran '
                 f'a la vez. Lo máximo que llegó a abrirse fueron {opened}.']
        if opened <= 1:
            notes.append(
                'Nunca se pudo abrir ni la segunda. Eso no es ancho de banda ni '
                'formato: el driver no entrega un segundo dispositivo. Revisa que no '
                'haya otra aplicación con una cámara tomada, y que no quede un '
                'python.exe de una prueba anterior corriendo.')
        else:
            notes.append(
                f'Se abrieron {opened} pero no todas entregaron imagen: eso sí es '
                'ancho de banda USB. Reparte las cámaras entre controladores '
                'distintos o usa un hub con alimentación propia.')
        return notes
    best = winners[0]
    flag = '' if best['mjpg'] else ' --sin-mjpg'
    return [
        f"FUNCIONA: estrategia «{best['estrategia']}», backend {best['backend']}, "
        f"{best['ancho']}×{best['alto']}, pausa {best['pausa']}s, "
        f"{'MJPG' if best['mjpg'] else 'sin MJPG'}.",
        f"Opciones para la estación: --backend {best['backend']} "
        f"--capture-width {best['ancho']} --capture-height {best['alto']}{flag}",
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--indices', default='1,2,3')
    parser.add_argument('--backends', default='dshow,msmf')
    parser.add_argument('--resoluciones', default='1280x720,640x480')
    parser.add_argument('--pausas', default='0,1.5')
    parser.add_argument('--informe', type=Path, default=Path('logs/diagnostico_usb.json'))
    args = parser.parse_args()

    import cv2
    from .escanear_camaras import quiet
    quiet(cv2)

    indices = [int(value) for value in args.indices.split(',') if value.strip()]
    backends = [value.strip() for value in args.backends.split(',') if value.strip()]
    resolutions = []
    for item in args.resoluciones.split(','):
        width, _, height = item.strip().lower().partition('x')
        resolutions.append((int(width), int(height)))
    staggers = [float(value) for value in args.pausas.split(',') if value.strip()]

    total = len(STRATEGIES) * len(backends) * len(resolutions) * len(staggers) * 2
    print(f'Probando hasta {total} combinaciones para abrir {indices} a la vez.')
    print('Se detiene en cuanto una funcione.\n')

    def show(row):
        mark = 'OK  ' if row['todas'] else '    '
        detail = (f"{row['estrategia']:<24} {row['backend']:<6} "
                  f"{row['ancho']}×{row['alto']:<4} pausa {row['pausa']:<4} "
                  f"{'MJPG' if row['mjpg'] else 'sinMJPG':<8}")
        if row['fallo_al_abrir'] is not None:
            print(f"{mark}{detail} → no abrió la {row['fallo_al_abrir']}")
        else:
            print(f"{mark}{detail} → abiertas {row['abiertas']}, "
                  f"entregan {row['entregan']}")

    rows = sweep(cv2, indices, backends, resolutions, staggers, report=show)
    print()
    notes = recipe(rows, indices)
    for note in notes:
        print(f'- {note}')
    if args.informe:
        args.informe.parent.mkdir(parents=True, exist_ok=True)
        args.informe.write_text(json.dumps(
            {'indices': indices, 'combinaciones': rows, 'conclusion': notes},
            ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'\nInforme guardado en {args.informe}')
    return 0 if any(row['todas'] for row in rows) else 1


if __name__ == '__main__':
    raise SystemExit(main())
