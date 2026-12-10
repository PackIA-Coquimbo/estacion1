"""Diagnose E1 without cameras, network sends, or classifier weights.

The E2 protocol classes are extracted from a pinned source snapshot; only its
classifier is replaced. Issue flags describe observed failures, not passing QA.
"""
import argparse
import ast
from contextlib import redirect_stdout
from datetime import datetime, timezone
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
import subprocess
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import cv2
import numpy as np
from PIL import Image
from src import paired_capture as pc, send_e2
from src.burst import AutoBurst, BurstCollector
from src.detector import PositionResult
from src.image_quality import QualityResult

CAMERAS = ('camara_0', 'camara_1', 'camara_2')
GOOD = QualityResult(True, (), {'nitidez_laplaciano': 150, 'contraste': 30,
                              'brillo': 130, 'fraccion_saturada': 0})
POSITION = PositionResult(True, 'yolo', None, {'confianza_yolo': .9}, (200, 100, 400, 300))


def args_for(*extra):
    with patch.object(sys, 'argv', ['capture', '--lot', 'Audit', '--fruit', 'N001',
                                  '--camera', '0', '--camera-2', '1', '--camera-3', '2', *extra]):
        return pc.parse_args()


def e2_namespace(snapshot):
    oranges = {'__name__': 'audit_e2_oranges', '__file__': str(snapshot/'src/inf_erence/oranges.py')}
    exec(compile((snapshot/'src/inf_erence/oranges.py').read_text(encoding='utf-8'),
                 oranges['__file__'], 'exec'), oranges)
    client = {'__name__': 'audit_e2_client', '__file__': str(snapshot/'src/e5_client.py')}
    exec(compile((snapshot/'src/e5_client.py').read_text(encoding='utf-8'), client['__file__'], 'exec'), client)
    ns = {'__name__': 'audit_e2_protocol', 'QualityPredictor': object,
          'DeflectorController': object, 'HAS_OPENCV': True,
          'DEFAULT_PHOTO_TIMEOUT_SEC': 2., **oranges, **client}
    exec('from pathlib import Path\nfrom typing import *\nimport time,json,os,cv2,numpy as np,tempfile', ns)
    source = snapshot/'src/station_listener.py'
    tree = ast.parse(source.read_text(encoding='utf-8'))
    nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))
             and n.name in ('get_default_shm_dir', 'StationCommunicator', 'StationListener')]
    assert len(nodes) == 3
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), 'exec'), ns)
    return ns


class Predictor:
    """Synthetic outputs exercise protocol and grouping, never classification quality."""
    def predict_cv2(self, frame):
        return {'predicted_class': 'buen_estado', 'confidence': .8, 'confidence_percent': 80,
                'probabilities': {'buen_estado': .8, 'mal_estado': .1, 'marginalmente_buena': .1},
                'latency_preprocess_ms': 0, 'latency_inference_ms': 0}, None

    def predict_orange(self, frames, photo_names):
        result = self.predict_cv2(frames[0])[0]
        return {**result, 'photos_count': len(frames), 'photos_agree': True,
                'photos': [{'image_name': p} for p in photo_names],
                'latency_preprocess_ms': 0, 'latency_inference_ms': 0, 'latency_ms': 0}


def ranking_probe():
    collector = BurstCollector(('camara_0',), max_pairs=10, interval_seconds=.1, require_all=False)
    for index, (sharpness, contrast, brightness, clipped, confidence) in enumerate([
            (100, 50, 130, 0, 1), (200, 10, 180, .1, .5)]):
        quality = QualityResult(True, (), {'nitidez_laplaciano': sharpness, 'contraste': contrast,
                               'brillo': brightness, 'fraccion_saturada': clipped})
        position = PositionResult(True, 'yolo', None, {'confianza_yolo': confidence}, (0, 0, 120, 120))
        collector.offer({'camara_0': Image.new('RGB', (120, 120), (index, 0, 0))},
                        {'camara_0': (quality, position)}, float(index))
    selected, _ = collector.select_best(1, .7)
    kept = 100 if selected[0]['camara_0'].getpixel((0, 0))[0] == 0 else 200
    return {'minimum_expected': 140, 'selected_sharpness': kept, 'issue_reproduced': kept < 140}


def lock_probe(folder):
    lock = folder/'sender.lock'; stale = 987654321; lock.write_text(str(stale))
    observed = threading.Event(); acquired = threading.Event(); outcomes = []
    original_alive = send_e2._pid_alive

    def alive(pid):
        if pid != stale:
            return original_alive(pid)
        if threading.current_thread().name == 'sender-b':
            observed.set()
            if not acquired.wait(3):
                raise RuntimeError('First sender did not acquire lock')
        return False

    def second():
        try:
            send_e2._acquire_lock(lock); outcomes.append('B_acquired')
        except Exception as exc:
            outcomes.append(type(exc).__name__)

    with patch.object(send_e2, '_pid_alive', side_effect=alive):
        thread = threading.Thread(target=second, name='sender-b'); thread.start()
        try:
            assert observed.wait(3)
            send_e2._acquire_lock(lock); outcomes.append('A_acquired'); acquired.set()
        finally:
            acquired.set(); thread.join(4)
        assert not thread.is_alive()
    return {'outcomes': outcomes, 'issue_reproduced': set(outcomes) == {'A_acquired', 'B_acquired'}}


def incomplete_probe(folder):
    images = {c: Image.new('RGB', (640, 480), (180, 100, 30)) for c in CAMERAS[:2]}
    configs = {c: pc.CaptureConfig() for c in images}
    with patch.object(pc, 'quality_for_position', return_value=GOOD):
        metadata, _, manifest = pc.process_capture(images, 'Audit', 'N001', configs,
             folder/'out', folder/'evidence', position_detector=lambda *a: POSITION,
             expected_cameras=CAMERAS)
    return {'status': metadata['estado_captura'], 'incomplete': metadata['vistas_incompletas'],
            'images': len(images), 'published_to_outbox': manifest.is_relative_to(folder/'out'),
            'issue_reproduced': metadata['estado_captura'] == 'aceptada'}


def legacy_identity_probe(folder, ns):
    from src.client_e2 import publish
    out, channel = folder/'out', folder/'channel'
    publish({c: Image.new('RGB', (480, 640), (180, 100, 30)) for c in CAMERAS},
            {'id_lote': 'Audit', 'id_fruta': 'N001', 'id_captura': 'C001',
             'estado_captura': 'aceptada',
             'vistas': [{'camara': c, 'metodo_posicion': 'yolo'} for c in CAMERAS]}, out)
    listener = ns['StationListener'](Predictor(), channel)
    stop = threading.Event(); errors = []

    def listen():
        while not stop.wait(.001):
            try:
                listener.process_pending_event()
            except Exception as exc:
                errors.append(repr(exc)); break
    thread = threading.Thread(target=listen); thread.start()
    try:
        first = send_e2.drain(out, channel, timeout=2.)
        second = send_e2.drain(out, channel, timeout=2.)
    finally:
        stop.set(); thread.join(3)
    assert not thread.is_alive() and not errors, errors
    receipts = [json.loads(p.read_text(encoding='utf-8')) for p in (out/'.e2_receipts').glob('*.json')]
    ids = [{'id_lote': r['resultado_e2'].get('id_lote'),
            'id_fruta': r['resultado_e2'].get('id_fruta')} for r in receipts]
    return {'delivered_views': first, 'second_drain_views': second,
            'e2_processed_events': listener.processed_count, 'result_identities': ids,
            'issue_reproduced': any(x['id_fruta'] != 'N001' for x in ids)}


def grouped_e2_probe(folder, ns):
    listener = ns['StationListener'](Predictor(), folder/'default')
    comm = listener.communicator
    frame = np.full((640, 480, 3), 130, np.uint8)
    comm.send_orange_photos_from_station1('audit', 1, [frame, frame], id_lote='Audit', id_fruta='N001')
    early = listener.process_pending_oranges()
    path = comm.inbox_dir/ns['format_orange_photo_name']('audit', 1, 3)
    cv2.imwrite(str(path), frame)
    listener.process_pending_oranges()
    for key in listener._first_seen:
        listener._first_seen[key] -= 3
    late = listener.process_pending_oranges()
    fixed = ns['StationListener'](Predictor(), folder/'three', expected_photos=3)
    fixed.communicator.send_orange_photos_from_station1('audit', 1, [frame]*3,
                                                     id_lote='Audit', id_fruta='N001')
    complete = fixed.process_pending_oranges()
    fixed.communicator.send_orange_photos_from_station1('audit', 1, [frame]*3,
                                                     id_lote='Audit', id_fruta='N001')
    repeat = fixed.process_pending_oranges()
    return {'default_expected_photos': listener.expected_photos,
            'processed_after_only_two': len(early) == 1,
            'late_third_photo_result_count': len(late),
            'late_third_photo_complete': late[0]['complete'],
            'human_filename_parses': ns['parse_orange_photo_name']('Camara1naranja1.jpg'),
            'wire_filename_example': ns['format_orange_photo_name']('audit', 1, 1),
            'expected_three_control': {'results': len(complete), 'complete': complete[0]['complete'],
                  'photos': complete[0]['photos_count'], 'fruit_id': complete[0]['id_fruta']},
            'same_uid_reupload_processed_again': len(repeat) == 1,
            'issue_reproduced': bool(early and late)}


def dropout_probe():
    cycle = AutoBurst(CAMERAS, 2, 15, .1, 0, require_all=False, max_duration_seconds=2.4)
    images = {c: Image.new('RGB', (640, 480)) for c in CAMERAS}
    present = {c: (GOOD, POSITION) for c in CAMERAS}
    absent = {c: (GOOD, PositionResult(False, 'yolo', 'fruta_ausente', {})) for c in CAMERAS}
    cycle.observe(images, present, 0.)
    cycle.observe(images, absent, .1)
    ended = cycle.observe(images, absent, .2)
    cycle.observe(images, present, .3)
    return {'physical_cycle_simulated_as_unchanged': True, 'ended_after_two_missed_frames': ended is not None,
            'started_another_visual_cycle': cycle.active,
            'issue_reproduced': ended is not None and cycle.active}


def timing_probe(folder):
    args = args_for('--auto', '--burst-duration', '2.4', '--burst-count', '15', '--burst-keep', '1')
    args.output, args.evidence = folder/'out', folder/'evidence'
    class Detector:
        calls = 0
        def __call__(self, *_):
            self.calls += 1; time.sleep(.65); return POSITION
    detector = Detector(); args.position_detector = detector
    class Camera:
        def read(self):
            return True, np.full((480, 640, 3), 130, np.uint8)
        def get(self, key):
            return 640 if key == cv2.CAP_PROP_FRAME_WIDTH else 480
        def release(self):
            pass
    keys = iter((0, 0, ord('q')))
    start = time.monotonic()
    with patch.object(pc, 'open_camera', side_effect=lambda *a: Camera()), \
         patch.object(pc, 'quality_for_position', return_value=GOOD), \
         patch('cv2.imshow'), patch('cv2.waitKey', side_effect=lambda _: next(keys)), \
         patch('cv2.getWindowProperty', return_value=1), patch('cv2.destroyAllWindows'), redirect_stdout(StringIO()):
        result = pc.camera_loop(args, {c: pc.CaptureConfig() for c in CAMERAS}, {})
    elapsed = time.monotonic() - start
    return {'kind': 'controlled slow-detector simulation; no physical cameras',
            'simulated_detector_seconds_per_view': .65, 'configured_burst_seconds': 2.4,
            'measured_loop_and_publish_seconds': round(elapsed, 3), 'detector_calls': detector.calls,
            'published_images': len(list((folder/'out').rglob('*.jpg'))), 'exit_code': result,
            'issue_reproduced': elapsed > 4}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--e2-source', type=Path, required=True, help='Read-only E2 source snapshot at the commit listed in the report')
    parser.add_argument('--output', type=Path, default=ROOT/'logs/revision_etapa1/diagnosticos.json')
    options = parser.parse_args()
    if subprocess.run(['git','diff','--quiet','5a5ae09f82993f82fdf17776b347c3317dd069e3','--','src'],cwd=ROOT).returncode:
        parser.error('Diagnóstico histórico: requiere el código original 5a5ae09. En la versión nueva ejecuta unittest y tools/simulate_station.py.')
    ns = e2_namespace(options.e2_source)
    defaults = args_for()
    report = {'e1_commit': '5a5ae09f82993f82fdf17776b347c3317dd069e3',
              'e2_commit': '1901d1ea6407c75146ceab6a97467b4c385d2c94',
              'timestamp': datetime.now(timezone.utc).isoformat(),
              'classifier': 'simulated; actual pinned E2 protocol classes',
              'defaults': {'keep_per_camera': defaults.burst_keep, 'max_final_images': 3*defaults.burst_keep,
                           'burst_seconds': defaults.burst_duration, 'model': str(defaults.yolo_model)},
              'relative_sharpness': ranking_probe(), 'visual_dropout': dropout_probe()}
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        report['stale_pid_lock'] = lock_probe(folder)
        report['incomplete_capture'] = incomplete_probe(folder/'incomplete')
        report['real_e2_legacy_identity'] = legacy_identity_probe(folder/'legacy', ns)
        report['real_e2_grouped'] = grouped_e2_probe(folder/'grouped', ns)
        report['timing'] = timing_probe(folder/'timing')
    options.output.parent.mkdir(parents=True, exist_ok=True)
    options.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
