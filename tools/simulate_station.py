"""30 synthetic cycles + pinned E2 protocol with fake classifier; no cameras/network."""
import argparse
from pathlib import Path
import runpy
import sys
import threading
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import numpy as np
from PIL import Image
from src.capture_cycle import CAMERAS, CaptureCycle
from src.config import CaptureConfig
from src.cycle_output import dump, prepare_capture, snapshot
from src.detector import PositionResult
from src.image_quality import quality_for_position
from src.grouped_e2 import drain_grouped
from src.run_metrics import summarize


class FakeClassifier:
    def predict_orange(self, frames, photo_names):
        return {'predicted_class': 'buen_estado', 'confidence': .8, 'confidence_percent': 80.,
                'probabilities': {'buen_estado': .8, 'marginalmente_buena': .1, 'mal_estado': .1},
                'photos_count': len(frames), 'photos_agree': True,
                'photos': [{'image_name': name} for name in photo_names],
                'latency_preprocess_ms': 0., 'latency_inference_ms': 0., 'latency_ms': 0.}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--count', type=int, default=30)
    parser.add_argument('--output', type=Path, default=Path('logs')/('simulacion_'+uuid4().hex[:8]))
    args = parser.parse_args()
    if args.count < 1 or args.output.exists():
        parser.error('Usa --count positivo y una carpeta de salida nueva')
    args.output.mkdir(parents=True)
    started = time.monotonic()
    rng = np.random.default_rng(42)
    image = Image.fromarray(rng.integers(50, 200, (480, 640, 3), dtype=np.uint8))
    position = PositionResult(True, 'yolo', None, {'confianza_yolo': .9}, (200, 100, 400, 300))
    configs = {c: CaptureConfig(min_contrast=10) for c in CAMERAS}
    lot = 'Simulacion_sin_hardware'
    for number in range(1, args.count+1):
        cycle = CaptureCycle(lot, f'N{number:03}', 0.)
        for camera in CAMERAS:
            if number % 10 == 0 and camera == 'camara_2':
                cycle.reasons[camera]['camara_desconectada_simulada'] += 1
                continue
            ticket = cycle.reserve(camera, 1, .5, .5)
            cycle.accept(ticket, image, quality_for_position(image, configs[camera], position), position, 0., .51)
        cycle.tick(2.81); cycle.select(2.81)
        prepare_capture(snapshot(cycle, configs, 'SIMULATED_DETECTOR_NO_MODEL'),
                        args.output/'out', args.output/'evidence', clock=lambda: 3.1)
    namespace = runpy.run_path(str(ROOT/'tests/fixtures/e2_current_reference.py'))
    listener = namespace['StationListener'](FakeClassifier(), args.output/'channel', expected_photos=3)
    stop = threading.Event(); errors = []
    def serve():
        while not stop.wait(.001):
            try:
                listener.process_pending_oranges()
            except Exception as exc:
                errors.append(repr(exc)); return
    thread = threading.Thread(target=serve); thread.start()
    try:
        delivered = drain_grouped(args.output/'out', args.output/'channel', timeout=2.)
        second = drain_grouped(args.output/'out', args.output/'channel', timeout=2.)
    finally:
        stop.set(); thread.join(3.)
    if errors:
        raise RuntimeError(errors)
    reference = {'mode': 'simulation', 'confirmed_unseen_in_training': False, 'lot_id': lot,
                 'fruit_ids': [f'N{n:03}' for n in range(1, args.count+1)]}
    dump(args.output/'reference.json', reference)
    report = summarize(args.output, reference)
    report.update(confirmed_group_deliveries=delivered, redeliveries_on_second_drain=second,
                  e2_classifications=listener.processed_count,
                  exercise_wall_seconds=round(time.monotonic()-started, 3),
                  intentionally_missing_camera_every_tenth_cycle=True)
    assert delivered == args.count-args.count//10 and second == 0
    assert listener.processed_count == delivered and not report['physical_target_validated']
    dump(args.output/'summary.json', report)
    print(args.output/'summary.json')
    print('SIMULACIÓN. No mide rendimiento físico. Entregas:', delivered, 'Reenvíos duplicados:', second)


if __name__ == '__main__':
    main()
