from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from src import paired_capture, windows_camera_launcher
from src.timed_capture import CycleRunner, DuplicateFruitError, cameras_ready
from src.async_capture import Frame
from src.capture_cycle import CAMERAS
from test_capture_cycle import CONFIGS, selected_cycle
from src.cycle_output import snapshot, prepare_capture


class EntrypointTests(unittest.TestCase):
    def test_cycle_waits_for_all_three_recent_nonblack_frames(self):
        import numpy as np
        frames = {camera: Frame(1, 1., np.full((8, 8, 3), 60, dtype=np.uint8))
                  for camera in CAMERAS}
        self.assertTrue(cameras_ready(frames, 1.1))
        frames[CAMERAS[0]] = Frame(1, 1., np.zeros((8, 8, 3), dtype=np.uint8))
        self.assertFalse(cameras_ready(frames, 1.1))
        frames[CAMERAS[0]] = Frame(1, .4, np.full((8, 8, 3), 60, dtype=np.uint8))
        self.assertFalse(cameras_ready(frames, 1.1))
        del frames[CAMERAS[2]]
        self.assertFalse(cameras_ready(frames, 1.1))

    def test_collection_cli_skips_yolo_and_dispatches_to_responsive_collector(self):
        with patch.object(sys, 'argv', ['capture', '--lot', 'L1', '--collect-training',
                                      '--camera', '0', '--camera-2', '1', '--camera-3', '2']), \
             patch('src.yolo_detector.YoloOrangeDetector', side_effect=AssertionError('YOLO should not load')), \
             patch('src.training_capture.run', return_value=0) as run:
            self.assertEqual(paired_capture.main(), 0)
            self.assertEqual(set(run.call_args.args[1]), {'camara_0', 'camara_1', 'camara_2'})

    def test_cycle_launcher_has_no_legacy_auto_flag_and_forwards_three_indices(self):
        with patch('src.windows_camera_launcher.discover_cameras', return_value=[(1, 'A'), (2, 'B'), (3, 'C')]), \
             patch('builtins.input', return_value='L1'), patch('subprocess.call', return_value=0) as call:
            # Tres cámaras hay que pedirlas: el default del montaje son dos.
            self.assertEqual(
                windows_camera_launcher.main(['--timed-cycle', '--cameras', '3']), 0)
            command = call.call_args.args[0]
            self.assertIn('--timed-cycle', command)
            self.assertNotIn('--auto', command)
            self.assertEqual(command[command.index('--camera-3')+1], '3')

    def test_three_logical_cameras_cannot_use_a_duplicate_device_in_cycle_mode(self):
        with patch.object(sys, 'argv', ['capture', '--lot', 'L1', '--timed-cycle',
                     '--camera', '0', '--camera-2', '0', '--camera-3', '2']), patch('builtins.print'):
            self.assertEqual(paired_capture.main(), 1)

    def test_ready_fruit_is_not_recaptured_after_process_restart(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            prepare_capture(snapshot(selected_cycle(), CONFIGS, 'test'), root/'out', root/'bad', clock=lambda: 3.1)
            runner = CycleRunner(lambda *_: None, CONFIGS, root/'out', root/'bad')
            try:
                with self.assertRaises(DuplicateFruitError):
                    runner.start('L1', 'N001')
                self.assertEqual(runner.start('L1', 'N002').fruit_id, 'N002')
            finally:
                runner.close()
