"""Ajustes de cámara para fruta en movimiento: orden, informe y rechazos."""

import argparse
import unittest

import cv2

from src.camera_settings import (AUTOMATIC_AUTO_EXPOSURE, MANUAL_AUTO_EXPOSURE,
                                 CameraSettings, apply_settings, describe_report,
                                 unsupported)
from src.paired_capture import camera_settings_from_args


class FakeCapture:
    """Cámara simulada: registra el orden de las propiedades y puede rechazarlas."""

    def __init__(self, unsupported_ids=()):
        self.values = {}
        self.order = []
        self.unsupported_ids = set(unsupported_ids)

    def set(self, property_id, value):
        self.order.append(property_id)
        if property_id in self.unsupported_ids:
            return False
        self.values[property_id] = value
        return True

    def get(self, property_id):
        return self.values.get(property_id)


class CameraSettingsTests(unittest.TestCase):
    def test_manual_exposure_is_set_before_the_exposure_value(self):
        """Si se fija la exposición antes del modo manual, el driver la sobrescribe."""
        capture = FakeCapture()
        apply_settings(capture, CameraSettings(exposure=-7))
        self.assertIn(cv2.CAP_PROP_AUTO_EXPOSURE, capture.order)
        self.assertLess(capture.order.index(cv2.CAP_PROP_AUTO_EXPOSURE),
                        capture.order.index(cv2.CAP_PROP_EXPOSURE))
        self.assertEqual(capture.values[cv2.CAP_PROP_AUTO_EXPOSURE], MANUAL_AUTO_EXPOSURE)
        self.assertEqual(capture.values[cv2.CAP_PROP_EXPOSURE], -7)

    def test_manual_and_automatic_markers_differ(self):
        self.assertNotEqual(MANUAL_AUTO_EXPOSURE, AUTOMATIC_AUTO_EXPOSURE)

    def test_manual_marker_can_be_overridden_for_odd_drivers(self):
        capture = FakeCapture()
        apply_settings(capture, CameraSettings(exposure=100, manual_auto_exposure=3.0))
        self.assertEqual(capture.values[cv2.CAP_PROP_AUTO_EXPOSURE], 3.0)

    def test_auto_exposure_is_untouched_when_no_exposure_is_requested(self):
        """Sin --exposicion no se toca el modo automático de la cámara."""
        capture = FakeCapture()
        apply_settings(capture, CameraSettings(fps=30))
        self.assertNotIn(cv2.CAP_PROP_AUTO_EXPOSURE, capture.order)

    def test_single_frame_buffer_is_the_default(self):
        capture = FakeCapture()
        apply_settings(capture, CameraSettings())
        self.assertEqual(capture.values[cv2.CAP_PROP_BUFFERSIZE], 1)

    def test_focus_and_white_balance_are_disabled_as_booleans(self):
        capture = FakeCapture()
        apply_settings(capture, CameraSettings(autofocus=False, auto_white_balance=False,
                                               focus=30, white_balance=4600))
        self.assertEqual(capture.values[cv2.CAP_PROP_AUTOFOCUS], 0)
        self.assertEqual(capture.values[cv2.CAP_PROP_AUTO_WB], 0)
        self.assertEqual(capture.values[cv2.CAP_PROP_FOCUS], 30)
        self.assertEqual(capture.values[cv2.CAP_PROP_WB_TEMPERATURE], 4600)

    def test_rejected_properties_are_reported_not_raised(self):
        """Muchas cámaras USB ignoran propiedades; hay que verlo, no fallar."""
        capture = FakeCapture(unsupported_ids=[cv2.CAP_PROP_EXPOSURE])
        report = apply_settings(capture, CameraSettings(exposure=-7, fps=30))
        self.assertEqual(unsupported(report), ("exposicion",))
        self.assertIn("rechazado", describe_report(report))
        self.assertTrue(report["fps"]["aceptado"])

    def test_no_settings_produces_an_empty_report(self):
        self.assertEqual(apply_settings(FakeCapture(), None), {})
        self.assertEqual(describe_report({}), "sin ajustes de cámara solicitados")

    def test_driver_exception_is_contained(self):
        class Broken:
            def set(self, *_):
                raise RuntimeError("driver sin soporte")

            def get(self, *_):
                raise RuntimeError("driver sin soporte")

        report = apply_settings(Broken(), CameraSettings(fps=30))
        self.assertFalse(report["fps"]["aceptado"])
        self.assertIsNone(report["fps"]["aplicado"])

    def test_invalid_values_are_rejected_early(self):
        for kwargs in ({"fps": 0}, {"buffer_size": 0}, {"drain_frames": -1}):
            with self.assertRaises(ValueError):
                CameraSettings(**kwargs)

    def test_default_settings_only_ask_for_the_single_frame_buffer(self):
        self.assertTrue(CameraSettings().is_empty())
        self.assertFalse(CameraSettings(exposure=-7).is_empty())


class CommandLineTests(unittest.TestCase):
    def test_flags_become_camera_settings(self):
        args = argparse.Namespace(fps=30, exposicion=-7, ganancia=80, sin_autofoco=True,
                                  foco=25, sin_balance_auto=True, balance_blancos=4600,
                                  buffer=1, descartar_fotogramas=2)
        settings = camera_settings_from_args(args)
        self.assertEqual(settings.exposure, -7)
        self.assertEqual(settings.fps, 30)
        self.assertFalse(settings.autofocus)
        self.assertFalse(settings.auto_white_balance)
        self.assertEqual(settings.drain_frames, 2)

    def test_absent_flags_leave_the_driver_untouched(self):
        settings = camera_settings_from_args(argparse.Namespace())
        self.assertIsNone(settings.exposure)
        self.assertIsNone(settings.autofocus)
        self.assertIsNone(settings.auto_white_balance)
        self.assertEqual(settings.buffer_size, 1)


if __name__ == '__main__':
    unittest.main()
