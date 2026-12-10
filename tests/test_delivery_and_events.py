import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PIL import Image

from src.channel_lock import ChannelLock
from src.cycle_output import dump, prepare_capture, snapshot
from src.cycle_trigger import TriggerInbox, emit
from src.delivery_state import reserve_delivery
from src.grouped_e2 import drain_grouped
from src.telemetry import validate_result
from src.training_capture import TrainingCollector
from src.training_samples import save_samples
from test_capture_cycle import selected_cycle, CONFIGS

REFERENCE = runpy.run_path(str(Path(__file__).parent/'fixtures/e2_current_reference.py'))


class Predictor:
    def predict_orange(self, frames, photo_names):
        return {'predicted_class': 'buen_estado', 'confidence': .8, 'confidence_percent': 80.,
                'probabilities': {'buen_estado': .8, 'marginalmente_buena': .1, 'mal_estado': .1},
                'photos_count': len(frames), 'photos_agree': True,
                'photos': [{'image_name': name} for name in photo_names],
                'latency_ms': 0., 'latency_preprocess_ms': 0., 'latency_inference_ms': 0.}


def package(root):
    return prepare_capture(snapshot(selected_cycle(), CONFIGS, 'simulated-model'),
                           root/'out', root/'bad', clock=lambda: 3.1)


class DeliveryTests(unittest.TestCase):
    def test_lock_is_released_when_owner_exits_without_cleanup(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'channel.lock'
            subprocess.run([sys.executable, '-B', '-c',
                'import os,sys; from pathlib import Path; from src.channel_lock import ChannelLock; '
                'owner=ChannelLock(Path(sys.argv[1])); os._exit(0)', str(path)],
                cwd=Path(__file__).resolve().parents[1], check=True, timeout=10.)
            with ChannelLock(path):
                self.assertTrue(path.exists())

    def test_delivery_cannot_switch_protocol_or_capture_for_same_fruit(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            metadata = {'id_lote': 'L1', 'id_fruta': 'N001', 'id_captura': 'C1'}
            reserve_delivery(root, metadata, 'grouped')
            reserve_delivery(root, metadata, 'grouped')
            with self.assertRaises(ValueError):
                reserve_delivery(root, metadata, 'legacy')
            with self.assertRaises(ValueError):
                reserve_delivery(root, dict(metadata, id_captura='C2'), 'grouped')

    def test_native_lock_excludes_second_owner_and_recovers_after_close(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'channel.lock'
            path.write_text('987654321', encoding='ascii')
            first = ChannelLock(path)
            try:
                with self.assertRaises(FileExistsError):
                    ChannelLock(path)
            finally:
                first.close()
            self.assertTrue(path.exists())
            with ChannelLock(path):
                self.assertTrue(path.exists())

    def test_actual_grouped_protocol_three_views_one_result_and_no_redelivery(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); result = package(root)
            listener = REFERENCE['StationListener'](Predictor(), root/'channel', expected_photos=3)
            stop = threading.Event(); errors = []
            def listen():
                while not stop.wait(.001):
                    try:
                        listener.process_pending_oranges()
                    except Exception as exc:
                        errors.append(repr(exc)); return
            thread = threading.Thread(target=listen); thread.start()
            try:
                self.assertEqual(drain_grouped(root/'out', root/'channel', 2.), 1)
                self.assertEqual(drain_grouped(root/'out', root/'channel', 2.), 0)
            finally:
                stop.set(); thread.join(2.)
            self.assertFalse(errors)
            self.assertEqual(listener.processed_count, 1)
            receipt = json.loads(next((root/'out/.e2_group_receipts').glob('*.json')).read_text())
            self.assertEqual(receipt['result']['id_fruta'], 'N001')
            self.assertEqual(receipt['result']['photos_count'], 3)
            e6 = json.loads((Path(result['manifest']).parent/'result_e6.json').read_text())
            self.assertEqual(e6['delivery_status'], 'delivered')

    def test_timeout_and_restart_reconcile_existing_remote_result_without_upload(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); package(root)
            with self.assertRaises(TimeoutError):
                drain_grouped(root/'out', root/'channel', .03)
            self.assertEqual(len(list((root/'channel/estacion2_inbox').glob('*.jpg'))), 3)
            self.assertEqual(len(list((root/'out/.e2_group_pending').glob('*.json'))), 1)
            listener = REFERENCE['StationListener'](Predictor(), root/'channel', expected_photos=3)
            self.assertEqual(len(listener.process_pending_oranges()), 1)
            self.assertEqual(drain_grouped(root/'out', root/'channel', .03), 1)
            self.assertEqual(listener.processed_count, 1)
            self.assertFalse(list((root/'channel/estacion2_inbox').glob('*.jpg')))
            self.assertEqual(drain_grouped(root/'out', root/'channel', .03), 0)

    def test_receiver_configured_for_two_is_not_confirmed_as_three(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); result = package(root)
            with self.assertRaises(TimeoutError):
                drain_grouped(root/'out', root/'channel', .03)
            listener = REFERENCE['StationListener'](Predictor(), root/'channel')
            listener.process_pending_oranges()
            with self.assertRaises(ValueError):
                drain_grouped(root/'out', root/'channel', .03)
            self.assertFalse(list((root/'out/.e2_group_receipts').glob('*.json')))
            payload = json.loads((Path(result['manifest']).parent/'result_e6.json').read_text())
            self.assertEqual(payload['delivery_status'], 'needs_review')

    def test_changed_image_never_enters_channel(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); result = package(root)
            next(Path(result['manifest']).parent.glob('*.jpg')).write_bytes(b'corrupt')
            with self.assertRaises(ValueError):
                drain_grouped(root/'out', root/'channel', .03)
            self.assertFalse(list((root/'channel/estacion2_inbox').glob('*.jpg')))

    def test_wrong_identity_response_preserves_pending(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); package(root)
            with self.assertRaises(TimeoutError):
                drain_grouped(root/'out', root/'channel', .03)
            listener = REFERENCE['StationListener'](Predictor(), root/'channel', expected_photos=3)
            listener.process_pending_oranges()
            path = next((root/'channel/estacion2_results').glob('*.json'))
            response = json.loads(path.read_text()); response['id_fruta'] = 'OTRA'; dump(path, response)
            with self.assertRaises(ValueError):
                drain_grouped(root/'out', root/'channel', .03)
            self.assertEqual(len(list((root/'out/.e2_group_pending').glob('*.json'))), 1)

    def test_ambiguous_partial_publication_does_not_reupload_consumed_views(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); result = package(root)
            with self.assertRaises(TimeoutError):
                drain_grouped(root/'out', root/'channel', .03)
            pending = next((root/'out/.e2_group_pending').glob('*.json'))
            data = json.loads(pending.read_text()); data['phase'] = 'publishing'; dump(pending, data)
            photos = sorted((root/'channel/estacion2_inbox').glob('*.jpg'))
            for photo in photos[:2]:
                photo.unlink()
            with self.assertRaises(RuntimeError):
                drain_grouped(root/'out', root/'channel', .03)
            self.assertEqual(list((root/'channel/estacion2_inbox').glob('*.jpg')), photos[2:])
            payload = json.loads((Path(result['manifest']).parent/'result_e6.json').read_text())
            self.assertEqual(payload['delivery_status'], 'needs_review')

    def test_event_identity_and_receipt_survive_restart_and_duplicate_event(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); emit(root/'events', 'L1', 'N001', 'stop1')
            inbox = TriggerInbox(root/'events', root/'ledger')
            request = inbox.peek(); inbox.started(request, 'C1')
            restarted = TriggerInbox(root/'events', root/'ledger')
            self.assertIsNone(restarted.peek())
            restarted.completed('C1', {'capture_complete': False, 'manifest': 'evidence.json'})
            emit(root/'events', 'L1', 'N001', 'retry1')
            retry = restarted.peek()
            self.assertEqual(retry.fruit_id, 'N001')
            self.assertNotEqual(retry.event_id, request.event_id)
            with self.assertRaises(ValueError):
                emit(root/'events', 'L1', 'N002', 'stop1')

    def test_png_writer_does_not_block_controls_or_mix_fruit_identity_or_pixels(self):
        release = threading.Event(); entered = threading.Event()
        def slow(*args):
            entered.set(); release.wait(2.); return save_samples(*args)
        with tempfile.TemporaryDirectory() as temp:
            collector = TrainingCollector(Path(temp), save=slow)
            original = Image.new('RGB', (40, 40), (200, 100, 10))
            try:
                start = time.monotonic()
                self.assertTrue(collector.submit({'camara_0': original}, 'N001', 'L1'))
                self.assertLess(time.monotonic()-start, .3)
                self.assertTrue(entered.wait(1.))
                original.paste((10, 10, 10), (0, 0, 40, 40))
                self.assertTrue(collector.submit({'camara_0': original}, 'N002', 'L1'))
            finally:
                release.set(); collector.close()
            records = [json.loads(p.read_text()) for p in Path(temp).glob('*.json')]
            by_id = {r['fruit_group']: r for r in records}
            self.assertEqual(set(by_id), {'L1__N001', 'L1__N002'})
            with Image.open(Path(temp)/by_id['L1__N001']['image']) as image:
                self.assertEqual(image.getpixel((0, 0)), (200, 100, 10))
            self.assertTrue(all(not r['reviewed'] and r['boxes'] is None for r in records))

    def test_e6_rejects_mismatched_counts_percent_confidence_and_fake_ready(self):
        with tempfile.TemporaryDirectory() as temp:
            payload = package(Path(temp))['result_payload']
            validate_result(payload)
            changed = json.loads(json.dumps(payload)); changed['images'][0]['detection_confidence'] = 95.
            with self.assertRaises(ValueError): validate_result(changed)
            changed = json.loads(json.dumps(payload)); changed['valid_images'] = 2
            with self.assertRaises(ValueError): validate_result(changed)
            changed = json.loads(json.dumps(payload)); changed['capture_complete'] = False
            with self.assertRaises(ValueError): validate_result(changed)
