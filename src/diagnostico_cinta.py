"""Mide el comportamiento del detector sobre la cinta, con video grabado o en vivo.

Para calibrar hay que conocer números que hoy no se miden: cuántos fotogramas dura
el paso de una fruta, qué fracción de fotogramas con fruta la detecta el modelo, y
cuántas naranjas distintas pasaron realmente. Con un video grabado de la pista se
pueden probar umbral, exposición y ROI repetidas veces sin estar en la máquina.

El número que condiciona todo lo demás es `fotogramas_por_fruta`: si el paso dura
pocos fotogramas, no hay configuración del detector que lo compense y hay que subir
FPS, ampliar la zona o bajar la velocidad de la cinta.

Este diagnóstico cuenta frutas **según el seguimiento**, que no es la verdad: es la
medición del propio sistema. Para saber si pierde o duplica fruta hay que comparar
su conteo con el conteo manual de las naranjas que se pusieron en la cinta.
"""

import argparse
import json
from pathlib import Path
import statistics

from PIL import Image

from .cinta import BeltSelector
from .config import CaptureConfig
from .image_quality import quality_for_position


def default_yolo_model() -> Path:
    trained = Path('models/naranjas_artificiales.pt')
    return trained if trained.is_file() else Path('models/yolov8n.pt')


def summarise(passages, detected_frames, total_frames, rejections,
              ambiguous_events, discarded_short) -> dict:
    """Resumen de una corrida. `passages` son los fotogramas de cada fruta."""
    summary = {
        'fotogramas_analizados': total_frames,
        'fotogramas_con_deteccion': detected_frames,
        'tasa_deteccion': round(detected_frames / total_frames, 4) if total_frames else 0.0,
        'frutas_seguidas': len(passages),
        'eventos_descartados_por_cortos': discarded_short,
        'eventos_con_vistas_ambiguas': ambiguous_events,
        'motivos_de_rechazo': dict(sorted(rejections.items(), key=lambda item: -item[1])),
    }
    if passages:
        summary['fotogramas_por_fruta'] = {
            'minimo': min(passages),
            'mediana': round(statistics.median(passages), 1),
            'maximo': max(passages),
        }
    return summary


def advice(summary: dict) -> list[str]:
    """Avisos accionables; no sustituyen la validación con fruta real."""
    notes = []
    passages = summary.get('fotogramas_por_fruta')
    if passages and passages['mediana'] < 5:
        notes.append(
            f"El paso de una fruta dura {passages['mediana']} fotogramas en mediana. "
            "Con menos de 5 no hay margen para elegir la mejor vista: sube --fps, "
            "amplía --roi o baja la velocidad de la cinta antes de tocar el detector.")
    if summary['tasa_deteccion'] < 0.5 and summary['fotogramas_analizados']:
        notes.append(
            f"Solo {summary['tasa_deteccion']:.0%} de los fotogramas tienen detección. "
            "Revisa el umbral con 'train_detector evaluate --barrido' y la exposición "
            "antes de culpar al modelo.")
    borrosos = summary['motivos_de_rechazo'].get('imagen_borrosa', 0)
    if borrosos and borrosos >= 0.3 * max(1, summary['fotogramas_con_deteccion']):
        notes.append(
            f"{borrosos} fotogramas se rechazaron por borrosos. Acorta --exposicion y "
            "agrega luz sobre la cinta; con ganancia alta el ruido baja la confianza.")
    if summary['eventos_con_vistas_ambiguas']:
        notes.append(
            f"{summary['eventos_con_vistas_ambiguas']} frutas pasaron acompañadas de otra "
            "en el mismo fotograma: la vista de las cámaras secundarias no se pudo "
            "asociar con certeza. Separa más la fruta en la cinta para esas tomas.")
    if summary['eventos_descartados_por_cortos']:
        notes.append(
            f"{summary['eventos_descartados_por_cortos']} detecciones duraron menos de "
            "los fotogramas mínimos y se descartaron como ruido. Si eran fruta real, "
            "baja --min-frames.")
    return notes


def run_video(path, detector, config, cameras=('camara_0',), fps=30.0,
              min_frames=2, missing_seconds=0.4, limit=None, output=None):
    import cv2

    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise ValueError(f'No se pudo abrir el video {path}')
    reported = capture.get(cv2.CAP_PROP_FPS)
    step = 1 / (reported if reported and reported > 0 else fps)
    selector = BeltSelector(cameras, missing_seconds=missing_seconds, min_frames=min_frames)
    passages, rejections = [], {}
    detected_frames = total_frames = ambiguous_events = 0
    saved = 0
    if output:
        Path(output).mkdir(parents=True, exist_ok=True)

    def handle(events):
        nonlocal ambiguous_events, saved
        for event in events:
            passages.append(event.frames_seen)
            if event.ambiguous_views:
                ambiguous_events += 1
            if output:
                for camera, image in event.frames.items():
                    image.save(Path(output) / f'fruta_{event.track_id:04d}_{camera}.jpg',
                               quality=92)
                    saved += 1

    try:
        while limit is None or total_frames < limit:
            ok, frame = capture.read()
            if not ok:
                break
            image = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            now = total_frames * step
            total_frames += 1
            position = detector(image, None, config)
            quality = quality_for_position(image, config, position)
            if position.candidate_boxes or position.subject_bounds:
                detected_frames += 1
            if position.reason:
                rejections[position.reason] = rejections.get(position.reason, 0) + 1
            for reason in quality.reasons:
                rejections[reason] = rejections.get(reason, 0) + 1
            handle(selector.observe({cameras[0]: image},
                                    {cameras[0]: (quality, position)}, now))
        handle(selector.flush())
    finally:
        capture.release()
    summary = summarise(passages, detected_frames, total_frames, rejections,
                        ambiguous_events, selector.discarded_short)
    if output:
        summary['vistas_guardadas'] = saved
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--video', type=Path, required=True,
                        help='Video de la cinta grabado con la cámara en su montaje definitivo')
    parser.add_argument('--yolo-model', type=Path, default=default_yolo_model())
    parser.add_argument('--yolo-confidence', type=float, default=0.55)
    parser.add_argument('--roi', default='0.25,0.20,0.75,0.80')
    parser.add_argument('--guide-roi', default='0.36,0.25,0.64,0.75')
    parser.add_argument('--min-sharpness', type=float, default=65.0)
    parser.add_argument('--min-brightness', type=float, default=40.0)
    parser.add_argument('--min-contrast', type=float, default=10.0)
    parser.add_argument('--min-frames', type=int, default=2,
                        help='Fotogramas mínimos para aceptar una fruta y no ruido')
    parser.add_argument('--missing-seconds', type=float, default=0.4,
                        help='Tiempo sin ver una fruta antes de dar por cerrado su paso')
    parser.add_argument('--fps', type=float, default=30.0,
                        help='FPS a usar si el video no los declara')
    parser.add_argument('--limit', type=int, default=None, help='Analizar solo N fotogramas')
    parser.add_argument('--aumento-inferencia', action='store_true')
    parser.add_argument('--clases-fruta', action='store_true')
    parser.add_argument('--nms-iou', type=float, default=None)
    parser.add_argument('--guardar-vistas', type=Path, default=None,
                        help='Carpeta donde guardar la mejor vista de cada fruta')
    parser.add_argument('--informe', type=Path, default=None,
                        help='Guardar el resumen como JSON')
    args = parser.parse_args()

    from .yolo_detector import YoloOrangeDetector
    detector = YoloOrangeDetector(
        args.yolo_model, args.yolo_confidence, multi_fruit=True,
        test_time_augment=args.aumento_inferencia,
        accept_fruit_classes=args.clases_fruta, nms_iou=args.nms_iou)
    config = CaptureConfig(
        roi=tuple(float(value) for value in args.roi.split(',')),
        guide_roi=tuple(float(value) for value in args.guide_roi.split(',')),
        min_sharpness=args.min_sharpness, min_brightness=args.min_brightness,
        min_contrast=args.min_contrast, multi_fruit=True)
    summary = run_video(args.video, detector, config, min_frames=args.min_frames,
                        missing_seconds=args.missing_seconds, fps=args.fps,
                        limit=args.limit, output=args.guardar_vistas)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    notes = advice(summary)
    if notes:
        print('\nQué revisar:')
        for note in notes:
            print(f'- {note}')
    print('\nEl conteo de frutas es la medición del propio sistema, no la verdad: '
          'compáralo con el número de naranjas que pusiste en la cinta.')
    if args.informe:
        args.informe.parent.mkdir(parents=True, exist_ok=True)
        args.informe.write_text(json.dumps(
            {'video': str(args.video), 'modelo': str(args.yolo_model),
             'umbral': args.yolo_confidence, 'resumen': summary, 'avisos': notes},
            ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'Informe guardado en {args.informe}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
