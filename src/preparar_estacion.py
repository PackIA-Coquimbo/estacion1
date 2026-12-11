"""Ensayo de la estación antes de producción: ¿caben tres cámaras en 4 segundos?

Se corre apenas se enchufan las cámaras. Abre las tres, mide lo que cuesta cada
parte y ejecuta ciclos reales de `CaptureCycle` con el modelo verdadero, sin
publicar nada a E2. Termina con un veredicto y, si algo falla, con qué cambiar.

La pregunta que responde es la única que importa el día de la prueba: con esta
máquina, estas cámaras y este modelo, ¿la estación alcanza a entregar una vista
por cámara dentro de los 4 segundos que la naranja está detenida?

Lo que mide es este equipo. No dice nada sobre la calidad del modelo ni sobre
cuántas naranjas clasificará bien.
"""

import argparse
import json
from pathlib import Path
import statistics
import time

from PIL import Image

from .camera import frame_to_image
from .camera_bringup import bring_up, report_lines
from .capture_cycle import CAMERAS, CaptureCycle, CycleSettings
from .config import CaptureConfig
from .image_quality import quality_for_position
from .paired_capture import camera_settings_from_args


def save_samples(captures, indices, folder) -> list:
    """Una foto por cámara, nombrada por índice, para identificarlas mirando.

    Con la webcam integrada del notebook presente, el índice 0 no es
    necesariamente una de las cámaras de la pista. Comparar resoluciones no
    basta: lo que distingue a cada una es lo que está viendo.
    """
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    saved = []
    for name, capture in captures.items():
        frame = None
        for _ in range(5):
            try:
                ok, frame = capture.read()
            except Exception:
                ok, frame = False, None
            if ok and frame is not None:
                break
            frame = None
        if frame is None:
            continue
        path = folder / f'{name}_indice{indices[name]}.jpg'
        frame_to_image(frame).save(path, quality=90)
        saved.append(path)
    return saved


class _CamerasOnly(Exception):
    """Corte limpio tras revisar las cámaras, para liberar siempre las abiertas."""


def measure_reads(capture, samples, clock=time.monotonic):
    """Latencia de lectura por cámara: cuánto tarda en entregar un fotograma."""
    latencies, failures = [], 0
    for _ in range(samples):
        started = clock()
        try:
            ok, frame = capture.read()
        except Exception:
            ok, frame = False, None
        if ok and frame is not None:
            latencies.append((clock() - started) * 1000)
        else:
            failures += 1
    if not latencies:
        return {'lecturas': 0, 'fallidas': failures}
    return {'lecturas': len(latencies), 'fallidas': failures,
            'latencia_ms_mediana': round(statistics.median(latencies), 1),
            'latencia_ms_maxima': round(max(latencies), 1),
            'fps_estimado': round(1000 / statistics.median(latencies), 1)
            if statistics.median(latencies) else 0.0}


def run_cycle(captures, detector, configs, settings, clock=time.monotonic,
              lot='Ensayo', fruit='N000'):
    """Un ciclo completo, igual que en producción pero sin publicar a E2."""
    started = clock()
    cycle = CaptureCycle(lot, fruit, started, settings)
    sequence = {name: 0 for name in captures}
    detections = []
    while cycle.tick(clock()) in {'STABILIZING', 'CAPTURING'}:
        for name, capture in captures.items():
            now = clock()
            if cycle.tick(now) != 'CAPTURING':
                break
            ok, frame = capture.read()
            captured_at = clock()
            if not ok or frame is None:
                continue
            sequence[name] += 1
            ticket = cycle.reserve(name, sequence[name], captured_at, clock())
            if ticket is None:
                continue
            image = frame_to_image(frame)
            inference_start = clock()
            try:
                position = detector(image, None, configs[name])
                error = None
            except Exception as failure:          # el ensayo no debe caerse
                position, error = None, str(failure)
            detection_ms = (clock() - inference_start) * 1000
            detections.append(detection_ms)
            if error is not None:
                cycle.accept(ticket, image, None, None, detection_ms, clock(), error=error)
                continue
            quality = quality_for_position(image, configs[name], position)
            cycle.accept(ticket, image, quality, position, detection_ms, clock())
    while not cycle.can_select(clock()):
        time.sleep(0.01)
    selected = cycle.select(clock())
    elapsed = clock() - started
    return {
        'segundos': round(elapsed, 3),
        'dentro_de_presupuesto': elapsed <= settings.timeout,
        'camaras_con_vista': sorted(selected),
        'camaras_sin_vista': cycle.missing_cameras,
        'completo': len(selected) == len(captures),
        'candidatas': {name: len(items) for name, items in cycle.candidates.items()},
        'rechazos': {name: dict(counter) for name, counter in cycle.reasons.items()
                     if counter},
        'inferencia_ms_mediana': round(statistics.median(detections), 1) if detections else None,
        'inferencias': len(detections),
    }


def verdict(bringup_ok, cycles, expected_cameras, cycles_requested=True):
    """Veredicto y arreglos concretos. Conservador: ante la duda, no-go."""
    notes = []
    ready = bringup_ok
    if not bringup_ok:
        notes.append('No se abrieron todas las cámaras: eso se resuelve antes que nada.')
    if not cycles_requested:
        # Revisión solo de cámaras: no se afirma nada sobre el ciclo de 4 s.
        notes.append('Solo se revisaron las cámaras. Falta el ensayo del ciclo de 4 s '
                     'con fruta: vuelve a correr con --ciclos 3.')
        return ready, notes
    if not cycles:
        return False, notes + ['No se completó ningún ciclo de ensayo.']

    complete = [cycle for cycle in cycles if cycle['completo']]
    on_time = [cycle for cycle in cycles if cycle['dentro_de_presupuesto']]
    if len(complete) < len(cycles):
        ready = False
        notes.append(
            f'{len(cycles) - len(complete)} de {len(cycles)} ciclos quedaron sin una vista '
            'por cámara. E2 espera las tres: revisa los motivos de rechazo de abajo.')
    if len(on_time) < len(cycles):
        ready = False
        notes.append(
            f'{len(cycles) - len(on_time)} de {len(cycles)} ciclos pasaron de 4 segundos. '
            'La naranja ya se fue cuando terminas.')

    inferences = [cycle['inferencia_ms_mediana'] for cycle in cycles
                  if cycle['inferencia_ms_mediana']]
    if inferences:
        median = statistics.median(inferences)
        if median > 400:
            notes.append(
                f'La inferencia tarda {median:.0f} ms por fotograma. Con {expected_cameras} '
                'cámaras eso deja pocas candidatas dentro de la ráfaga: considera '
                '--yolo-imgsz menor, exportar el modelo a ONNX, o subir --burst del ciclo.')

    thin = [name for cycle in cycles for name, count in cycle['candidatas'].items()
            if count <= 1]
    if thin:
        notes.append(
            f"Cámaras con una candidata o menos en algún ciclo: {', '.join(sorted(set(thin)))}. "
            'Con una sola candidata no hay de dónde elegir la mejor vista.')

    reasons = {}
    for cycle in cycles:
        for camera, counter in cycle['rechazos'].items():
            for reason, count in counter.items():
                reasons[reason] = reasons.get(reason, 0) + count
    advice = {
        'imagen_borrosa': 'Acorta --exposicion y agrega luz; revisa el foco fijo.',
        'imagen_oscura': 'Agrega luz sobre la naranja antes de bajar --min-brightness.',
        'confianza_yolo_baja': 'Mide el umbral con train_detector evaluate --barrido.',
        'fruta_ausente': 'Revisa el encuadre y la --roi: la naranja debe caer en la zona.',
        'varias_frutas_en_zona': 'Agrega --multi-fruta: la siguiente naranja asoma por el borde.',
        'fruta_cortada_en_borde': 'Centra la cámara o amplía el encuadre.',
        'inferencia_fuera_de_plazo': 'La inferencia no alcanza: baja resolución o usa ONNX.',
    }
    for reason, count in sorted(reasons.items(), key=lambda item: -item[1])[:4]:
        notes.append(f'Rechazo «{reason}» ×{count}. ' + advice.get(reason, ''))
    return ready, notes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--camera', type=int, default=0)
    parser.add_argument('--camera-2', dest='camera_2', type=int, default=1)
    parser.add_argument('--camera-3', dest='camera_3', type=int, default=2)
    parser.add_argument('--capture-width', type=int, default=1280)
    parser.add_argument('--capture-height', type=int, default=720)
    parser.add_argument('--ciclos', type=int, default=3,
                        help='Ciclos de ensayo; pon una naranja distinta en cada uno. '
                             'Con 0 solo revisa las cámaras, sin necesitar fruta')
    parser.add_argument('--lecturas', type=int, default=20,
                        help='Lecturas por cámara para medir latencia')
    parser.add_argument('--yolo-model', type=Path, default=None)
    parser.add_argument('--yolo-confidence', type=float, default=0.55)
    parser.add_argument('--roi', default='0.25,0.20,0.75,0.80')
    parser.add_argument('--guide-roi', default='0.36,0.25,0.64,0.75')
    parser.add_argument('--min-sharpness', type=float, default=65.0)
    parser.add_argument('--min-brightness', type=float, default=40.0)
    parser.add_argument('--min-contrast', type=float, default=10.0)
    parser.add_argument('--multi-fruta', action='store_true', default=True,
                        help='Activo por defecto: la naranja siguiente puede asomar por el borde')
    parser.add_argument('--sin-multi-fruta', dest='multi_fruta', action='store_false')
    parser.add_argument('--aumento-inferencia', action='store_true')
    parser.add_argument('--exposicion', type=float, default=None)
    parser.add_argument('--ganancia', type=float, default=None)
    parser.add_argument('--sin-autofoco', action='store_true')
    parser.add_argument('--foco', type=float, default=None)
    parser.add_argument('--sin-balance-auto', action='store_true')
    parser.add_argument('--balance-blancos', type=float, default=None)
    parser.add_argument('--fps', type=float, default=None)
    parser.add_argument('--buffer', type=int, default=1)
    parser.add_argument('--descartar-fotogramas', type=int, default=0)
    parser.add_argument('--backend', default=None,
                        help="Backend de captura: dshow, msmf, any. Por defecto prueba "
                             "dshow, luego msmf. Usa el que indique src.escanear_camaras")
    parser.add_argument('--sin-mjpg', dest='force_mjpg', action='store_false', default=True,
                        help='No forzar MJPG. En MSMF fijar el FOURCC tras abrir puede '
                             'dejar la cámara sin entregar fotogramas')
    parser.add_argument('--muestras', type=Path, default=Path('logs/muestras'),
                        help='Carpeta donde dejar una foto por cámara, para identificar '
                             'cuál índice es cuál. Vacío para no guardarlas')
    parser.add_argument('--informe', type=Path, default=None)
    args = parser.parse_args()

    indices = {'camara_0': args.camera, 'camara_1': args.camera_2, 'camara_2': args.camera_3}
    requested = (args.capture_width, args.capture_height)
    import cv2
    from .escanear_camaras import quiet
    quiet(cv2)        # sin esto el diluvio de advertencias tapa el diagnóstico
    detail = f"backend {args.backend or 'automático'}, "
    detail += 'MJPG' if args.force_mjpg else 'sin MJPG'
    print(f'Abriendo {len(indices)} cámaras a {requested[0]}×{requested[1]} ({detail})…\n')
    captures, statuses, resolution = bring_up(
        indices, *requested, settings=camera_settings_from_args(args),
        api=args.backend, force_mjpg=args.force_mjpg)
    for line in report_lines(statuses, resolution, requested):
        print(line)
    bringup_ok = len(captures) == len(indices)

    report = {'resolucion': list(resolution), 'resolucion_pedida': list(requested),
              'camaras': {name: status.diagnosis() for name, status in statuses.items()},
              'lecturas': {}, 'ciclos': []}
    cameras_only = False
    try:
        if not captures:
            print('\nNo hay ninguna cámara utilizable: no hay nada que ensayar.')
            return 1
        print('\nLatencia de lectura por cámara:')
        for name, capture in captures.items():
            measured = measure_reads(capture, args.lecturas)
            report['lecturas'][name] = measured
            print(f'  {name}: {json.dumps(measured, ensure_ascii=False)}')

        if args.muestras:
            saved = save_samples(captures, indices, args.muestras)
            if saved:
                print('\nUna foto de cada cámara, para identificar los índices:')
                for path in saved:
                    print(f'  {path}')
                print('  Ábrelas: la que vea la sala en vez de la pista es la del '
                      'notebook, y ese índice no va en la estación.')
                report['muestras'] = [str(path) for path in saved]

        if args.ciclos < 0:
            raise SystemExit('--ciclos no puede ser negativo')
        if args.ciclos == 0:
            print('\nSolo revisión de cámaras (--ciclos 0): no se carga el modelo.')
            raise _CamerasOnly()

        model_path = args.yolo_model
        if model_path is None:
            trained = Path('models/naranjas_artificiales.pt')
            model_path = trained if trained.is_file() else Path('models/yolov8n.pt')
        from .yolo_detector import YoloOrangeDetector
        detector = YoloOrangeDetector(
            model_path, args.yolo_confidence, multi_fruit=args.multi_fruta,
            test_time_augment=args.aumento_inferencia)
        print(f'\nModelo {model_path}: precalentando…')
        detector.warmup((args.capture_width, args.capture_height))

        base = CaptureConfig(
            roi=tuple(float(value) for value in args.roi.split(',')),
            guide_roi=tuple(float(value) for value in args.guide_roi.split(',')),
            min_sharpness=args.min_sharpness, min_brightness=args.min_brightness,
            min_contrast=args.min_contrast, multi_fruit=args.multi_fruta)
        configs = {name: base for name in captures}
        settings = CycleSettings()

        print(f'\nEnsayo de {args.ciclos} ciclos de {settings.timeout:g} s. '
              'Pon una naranja en posición y deja que se detenga antes de cada uno.')
        for number in range(1, args.ciclos + 1):
            input(f'  Ciclo {number}/{args.ciclos}: Enter cuando la naranja esté detenida… ')
            result = run_cycle(captures, detector, configs, settings,
                               fruit=f'N{number:03d}')
            report['ciclos'].append(result)
            mark = 'OK ' if result['completo'] and result['dentro_de_presupuesto'] else 'NO '
            print(f"  {mark}{result['segundos']:.2f} s, vistas "
                  f"{len(result['camaras_con_vista'])}/{len(captures)}, "
                  f"candidatas {result['candidatas']}")
            if result['rechazos']:
                print(f"      rechazos: {json.dumps(result['rechazos'], ensure_ascii=False)}")
    except _CamerasOnly:
        cameras_only = True
    finally:
        for capture in captures.values():
            for method in ('release', 'close'):
                action = getattr(capture, method, None)
                if callable(action):
                    try:
                        action()
                    except Exception:
                        pass
                    break

    ready, notes = verdict(bringup_ok, report['ciclos'], len(indices),
                           cycles_requested=not cameras_only)
    report['listo'] = ready
    report['observaciones'] = notes
    print('\n' + ('ESTACIÓN LISTA' if ready else 'ESTACIÓN NO LISTA'))
    for note in notes:
        print(f'- {note}')
    print('\nEsto mide este equipo, estas cámaras y este modelo. No dice nada sobre '
          'cuántas naranjas clasificará bien.')
    if args.informe:
        args.informe.parent.mkdir(parents=True, exist_ok=True)
        args.informe.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                encoding='utf-8')
        print(f'Informe guardado en {args.informe}')
    return 0 if ready else 1


if __name__ == '__main__':
    raise SystemExit(main())
