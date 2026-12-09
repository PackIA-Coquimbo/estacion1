"""Entrenamiento y evaluación pensados para naranjas distintas a las del dataset."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from src.desenfoque_movimiento import augment_training_split, motion_kernel
from src.metricas_deteccion import (ThresholdScore, best_threshold, format_table,
                                    iou, match_image, sweep)
from src.train_detector import (PRESETS, dataset_split_folders, main as train_main,
                                read_truth_boxes, resolve_hyperparameters)
from tests.ultralytics_stub import fake_ultralytics


class Arguments:
    def __init__(self, **values):
        self.preset = values.pop('preset', 'base')
        for name in PRESETS['base']:
            setattr(self, name, values.pop(name, None))
        for name, value in values.items():
            setattr(self, name, value)


class PresetTests(unittest.TestCase):
    def test_base_preset_reproduces_the_validated_training(self):
        values = resolve_hyperparameters(Arguments())
        self.assertEqual(values['hsv_h'], 0.12)
        self.assertEqual(values['mosaic'], 0.3)
        self.assertEqual(values['freeze'], 10)
        self.assertEqual(values['mixup'], 0.0)
        self.assertEqual(values['multi_scale'], 0.0)

    def test_generalise_preset_widens_colour_and_geometry(self):
        """El modelo actual se entrenó con naranjas pintadas: hay salto de dominio."""
        base = resolve_hyperparameters(Arguments(preset='base'))
        wide = resolve_hyperparameters(Arguments(preset='generalizar'))
        self.assertGreater(wide['hsv_h'], base['hsv_h'])
        self.assertGreater(wide['hsv_s'], base['hsv_s'])
        self.assertGreater(wide['scale'], base['scale'])
        self.assertGreater(wide['mixup'], base['mixup'])
        self.assertGreater(wide['multi_scale'], base['multi_scale'])
        self.assertGreater(wide['epochs'], base['epochs'])
        self.assertTrue(wide['cos_lr'])

    def test_generalise_preset_keeps_coco_features_frozen(self):
        """Con pocas frutas, congelar la base evita olvidar lo aprendido en COCO."""
        self.assertEqual(resolve_hyperparameters(Arguments(preset='generalizar'))['freeze'], 10)

    def test_explicit_flags_override_the_preset(self):
        values = resolve_hyperparameters(Arguments(preset='generalizar', epochs=7, hsv_h=0.01))
        self.assertEqual(values['epochs'], 7)
        self.assertEqual(values['hsv_h'], 0.01)
        self.assertEqual(values['mixup'], PRESETS['generalizar']['mixup'])

    def test_unknown_preset_is_rejected(self):
        with self.assertRaises(ValueError):
            resolve_hyperparameters(Arguments(preset='inventado'))

    def test_every_preset_argument_is_accepted_by_ultralytics(self):
        """Un nombre inválido aquí revienta recién al entrenar en el PC de la estación."""
        valid = {
            'epochs', 'batch', 'imgsz', 'patience', 'freeze', 'optimizer', 'lr0',
            'cos_lr', 'degrees', 'flipud', 'fliplr', 'hsv_h', 'hsv_s', 'hsv_v',
            'scale', 'translate', 'shear', 'perspective', 'mosaic', 'mixup',
            'cutmix', 'multi_scale', 'close_mosaic', 'erasing',
        }
        for name, preset in PRESETS.items():
            self.assertEqual(set(preset) - valid, set(), f'preset {name}')

    def test_preset_reaches_the_trainer(self):
        calls = []

        class FakeYOLO:
            def __init__(self, model_path):
                self.model_path = model_path

            def train(self, **kwargs):
                calls.append(kwargs)

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            data, model = root / 'data.yaml', root / 'yolov8n.pt'
            data.write_text('names: {0: orange}\n', encoding='utf-8')
            model.write_bytes(b'weights')
            with fake_ultralytics(FakeYOLO), \
                 patch.object(sys, 'argv', ['train_detector', 'train', '--data', str(data),
                                            '--model', str(model), '--preset', 'generalizar',
                                            '--epochs', '3']):
                train_main()
        self.assertEqual(calls[0]['epochs'], 3)
        self.assertEqual(calls[0]['mixup'], PRESETS['generalizar']['mixup'])
        self.assertEqual(calls[0]['hsv_h'], PRESETS['generalizar']['hsv_h'])


class MotionBlurTests(unittest.TestCase):
    def test_kernel_sums_to_one_and_is_directional(self):
        kernel = motion_kernel(9, 0.0)
        self.assertAlmostEqual(float(kernel.sum()), 1.0, places=5)
        # Horizontal: toda la energía en la fila central.
        self.assertAlmostEqual(float(kernel[4].sum()), 1.0, places=5)
        vertical = motion_kernel(9, 90.0)
        self.assertAlmostEqual(float(vertical[:, 4].sum()), 1.0, places=5)

    def test_kernel_rejects_degenerate_length(self):
        with self.assertRaises(ValueError):
            motion_kernel(1, 0.0)

    def test_blurred_copies_reuse_the_same_annotations(self):
        """El arrastre difumina la fruta pero no la mueve: la caja no cambia."""
        with tempfile.TemporaryDirectory() as temp:
            images = Path(temp) / 'images/train'
            labels = Path(temp) / 'labels/train'
            images.mkdir(parents=True)
            labels.mkdir(parents=True)
            rng = np.random.default_rng(3)
            Image.fromarray(rng.integers(0, 255, (480, 640, 3), dtype=np.uint8)).save(images / 'f1.png')
            (labels / 'f1.txt').write_text('0 0.5 0.5 0.3 0.3\n', encoding='utf-8')
            created = augment_training_split(images, labels, lengths=(9,), angles=(0.0,))
            self.assertEqual(len(created), 1)
            variant = created[0]
            self.assertTrue(variant.is_file())
            label = labels / (variant.stem + '.txt')
            self.assertEqual(label.read_text(encoding='utf-8'),
                             (labels / 'f1.txt').read_text(encoding='utf-8'))

    def test_blurring_actually_reduces_sharpness(self):
        with tempfile.TemporaryDirectory() as temp:
            images = Path(temp) / 'images/train'
            labels = Path(temp) / 'labels/train'
            images.mkdir(parents=True)
            labels.mkdir(parents=True)
            rng = np.random.default_rng(11)
            original = rng.integers(0, 255, (240, 320, 3), dtype=np.uint8)
            Image.fromarray(original).save(images / 'f1.png')
            (labels / 'f1.txt').write_text('0 0.5 0.5 0.3 0.3\n', encoding='utf-8')
            created = augment_training_split(images, labels, lengths=(15,), angles=(0.0,))
            def sharpness(array):
                gray = array.astype(np.float32).mean(axis=2)
                return float(np.var(np.diff(gray, axis=1)))
            with Image.open(created[0]) as blurred:
                self.assertLess(sharpness(np.asarray(blurred.convert('RGB'))),
                                sharpness(original))

    def test_repeating_the_augmentation_does_not_duplicate_variants(self):
        with tempfile.TemporaryDirectory() as temp:
            images = Path(temp) / 'images/train'
            labels = Path(temp) / 'labels/train'
            images.mkdir(parents=True)
            labels.mkdir(parents=True)
            Image.new('RGB', (320, 240), 'orange').save(images / 'f1.png')
            (labels / 'f1.txt').write_text('0 0.5 0.5 0.3 0.3\n', encoding='utf-8')
            self.assertEqual(len(augment_training_split(images, labels, lengths=(9,), angles=(0.0,))), 1)
            self.assertEqual(len(augment_training_split(images, labels, lengths=(9,), angles=(0.0,))), 0)

    def test_missing_annotation_is_an_error_not_a_silent_skip(self):
        with tempfile.TemporaryDirectory() as temp:
            images = Path(temp) / 'images/train'
            labels = Path(temp) / 'labels/train'
            images.mkdir(parents=True)
            labels.mkdir(parents=True)
            Image.new('RGB', (320, 240), 'orange').save(images / 'f1.png')
            with self.assertRaises(ValueError):
                augment_training_split(images, labels, lengths=(9,), angles=(0.0,))


class ThresholdSweepTests(unittest.TestCase):
    def test_iou_of_identical_and_disjoint_boxes(self):
        self.assertAlmostEqual(iou((0, 0, 10, 10), (0, 0, 10, 10)), 1.0)
        self.assertEqual(iou((0, 0, 10, 10), (20, 20, 30, 30)), 0.0)

    def test_each_annotation_is_matched_only_once(self):
        truth = [(0, 0, 10, 10)]
        predictions = [((0, 0, 10, 10), .9), ((1, 1, 11, 11), .8)]
        self.assertEqual(match_image(truth, predictions), (1, 1, 0))

    def test_undetected_fruit_counts_as_a_miss(self):
        self.assertEqual(match_image([(0, 0, 10, 10)], []), (0, 0, 1))

    def test_higher_threshold_trades_recall_for_precision(self):
        samples = [([(0, 0, 10, 10)], [((0, 0, 10, 10), .40)]),
                   ([(0, 0, 10, 10)], [((0, 0, 10, 10), .80)]),
                   ([], [((50, 50, 60, 60), .45)])]
        low, high = sweep(samples, thresholds=(0.3, 0.6))
        self.assertEqual(low.recall, 1.0)
        self.assertEqual(low.false_positives, 1)
        self.assertEqual(high.recall, 0.5)
        self.assertEqual(high.false_positives, 0)
        self.assertEqual(high.images_without_detection, 2)

    def test_proposed_threshold_maximises_f1_by_default(self):
        samples = [([(0, 0, 10, 10)], [((0, 0, 10, 10), .80)]),
                   ([], [((50, 50, 60, 60), .45)])]
        chosen = best_threshold(sweep(samples, thresholds=(0.3, 0.6)))
        self.assertEqual(chosen.threshold, 0.6)
        self.assertEqual(chosen.f1, 1.0)

    def test_minimum_recall_takes_priority_over_f1(self):
        """En cinta la fruta perdida no llega a E2: el recall manda."""
        samples = [([(0, 0, 10, 10)], [((0, 0, 10, 10), .40)]),
                   ([(0, 0, 10, 10)], [((0, 0, 10, 10), .80)])]
        scores = sweep(samples, thresholds=(0.3, 0.6))
        self.assertEqual(best_threshold(scores, min_recall=1.0).threshold, 0.3)

    def test_unreachable_recall_is_reported_clearly(self):
        samples = [([(0, 0, 10, 10)], [])]
        with self.assertRaises(ValueError) as caught:
            best_threshold(sweep(samples, thresholds=(0.3,)), min_recall=0.9)
        self.assertIn('recall', str(caught.exception))

    def test_sweep_validates_its_inputs(self):
        with self.assertRaises(ValueError):
            sweep([], thresholds=(0.5,))
        with self.assertRaises(ValueError):
            sweep([([(0, 0, 1, 1)], [])], thresholds=(1.5,))

    def test_table_and_dict_report_the_belt_metric(self):
        score = ThresholdScore(0.55, 8, 2, 1, 1, 9)
        self.assertIn('fotos s/det', format_table([score]))
        self.assertEqual(score.as_dict()['fotos_sin_deteccion'], 1)
        self.assertEqual(score.as_dict()['umbral'], 0.55)


class DatasetReadingTests(unittest.TestCase):
    def test_label_coordinates_become_pixels(self):
        with tempfile.TemporaryDirectory() as temp:
            label = Path(temp) / 'f1.txt'
            label.write_text('0 0.5 0.5 0.25 0.5\n', encoding='utf-8')
            self.assertEqual(read_truth_boxes(label, 640, 480), [(240, 120, 400, 360)])

    def test_missing_or_empty_label_means_no_fruit(self):
        with tempfile.TemporaryDirectory() as temp:
            empty = Path(temp) / 'none.txt'
            empty.write_text('', encoding='utf-8')
            self.assertEqual(read_truth_boxes(empty, 640, 480), [])
            self.assertEqual(read_truth_boxes(Path(temp) / 'absent.txt', 640, 480), [])

    def test_split_folders_do_not_rewrite_a_path_containing_images(self):
        """Una carpeta del usuario llamada 'images' no debe romper la ruta."""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'images' / 'dataset_v1'
            (root / 'images/test').mkdir(parents=True)
            (root / 'labels/test').mkdir(parents=True)
            data = root / 'data.yaml'
            data.write_text(json.dumps({'path': root.as_posix(), 'train': 'images/train',
                                        'val': 'images/val', 'test': 'images/test',
                                        'names': {0: 'orange'}}), encoding='utf-8')
            images, labels = dataset_split_folders(data, 'test')
            self.assertEqual(images, root / 'images/test')
            self.assertEqual(labels, root / 'labels/test')

    def test_unknown_split_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp) / 'data.yaml'
            data.write_text(json.dumps({'path': temp, 'train': 'images/train'}), encoding='utf-8')
            with self.assertRaises(ValueError):
                dataset_split_folders(data, 'test')


if __name__ == '__main__':
    unittest.main()


class SweepCommandTests(unittest.TestCase):
    """El barrido completo: dataset exportado -> predicciones -> umbral propuesto."""

    def _dataset(self, root):
        images, labels = root / 'images/test', root / 'labels/test'
        images.mkdir(parents=True)
        labels.mkdir(parents=True)
        for index in range(3):
            Image.new('RGB', (640, 480), 'orange').save(images / f'f{index}.png')
            (labels / f'f{index}.txt').write_text('0 0.5 0.5 0.25 0.5\n', encoding='utf-8')
        data = root / 'data.yaml'
        data.write_text(json.dumps({'path': root.as_posix(), 'train': 'images/train',
                                    'val': 'images/val', 'test': 'images/test',
                                    'names': {0: 'orange'}}), encoding='utf-8')
        return data

    def test_sweep_reports_a_threshold_and_writes_the_report(self):
        class Boxes:
            data = None

            def __init__(self, rows):
                Boxes.data = self
                self.rows = rows

            def cpu(self):
                return self

            def numpy(self):
                return np.asarray(self.rows, dtype=float).reshape(-1, 6)

        class FakeYOLO:
            def __init__(self, model_path):
                self.model_path = model_path

            def predict(self, source, **kwargs):
                boxes = Boxes([[240, 120, 400, 360, 0.62, 0]])
                boxes.data = boxes
                return [type('Result', (), {'boxes': boxes})()]

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            data = self._dataset(root)
            model = root / 'best.pt'
            model.write_bytes(b'weights')
            report = root / 'barrido.json'
            with fake_ultralytics(FakeYOLO), \
                 patch.object(sys, 'argv', ['train_detector', 'evaluate', '--data', str(data),
                                            '--model', str(model), '--barrido',
                                            '--umbrales', '0.4,0.8',
                                            '--informe', str(report)]):
                train_main()
            saved = json.loads(report.read_text(encoding='utf-8'))
        self.assertEqual(saved['conjunto'], 'test')
        self.assertEqual(saved['umbral_propuesto'], 0.4)
        by_threshold = {entry['umbral']: entry for entry in saved['resultados']}
        self.assertEqual(by_threshold[0.4]['recall'], 1.0)
        self.assertEqual(by_threshold[0.8]['recall'], 0.0)
        self.assertEqual(by_threshold[0.8]['fotos_sin_deteccion'], 3)

    def test_sweep_refuses_the_training_split(self):
        class FakeYOLO:
            def __init__(self, model_path):
                pass

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            data = self._dataset(root)
            model = root / 'best.pt'
            model.write_bytes(b'weights')
            with fake_ultralytics(FakeYOLO), \
                 patch.object(sys, 'argv', ['train_detector', 'evaluate', '--data', str(data),
                                            '--model', str(model), '--barrido',
                                            '--split', 'train']):
                with self.assertRaises(ValueError):
                    train_main()
