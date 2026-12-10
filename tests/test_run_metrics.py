import json
from pathlib import Path
import tempfile
import unittest

from src.capture_cycle import CAMERAS, CaptureCycle
from src.cycle_output import dump, prepare_capture, snapshot
from src.run_metrics import summarize
from test_capture_cycle import CONFIGS, IMAGE, POSITION, quality, selected_cycle


class MetricsTests(unittest.TestCase):
    def test_quality_rejection_is_distinct_from_detection_and_missing_physical_ids(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            c = CaptureCycle('L1', 'N001', 0.)
            for camera in CAMERAS:
                ticket = c.reserve(camera, 1, .5, .5)
                c.accept(ticket, IMAGE, quality(accepted=camera!='camara_2'), POSITION, 1., .51)
            c.tick(2.81); c.select(2.81)
            result = prepare_capture(snapshot(c, CONFIGS, 'simulated'), root/'out', root/'bad', clock=lambda: 3.1)
            self.assertFalse(result['capture_complete'])
            reference = {'mode': 'simulation', 'lot_id': 'L1', 'fruit_ids': ['N001', 'N002']}
            report = summarize(root, reference)
            self.assertEqual(report['lost_fruit_ids'], ['N002'])
            self.assertEqual(report['detection_rate_per_camera_first_cycle']['camara_2'], .5)
            self.assertEqual(report['rejected_candidate_images'], 1)
            self.assertEqual(report['rejected_or_missing_selected_views'], 1)
            self.assertFalse(report['physical_target_validated'])
            reference['mode'] = 'physical'
            with self.assertRaises(ValueError): summarize(root, reference)

    def test_multiple_ready_attempts_of_one_fruit_are_reported_as_duplicates(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            result = prepare_capture(snapshot(selected_cycle(), CONFIGS, 'simulated'), root/'out', root/'bad', clock=lambda: 3.1)
            payload = json.loads(json.dumps(result['result_payload']))
            payload['capture_id'] = 'OTHER'
            dump(root/'other/result_e6.json', payload)
            report = summarize(root, {'mode': 'simulation', 'lot_id': 'L1', 'fruit_ids': ['N001']})
            self.assertEqual(report['duplicate_ready_fruit_ids'], ['N001'])
            self.assertEqual(report['attempts'], 2)
