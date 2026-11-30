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
                self.assertEqual(main([]), 0)
            command = run_mock.call_args.args[0]
            self.assertIn("--auto", command)
            self.assertIn("--camera-2", command)
            self.assertIn("--camera-3", command)
            with patch("builtins.input", side_effect=["Lote_X", "n"]):
                self.assertEqual(main([]), 0)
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


if __name__ == "__main__":
    unittest.main()
