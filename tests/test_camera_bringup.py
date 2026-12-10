"""Apertura de tres cámaras USB: reintentos, respaldo de resolución y diagnóstico."""

import unittest

import numpy as np

from src.camera_bringup import (CameraStatus, bring_up, decode_fourcc, frame_is_black,
                                report_lines)


class FakeCv2:
    CAP_PROP_FRAME_WIDTH = 3
    CAP_PROP_FRAME_HEIGHT = 4
    CAP_PROP_FOURCC = 6


def mjpg_code():
    return sum(ord(letter) << shift for letter, shift in zip('MJPG', (0, 8, 16, 24)))


class FakeCapture:
    """Cámara simulada: fotogramas negros al principio, luego imagen."""

    def __init__(self, width, height, black_first=0, fail_reads=0, never_good=False,
                 fourcc=None):
        self.width, self.height = width, height
        self.black_first = black_first
        self.fail_reads = fail_reads
        self.never_good = never_good
        self.fourcc = mjpg_code() if fourcc is None else fourcc
        self.released = False

    def read(self):
        if self.fail_reads > 0:
            self.fail_reads -= 1
            return False, None
        if self.black_first > 0:
            self.black_first -= 1
            return True, np.zeros((self.height, self.width, 3), dtype=np.uint8)
        if self.never_good:
            return True, np.zeros((self.height, self.width, 3), dtype=np.uint8)
        return True, np.full((self.height, self.width, 3), 120, dtype=np.uint8)

    def get(self, prop):
        return {FakeCv2.CAP_PROP_FRAME_WIDTH: self.width,
                FakeCv2.CAP_PROP_FRAME_HEIGHT: self.height,
                FakeCv2.CAP_PROP_FOURCC: self.fourcc}[prop]

    def release(self):
        self.released = True


class Clock:
    def __init__(self):
        self.value = 0.0

    def __call__(self):
        return self.value

    def sleep(self, seconds):
        self.value += seconds


def run(behaviour, indices=None, width=1280, height=720, **kwargs):
    """`behaviour` decide qué cámara simulada entregar en cada apertura."""
    indices = indices or {'camara_0': 0, 'camara_1': 1, 'camara_2': 2}
    clock = Clock()
    opened = []

    def opener(_backend, index, open_width, open_height, _settings,
               _api=None, _force_mjpg=True):
        opened.append((index, open_width, open_height))
        capture = behaviour(index, open_width, open_height)
        if capture is None:
            raise RuntimeError(f'No se pudo abrir la camara OpenCV {index}')
        return capture

    captures, statuses, resolution = bring_up(
        indices, width, height, opener=opener, cv2_module=FakeCv2,
        clock=clock, sleep=clock.sleep, stagger_seconds=0.6, **kwargs)
    return captures, statuses, resolution, opened, clock


class BringUpTests(unittest.TestCase):
    def test_three_cameras_open_at_the_requested_resolution(self):
        captures, statuses, resolution, opened, _ = run(
            lambda index, w, h: FakeCapture(w, h))
        self.assertEqual(len(captures), 3)
        self.assertEqual(resolution, (1280, 720))
        self.assertTrue(all(status.usable for status in statuses.values()))
        self.assertEqual([entry[0] for entry in opened], [0, 1, 2])

    def test_cameras_are_opened_one_at_a_time_with_a_pause(self):
        """Abrirlas en bloque hace fallar a la segunda o tercera en varios drivers."""
        _, _, _, _, clock = run(lambda index, w, h: FakeCapture(w, h))
        # Dos pausas de 0.6 s entre las tres aperturas, más las lecturas.
        self.assertGreaterEqual(clock.value, 1.2)

    def test_initial_black_frames_are_tolerated_not_fatal(self):
        captures, statuses, _, _, _ = run(
            lambda index, w, h: FakeCapture(w, h, black_first=4))
        self.assertEqual(len(captures), 3)
        self.assertTrue(all(status.black_frames >= 1 for status in statuses.values()))
        self.assertTrue(all(status.usable for status in statuses.values()))

    def test_a_transient_failure_is_retried(self):
        calls = {'count': 0}

        def behaviour(index, w, h):
            if index == 2:
                calls['count'] += 1
                if calls['count'] == 1:
                    return None
            return FakeCapture(w, h)

        captures, statuses, _, _, _ = run(behaviour, attempts=3)
        self.assertEqual(len(captures), 3)
        self.assertEqual(statuses['camara_2'].attempts, 2)

    def test_resolution_drops_when_the_third_camera_does_not_fit(self):
        """Tres flujos de 1280x720 pueden no caber en un mismo controlador USB."""
        def behaviour(index, w, h):
            if index == 2 and w * h > 848 * 480:
                return FakeCapture(w, h, never_good=True)
            return FakeCapture(w, h)

        captures, statuses, resolution, _, _ = run(behaviour, attempts=1, warmup_timeout=0.5)
        self.assertEqual(resolution, (848, 480))
        self.assertEqual(len(captures), 3)
        self.assertTrue(all(status.usable for status in statuses.values()))

    def test_best_attempt_is_kept_when_no_resolution_fits_all(self):
        def behaviour(index, w, h):
            if index == 2:
                return FakeCapture(w, h, never_good=True)
            return FakeCapture(w, h)

        captures, statuses, _, _, _ = run(behaviour, attempts=1, warmup_timeout=0.5)
        self.assertEqual(len(captures), 2)
        self.assertFalse(statuses['camara_2'].usable)
        self.assertTrue(statuses['camara_0'].usable)

    def test_unused_captures_are_released_not_leaked(self):
        """Dejar una cámara abierta impide reabrirla en el siguiente intento."""
        made = []

        def behaviour(index, w, h):
            capture = FakeCapture(w, h, never_good=(index == 2))
            made.append(capture)
            return capture

        run(behaviour, attempts=1, warmup_timeout=0.5)
        discarded = [capture for capture in made if capture.released]
        self.assertTrue(discarded, 'las cámaras descartadas deben liberarse')

    def test_duplicate_indices_are_rejected(self):
        with self.assertRaises(ValueError):
            bring_up({'camara_0': 1, 'camara_1': 1}, 640, 480,
                     opener=lambda *a, **k: None, cv2_module=FakeCv2)

    def test_no_cameras_is_rejected(self):
        with self.assertRaises(ValueError):
            bring_up({}, 640, 480, opener=lambda *a, **k: None, cv2_module=FakeCv2)


class DiagnosisTests(unittest.TestCase):
    def test_camera_that_does_not_open_points_at_the_index(self):
        status = CameraStatus('camara_2', 2, False, error='no abre')
        self.assertIn('índice', status.diagnosis())
        self.assertFalse(status.usable)

    def test_black_frames_point_at_light_or_exposure(self):
        status = CameraStatus('camara_1', 1, True, 1280, 720, 'MJPG', 0, 12)
        self.assertIn('negros', status.diagnosis())
        self.assertIn('luz', status.diagnosis())

    def test_no_frames_at_all_points_at_usb_bandwidth(self):
        status = CameraStatus('camara_2', 2, True, 1280, 720, 'MJPG', 0, 0, 20)
        self.assertIn('USB', status.diagnosis())

    def test_non_mjpg_stream_is_flagged_as_a_bandwidth_risk(self):
        status = CameraStatus('camara_0', 0, True, 1280, 720, 'YUYV', 5)
        self.assertIn('MJPG', status.diagnosis())

    def test_healthy_camera_reads_as_correct(self):
        status = CameraStatus('camara_0', 0, True, 1280, 720, 'MJPG', 5)
        self.assertIn('correcta', status.diagnosis())

    def test_report_warns_about_lowered_resolution_and_missing_cameras(self):
        statuses = {'camara_0': CameraStatus('camara_0', 0, True, 848, 480, 'MJPG', 5),
                    'camara_2': CameraStatus('camara_2', 2, False)}
        lines = report_lines(statuses, (848, 480), (1280, 720))
        joined = '\n'.join(lines)
        self.assertIn('ancho de banda USB', joined)
        self.assertIn('FALTAN', joined)
        self.assertIn('E2', joined)

    def test_report_is_quiet_when_everything_is_fine(self):
        statuses = {'camara_0': CameraStatus('camara_0', 0, True, 1280, 720, 'MJPG', 5)}
        lines = report_lines(statuses, (1280, 720), (1280, 720))
        self.assertEqual(len(lines), 1)
        self.assertIn('correcta', lines[0])


class HelperTests(unittest.TestCase):
    def test_fourcc_is_decoded_to_letters(self):
        self.assertEqual(decode_fourcc(mjpg_code()), 'MJPG')
        self.assertEqual(decode_fourcc(0), '')
        self.assertEqual(decode_fourcc(None), '')

    def test_black_frame_detection(self):
        self.assertTrue(frame_is_black(np.zeros((8, 8, 3), dtype=np.uint8)))
        self.assertTrue(frame_is_black(None))
        self.assertFalse(frame_is_black(np.full((8, 8, 3), 120, dtype=np.uint8)))


if __name__ == '__main__':
    unittest.main()
