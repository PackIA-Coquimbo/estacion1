import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np
from PIL import Image, ImageFilter

from src.config import CaptureConfig
from src.detector import evaluate_position
from src.image_quality import evaluate_quality
from src.paired_capture import (
    ARTIFICIAL_ORANGE_MODEL, BASE_YOLO_MODEL, camera_source,
    default_yolo_model, main as paired_main, process_capture, rotate_frame, rotate_image,
)
from src.output_image import prepare_output
from src.passage import PassageSelector


def fruit_scene():
    rng = np.random.default_rng(42)
    base = np.full((720, 1280, 3), 100, dtype=np.uint8)
    yy, xx = np.ogrid[:720, :1280]
    fruit = (xx - 640) ** 2 + (yy - 360) ** 2 <= 140 ** 2
    texture = rng.integers(40, 220, size=(720, 1280), dtype=np.uint8)
    base[fruit] = np.repeat(texture[fruit, None], 3, axis=1)
    return Image.fromarray(base), Image.new("RGB", (1280, 720), (100, 100, 100))


class StationOneTests(unittest.TestCase):
    def setUp(self):
        self.config = CaptureConfig()
        self.good, self.empty = fruit_scene()

    def test_quality_and_position(self):
        position = evaluate_position(self.good, self.empty, self.config)
        self.assertTrue(position.correct)
        self.assertGreater(position.metrics["ancho_fruta_px"], 100)
        self.assertTrue(evaluate_quality(self.good, self.config, position.subject_bounds).accepted)
        blurred = self.good.filter(ImageFilter.GaussianBlur(8))
        self.assertIn(
            "imagen_borrosa",
            evaluate_quality(blurred, self.config, position.subject_bounds).reasons
        )
        self.assertFalse(evaluate_position(self.empty, self.empty, self.config).correct)
        self.assertFalse(evaluate_position(self.good, None, self.config).correct)

    def test_small_visible_guide_does_not_crop_detected_fruit(self):
        shifted = Image.fromarray(np.roll(np.asarray(self.good), 70, axis=1))
        position = evaluate_position(shifted, self.empty, self.config)
        self.assertTrue(position.correct)
        self.assertGreater(position.subject_bounds[2], 0.64 * shifted.width)
        self.assertTrue(evaluate_quality(shifted, self.config, position.subject_bounds).accepted)

    def test_movement_outside_capture_zone_does_not_reject_fruit(self):
        frame = np.asarray(self.good).copy()
        frame[:300, :310] = 180  # A person moves outside the fruit's capture zone.
        position = evaluate_position(Image.fromarray(frame), self.empty, self.config)
        self.assertGreater(position.metrics["ocupacion_fuera_roi"], 0.08)
        self.assertTrue(position.correct)
        self.assertEqual(position.subject_bounds, evaluate_position(
            self.good, self.empty, self.config).subject_bounds)

    def test_one_and_two_camera_delivery(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temporary:
            root = Path(temporary)
            output, evidence = root / "e2", root / "evidence"
            configs = {"camara_0": self.config, "camara_1": self.config}
            refs = {"camara_0": self.empty, "camara_1": self.empty}
            images = {"camara_0": self.good, "camara_1": self.good.transpose(Image.Transpose.FLIP_LEFT_RIGHT)}
            metadata, photos, manifest = process_capture(
                images, "Lote_001", "Fruta_001", configs, output, evidence, refs
            )
            self.assertEqual(metadata["estado_captura"], "aceptada")
            payload = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(payload["id_fruta"], "Fruta_001")
            self.assertEqual(len(payload["vistas"]), 2)
            for view in payload["vistas"]:
                photo = photos[view["camara"]]
                self.assertEqual(view["sha256"], hashlib.sha256(photo.read_bytes()).hexdigest())
                self.assertEqual(view["imagen"], photo.name)
                with Image.open(photo) as saved:
                    self.assertEqual(saved.size, (480, 640))
                self.assertEqual(view["resolucion_origen_px"], [1280, 720])
                self.assertEqual(view["resolucion_guardada_px"], [480, 640])
                self.assertEqual(view["encuadre_salida"], "crop")
                self.assertIsNotNone(view["recorte_origen_xyxy"])
            rejected, _, _ = process_capture(
                {"camara_0": self.good, "camara_1": self.empty},
                "Lote_001", "Fruta_002", configs, output, evidence, refs
            )
            self.assertEqual(rejected["estado_captura"], "repetir_captura")
            self.assertEqual(len(list(output.rglob("*.json"))), 1)
            self.assertEqual(rejected["vistas"][0]["encuadre_salida"], "original_evidencia")
            single, single_photos, _ = process_capture(
                {"camara_0": self.good}, "Lote_001", "Fruta_003",
                {"camara_0": self.config}, output, evidence, {"camara_0": self.empty}
            )
            self.assertEqual(single["estado_captura"], "aceptada")
            self.assertEqual(len(single_photos), 1)

    def test_three_camera_delivery(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temporary:
            root = Path(temporary)
            output, evidence = root / "e2", root / "evidence"
            configs = {f"camara_{i}": self.config for i in range(3)}
            refs = {f"camara_{i}": self.empty for i in range(3)}
            images = {
                "camara_0": self.good,
                "camara_1": self.good.transpose(Image.Transpose.FLIP_LEFT_RIGHT),
                "camara_2": self.good.transpose(Image.Transpose.FLIP_TOP_BOTTOM),
            }
            metadata, photos, manifest = process_capture(
                images, "Lote_001", "Fruta_001", configs, output, evidence, refs
            )
            self.assertEqual(metadata["estado_captura"], "aceptada")
            payload = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(len(payload["vistas"]), 3)
            self.assertEqual(len(photos), 3)
            self.assertEqual(payload["camaras_esperadas"], ["camara_0", "camara_1", "camara_2"])
            self.assertFalse(payload["vistas_incompletas"])

            rejected, _, _ = process_capture(
                {"camara_0": self.good, "camara_1": self.good, "camara_2": self.empty},
                "Lote_001", "Fruta_002", configs, output, evidence, refs
            )
            self.assertEqual(rejected["estado_captura"], "repetir_captura")
            self.assertEqual(len(list(output.rglob("*.json"))), 1)

    def test_output_framing_keeps_fruit_visible_without_stretching(self):
        image = Image.new("RGB", (1280, 720), (80, 80, 80))
        image.paste((255, 110, 0), (930, 290, 1050, 410))
        prepared, mode, box = prepare_output(
            image, (930, 290, 1050, 410), self.config.roi
        )
        self.assertEqual((prepared.size, mode), ((480, 640), "crop"))
        self.assertLessEqual(box[0], 930)
        self.assertGreaterEqual(box[2], 1050)
        self.assertEqual(round((box[2] - box[0]) / (box[3] - box[1]), 3), 0.75)
        self.assertEqual(prepared.getpixel((240, 320)), (255, 110, 0))

        padded, mode, box = prepare_output(
            image, (930, 290, 1050, 410), self.config.roi, "pad"
        )
        self.assertEqual((padded.size, mode, box), ((480, 640), "pad", None))
        self.assertEqual(padded.getpixel((240, 10)), (32, 32, 32))

        oversized, mode, box = prepare_output(
            image, (100, 100, 1180, 620), self.config.roi
        )
        self.assertEqual((oversized.size, mode, box), ((480, 640), "pad", None))

    def test_camera_source_accepts_linux_device_paths(self):
        self.assertEqual(camera_source("2"), 2)
        self.assertEqual(camera_source("/dev/v4l/by-id/usb-camera-video-index0"),
                         "/dev/v4l/by-id/usb-camera-video-index0")

    def test_passage_selects_best_and_rearms_after_gap(self):
        selector = PassageSelector(("camara_0", "camara_1"), gap_frames=2)
        good_position = evaluate_position(self.good, self.empty, self.config)
        absent_position = evaluate_position(self.empty, self.empty, self.config)
        good_quality = evaluate_quality(self.good, self.config, good_position.subject_bounds)
        bad_quality = evaluate_quality(self.empty, self.config)
        frames = {"camara_0": self.good, "camara_1": self.good}
        present = {camera: (good_quality, good_position) for camera in frames}
        absent = {camera: (bad_quality, absent_position) for camera in frames}
        self.assertIsNone(selector.observe(frames, present))
        self.assertIsNone(selector.observe({"camara_0": self.empty, "camara_1": self.empty}, absent))
        selected = selector.observe({"camara_0": self.empty, "camara_1": self.empty}, absent)
        self.assertEqual(set(selected), set(frames))
        self.assertIsNone(selector.observe(frames, present))
        self.assertTrue(selector.active)

    def test_rotation_helpers_and_config_validation(self):
        with self.assertRaises(ValueError):
            CaptureConfig(rotation=45)
        with self.assertRaises(ValueError):
            rotate_image(self.good, 45)
        rect = Image.new("RGB", (1280, 720), (10, 20, 30))
        self.assertEqual(rotate_image(rect, 90).size, (720, 1280))
        self.assertEqual(rotate_image(rect, 180).size, (1280, 720))
        self.assertEqual(rotate_image(rect, 270).size, (720, 1280))
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.assertEqual(rotate_frame(frame, 90).shape, (1280, 720, 3))
        self.assertEqual(rotate_frame(frame, 270).shape, (1280, 720, 3))

    def test_static_image_cli_rotates_and_auto_rotates(self):
        import sys
        from unittest.mock import patch
        from src.detector import PositionResult

        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temporary:
            root = Path(temporary)
            img_path = root / "sideways.png"
            ref_path = root / "ref.png"
            self.good.transpose(Image.Transpose.ROTATE_90).save(img_path)
            self.empty.transpose(Image.Transpose.ROTATE_90).save(ref_path)
            with patch.object(sys, "argv", [
                "paired_capture", "--detector", "background", "--lot", "L_rot",
                "--image", str(img_path), "--reference", str(ref_path),
                "--rotate", "90", "--output", str(root / "out"), "--evidence", str(root / "bad"),
            ]), patch("builtins.print"):
                code = paired_main()
            self.assertEqual(code, 0)
            manifests = list((root / "out").rglob("*.json"))
            self.assertEqual(len(manifests), 1)
            payload = json.loads(manifests[0].read_text(encoding="utf-8"))
            self.assertEqual(payload["vistas"][0]["resolucion_origen_px"], [1280, 720])

            # Test --auto-rotate picking 90° CW when only upright (1280x720) detects fruit.
            class FakeDetector:
                def __init__(self, *_a, **_kw):
                    pass

                def __call__(self, image, _ref, _cfg, _manual=False):
                    if image.size == (1280, 720):
                        return PositionResult(True, "yolo", None, {"confianza_yolo": 0.9}, (500, 220, 780, 500))
                    return PositionResult(False, "yolo", "fruta_ausente", {"mejor_confianza_yolo": 0.0})

            with patch("src.yolo_detector.YoloOrangeDetector", FakeDetector), \
                 patch.object(sys, "argv", [
                     "paired_capture", "--detector", "yolo", "--lot", "L_auto",
                     "--image", str(img_path), "--auto-rotate",
                     "--output", str(root / "out2"), "--evidence", str(root / "bad2"),
                 ]), patch("builtins.print"):
                self.assertEqual(paired_main(), 0)
            payload2 = json.loads(next((root / "out2").rglob("*.json")).read_text(encoding="utf-8"))
            self.assertEqual(payload2["vistas"][0]["resolucion_origen_px"], [1280, 720])

    def test_artificial_orange_defaults_and_model_preference(self):
        from unittest.mock import patch

        cfg = CaptureConfig(min_contrast=10.0)
        self.assertEqual(cfg.min_brightness, 40.0)
        self.assertEqual(cfg.max_clipped_fraction, 0.25)

        rng = np.random.default_rng(7)
        dark_mottled = np.full((720, 1280, 3), 48, dtype=np.uint8)
        texture = rng.integers(5, 110, size=(720, 1280), dtype=np.uint8)
        dark_mottled[200:520, 480:800] = np.repeat(texture[200:520, 480:800, None], 3, axis=2)
        result = evaluate_quality(Image.fromarray(dark_mottled), cfg, (480, 200, 800, 520))
        self.assertTrue(result.accepted)

        with patch.object(Path, "is_file", autospec=True, side_effect=lambda p: p == ARTIFICIAL_ORANGE_MODEL):
            self.assertEqual(default_yolo_model(), ARTIFICIAL_ORANGE_MODEL)
        with patch.object(Path, "is_file", autospec=True, return_value=False):
            self.assertEqual(default_yolo_model(), BASE_YOLO_MODEL)


if __name__ == "__main__":
    unittest.main()
