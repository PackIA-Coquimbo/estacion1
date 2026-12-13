import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from src.windows_camera_launcher import discover_cameras, main, select_cameras


class CameraLauncherTests(unittest.TestCase):
    def test_main_defaults_auto_mode_to_yes_and_respects_no(self):
        with patch("src.windows_camera_launcher.discover_cameras", return_value=[(0, "Cam 0"), (1, "Cam 1"), (2, "Cam 2")]), \
             patch("src.windows_camera_launcher.subprocess.call", return_value=0) as run_mock:
            with patch("builtins.input", side_effect=["", ""]):
                self.assertEqual(main(["--cameras", "3"]), 0)
            command = run_mock.call_args.args[0]
            self.assertIn("--auto", command)
            self.assertIn("--camera-2", command)
            self.assertIn("--camera-3", command)
            with patch("builtins.input", side_effect=["Lote_X", "n"]):
                self.assertEqual(main(["--cameras", "3"]), 0)
            command = run_mock.call_args.args[0]
            self.assertNotIn("--auto", command)
            self.assertIn("Lote_X", command)
            self.assertIn("--camera-3", command)

    def test_main_allows_overriding_camera_count(self):
        with patch("src.windows_camera_launcher.discover_cameras", return_value=[(0, "Cam 0"), (1, "Cam 1")]), \
             patch("src.windows_camera_launcher.subprocess.call", return_value=0) as run_mock:
            with patch("builtins.input", side_effect=["", ""]):
                self.assertEqual(main(["--cameras", "2"]), 0)
            command = run_mock.call_args.args[0]
            self.assertIn("--camera-2", command)
            self.assertNotIn("--camera-3", command)

    def test_selects_three_detected_cameras_without_prompt(self):
        with patch("builtins.input") as prompt:
            self.assertEqual(
                select_cameras([(0, "Cámara A"), (2, "Cámara B"), (4, "Cámara C")]),
                (0, 2, 4),
            )
        prompt.assert_not_called()

    def test_prompts_for_distinct_indices_when_more_than_three_are_detected(self):
        output = io.StringIO()
        with redirect_stdout(output), patch("builtins.input", side_effect=["x", "2", "2", "3", "4"]):
            self.assertEqual(
                select_cameras([(0, "Cámara A"), (2, "Cámara B"), (3, "Cámara C"), (4, "Cámara D")]),
                (2, 3, 4),
            )
        self.assertIn("2: Cámara B", output.getvalue())

    def test_requires_at_least_three_detected_cameras(self):
        with self.assertRaisesRegex(RuntimeError, "se necesitan al menos 3"):
            select_cameras([(0, "Cámara A"), (1, "Cámara B")])

    def test_discovery_keeps_only_cameras_that_deliver_a_frame(self):
        class Capture:
            def __init__(self, delivers_frame):
                self.delivers_frame = delivers_frame
                self.released = False

            def read(self):
                return (True, object()) if self.delivers_frame else (False, None)

            def release(self):
                self.released = True

        opened = {}
        names = ["Cámara A", "Cámara B", "Cámara C"]

        def open_camera(_backend, index, _width, _height):
            if index not in (0, 2):
                raise RuntimeError("No camera")
            opened[index] = Capture(index == 2)
            return opened[index]

        with patch("src.windows_camera_launcher.camera_device_names", return_value=names):
            with patch("src.windows_camera_launcher.open_camera", side_effect=open_camera):
                self.assertEqual(discover_cameras(), [(2, "Cámara C")])
        self.assertTrue(opened[0].released)
        self.assertTrue(opened[2].released)

    def test_choose_cameras_and_preview_allow_reordering_when_usb_ports_change(self):
        self.assertEqual(
            select_cameras([(0, "Webcam"), (1, "Webcam"), (2, "Webcam")], count=3, choose=False),
            (0, 1, 2),
        )
        with redirect_stdout(io.StringIO()), patch("builtins.input", side_effect=["2", "0", "1"]):
            self.assertEqual(
                select_cameras([(0, "Webcam"), (1, "Webcam"), (2, "Webcam")], count=3, choose=True),
                (2, 0, 1),
            )
        with patch("src.windows_camera_launcher.discover_cameras", return_value=[(0, "Webcam"), (2, "Webcam"), (3, "Webcam")]), \
             patch("src.windows_camera_launcher.preview_cameras") as preview_mock, \
             patch("src.windows_camera_launcher.subprocess.call", return_value=0) as run_mock, \
             redirect_stdout(io.StringIO()), \
             patch("builtins.input", side_effect=["3", "0", "2", "Lote_USB", ""]):
            self.assertEqual(main(["--cameras", "3", "--choose-cameras", "--preview"]), 0)
        preview_mock.assert_called_once()
        command = run_mock.call_args.args[0]
        self.assertEqual(command[:11], [
            command[0], "-m", "src.paired_capture", "--lot", "Lote_USB",
            "--camera", "3", "--camera-2", "0", "--camera-3", "2",
        ])


if __name__ == "__main__":
    unittest.main()


class TwoCameraLauncherTests(unittest.TestCase):
    """El lanzador debe poder arrancar el ciclo con dos cámaras."""

    def run_launcher(self, argv, detected):
        commands = []

        def fake_call(command, *a, **k):
            commands.append(command)
            return 0

        with patch('src.windows_camera_launcher.discover_cameras', lambda: detected), \
             patch('src.windows_camera_launcher.subprocess.call', fake_call), \
             patch('builtins.input', lambda *_: ''), \
             redirect_stdout(io.StringIO()):
            code = main(argv)
        return code, commands

    def test_the_cycle_starts_with_two_cameras(self):
        """Antes abortaba con «El ciclo requiere --cameras 3»."""
        code, commands = self.run_launcher(
            ['--timed-cycle', '--cameras', '2'], [(0, 'Webcam'), (1, 'Webcam')])
        self.assertEqual(code, 0)
        self.assertIn('--timed-cycle', commands[0])
        self.assertIn('--camera-2', commands[0])
        self.assertNotIn('--camera-3', commands[0])

    def test_two_cameras_are_the_default(self):
        """El montaje admite dos cámaras USB directas, no tres por hub.

        El default manda: si hay que acordarse de escribir --cameras 2, el día
        de la prueba se arranca con tres y la estación no entrega.
        """
        code, commands = self.run_launcher(
            ['--timed-cycle'], [(0, 'A'), (1, 'B')])
        self.assertEqual(code, 0)
        self.assertIn('--camera-2', commands[0])
        self.assertNotIn('--camera-3', commands[0])

    def test_useless_input_gives_up_instead_of_hanging(self):
        """Sin tope, un .bat sin consola interactiva gira para siempre."""
        code, _ = self.run_launcher(
            ['--timed-cycle'], [(0, 'A'), (1, 'B'), (2, 'C')])
        self.assertEqual(code, 1)

    def test_three_cameras_still_available_on_request(self):
        """Dejar de ser el default no es dejar de existir."""
        code, commands = self.run_launcher(
            ['--timed-cycle', '--cameras', '3'], [(0, 'A'), (1, 'B'), (2, 'C')])
        self.assertEqual(code, 0)
        self.assertIn('--camera-3', commands[0])

    def test_the_integrated_webcam_is_left_out(self):
        """El fallo real del montaje: la webcam del notebook como vista 1."""
        code, commands = self.run_launcher(
            ['--timed-cycle'],
            [(0, 'HP TrueVision HD Camera'), (1, 'USB2.0 Camera'), (2, 'USB2.0 Camera')])
        self.assertEqual(code, 0)
        self.assertEqual(commands[0][commands[0].index('--camera') + 1], '1')
        self.assertEqual(commands[0][commands[0].index('--camera-2') + 1], '2')

    def test_pinned_indices_skip_the_prompt(self):
        code, commands = self.run_launcher(
            ['--timed-cycle', '--indices', '2,1'],
            [(0, 'A'), (1, 'B'), (2, 'C')])
        self.assertEqual(code, 0)
        self.assertEqual(commands[0][commands[0].index('--camera') + 1], '2')
        self.assertEqual(commands[0][commands[0].index('--camera-2') + 1], '1')

    def test_the_cycle_still_refuses_training_collection(self):
        with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()):
            main(['--timed-cycle', '--collect-training'])

    def test_extra_arguments_reach_the_station(self):
        """--multi-fruta y los ajustes de cámara tienen que pasar de largo."""
        code, commands = self.run_launcher(
            ['--timed-cycle', '--cameras', '2', '--multi-fruta', '--sin-autofoco'],
            [(0, 'A'), (1, 'B')])
        self.assertEqual(code, 0)
        self.assertIn('--multi-fruta', commands[0])
        self.assertIn('--sin-autofoco', commands[0])


class AutomaticLauncherTests(unittest.TestCase):
    """Doble clic y a escanear: sin preguntar el lote ni nada."""

    def run_launcher(self, argv, detected=((1, 'USB2.0 Camera'), (2, 'USB2.0 Camera'))):
        commands = []
        with patch('src.windows_camera_launcher.discover_cameras', lambda: list(detected)), \
             patch('src.windows_camera_launcher.subprocess.call',
                   lambda command, *a, **k: commands.append(command) or 0), \
             patch('builtins.input', side_effect=AssertionError('no debe preguntar nada')), \
             redirect_stdout(io.StringIO()):
            code = main(argv)
        return code, commands

    def test_automatico_no_pregunta_y_activa_el_ciclo_automatico(self):
        code, commands = self.run_launcher(['--timed-cycle', '--automatico'])
        self.assertEqual(code, 0)
        command = commands[0]
        self.assertIn('--auto-ciclo', command)
        lot = command[command.index('--lot') + 1]
        self.assertTrue(lot.startswith('Lote_'), lot)

    def test_lote_dado_se_respeta(self):
        _, commands = self.run_launcher(['--timed-cycle', '--automatico', '--lote', 'Demo'])
        self.assertEqual(commands[0][commands[0].index('--lot') + 1], 'Demo')

    def test_manual_gana_sobre_automatico(self):
        with patch('src.windows_camera_launcher.discover_cameras',
                   lambda: [(1, 'A'), (2, 'B')]), \
             patch('src.windows_camera_launcher.subprocess.call', return_value=0) as call, \
             patch('builtins.input', return_value=''), redirect_stdout(io.StringIO()):
            main(['--timed-cycle', '--automatico', '--manual'])
        self.assertNotIn('--auto-ciclo', call.call_args.args[0])

    def test_lo_extra_del_bat_llega_a_la_estacion(self):
        _, commands = self.run_launcher(
            ['--timed-cycle', '--automatico', '--enviar-e5', 'http://192.168.0.10:8000',
             '--e5-vistas', 'todas'])
        self.assertIn('--enviar-e5', commands[0])
        self.assertEqual(commands[0][commands[0].index('--e5-vistas') + 1], 'todas')
