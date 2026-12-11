import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PIL import Image

from src.async_capture import Frame, LatestCamera
from src.burst import BurstCollector, quality_score
from src.capture_cycle import CAMERAS, CaptureCycle, CycleSettings
from src.config import CaptureConfig
from src.cycle_output import load_ready, prepare_capture, snapshot
from src.detector import PositionResult
from src.image_quality import QualityResult
from src.timed_capture import CycleRunner


def quality(focus=150, accepted=True):
    return QualityResult(accepted, () if accepted else ('imagen_borrosa',),
                         {'nitidez_laplaciano': focus, 'brillo': 130., 'contraste': 35., 'fraccion_saturada': 0.})


POSITION = PositionResult(True, 'yolo', None, {'confianza_yolo': .9}, (200, 100, 400, 300))
IMAGE = Image.new('RGB', (640, 480), (180, 100, 30))
CONFIGS = {c: CaptureConfig(min_contrast=10) for c in CAMERAS}


def selected_cycle(cameras=CAMERAS, configured=None):
    """`configured` son las cámaras de la estación; `cameras`, las que entregaron."""
    cycle = CaptureCycle('L1', 'N001', 0., capture_id='C1',
                         cameras=configured or CAMERAS)
    for camera in cameras:
        ticket = cycle.reserve(camera, 1, .5, .5)
        assert ticket is not None
        cycle.accept(ticket, IMAGE, quality(), POSITION, 2., .51)
    cycle.tick(2.81)
    cycle.select(2.81)
    return cycle


class CycleTests(unittest.TestCase):
    def test_stabilization_fresh_frames_interval_and_candidate_limit(self):
        c = CaptureCycle('L1', 'N001', 0., CycleSettings(max_candidates=2))
        self.assertIsNone(c.reserve(CAMERAS[0], 1, .3, .3))
        self.assertIsNone(c.reserve(CAMERAS[0], 2, .3, .5))
        first = c.reserve(CAMERAS[0], 3, .5, .5)
        c.accept(first, IMAGE, quality(), POSITION, 1., .51)
        self.assertIsNone(c.reserve(CAMERAS[0], 3, .6, .6))
        self.assertIsNone(c.reserve(CAMERAS[0], 4, .55, .55))
        second = c.reserve(CAMERAS[0], 4, .7, .7)
        c.accept(second, IMAGE, quality(), POSITION, 1., .71)
        self.assertIsNone(c.reserve(CAMERAS[0], 5, 1., 1.))
        self.assertEqual(c.counts[CAMERAS[0]], 2)

    def test_best_index_is_independent_for_each_camera(self):
        c = CaptureCycle('L1', 'N001', 0.)
        foci = {CAMERAS[0]: [100, 400, 200], CAMERAS[1]: [400, 100, 200], CAMERAS[2]: [100, 200, 400]}
        for i, now in enumerate((.5, .7, .9)):
            for camera in CAMERAS:
                ticket = c.reserve(camera, i+1, now, now)
                c.accept(ticket, IMAGE, quality(foci[camera][i]), POSITION, 1., now+.01)
        c.tick(2.81)
        chosen = c.select(2.81)
        self.assertEqual([chosen[camera].ticket.index for camera in CAMERAS], [2, 1, 3])
        self.assertEqual(len(chosen), 3)

    def test_rejection_and_missed_detection_keep_identity_and_other_views(self):
        c = CaptureCycle('L1', 'N001', 0.)
        for camera in CAMERAS:
            ticket = c.reserve(camera, 1, .5, .5)
            position = POSITION if camera != CAMERAS[2] else PositionResult(False, 'yolo', 'fruta_ausente', {})
            c.accept(ticket, IMAGE, quality(), position, 1., .51)
        c.tick(2.81); chosen = c.select(2.81)
        self.assertEqual(set(chosen), set(CAMERAS[:2]))
        self.assertEqual(c.fruit_id, 'N001')
        self.assertIn('fruta_ausente', c.reasons[CAMERAS[2]])

    def test_late_and_foreign_results_cannot_contaminate_the_next_cycle(self):
        first = CaptureCycle('L1', 'N001', 0., capture_id='C1')
        ticket = first.reserve(CAMERAS[0], 1, .5, .5)
        self.assertFalse(first.accept(ticket, IMAGE, quality(), POSITION, 4000., 4.1))
        second = CaptureCycle('L1', 'N002', 5., capture_id='C2')
        self.assertFalse(second.accept(ticket, IMAGE, quality(), POSITION, 1., 5.5))
        self.assertFalse(second.candidates[CAMERAS[0]])
        self.assertEqual(second.fruit_id, 'N002')

    def test_absolute_gates_and_relative_focus_apply_before_first_winner(self):
        collector = BurstCollector(('camara_0',), require_all=False)
        for i, (focus, contrast, confidence) in enumerate(((100, 50, 1.), (200, 10, .5))):
            q = QualityResult(True, (), {'nitidez_laplaciano': focus, 'contraste': contrast,
                           'brillo': 130., 'fraccion_saturada': 0.})
            p = PositionResult(True, 'yolo', None, {'confianza_yolo': confidence}, (0, 0, 120, 120))
            collector.offer({'camara_0': Image.new('RGB', (120, 120), (i, 0, 0))}, {'camara_0': (q, p)}, i)
        selected, _ = collector.select_best(1, .7)
        self.assertEqual(selected[0]['camara_0'].getpixel((0, 0))[0], 1)
        self.assertLessEqual(quality_score(quality(1e20), POSITION), 100.)
        self.assertLess(quality_score(quality(100, accepted=False), POSITION), 0.)

    def test_exact_three_unique_jpegs_identity_dimensions_hash_and_readiness(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); c = selected_cycle()
            result = prepare_capture(snapshot(c, CONFIGS, 'test-model'), root/'out', root/'bad', clock=lambda: 3.1)
            self.assertTrue(result['capture_complete'])
            manifest = Path(result['manifest']); meta = load_ready(manifest)
            self.assertEqual(meta['id_fruta'], 'N001')
            self.assertEqual({p.name for p in manifest.parent.glob('*.jpg')},
                             {'Camara1naranja1.jpg', 'Camara2naranja1.jpg', 'Camara3naranja1.jpg'})
            for p in manifest.parent.glob('*.jpg'):
                with Image.open(p) as image:
                    self.assertEqual(image.size, (480, 640))
            payload = result['result_payload']
            self.assertEqual(payload['valid_images'], 3)
            self.assertEqual(payload['capture_status'], 'READY')
            self.assertEqual(payload['latency_total_ms'], 3100.)
            self.assertEqual(payload['delivery_status'], 'pending')
            with self.assertRaises(FileExistsError):
                prepare_capture(snapshot(c, CONFIGS, 'test'), root/'out', root/'bad', clock=lambda: 3.1)

    def test_incomplete_preserves_good_views_without_publishing_a_ready_package(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); c = selected_cycle(CAMERAS[:2])
            result = prepare_capture(snapshot(c, CONFIGS, 'test'), root/'out', root/'bad', clock=lambda: 3.1)
            self.assertFalse(result['capture_complete'])
            self.assertFalse(list((root/'out').rglob('*.jpg')))
            self.assertEqual(len(list((root/'bad').rglob('*.jpg'))), 2)
            self.assertEqual(result['result_payload']['missing_cameras'], [CAMERAS[2]])
            with self.assertRaises(ValueError):
                load_ready(result['manifest'])

    def test_slow_disk_cannot_seal_a_late_capture_as_successful(self):
        from src import cycle_output
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); c = selected_cycle(); now = [3.1]
            original = cycle_output._atomic_bytes
            def slow(path, data):
                original(path, data); now[0] += .4
            with patch.object(cycle_output, '_atomic_bytes', side_effect=slow):
                result = prepare_capture(snapshot(c, CONFIGS, 'test'), root/'out', root/'bad', clock=lambda: now[0])
            self.assertFalse(result['capture_complete'])
            self.assertGreater(result['result_payload']['latency_total_ms'], 4000)
            self.assertFalse(list(root.rglob('*.ready')))
            self.assertFalse(list((root/'out').rglob('*.jpg')))

    def test_blocked_inference_does_not_block_poll_or_deadline(self):
        release = threading.Event(); entered = threading.Event(); now = [0.]
        def detector(*_):
            entered.set(); release.wait(2.); return POSITION
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runner = CycleRunner(detector, CONFIGS, root/'out', root/'bad', clock=lambda: now[0])
            try:
                c = runner.start('L1', 'N001')
                now[0] = .5
                start = time.monotonic()
                runner.poll({camera: Frame(1, .5, IMAGE) for camera in CAMERAS})
                self.assertLess(time.monotonic()-start, .3)
                self.assertTrue(entered.wait(1.))
                now[0] = 4.1
                runner.poll({})
                self.assertEqual(c.state, 'INCOMPLETE')
                self.assertEqual(c.fruit_id, 'N001')
            finally:
                release.set(); runner.close()

    def test_reader_failure_does_not_prevent_other_camera_frames(self):
        import numpy as np
        class Good:
            def read(self):
                time.sleep(.005); return True, np.zeros((20, 30, 3), np.uint8)
            def release(self):
                pass
        def broken():
            raise RuntimeError('camera disconnected')
        good, bad = LatestCamera(Good).start(), LatestCamera(broken).start()
        try:
            until = time.monotonic()+1.
            while good.snapshot()[0] is None and time.monotonic() < until:
                time.sleep(.005)
            self.assertIsNotNone(good.snapshot()[0])
            self.assertIsNone(bad.snapshot()[0])
            self.assertIn('desconectada', bad.snapshot()[1])
        finally:
            good.close(); bad.close()

    def test_reader_recovers_after_initial_disconnect(self):
        import numpy as np
        attempts = []
        class Reconnected:
            def read(self):
                time.sleep(.005)
                return True, np.zeros((20, 30, 3), np.uint8)
            def release(self):
                pass
        def opener():
            attempts.append(True)
            if len(attempts) == 1:
                raise OSError('disconnected')
            return Reconnected()
        source = LatestCamera(opener).start()
        try:
            until = time.monotonic()+2.
            while source.snapshot()[0] is None and time.monotonic() < until:
                time.sleep(.01)
            frame, error = source.snapshot()
            self.assertIsNotNone(frame)
            self.assertIsNone(error)
            self.assertGreaterEqual(len(attempts), 2)
        finally:
            source.close()


if __name__ == '__main__':
    unittest.main()


class TwoCameraCycleTests(unittest.TestCase):
    """La estación debe poder correr con menos de tres cámaras."""

    def runner_with(self, cameras, temporary):
        from src.timed_capture import CycleRunner

        configs = {camera: CONFIGS[camera] for camera in cameras}
        return CycleRunner(lambda *a, **k: None, configs,
                           Path(temporary) / 'out', Path(temporary) / 'ev',
                           writer=lambda data: {'capture_complete': False})

    def test_a_two_camera_cycle_starts(self):
        import tempfile

        with tempfile.TemporaryDirectory() as temporary:
            runner = self.runner_with(('camara_0', 'camara_1'), temporary)
            try:
                self.assertEqual(runner.cameras, ('camara_0', 'camara_1'))
            finally:
                runner.close()

    def test_three_cameras_remain_the_normal_case(self):
        import tempfile

        with tempfile.TemporaryDirectory() as temporary:
            runner = self.runner_with(CAMERAS, temporary)
            try:
                self.assertEqual(runner.cameras, tuple(CAMERAS))
            finally:
                runner.close()

    def test_an_unknown_camera_name_is_still_rejected(self):
        import tempfile

        from src.timed_capture import CycleRunner

        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(ValueError, 'desconocidas'):
                CycleRunner(lambda *a, **k: None,
                            {'camara_9': CONFIGS['camara_0']},
                            Path(temporary) / 'out', Path(temporary) / 'ev',
                            writer=lambda data: {})

    def test_no_cameras_at_all_is_rejected(self):
        import tempfile

        from src.timed_capture import CycleRunner

        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(ValueError, 'al menos una'):
                CycleRunner(lambda *a, **k: None, {},
                            Path(temporary) / 'out', Path(temporary) / 'ev',
                            writer=lambda data: {})

    def test_readiness_only_waits_for_the_active_cameras(self):
        """Con dos cámaras, esperar la tercera dejaría el ciclo sin arrancar nunca."""
        from src.timed_capture import Frame, cameras_ready

        import numpy as np
        pixels = np.full((64, 64, 3), 120, dtype=np.uint8)
        frames = {'camara_0': Frame(1, 10.0, pixels), 'camara_1': Frame(1, 10.0, pixels)}
        self.assertTrue(cameras_ready(frames, 10.1, ('camara_0', 'camara_1')))
        self.assertFalse(cameras_ready(frames, 10.1, CAMERAS))


class StartupBrightnessTests(unittest.TestCase):
    """Por qué una cámara no arranca: hay que decir el número, no 'None'."""

    def frame(self, level, age=0.1):
        import numpy as np
        from src.timed_capture import Frame
        return Frame(1, 10.0 - age, np.full((64, 64, 3), level, dtype=np.uint8))

    def test_a_dark_scene_is_named_with_its_measured_brightness(self):
        from src.timed_capture import not_ready_reason

        reason = not_ready_reason(self.frame(2), 10.0)
        self.assertIn('brillo 2.0', reason)
        self.assertIn('--brillo-arranque', reason)

    def test_no_frame_at_all_is_a_different_message(self):
        from src.timed_capture import not_ready_reason

        self.assertIn('ningún fotograma', not_ready_reason(None, 10.0))

    def test_a_stale_frame_is_a_different_message(self):
        from src.timed_capture import not_ready_reason

        self.assertIn('antigüedad', not_ready_reason(self.frame(120, age=3.0), 10.0))

    def test_lowering_the_threshold_lets_a_dim_camera_start(self):
        from src.timed_capture import camera_ready

        dim = self.frame(3)
        self.assertFalse(camera_ready(dim, 10.0))
        self.assertTrue(camera_ready(dim, 10.0, min_brightness=1.0))


class PreviewLayoutTests(unittest.TestCase):
    """El panel sigue al número de cámaras activas."""

    def test_the_panel_matches_the_width_of_two_tiles(self):
        from src.timed_capture import status_panel

        panel = status_panel('L', 'F', 'IDLE', 0, 0, 0, True, width=800,
                             camera_count=2)
        self.assertEqual(panel.shape[1], 800)

    def test_the_waiting_message_names_the_real_camera_count(self):
        import cv2
        import numpy as np
        from src.timed_capture import status_panel

        # Se compara el panel con dos cámaras contra el de tres: deben diferir.
        two = status_panel('L', 'F', 'IDLE', 0, 0, 0, False, width=800, camera_count=2)
        three = status_panel('L', 'F', 'IDLE', 0, 0, 0, False, width=800, camera_count=3)
        self.assertFalse(np.array_equal(two, three))

    def test_text_stays_inside_a_narrow_panel(self):
        import numpy as np
        from src.timed_capture import status_panel

        panel = status_panel('L', 'F', 'IDLE', 0, 7, 2, True, width=800,
                             camera_count=2)
        # La última columna no debe quedar pintada: indicaría texto cortado.
        self.assertTrue(np.array_equal(panel[:, -1], panel[:, -2]))


class TwoCameraCompletenessTests(unittest.TestCase):
    """Con dos cámaras configuradas, dos vistas son una captura COMPLETA."""

    def two_camera_cycle(self):
        from src.capture_cycle import CaptureCycle

        cameras = ('camara_0', 'camara_1')
        cycle = CaptureCycle('L', 'N001', 0.0, CycleSettings(), cameras=cameras)
        self.assertEqual(cycle.cameras, cameras)
        return cycle

    def test_the_cycle_only_tracks_its_own_cameras(self):
        cycle = self.two_camera_cycle()
        self.assertEqual(sorted(cycle.candidates), ['camara_0', 'camara_1'])
        self.assertNotIn('camara_2', cycle.counts)

    def test_a_missing_third_camera_is_not_reported_as_missing(self):
        cycle = self.two_camera_cycle()
        self.assertEqual(cycle.missing_cameras, ['camara_0', 'camara_1'])
        self.assertNotIn('camara_2', cycle.missing_cameras)

    def test_two_views_make_a_complete_capture(self):
        """Antes, dos vistas siempre daban capture_complete=false."""
        import tempfile

        cameras = ('camara_0', 'camara_1')
        data = snapshot(selected_cycle(cameras=cameras, configured=cameras),
                        {c: CONFIGS[c] for c in cameras}, 'test')
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            prepare_capture(data, root / 'out', root / 'ev', clock=lambda: 3.1)
            manifest = next((root / 'out').rglob('naranja*.json'))
            metadata = json.loads(manifest.read_text(encoding='utf-8'))
        self.assertEqual(metadata['camaras_esperadas'], list(cameras))
        self.assertEqual(metadata['missing_cameras'], [])
        self.assertFalse(metadata['vistas_incompletas'])
        self.assertEqual(len(metadata['vistas']), 2)

    def test_three_configured_cameras_still_require_three_views(self):
        """Si la estación tiene tres, dos vistas siguen siendo incompletas."""
        import tempfile

        data = snapshot(selected_cycle(cameras=('camara_0', 'camara_1')),
                        CONFIGS, 'test')
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            result = prepare_capture(data, root / 'out', root / 'ev',
                                     clock=lambda: 3.1)
        self.assertFalse(result['capture_complete'])
        self.assertEqual(result['result_payload']['missing_cameras'], ['camara_2'])
