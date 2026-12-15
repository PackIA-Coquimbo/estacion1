"""Detección sobre cinta: varias naranjas en la zona y fruta saliendo del cuadro."""

import unittest

import numpy as np
from PIL import Image

from src.config import CaptureConfig
from src.yolo_detector import YoloOrangeDetector


class Boxes:
    def __init__(self, rows):
        self.rows = rows
        self.data = self

    def cpu(self):
        return self

    def numpy(self):
        return np.asarray(self.rows, dtype=float).reshape(-1, 6)


def detector(rows, **kwargs):
    instance = object.__new__(YoloOrangeDetector)
    instance.confidence = 0.55
    instance.orange_ids = [49]
    instance.multi_fruit = kwargs.get('multi_fruit', False)
    instance.test_time_augment = kwargs.get('test_time_augment', False)
    instance.nms_iou = kwargs.get('nms_iou', None)
    instance.max_detections = kwargs.get('max_detections', 30)
    # Estas pruebas cuentan los reintentos de recorte y aumento; el giro
    # tiene las suyas en test_yolo_pipeline.
    instance.try_flipped = kwargs.get('try_flipped', False)
    calls = []

    class Model:
        def predict(self, source, **options):
            calls.append(options)
            return [type('Result', (), {'boxes': Boxes(rows)})()]

    instance.model = Model()
    return instance, calls


class MultiFruitTests(unittest.TestCase):
    def test_single_fruit_mode_still_rejects_two_fruits(self):
        """El flujo de una naranja a la vez no cambia: sigue rechazando."""
        instance, _ = detector([[500, 200, 780, 500, .9, 49],
                                [700, 200, 900, 500, .8, 49]])
        position = instance(Image.new('RGB', (1280, 720)), None, CaptureConfig(roi=(0, 0, 1, 1)))
        self.assertFalse(position.correct)
        self.assertEqual(position.reason, 'varias_frutas_en_zona')

    def test_belt_mode_photographs_the_most_centred_fruit(self):
        """Con varias frutas elige la del centro de la zona, no la primera detectada."""
        centred = [540, 220, 740, 420]
        off_centre = [900, 240, 1100, 440]
        instance, _ = detector([[*off_centre, .92, 49], [*centred, .61, 49]],
                               multi_fruit=True)
        position = instance(Image.new('RGB', (1280, 720)), None,
                            CaptureConfig(roi=(0, 0, 1, 1), multi_fruit=True))
        self.assertTrue(position.correct)
        self.assertEqual(position.subject_bounds, tuple(centred))
        self.assertEqual(position.metrics['frutas_detectadas'], 2)
        self.assertEqual(position.metrics['confianza_yolo'], .61)

    def test_belt_mode_prefers_complete_fruit_over_one_leaving_the_frame(self):
        """Una fruta cortada en el borde no debe ganarle a una completa."""
        leaving = [0, 250, 260, 510]
        complete = [500, 240, 760, 500]
        instance, _ = detector([[*leaving, .95, 49], [*complete, .70, 49]],
                               multi_fruit=True)
        position = instance(Image.new('RGB', (1280, 720)), None,
                            CaptureConfig(roi=(0, 0, 1, 1), multi_fruit=True))
        self.assertTrue(position.correct)
        self.assertEqual(position.subject_bounds, tuple(complete))

    def test_belt_mode_still_reports_edge_cut_when_every_fruit_is_cut(self):
        instance, _ = detector([[0, 250, 260, 510, .9, 49],
                                [1040, 250, 1280, 510, .9, 49]], multi_fruit=True)
        position = instance(Image.new('RGB', (1280, 720)), None,
                            CaptureConfig(roi=(0, 0, 1, 1), multi_fruit=True))
        self.assertFalse(position.correct)
        self.assertEqual(position.reason, 'fruta_cortada_en_borde')
        self.assertEqual(position.metrics['frutas_detectadas'], 2)

    def test_edge_margin_is_configurable_for_tight_framing(self):
        bounds = [8, 250, 268, 510]
        instance, _ = detector([[*bounds, .9, 49]])
        config = CaptureConfig(roi=(0, 0, 1, 1), min_edge_margin_px=5)
        self.assertTrue(instance(Image.new('RGB', (1280, 720)), None, config).correct)
        strict = CaptureConfig(roi=(0, 0, 1, 1), min_edge_margin_px=40)
        position = instance(Image.new('RGB', (1280, 720)), None, strict)
        self.assertFalse(position.correct)
        self.assertEqual(position.reason, 'fruta_cortada_en_borde')

    def test_config_rejects_margin_below_one_pixel(self):
        with self.assertRaises(ValueError):
            CaptureConfig(min_edge_margin_px=0)

    def test_test_time_augmentation_runs_only_as_a_last_resort(self):
        """El aumento en inferencia es lento: solo tras fallar las tres búsquedas."""
        instance, calls = detector([], test_time_augment=True)
        position = instance(Image.new('RGB', (1280, 720)), None, CaptureConfig())
        self.assertFalse(position.correct)
        self.assertEqual(len(calls), 4)
        self.assertNotIn('augment', calls[0])
        self.assertTrue(calls[-1]['augment'])
        self.assertTrue(position.metrics['aumento_inferencia'])

    def test_without_augmentation_flag_no_extra_prediction_is_requested(self):
        instance, calls = detector([])
        instance(Image.new('RGB', (1280, 720)), None, CaptureConfig())
        self.assertEqual(len(calls), 3)
        self.assertFalse(any('augment' in options for options in calls))

    def test_nms_iou_and_max_detections_reach_the_model(self):
        instance, calls = detector([[500, 220, 780, 500, .9, 49]],
                                   nms_iou=0.45, max_detections=12)
        instance(Image.new('RGB', (1280, 720)), None, CaptureConfig())
        self.assertEqual(calls[0]['iou'], 0.45)
        self.assertEqual(calls[0]['max_det'], 12)

    def test_detection_count_is_reported_for_auditing_belt_runs(self):
        instance, _ = detector([[540, 220, 740, 420, .8, 49]], multi_fruit=True)
        position = instance(Image.new('RGB', (1280, 720)), None,
                            CaptureConfig(roi=(0, 0, 1, 1), multi_fruit=True))
        self.assertEqual(position.metrics['frutas_detectadas'], 1)
        self.assertFalse(position.metrics['aumento_inferencia'])


if __name__ == '__main__':
    unittest.main()
