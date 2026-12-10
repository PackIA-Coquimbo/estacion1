"""Ensaya un ciclo real de 4 s con dos USB; el tercer ángulo queda incompleto."""
import argparse
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np
from src.async_capture import LatestCamera
from src.camera import open_camera
from src.capture_cycle import CAMERAS, CycleSettings
from src.config import CaptureConfig
from src.timed_capture import CycleRunner
from src.yolo_detector import YoloOrangeDetector


def run(indices, output, lot, fruit, confidence=.55):
    if len(set(indices)) != 2:
        raise ValueError('Se necesitan dos cámaras distintas')
    root = Path(output)
    if root.exists():
        raise FileExistsError(f'Usa otra carpeta: {root}')
    root.mkdir(parents=True)
    sources = {}
    runner = None
    try:
        # Start devices one by one: simultaneous opening was intermittent here.
        for camera, index in zip(CAMERAS[:2], indices):
            source = LatestCamera(lambda i=index: open_camera('opencv', i, 1280, 720)).start()
            sources[camera] = source
            until = time.monotonic()+10.
            while time.monotonic() < until:
                frame, error = source.snapshot()
                if frame is not None and float(np.mean(frame.pixels[::32, ::32])) > 5:
                    break
                time.sleep(.05)
            else:
                raise RuntimeError(f'Cámara {index} sin imagen iluminada: {error}')
        detector = YoloOrangeDetector(ROOT/'models/naranjas_artificiales.pt', confidence)
        detector.warmup((1280, 720))
        configs = {camera: CaptureConfig(min_contrast=10) for camera in CAMERAS}
        runner = CycleRunner(detector, configs, root/'out', root/'evidence',
                             'naranjas_artificiales.pt', CycleSettings())
        cycle = runner.start(lot, fruit)
        until = time.monotonic()+6.
        while time.monotonic() < until:
            frames, errors = {}, {'camara_2': 'tercera_camara_no_conectada'}
            for camera, source in sources.items():
                frame, error = source.snapshot()
                if frame is not None:
                    frames[camera] = frame
                if error:
                    errors[camera] = error
            runner.poll(frames, errors)
            if cycle.result is not None:
                break
            time.sleep(.01)
        if cycle.result is None:
            raise TimeoutError('El guardado no terminó en 6 s')
        report = {'mode': 'physical_two_usb_trial', 'camera_indices': list(indices),
                  'third_camera_connected': False, 'result': cycle.result['result_payload'],
                  'manifest': cycle.result['manifest']}
        (root/'trial.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        return report
    finally:
        if runner is not None:
            runner.close()
        for source in sources.values():
            source.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--camera', type=int, required=True)
    parser.add_argument('--camera-2', type=int, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--lot', default='Prueba_pista_E6')
    parser.add_argument('--fruit', default='N001')
    parser.add_argument('--confidence', type=float, default=.55)
    args = parser.parse_args()
    result = run((args.camera, args.camera_2), args.output, args.lot, args.fruit, args.confidence)
    data = result['result']
    print(json.dumps({'capture_status': data['capture_status'], 'valid_images': data['valid_images'],
        'candidate_counts': [image['candidate_count'] for image in data['images']],
        'latency_total_ms': data['latency_total_ms'], 'manifest': result['manifest']},
        ensure_ascii=False))
