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


class GroupBandwidthTests(unittest.TestCase):
    """Tres cámaras sin compresión saturan un controlador USB 2.0."""

    def group_cv2(self, limit_pixels):
        """Simula ancho de banda: sobre cierto total de píxeles, nadie entrega."""
        opened = {'total': 0}

        def behaviour(index, api):
            capture = FakeCapture()
            capture._index = index
            capture._limit = limit_pixels
            capture._opened = opened
            return capture

        class Limited(FakeCapture):
            pass

        cv2 = FakeCv2(behaviour)
        return cv2

    def test_the_highest_working_resolution_is_chosen(self):
        from src.escanear_camaras import scan_group

        # Solo entregan a 848x480 o menos.
        def behaviour(index, api):
            return _BandwidthCapture(index, max_pixels=848 * 480)

        results = scan_group(FakeCv2(behaviour), [1, 2, 3], FakeCv2.CAP_DSHOW,
                             seconds=0.05, min_fps=1.0)
        good = [entry for entry in results if entry['suficiente']]
        self.assertTrue(good)
        self.assertEqual((good[0]['ancho'], good[0]['alto']), (848, 480))

    def test_advice_names_the_flags_to_pass_to_the_station(self):
        from src.escanear_camaras import group_advice, scan_group

        def behaviour(index, api):
            return _BandwidthCapture(index, max_pixels=640 * 480)

        results = scan_group(FakeCv2(behaviour), [1, 2, 3], FakeCv2.CAP_DSHOW,
                             seconds=0.05, min_fps=1.0)
        notes = group_advice(results, [1, 2, 3], 1.0)
        joined = '\n'.join(notes)
        self.assertIn('--capture-width 640', joined)
        self.assertIn('controladores', joined)

    def test_when_nothing_fits_the_advice_is_about_usb_not_the_model(self):
        from src.escanear_camaras import group_advice, scan_group

        def behaviour(index, api):
            return _BandwidthCapture(index, max_pixels=0)

        results = scan_group(FakeCv2(behaviour), [1, 2, 3], FakeCv2.CAP_DSHOW,
                             seconds=0.05, min_fps=1.0)
        notes = group_advice(results, [1, 2, 3], 1.0)
        self.assertTrue(any('ancho de banda USB saturado' in note for note in notes))
        self.assertTrue(any('hub con alimentación propia' in note for note in notes))

    def test_every_capture_is_released_between_resolutions(self):
        from src.escanear_camaras import measure_group

        made = []

        def behaviour(index, api):
            capture = _BandwidthCapture(index, max_pixels=0)
            made.append(capture)
            return capture

        measure_group(FakeCv2(behaviour), [1, 2], 1280, 720, FakeCv2.CAP_DSHOW,
                      True, seconds=0.05)
        self.assertTrue(all(capture.released for capture in made))


class BandwidthEstimateTests(unittest.TestCase):
    def test_uncompressed_needs_far_more_than_compressed(self):
        from src.escanear_camaras import bandwidth_mbps

        raw = bandwidth_mbps(1280, 720, 'YUY2', 30)
        compressed = bandwidth_mbps(1280, 720, 'MJPG', 30)
        self.assertGreater(raw, 400)          # satura USB 2.0 con una sola cámara
        self.assertLess(compressed, raw / 5)

    def test_halving_each_side_quarters_the_bandwidth(self):
        from src.escanear_camaras import bandwidth_mbps

        self.assertAlmostEqual(bandwidth_mbps(1280, 720, 'YUY2', 30) / 4,
                               bandwidth_mbps(640, 360, 'YUY2', 30), places=3)


class _BandwidthCapture(FakeCapture):
    """Entrega solo si la resolución pedida cabe en el presupuesto simulado."""

    def __init__(self, index, max_pixels):
        super().__init__()
        self.index = index
        self.max_pixels = max_pixels
        self.width = 1280
        self.height = 720

    def set(self, prop, value):
        if prop == FakeCv2.CAP_PROP_FRAME_WIDTH:
            self.width = value
        elif prop == FakeCv2.CAP_PROP_FRAME_HEIGHT:
            self.height = value
        return super().set(prop, value)

    def get(self, prop):
        if prop == FakeCv2.CAP_PROP_FRAME_WIDTH:
            return self.width
        if prop == FakeCv2.CAP_PROP_FRAME_HEIGHT:
            return self.height
        return super().get(prop)

    def read(self):
        if self.width * self.height > self.max_pixels:
            return False, None
        return True, np.full((self.height, self.width, 3), 120, dtype=np.uint8)
