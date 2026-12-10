"""Ensayo previo: medición de lecturas, ciclo real de 4 s y veredicto."""

import unittest

import numpy as np

from src.capture_cycle import CycleSettings
from src.config import CaptureConfig
from src.detector import PositionResult
from src.preparar_estacion import measure_reads, run_cycle, verdict

CAMERAS = ('camara_0', 'camara_1', 'camara_2')


class Clock:
    """Reloj controlado: el ensayo no puede depender del tiempo real."""

    def __init__(self, step=0.02):
        self.value = 0.0
        self.step = step

    def __call__(self):
        self.value += self.step
        return self.value


class FakeCapture:
    def __init__(self, fail_every=0):
        self.reads = 0
        self.fail_every = fail_every

    def read(self):
        self.reads += 1
        if self.fail_every and self.reads % self.fail_every == 0:
            return False, None
        return True, np.full((480, 640, 3), 120, dtype=np.uint8)


def detector_for(found=True, bounds=(200, 150, 420, 370)):
    def detect(image, reference, config, manual_confirmed=False):
        if not found:
            return PositionResult(False, 'yolo', 'fruta_ausente', {'frutas_detectadas': 0})
        return PositionResult(True, 'yolo', None, {'confianza_yolo': 0.8},
                              bounds, ((bounds, 0.8),))
    return detect


def cycle_config():
    return CaptureConfig(roi=(0, 0, 1, 1), min_sharpness=0.0, min_brightness=0.0,
                         min_contrast=0.0, min_subject_width=10, min_subject_height=10,
                         multi_fruit=True)


class ReadMeasurementTests(unittest.TestCase):
    def test_latency_and_fps_are_reported(self):
        measured = measure_reads(FakeCapture(), 10, clock=Clock(step=0.05))
        self.assertEqual(measured['lecturas'], 10)
        self.assertEqual(measured['fallidas'], 0)
        self.assertGreater(measured['latencia_ms_mediana'], 0)
        self.assertGreater(measured['fps_estimado'], 0)

    def test_failed_reads_are_counted_not_hidden(self):
        measured = measure_reads(FakeCapture(fail_every=2), 10, clock=Clock(step=0.05))
        self.assertEqual(measured['fallidas'], 5)
        self.assertEqual(measured['lecturas'], 5)

    def test_a_camera_that_never_reads_reports_zero(self):
        class Dead:
            def read(self):
                raise RuntimeError('sin señal')

        measured = measure_reads(Dead(), 3)
        self.assertEqual(measured['lecturas'], 0)
        self.assertEqual(measured['fallidas'], 3)
        self.assertNotIn('fps_estimado', measured)


class CycleRehearsalTests(unittest.TestCase):
    def test_a_good_cycle_delivers_one_view_per_camera(self):
        captures = {name: FakeCapture() for name in CAMERAS}
        configs = {name: cycle_config() for name in CAMERAS}
        result = run_cycle(captures, detector_for(), configs, CycleSettings(),
                           clock=Clock(step=0.02))
        self.assertTrue(result['completo'])
        self.assertEqual(sorted(result['camaras_con_vista']), list(CAMERAS))
        self.assertEqual(result['camaras_sin_vista'], [])
        self.assertGreater(result['inferencias'], 0)

    def test_a_cycle_without_fruit_reports_which_cameras_failed(self):
        captures = {name: FakeCapture() for name in CAMERAS}
        configs = {name: cycle_config() for name in CAMERAS}
        result = run_cycle(captures, detector_for(found=False), configs, CycleSettings(),
                           clock=Clock(step=0.02))
        self.assertFalse(result['completo'])
        self.assertEqual(sorted(result['camaras_sin_vista']), list(CAMERAS))
        self.assertIn('fruta_ausente', result['rechazos']['camara_0'])

    def test_a_detector_that_crashes_does_not_abort_the_rehearsal(self):
        def exploding(image, reference, config, manual_confirmed=False):
            raise RuntimeError('modelo roto')

        captures = {name: FakeCapture() for name in CAMERAS}
        configs = {name: cycle_config() for name in CAMERAS}
        result = run_cycle(captures, exploding, configs, CycleSettings(), clock=Clock(step=0.02))
        self.assertFalse(result['completo'])
        self.assertIn('error_inferencia', result['rechazos']['camara_0'])

    def test_slow_inference_shows_up_as_fewer_candidates(self):
        """Si la inferencia es lenta caben menos candidatas en la ráfaga."""
        fast = run_cycle({n: FakeCapture() for n in CAMERAS}, detector_for(),
                         {n: cycle_config() for n in CAMERAS}, CycleSettings(),
                         clock=Clock(step=0.02))
        slow = run_cycle({n: FakeCapture() for n in CAMERAS}, detector_for(),
                         {n: cycle_config() for n in CAMERAS}, CycleSettings(),
                         clock=Clock(step=0.12))
        self.assertGreater(sum(fast['candidatas'].values()),
                           sum(slow['candidatas'].values()))


class VerdictTests(unittest.TestCase):
    def good_cycle(self):
        return {'completo': True, 'dentro_de_presupuesto': True, 'candidatas':
                {name: 5 for name in CAMERAS}, 'rechazos': {},
                'inferencia_ms_mediana': 120.0, 'segundos': 3.4}

    def test_everything_fine_is_ready(self):
        ready, notes = verdict(True, [self.good_cycle()], 3)
        self.assertTrue(ready)
        self.assertEqual(notes, [])

    def test_cameras_not_opening_blocks_everything(self):
        ready, notes = verdict(False, [self.good_cycle()], 3)
        self.assertFalse(ready)
        self.assertIn('cámaras', notes[0])

    def test_an_incomplete_cycle_is_not_ready(self):
        cycle = self.good_cycle() | {'completo': False}
        ready, notes = verdict(True, [cycle], 3)
        self.assertFalse(ready)
        self.assertTrue(any('E2 espera las tres' in note for note in notes))

    def test_going_over_four_seconds_is_not_ready(self):
        cycle = self.good_cycle() | {'dentro_de_presupuesto': False}
        ready, notes = verdict(True, [cycle], 3)
        self.assertFalse(ready)
        self.assertTrue(any('4 segundos' in note for note in notes))

    def test_slow_inference_is_called_out_with_a_remedy(self):
        cycle = self.good_cycle() | {'inferencia_ms_mediana': 900.0}
        _, notes = verdict(True, [cycle], 3)
        self.assertTrue(any('ONNX' in note for note in notes))

    def test_a_single_candidate_leaves_nothing_to_choose_from(self):
        cycle = self.good_cycle() | {'candidatas': {'camara_0': 1, 'camara_1': 5,
                                                    'camara_2': 5}}
        _, notes = verdict(True, [cycle], 3)
        self.assertTrue(any('una candidata' in note for note in notes))

    def test_rejection_reasons_come_with_concrete_advice(self):
        cycle = self.good_cycle() | {
            'completo': False,
            'rechazos': {'camara_0': {'imagen_borrosa': 7, 'varias_frutas_en_zona': 3}}}
        _, notes = verdict(True, [cycle], 3)
        joined = '\n'.join(notes)
        self.assertIn('exposicion', joined)
        self.assertIn('--multi-fruta', joined)

    def test_no_cycles_is_never_ready(self):
        ready, notes = verdict(True, [], 3)
        self.assertFalse(ready)
        self.assertTrue(any('ningún ciclo' in note for note in notes))


if __name__ == '__main__':
    unittest.main()


class CamerasOnlyTests(unittest.TestCase):
    """Revisión sin fruta: no puede afirmar que la estación esté lista."""

    def test_cameras_only_does_not_claim_the_cycle_works(self):
        ready, notes = verdict(True, [], 3, cycles_requested=False)
        self.assertTrue(ready)
        self.assertTrue(any('--ciclos 3' in note for note in notes))

    def test_cameras_only_still_fails_when_a_camera_is_missing(self):
        ready, notes = verdict(False, [], 3, cycles_requested=False)
        self.assertFalse(ready)
        self.assertTrue(any('cámaras' in note for note in notes))


class SampleTests(unittest.TestCase):
    """Identificar los índices mirando lo que ve cada cámara."""

    def test_one_photo_per_camera_named_by_index(self):
        import tempfile
        from pathlib import Path
        from src.preparar_estacion import save_samples

        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary) / 'muestras'
            saved = save_samples({'camara_0': FakeCapture(), 'camara_1': FakeCapture()},
                                 {'camara_0': 1, 'camara_1': 2}, folder)
        self.assertEqual(len(saved), 2)
        self.assertEqual(sorted(path.name for path in saved),
                         ['camara_0_indice1.jpg', 'camara_1_indice2.jpg'])

    def test_a_camera_without_frames_is_skipped_not_fatal(self):
        import tempfile
        from pathlib import Path
        from src.preparar_estacion import save_samples

        class Dead:
            def read(self):
                return False, None

        with tempfile.TemporaryDirectory() as temporary:
            saved = save_samples({'camara_0': FakeCapture(), 'camara_2': Dead()},
                                 {'camara_0': 1, 'camara_2': 3},
                                 Path(temporary) / 'muestras')
        self.assertEqual([path.name for path in saved], ['camara_0_indice1.jpg'])
