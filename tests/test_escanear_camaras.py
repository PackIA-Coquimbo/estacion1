"""Escaneo por índice y backend: separar índice inexistente, MJPG y ancho de banda."""

import unittest

import numpy as np

from src.escanear_camaras import advice, scan, summarise, try_open, working


class FakeCv2:
    CAP_DSHOW, CAP_MSMF, CAP_ANY = 700, 1400, 0
    CAP_PROP_FRAME_WIDTH, CAP_PROP_FRAME_HEIGHT = 3, 4
    CAP_PROP_FOURCC = 6

    def __init__(self, behaviour):
        self.behaviour = behaviour
        self.opened = []

    def VideoCapture(self, index, api):
        self.opened.append((index, api))
        return self.behaviour(index, api)

    @staticmethod
    def VideoWriter_fourcc(*letters):
        return sum(ord(letter) << shift
                   for letter, shift in zip(letters, (0, 8, 16, 24)))


class FakeCapture:
    def __init__(self, delivers=True, opens=True, black=False, breaks_on_mjpg=False):
        self.delivers = delivers
        self.opens = opens
        self.black = black
        self.breaks_on_mjpg = breaks_on_mjpg
        self.mjpg_set = False
        self.released = False

    def isOpened(self):
        return self.opens

    def set(self, prop, value):
        if prop == FakeCv2.CAP_PROP_FOURCC:
            self.mjpg_set = True
        return True

    def get(self, prop):
        return {FakeCv2.CAP_PROP_FRAME_WIDTH: 1280,
                FakeCv2.CAP_PROP_FRAME_HEIGHT: 720,
                FakeCv2.CAP_PROP_FOURCC: FakeCv2.VideoWriter_fourcc('M', 'J', 'P', 'G')}[prop]

    def read(self):
        if self.breaks_on_mjpg and self.mjpg_set:
            return False, None
        if not self.delivers:
            return False, None
        if self.black:
            return True, np.zeros((720, 1280, 3), dtype=np.uint8)
        return True, np.full((720, 1280, 3), 120, dtype=np.uint8)

    def release(self):
        self.released = True


class ScanTests(unittest.TestCase):
    def test_a_working_camera_is_found_on_the_first_backend(self):
        cv2 = FakeCv2(lambda index, api: FakeCapture())
        findings = scan(cv2, [1], 1280, 720)
        self.assertEqual(working(findings), {1: 'dshow+mjpg'})
        self.assertIn('SIRVE', summarise(findings)[0])

    def test_a_phantom_index_opens_but_never_delivers(self):
        """MSMF abre dispositivos que no existen: hay que llamarlo por su nombre."""
        cv2 = FakeCv2(lambda index, api: FakeCapture(delivers=False))
        findings = scan(cv2, [4], 1280, 720)
        self.assertEqual(working(findings), {})
        self.assertIn('fantasma', summarise(findings)[0])

    def test_an_absent_index_does_not_even_open(self):
        cv2 = FakeCv2(lambda index, api: FakeCapture(opens=False))
        findings = scan(cv2, [5], 1280, 720)
        self.assertIn('No hay cámara', summarise(findings)[0])

    def test_black_frames_are_distinguished_from_no_frames(self):
        cv2 = FakeCv2(lambda index, api: FakeCapture(black=True))
        findings = scan(cv2, [1], 1280, 720)
        self.assertIn('NEGROS', summarise(findings)[0])

    def test_a_camera_broken_by_mjpg_is_found_without_it(self):
        """Fijar el FOURCC tras abrir puede invalidar el stream en MSMF."""
        cv2 = FakeCv2(lambda index, api: FakeCapture(breaks_on_mjpg=True))
        findings = scan(cv2, [1], 1280, 720)
        self.assertEqual(working(findings), {1: 'dshow'})
        self.assertTrue(any('--sin-mjpg' in note for note in advice(findings, 1)))

    def test_only_msmf_works_when_dshow_cannot_open(self):
        def behaviour(index, api):
            return FakeCapture(opens=api != FakeCv2.CAP_DSHOW)

        findings = scan(FakeCv2(behaviour), [1], 1280, 720)
        self.assertEqual(working(findings), {1: 'msmf+mjpg'})

    def test_every_capture_is_released(self):
        """Dejar una abierta impide probar el siguiente índice."""
        made = []

        def behaviour(index, api):
            capture = FakeCapture(delivers=False)
            made.append(capture)
            return capture

        scan(FakeCv2(behaviour), [1], 1280, 720)
        self.assertTrue(made)
        self.assertTrue(all(capture.released for capture in made))

    def test_try_open_contains_a_driver_exception(self):
        class Exploding(FakeCv2):
            def VideoCapture(self, index, api):
                raise RuntimeError('driver caído')

        result = try_open(Exploding(lambda *a: None), 1, 0, 1280, 720, True)
        self.assertFalse(result['abre'])
        self.assertIn('driver', result['error'])


class AdviceTests(unittest.TestCase):
    def test_the_working_backend_is_turned_into_a_command_line_flag(self):
        cv2 = FakeCv2(lambda index, api: FakeCapture())
        findings = scan(cv2, [1, 2, 3], 1280, 720)
        notes = advice(findings, 3)
        self.assertTrue(any('--backend dshow' in note for note in notes))

    def test_not_enough_cameras_is_called_out(self):
        def behaviour(index, api):
            return FakeCapture(delivers=index == 1)

        findings = scan(FakeCv2(behaviour), [1, 2], 1280, 720)
        notes = advice(findings, 3)
        self.assertTrue(any('solo 1 responden' in note for note in notes))

    def test_nothing_working_points_at_privacy_and_other_apps(self):
        cv2 = FakeCv2(lambda index, api: FakeCapture(opens=False))
        notes = advice(scan(cv2, [0, 1], 1280, 720), 3)
        joined = '\n'.join(notes)
        self.assertIn('Privacidad', joined)
        self.assertIn('Teams', joined)

    def test_mixed_backends_are_reported_rather_than_guessed(self):
        def behaviour(index, api):
            if index == 1:
                return FakeCapture(opens=api == FakeCv2.CAP_DSHOW)
            return FakeCapture(opens=api == FakeCv2.CAP_MSMF)

        notes = advice(scan(FakeCv2(behaviour), [1, 2], 1280, 720), 2)
        self.assertTrue(any('backend distinto' in note for note in notes))


if __name__ == '__main__':
    unittest.main()
