"""Diagnóstico local del montaje de dos USB, sin publicar nada a E2."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image
import numpy as np
from src.async_capture import LatestCamera
from src.camera import frame_to_image, open_camera
from src.config import CaptureConfig
from src.image_quality import quality_for_position
from src.paired_capture import rotate_image
from src.yolo_detector import YoloOrangeDetector


def collect(indices, output, seconds=2., interval=.15, rotations=(0, 0), confidence=.55,
            scene='unknown', fruit_id=None, lot_id=None):
    if len(indices) != 2 or len(set(indices)) != 2 or seconds <= 0 or interval <= 0:
        raise ValueError('Se requieren dos índices distintos y tiempos positivos')
    output = Path(output)
    if output.exists():
        raise FileExistsError(f'Usa una carpeta nueva: {output}')
    output.mkdir(parents=True)
    captures = {}
    frames = {index: [] for index in indices}
    started = time.monotonic()
    try:
        for index in indices:
            captures[index] = LatestCamera(lambda i=index: open_camera('opencv', i, 1280, 720)).start()
            ready_by = time.monotonic() + 10.
            while time.monotonic() < ready_by:
                frame, error = captures[index].snapshot()
                if frame is not None and float(np.mean(frame.pixels[::32, ::32])) > 5:
                    break
                time.sleep(.05)
            else:
                raise RuntimeError(f'La cámara {index} no entregó imagen iluminada en 10 s: {error}')
        deadline = time.monotonic() + seconds
        last_sequences = {index: -1 for index in indices}
        while time.monotonic() < deadline:
            sample_start = time.monotonic()
            for index in indices:
                frame, _ = captures[index].snapshot()
                if (frame is not None and frame.sequence > last_sequences[index]
                        and sample_start-frame.captured_at < .5):
                    last_sequences[index] = frame.sequence
                    frames[index].append((frame.captured_at-started, frame_to_image(frame.pixels)))
            time.sleep(max(0., interval-(time.monotonic()-sample_start)))
    finally:
        for camera in captures.values():
            camera.close()
    detector = YoloOrangeDetector(ROOT/'models/naranjas_artificiales.pt', confidence)
    detector.warmup((1280, 720))
    report = {'mode': 'diagnostic_only', 'timestamp': datetime.now(timezone.utc).isoformat(),
              'physical_oranges_counted': 0, 'indices': list(indices), 'seconds_requested': seconds,
              'confidence': confidence, 'scene': scene, 'fruit_id': fruit_id, 'lot_id': lot_id,
              'cameras': []}
    for index, rotation in zip(indices, rotations):
        rows = []
        config = CaptureConfig(min_contrast=10, rotation=rotation)
        for number, (captured_at, image) in enumerate(frames[index], 1):
            image = rotate_image(image, rotation)
            filename = f'camara_{index}_{number:02}.jpg'
            image.save(output/filename, quality=92)
            start = time.monotonic()
            position = detector(image, None, config)
            detection_ms = (time.monotonic()-start)*1000
            quality = quality_for_position(image, config, position)
            rows.append({'file': filename, 'captured_at_ms': round(captured_at*1000, 1),
                         'size': list(image.size), 'position_correct': position.correct,
                         'position_reason': position.reason, 'position_metrics': position.metrics,
                         'quality_accepted': quality.accepted, 'quality_reasons': list(quality.reasons),
                         'quality_metrics': quality.metrics, 'detection_ms': round(detection_ms, 2)})
        report['cameras'].append({'index': index, 'rotation': rotation,
            'frames': len(rows), 'valid_frames': sum(r['position_correct'] and r['quality_accepted'] for r in rows),
            'samples': rows})
    (output/'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--camera', type=int, required=True)
    parser.add_argument('--camera-2', type=int, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--seconds', type=float, default=2.)
    parser.add_argument('--interval', type=float, default=.15)
    parser.add_argument('--rotate', type=int, choices=(0, 90, 180, 270), default=0)
    parser.add_argument('--rotate-2', type=int, choices=(0, 90, 180, 270), default=0)
    parser.add_argument('--confidence', type=float, default=.55)
    parser.add_argument('--scene', choices=('unknown', 'orange', 'empty', 'hand', 'other'), default='unknown')
    parser.add_argument('--fruit-id', help='ID de la pieza física; repetirlo para sus giros')
    parser.add_argument('--lot-id', help='ID de la sesión de prueba')
    args = parser.parse_args()
    result = collect((args.camera, args.camera_2), args.output, args.seconds,
                     args.interval, (args.rotate, args.rotate_2), args.confidence,
                     args.scene, args.fruit_id, args.lot_id)
    print(json.dumps({'report': str(args.output/'report.json'),
        'cameras': [{key: row[key] for key in ('index', 'frames', 'valid_frames')}
                    for row in result['cameras']]}, ensure_ascii=False))
