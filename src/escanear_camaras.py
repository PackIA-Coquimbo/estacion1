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


# Resoluciones a probar en grupo, de mayor a menor. Sin compresión, el ancho de
# banda sube con el área: bajar de 1280x720 a 640x480 lo reduce a la cuarta parte.
GROUP_RESOLUTIONS = ((1280, 720), (1024, 576), (848, 480), (800, 600),
                     (640, 480), (640, 360), (424, 240))


def bandwidth_mbps(width, height, fourcc, fps):
    """Mbps que exige un flujo. YUY2 son 2 bytes por píxel, sin comprimir."""
    if fourcc.upper() in ('MJPG', 'MPEG'):
        # MJPG comprime ~10:1 en fotografía de objetos; estimación conservadora.
        bytes_per_frame = width * height * 2 / 10
    else:
        bytes_per_frame = width * height * 2
    return bytes_per_frame * fps * 8 / 1_000_000


def measure_group(cv2, indices, width, height, api, force_mjpg, seconds=2.0,
                  clock=None, warmup=0.5, fps=None, stagger=1.0, sleep=None,
                  retries=2):
    """Abre todas a la vez y cuenta fotogramas reales de cada una."""
    from .camera_bringup import decode_fourcc, frame_is_black
    import time as _time

    clock = clock or _time.monotonic
    sleep = sleep or _time.sleep
    captures = {}
    counts = {index: 0 for index in indices}
    formats = {}
    try:
        for position, index in enumerate(indices):
            if position and stagger:
                # DirectShow necesita tiempo entre aperturas: abrir dos seguidas
                # falla aunque haya ancho de banda de sobra.
                sleep(stagger)
            capture = None
            for attempt in range(retries + 1):
                capture = cv2.VideoCapture(index, api)
                if capture.isOpened():
                    break
                try:
                    capture.release()
                except Exception:
                    pass
                capture = None
                if attempt < retries:
                    sleep(stagger or 0.5)
            if capture is None:
                return {'abrieron': False, 'indice_fallido': index}
            if force_mjpg:
                capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))
            capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
            capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
            if fps:
                capture.set(cv2.CAP_PROP_FPS, fps)
            # Leer antes de abrir la siguiente: el driver no renegocia el formato
            # —ni libera el ancho de banda isócrono reservado— hasta que el flujo
            # arranca de verdad. Sin esto, la segunda cámara no abre nunca aunque
            # se haya bajado la resolución de la primera.
            for _ in range(3):
                capture.read()
            captures[index] = capture
        deadline = clock() + warmup
        while clock() < deadline:           # descartar los primeros, suelen ser negros
            for capture in captures.values():
                capture.read()
        started = clock()
        while clock() - started < seconds:
            for index, capture in captures.items():
                ok, frame = capture.read()
                if ok and frame is not None and not frame_is_black(frame):
                    counts[index] += 1
        elapsed = max(1e-6, clock() - started)
        for index, capture in captures.items():
            formats[index] = {
                'ancho': round(capture.get(cv2.CAP_PROP_FRAME_WIDTH)),
                'alto': round(capture.get(cv2.CAP_PROP_FRAME_HEIGHT)),
                'fourcc': decode_fourcc(capture.get(cv2.CAP_PROP_FOURCC))}
        return {'abrieron': True, 'fps': {index: round(counts[index] / elapsed, 1)
                                          for index in indices},
                'formatos': formats,
                'todas_entregan': all(counts[index] for index in indices)}
    finally:
        for capture in captures.values():
            try:
                capture.release()
            except Exception:
                pass


def scan_group(cv2, indices, api, resolutions=GROUP_RESOLUTIONS, seconds=2.0,
               min_fps=5.0, frame_rates=(None, 15), stagger=1.0):
    """Busca la mayor resolución donde las cámaras entreguen todas a la vez.

    Barre también la tasa de fotogramas: bajar los FPS reduce el ancho de banda
    igual que bajar la resolución, y conserva el detalle de la imagen, que es lo
    que el detector necesita.
    """
    results = []
    for width, height in resolutions:
        for force_mjpg in (True, False):
          for rate in frame_rates:
            measured = measure_group(cv2, indices, width, height, api, force_mjpg,
                                     seconds, fps=rate, stagger=stagger)
            measured.update({'ancho': width, 'alto': height, 'mjpg': force_mjpg,
                             'fps_pedidos': rate})
            measured['suficiente'] = bool(
                measured.get('todas_entregan')
                and min(measured.get('fps', {0: 0}).values()) >= min_fps)
            results.append(measured)
            if measured['suficiente']:
                return results           # la primera que sirve es la mayor
    return results


def scan_pairs(cv2, indices, api, width=640, height=480, seconds=1.0, stagger=1.0):
    """Qué cámaras pueden convivir de a dos.

    Si 1+3 funciona y 1+2 no, las dos que fallan comparten controlador USB y la
    solución es física: cambiar una de puerto, no tocar parámetros.
    """
    pairs = {}
    for first_position, first in enumerate(indices):
        for second in indices[first_position + 1:]:
            measured = measure_group(cv2, [first, second], width, height, api,
                                     True, seconds, stagger=stagger)
            if measured.get('todas_entregan'):
                estado = 'conviven'
            elif not measured.get('abrieron'):
                estado = f"no abrió la {measured.get('indice_fallido')}"
            else:
                sin = [str(index) for index, value in measured.get('fps', {}).items()
                       if not value]
                estado = f"sin fotogramas en {', '.join(sin) or 'alguna'}"
            pairs[(first, second)] = estado
    return pairs


def pair_advice(pairs, indices) -> list:
    good = [pair for pair, estado in pairs.items() if estado == 'conviven']
    bad = [pair for pair, estado in pairs.items() if estado != 'conviven']
    never_opened = [pair for pair, estado in pairs.items() if 'no abrió' in str(estado)]
    notes = []
    if not bad:
        notes.append('Todos los pares conviven. El problema aparece solo con las tres '
                     'juntas: falta ancho de banda para la tercera.')
        return notes
    if not good and len(never_opened) == len(pairs):
        notes.append(
            'Ningún par llegó siquiera a ABRIR la segunda cámara. Eso no es ancho de '
            'banda: a 640×480 caben de sobra dos flujos. Es que el driver no entrega '
            'un segundo dispositivo.')
        notes.append(
            'Si antes funcionaban dos, lo que cambió es el entorno, no el código. '
            'Revisa, en este orden: (1) que no haya otra aplicación con una cámara '
            'tomada —Cámara de Windows, Teams, Zoom, OBS, Discord, el propio '
            'navegador—; (2) que no haya quedado un proceso python.exe de una prueba '
            'anterior sin cerrar; (3) desenchufar y volver a enchufar las tres.')
        notes.append(
            'Para comprobar si es la prueba o el equipo, abre dos cámaras con la '
            'herramienta original: `python -m src.probe_cameras 1 2`. Si esa sí abre '
            'dos, el problema está en esta prueba y no en tu hardware.')
    elif not good:
        notes.append('Ningún par convive: ni siquiera dos cámaras caben a la vez.')
    else:
        notes.append('Pares que SÍ conviven: '
                     + ', '.join(f'{a}+{b}' for a, b in good) + '.')
        notes.append('Pares que NO: '
                     + ', '.join(f'{a}+{b} ({pairs[(a, b)]})' for a, b in bad) + '.')
        counts = {}
        for a, b in bad:
            counts[a] = counts.get(a, 0) + 1
            counts[b] = counts.get(b, 0) + 1
        worst = max(counts, key=counts.get)
        notes.append(f'La que más conflictos tiene es la {worst}: cámbiala de puerto '
                     'primero, al lado opuesto del equipo.')
    return notes


def group_advice(results, indices, min_fps) -> list:
    good = [entry for entry in results if entry.get('suficiente')]
    notes = []
    if good:
        best = good[0]
        formato = next(iter(best['formatos'].values()))['fourcc'] or '?'
        notes.append(
            f"Las {len(indices)} cámaras entregan juntas a {best['ancho']}×{best['alto']} "
            f"({formato}), a {min(best['fps'].values()):.0f} fps la más lenta.")
        flag = '' if best['mjpg'] else ' --sin-mjpg'
        rate = f" --fps {best['fps_pedidos']}" if best.get('fps_pedidos') else ''
        notes.append(
            'Pásale esto a la estación: --capture-width '
            f"{best['ancho']} --capture-height {best['alto']}{flag}{rate}")
        if best['ancho'] < 1280:
            notes.append(
                'No alcanzó 1280×720 con las tres juntas. Es ancho de banda USB: si '
                'necesitas más resolución, reparte las cámaras entre controladores '
                'distintos (puertos en lados opuestos del equipo, o un hub con '
                'alimentación propia).')
        return notes
    delivered = [entry for entry in results if entry.get('todas_entregan')]
    if delivered:
        best = max(delivered, key=lambda entry: min(entry['fps'].values()))
        notes.append(
            f"Las cámaras entregan juntas pero muy lento: {min(best['fps'].values()):.1f} fps "
            f"a {best['ancho']}×{best['alto']}, bajo el mínimo de {min_fps:g}. Con tan "
            'pocos fotogramas no hay de dónde elegir la mejor vista en 4 segundos.')
    else:
        failed = [entry for entry in results if not entry.get('abrieron')]
        if len(failed) == len(results):
            index = failed[0].get('indice_fallido')
            notes.append(
                f'La cámara {index} NO ABRE cuando otra ya está abierta, y falla igual '
                'en todas las resoluciones. Eso no es ancho de banda: si lo fuera, a '
                '424×240 entraría. Es el driver negándose a abrir un segundo flujo.')
            notes.append(
                'Las causas habituales, en orden: dos cámaras idénticas en el mismo '
                'hub que el driver no sabe separar; una cámara tomada por otra '
                'aplicación (Cámara de Windows, Teams, Zoom, OBS); o un driver UVC '
                'que solo admite un flujo activo por controlador.')
            notes.append(
                'Corre `--pares` para saber si el problema es una cámara concreta o '
                'cualquier combinación de dos.')
        else:
            notes.append(
                'En ninguna resolución entregan todas a la vez, aunque funcionen por '
                'separado. Eso sí apunta a ancho de banda USB.')
    notes.append(
        'Qué hacer, en orden: reparte las cámaras entre controladores USB distintos '
        '(no en el mismo hub pasivo); usa un hub con alimentación propia; o conecta '
        'una por USB 3.0 si el equipo lo tiene. Como último recurso, baja a dos '
        'cámaras y acuérdalo con E2.')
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
    parser.add_argument('--pares', default=None,
                        help='Índices separados por coma: prueba de a DOS para ver '
                             'cuáles conviven y cuáles comparten controlador USB')
    parser.add_argument('--grupo', default=None,
                        help='Índices separados por coma (ej. 1,2,3) para probarlas '
                             'TODAS A LA VEZ y encontrar hasta dónde aguanta el USB')
    parser.add_argument('--backend', default='dshow',
                        help='Backend para la prueba en grupo')
    parser.add_argument('--segundos', type=float, default=2.0,
                        help='Duración de la medición por resolución')
    parser.add_argument('--min-fps', type=float, default=5.0,
                        help='FPS mínimos por cámara para dar una resolución por buena')
    parser.add_argument('--informe', type=Path, default=None)
    args = parser.parse_args()

    import cv2
    quiet(cv2)

    if args.pares:
        indices = [int(value) for value in args.pares.split(',') if value.strip()]
        api = backend_ids(cv2)[args.backend]
        print(f'Probando los índices {indices} de a DOS, para ver cuáles conviven.\n')
        pairs = scan_pairs(cv2, indices, api, args.ancho, args.alto, args.segundos)
        for (first, second), estado in pairs.items():
            print(f'  {first}+{second}: {estado}')
        print()
        notes = pair_advice(pairs, indices)
        for note in notes:
            print(f'- {note}')
        if args.informe:
            args.informe.parent.mkdir(parents=True, exist_ok=True)
            args.informe.write_text(json.dumps(
                {'pares': {f'{a}+{b}': estado for (a, b), estado in pairs.items()},
                 'observaciones': notes}, ensure_ascii=False, indent=2), encoding='utf-8')
            print(f'\nInforme guardado en {args.informe}')
        return 0 if any(estado == 'conviven' for estado in pairs.values()) else 1

    if args.grupo:
        indices = [int(value) for value in args.grupo.split(',') if value.strip()]
        api = backend_ids(cv2)[args.backend]
        print(f'Probando los índices {indices} TODOS A LA VEZ, bajando resolución '
              'hasta que entren.\n')
        results = scan_group(cv2, indices, api, seconds=args.segundos,
                             min_fps=args.min_fps)
        for entry in results:
            rate = entry.get('fps_pedidos')
            label = (f"{entry['ancho']}×{entry['alto']} "
                     f"{'MJPG' if entry['mjpg'] else 'sin MJPG'}"
                     f"{f' @{rate}fps' if rate else ''}")
            if not entry.get('abrieron'):
                print(f"  {label}: no abrió la cámara {entry.get('indice_fallido')}")
            elif entry.get('todas_entregan'):
                formato = next(iter(entry['formatos'].values()))['fourcc'] or '?'
                fps = ', '.join(f'{index}:{value}' for index, value in entry['fps'].items())
                mark = 'OK ' if entry['suficiente'] else 'LENTO'
                print(f'  {mark} {label} → {formato}, fps {fps}')
            else:
                sin = [str(index) for index, value in entry.get('fps', {}).items() if not value]
                print(f"  {label}: sin fotogramas en {', '.join(sin) or 'alguna cámara'}")
        print()
        notes = group_advice(results, indices, args.min_fps)
        for note in notes:
            print(f'- {note}')
        if args.informe:
            args.informe.parent.mkdir(parents=True, exist_ok=True)
            args.informe.write_text(json.dumps(
                {'grupo': indices, 'resultados': results, 'observaciones': notes},
                ensure_ascii=False, indent=2, default=str), encoding='utf-8')
            print(f'\nInforme guardado en {args.informe}')
        return 0 if any(entry.get('suficiente') for entry in results) else 1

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
