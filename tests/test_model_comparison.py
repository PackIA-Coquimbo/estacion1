import json
from pathlib import Path
import tempfile
import unittest

from PIL import Image

from src.compare_detectors import compare
from src.detector import PositionResult


class ComparisonTests(unittest.TestCase):
    def test_threshold_comparison_reports_recovered_detection_and_negative_cost(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root/'images/test').mkdir(parents=True); (root/'labels/test').mkdir(parents=True)
            records = []
            for name, color, label in [('positive', 180, '0 .46875 .4166667 .3125 .4166667'),
                                        ('negative', 30, '')]:
                Image.new('RGB', (640, 480), (color, 80, 30)).save(root/f'images/test/{name}.png')
                (root/f'labels/test/{name}.txt').write_text(label)
                records.append({'image': name+'.png', 'fruit_group': name, 'camera': 'camara_0', 'split': 'test'})
            (root/'provenance.json').write_text(json.dumps(records))
            def factory(path, confidence):
                def detect(image, reference, config):
                    correct = path.name == 'candidate' and (image.getpixel((0, 0))[0] > 100 or config.yolo_confidence < .5)
                    return PositionResult(correct, 'yolo', None if correct else 'confianza_yolo_baja',
                            {'confianza_yolo': .8}, (200, 100, 400, 300) if correct else None)
                return detect
            result = compare(root, root/'baseline', root/'candidate', (.45, .55), factory)
            self.assertEqual(result['positive_single_images'], 1)
            self.assertEqual(result['negative_images'], 1)
            candidate = result['results']['candidate']
            self.assertEqual(candidate['0.45']['localized_positive_images'], 1)
            self.assertEqual(candidate['0.45']['false_positives_on_negatives'], 1)
            self.assertEqual(candidate['0.55']['false_positives_on_negatives'], 0)
            self.assertFalse(result['automatic_model_adoption'])
            records.append({**records[0], 'split': 'train'})
            (root/'provenance.json').write_text(json.dumps(records))
            with self.assertRaises(ValueError):
                compare(root, root/'baseline', root/'candidate', factory=factory)
