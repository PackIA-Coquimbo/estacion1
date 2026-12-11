"""Escaneo por índice y backend: separar índice inexistente, MJPG y ancho de banda."""

import unittest

import numpy as np

from src.escanear_camaras import advice, scan, summarise, try_open, working


class FakeCv2:
    CAP_DSHOW, CAP_MSMF, CAP_ANY = 700, 1400, 0
    CAP_PROP_FRAME_WIDTH, CAP_PROP_FRAME_HEIGHT = 3, 4
    CAP_PROP_FOURCC = 6
    CAP_PROP_FPS = 5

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
                             seconds=0.05, min_fps=1.0, stagger=0)
        good = [entry for entry in results if entry['suficiente']]
        self.assertTrue(good)
        self.assertEqual((good[0]['ancho'], good[0]['alto']), (848, 480))

    def test_advice_names_the_flags_to_pass_to_the_station(self):
        from src.escanear_camaras import group_advice, scan_group

        def behaviour(index, api):
            return _BandwidthCapture(index, max_pixels=640 * 480)

        results = scan_group(FakeCv2(behaviour), [1, 2, 3], FakeCv2.CAP_DSHOW,
                             seconds=0.05, min_fps=1.0, stagger=0)
        notes = group_advice(results, [1, 2, 3], 1.0)
        joined = '\n'.join(notes)
        self.assertIn('--capture-width 640', joined)
        self.assertIn('controladores', joined)

    def test_when_nothing_fits_the_advice_is_about_usb_not_the_model(self):
        from src.escanear_camaras import group_advice, scan_group

        def behaviour(index, api):
            return _BandwidthCapture(index, max_pixels=0)

        results = scan_group(FakeCv2(behaviour), [1, 2, 3], FakeCv2.CAP_DSHOW,
                             seconds=0.05, min_fps=1.0, stagger=0)
        notes = group_advice(results, [1, 2, 3], 1.0)
        # Abren pero no entregan: eso sí es ancho de banda.
        self.assertTrue(any('ancho de banda USB' in note for note in notes))
        self.assertTrue(any('hub con alimentación propia' in note for note in notes))

    def test_a_camera_that_never_opens_is_not_blamed_on_bandwidth(self):
        """Si falla igual a 424x240, no es ancho de banda: es el driver."""
        from src.escanear_camaras import group_advice, scan_group

        class NeverOpens(FakeCapture):
            def __init__(self, index):
                super().__init__(opens=index != 2)

        results = scan_group(FakeCv2(lambda index, api: NeverOpens(index)), [1, 2, 3],
                             FakeCv2.CAP_DSHOW, seconds=0.01, min_fps=1.0, stagger=0)
        notes = group_advice(results, [1, 2, 3], 1.0)
        joined = '\n'.join(notes)
        self.assertIn('NO ABRE', joined)
        self.assertIn('no es ancho de banda', joined)
        self.assertIn('--pares', joined)

    def test_every_capture_is_released_between_resolutions(self):
        from src.escanear_camaras import measure_group

        made = []

        def behaviour(index, api):
            capture = _BandwidthCapture(index, max_pixels=0)
            made.append(capture)
            return capture

        measure_group(FakeCv2(behaviour), [1, 2], 1280, 720, FakeCv2.CAP_DSHOW,
                      True, seconds=0.05, stagger=0)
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


class FormatNegotiationTests(unittest.TestCase):
    """El driver no libera ancho de banda hasta que el flujo arranca."""

    def test_each_camera_is_read_before_opening_the_next(self):
        order = []

        class Tracked(_BandwidthCapture):
            def read(self):
                order.append(('read', self.index))
                return super().read()

        def behaviour(index, api):
            order.append(('open', index))
            return Tracked(index, max_pixels=1280 * 720)

        from src.escanear_camaras import measure_group
        measure_group(FakeCv2(behaviour), [1, 2], 640, 480, FakeCv2.CAP_DSHOW,
                      True, seconds=0.01, warmup=0.0, stagger=0)
        first_read = order.index(('read', 1))
        second_open = order.index(('open', 2))
        self.assertLess(first_read, second_open,
                        'hay que leer de la primera antes de abrir la segunda')


class PairTests(unittest.TestCase):
    def test_pairs_that_share_a_controller_are_identified(self):
        from src.escanear_camaras import pair_advice, scan_pairs

        def behaviour(index, api):
            # 1 y 2 se pelean; 3 convive con cualquiera.
            return _ConflictCapture(index, conflicts={1, 2})

        pairs = scan_pairs(FakeCv2(behaviour), [1, 2, 3], FakeCv2.CAP_DSHOW,
                           seconds=0.01, stagger=0)
        self.assertNotEqual(pairs[(1, 2)], 'conviven')
        self.assertEqual(pairs[(1, 3)], 'conviven')
        notes = pair_advice(pairs, [1, 2, 3])
        joined = '\n'.join(notes)
        self.assertIn('1+2', joined)
        self.assertIn('cámbiala de puerto', joined)

    def test_when_every_pair_works_the_problem_is_the_third(self):
        from src.escanear_camaras import pair_advice, scan_pairs

        def behaviour(index, api):
            return _BandwidthCapture(index, max_pixels=1280 * 720)

        pairs = scan_pairs(FakeCv2(behaviour), [1, 2, 3], FakeCv2.CAP_DSHOW, seconds=0.01, stagger=0)
        notes = pair_advice(pairs, [1, 2, 3])
        self.assertTrue(any('solo con las tres juntas' in note for note in notes))

    def test_when_no_pair_works_it_is_a_single_controller(self):
        from src.escanear_camaras import pair_advice, scan_pairs

        def behaviour(index, api):
            return _BandwidthCapture(index, max_pixels=0)

        pairs = scan_pairs(FakeCv2(behaviour), [1, 2], FakeCv2.CAP_DSHOW, seconds=0.01, stagger=0)
        notes = pair_advice(pairs, [1, 2])
        # Abren pero no entregan: ancho de banda, no driver.
        self.assertTrue(any('ni siquiera dos' in note for note in notes))

    def test_a_pair_where_the_second_never_opens_points_at_the_driver(self):
        from src.escanear_camaras import pair_advice, scan_pairs

        class SecondNeverOpens(FakeCapture):
            def __init__(self, index):
                super().__init__(opens=index == 1)

        pairs = scan_pairs(FakeCv2(lambda index, api: SecondNeverOpens(index)),
                           [1, 2], FakeCv2.CAP_DSHOW, seconds=0.01, stagger=0)
        notes = pair_advice(pairs, [1, 2])
        joined = '\n'.join(notes)
        self.assertIn('no es ancho de banda', joined)
        self.assertIn('probe_cameras', joined)


class _ConflictCapture(_BandwidthCapture):
    """Simula cámaras que no pueden transmitir a la vez si comparten controlador."""

    active = set()

    def __init__(self, index, conflicts):
        super().__init__(index, max_pixels=1280 * 720)
        self.conflicts = conflicts

    def read(self):
        busy = _ConflictCapture.active - {self.index}
        if self.index in self.conflicts and busy & self.conflicts:
            return False, None
        _ConflictCapture.active.add(self.index)
        return super().read()

    def release(self):
        _ConflictCapture.active.discard(self.index)
        super().release()


class UsbSweepTests(unittest.TestCase):
    """Barrido de estrategias: el orden de las operaciones cambia el resultado."""

    def test_the_winning_strategy_is_reported_as_station_flags(self):
        from src.diagnostico_usb import recipe, sweep

        class OnlyIfOpenedFirst(FakeCapture):
            """Solo entrega si nadie leyó antes de abrirla (abrir-todas-luego-leer)."""
            streaming = set()

            def __init__(self, index):
                super().__init__()
                self.index = index

            def read(self):
                OnlyIfOpenedFirst.streaming.add(self.index)
                return super().read()

        rows = sweep(FakeCv2(lambda index, api: OnlyIfOpenedFirst(index)),
                     [1, 2], ['dshow'], [(640, 480)], [0], sleep=lambda s: None)
        notes = recipe(rows, [1, 2])
        self.assertTrue(any('FUNCIONA' in note for note in notes))
        self.assertTrue(any('--backend dshow' in note for note in notes))

    def test_it_stops_at_the_first_combination_that_works(self):
        from src.diagnostico_usb import sweep

        rows = sweep(FakeCv2(lambda index, api: FakeCapture()),
                     [1, 2], ['dshow', 'msmf'], [(1280, 720), (640, 480)], [0, 1.5],
                     sleep=lambda s: None)
        self.assertTrue(rows[-1]['todas'])
        self.assertEqual(sum(1 for row in rows if row['todas']), 1)

    def test_a_second_camera_that_never_opens_is_not_blamed_on_bandwidth(self):
        from src.diagnostico_usb import recipe, sweep

        class SecondNeverOpens(FakeCapture):
            def __init__(self, index):
                super().__init__(opens=index == 1)

        rows = sweep(FakeCv2(lambda index, api: SecondNeverOpens(index)),
                     [1, 2], ['dshow'], [(640, 480)], [0], sleep=lambda s: None)
        notes = recipe(rows, [1, 2])
        joined = '\n'.join(notes)
        self.assertIn('no es ancho de banda', joined)
        self.assertIn('python.exe', joined)

    def test_cameras_that_open_but_stay_silent_are_bandwidth(self):
        from src.diagnostico_usb import recipe, sweep

        rows = sweep(FakeCv2(lambda index, api: FakeCapture(delivers=False)),
                     [1, 2], ['dshow'], [(640, 480)], [0], sleep=lambda s: None)
        notes = recipe(rows, [1, 2])
        self.assertTrue(any('ancho de banda USB' in note for note in notes))

    def test_every_capture_is_released_between_attempts(self):
        from src.diagnostico_usb import attempt

        made = []

        def behaviour(index, api):
            capture = FakeCapture()
            made.append(capture)
            return capture

        attempt(FakeCv2(behaviour), [1, 2], 0, 640, 480, True,
                'abrir-todas-luego-leer', 0, sleep=lambda s: None)
        self.assertTrue(all(capture.released for capture in made))


class FrameRateTests(unittest.TestCase):
    """Bajar fps libera ancho de banda sin perder detalle de imagen."""

    def test_the_requested_frame_rate_reaches_the_camera(self):
        from src.diagnostico_usb import attempt

        recorded = []

        class Recording(FakeCapture):
            def set(self, prop, value):
                if prop == FakeCv2.CAP_PROP_FPS:
                    recorded.append(value)
                return super().set(prop, value)

        attempt(FakeCv2(lambda index, api: Recording()), [1], 0, 640, 480, True,
                'configurar-al-final', 0, sleep=lambda s: None, fps=15)
        self.assertEqual(recorded, [15])

    def test_no_frame_rate_leaves_the_camera_untouched(self):
        from src.diagnostico_usb import attempt

        recorded = []

        class Recording(FakeCapture):
            def set(self, prop, value):
                if prop == FakeCv2.CAP_PROP_FPS:
                    recorded.append(value)
                return super().set(prop, value)

        attempt(FakeCv2(lambda index, api: Recording()), [1], 0, 640, 480, True,
                'configurar-al-final', 0, sleep=lambda s: None)
        self.assertEqual(recorded, [])

    def test_the_winning_frame_rate_is_reported_as_a_flag(self):
        from src.diagnostico_usb import recipe, sweep

        class NeedsLowRate(FakeCapture):
            def __init__(self):
                super().__init__()
                self.rate = 30

            def set(self, prop, value):
                if prop == FakeCv2.CAP_PROP_FPS:
                    self.rate = value
                return super().set(prop, value)

            def read(self):
                if self.rate > 15:
                    return False, None
                return super().read()

        rows = sweep(FakeCv2(lambda index, api: NeedsLowRate()), [1, 2],
                     ['dshow'], [(640, 480)], [0], sleep=lambda s: None,
                     frame_rates=(30, 15))
        notes = recipe(rows, [1, 2])
        self.assertTrue(any('--fps 15' in note for note in notes))


class SequentialCaptureTests(unittest.TestCase):
    """Una sola cámara abierta a la vez: lo que este equipo sí puede hacer."""

    def test_each_camera_is_released_before_the_next_opens(self):
        from src.captura_secuencial import capture_round

        order = []

        class Tracked(FakeCapture):
            def __init__(self, index):
                super().__init__()
                self.index = index
                order.append(('open', index))

            def release(self):
                order.append(('release', self.index))
                super().release()

        capture_round(FakeCv2(lambda index, api: Tracked(index)), [1, 2, 3],
                      FakeCv2.CAP_DSHOW, 640, 480, None, True, frames=1,
                      settle=0, sleep=lambda s: None)
        self.assertEqual(order, [('open', 1), ('release', 1),
                                 ('open', 2), ('release', 2),
                                 ('open', 3), ('release', 3)])

    def test_all_three_deliver_when_opened_one_at_a_time(self):
        from src.captura_secuencial import capture_round, verdict

        result = capture_round(FakeCv2(lambda index, api: FakeCapture()), [1, 2, 3],
                               FakeCv2.CAP_DSHOW, 640, 480, None, True, frames=2,
                               settle=0, sleep=lambda s: None)
        ok, notes = verdict(result, [1, 2, 3])
        self.assertTrue(ok)
        self.assertTrue(any('de a una' in note for note in notes))

    def test_the_views_are_not_simultaneous_and_that_is_stated(self):
        from src.captura_secuencial import capture_round, verdict

        result = capture_round(FakeCv2(lambda index, api: FakeCapture()), [1, 2, 3],
                               FakeCv2.CAP_DSHOW, 640, 480, None, True, frames=2,
                               settle=0, sleep=lambda s: None)
        _, notes = verdict(result, [1, 2, 3])
        self.assertTrue(any('mismo instante' in note for note in notes))

    def test_going_over_the_budget_names_the_slowest_camera(self):
        from src.captura_secuencial import verdict

        result = {'segundos_total': 6.2, 'camaras': [
            {'indice': 1, 'fotogramas': 3, 'segundos_total': 1.0, 'segundos_abrir': 0.5},
            {'indice': 2, 'fotogramas': 3, 'segundos_total': 4.2, 'segundos_abrir': 3.9},
            {'indice': 3, 'fotogramas': 3, 'segundos_total': 1.0, 'segundos_abrir': 0.5}]}
        ok, notes = verdict(result, [1, 2, 3])
        self.assertFalse(ok)
        joined = '\n'.join(notes)
        self.assertIn('cámara 2', joined)
        self.assertIn('4 s', joined.replace('4.0 s', '4 s'))

    def test_a_camera_that_fails_alone_is_not_blamed_on_simultaneity(self):
        from src.captura_secuencial import capture_round, verdict

        def behaviour(index, api):
            return FakeCapture(delivers=index != 3)

        result = capture_round(FakeCv2(behaviour), [1, 2, 3], FakeCv2.CAP_DSHOW,
                               640, 480, None, True, frames=1, settle=0,
                               sleep=lambda s: None)
        ok, notes = verdict(result, [1, 2, 3])
        self.assertFalse(ok)
        self.assertTrue(any('no es la simultaneidad' in note for note in notes))


class SequentialRecoveryTests(unittest.TestCase):
    """Estas cámaras a veces no arrancan al primer intento."""

    def test_a_camera_that_fails_once_is_reopened(self):
        from src.captura_secuencial import capture_one

        attempts = {'count': 0}

        class SecondTimeLucky(FakeCapture):
            def __init__(self):
                attempts['count'] += 1
                super().__init__(delivers=attempts['count'] > 1)

        record = capture_one(FakeCv2(lambda index, api: SecondTimeLucky()), 1, 0,
                             640, 480, None, True, frames=2, timeout=0.2)
        self.assertTrue(record['reintento'])
        self.assertEqual(record['fotogramas'], 2)

    def test_only_black_frames_point_at_light_not_at_the_camera(self):
        from src.captura_secuencial import capture_round, verdict

        def behaviour(index, api):
            return FakeCapture(black=index == 2)

        result = capture_round(FakeCv2(behaviour), [1, 2, 3], FakeCv2.CAP_DSHOW,
                               640, 480, None, True, frames=1, settle=0,
                               sleep=lambda s: None, timeout=0.05)
        _, notes = verdict(result, [1, 2, 3])
        self.assertTrue(any('toda negra' in note for note in notes))
        self.assertTrue(any('luz' in note for note in notes))
        self.assertTrue(any('brillo máx' in note for note in notes))

    def test_a_silent_camera_is_suggested_to_be_tested_alone(self):
        from src.captura_secuencial import capture_round, verdict

        def behaviour(index, api):
            return FakeCapture(delivers=index != 2)

        result = capture_round(FakeCv2(behaviour), [1, 2, 3], FakeCv2.CAP_DSHOW,
                               640, 480, None, True, frames=1, settle=0,
                               sleep=lambda s: None, timeout=0.05)
        _, notes = verdict(result, [1, 2, 3])
        joined = '\n'.join(notes)
        self.assertIn('ni negro', joined)
        self.assertIn('puerto nativo', joined)


class BrightnessReportTests(unittest.TestCase):
    """Decir el brillo medido, no suponer por qué un fotograma salió negro."""

    def test_the_measured_brightness_is_reported(self):
        from src.captura_secuencial import capture_one

        class Dim(FakeCapture):
            def read(self):
                return True, np.full((48, 64, 3), 3, dtype=np.uint8)

        record = capture_one(FakeCv2(lambda index, api: Dim()), 2, 0, 640, 480,
                             None, True, frames=1, timeout=0.1, reopen=False)
        self.assertEqual(record['fotogramas'], 0)
        self.assertAlmostEqual(record['brillo_maximo'], 3.0, places=1)

    def test_lowering_the_black_threshold_accepts_a_dim_frame(self):
        from src.captura_secuencial import capture_one

        class Dim(FakeCapture):
            def read(self):
                return True, np.full((48, 64, 3), 4, dtype=np.uint8)

        strict = capture_one(FakeCv2(lambda index, api: Dim()), 2, 0, 640, 480,
                             None, True, frames=1, timeout=0.1, reopen=False)
        lenient = capture_one(FakeCv2(lambda index, api: Dim()), 2, 0, 640, 480,
                              None, True, frames=1, timeout=0.1, reopen=False,
                              black_level=1.0)
        self.assertEqual(strict['fotogramas'], 0)
        self.assertEqual(lenient['fotogramas'], 1)
