import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from PIL import Image
from src.train_detector import export_dataset, main as train_main
from src.training_samples import save_samples
from tools.importar_calibracion_dataset import import_samples
from src.detector import PositionResult
from src.image_quality import QualityResult
from tests.ultralytics_stub import fake_ultralytics


class TrainingTests(unittest.TestCase):
    def test_calibration_import_refuses_relabeling_another_physical_fruit(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); source=root/'source'; source.mkdir()
            (source/'report.json').write_text(json.dumps({'scene':'orange',
                'lot_id':'L1','fruit_id':'M01','cameras':[]}),encoding='utf-8')
            with self.assertRaises(ValueError):
                import_samples(source,root/'raw','L1','M02','orange')

    def test_negative_only_group_does_not_replace_a_positive_test_fruit(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); raw=root/'raw'; raw.mkdir()
            for fruit in ('A','B','C','EMPTY'):
                Image.new('RGB',(640,480)).save(raw/(fruit+'.png'))
                (raw/(fruit+'.json')).write_text(json.dumps({'image':fruit+'.png',
                    'fruit_group':fruit,'camera':'camara_0','reviewed':True,
                    'boxes':[] if fruit=='EMPTY' else [[200,100,400,300]]}),encoding='utf-8')
            export_dataset(raw,root/'v1')
            provenance=json.loads((root/'v1/provenance.json').read_text(encoding='utf-8'))
            self.assertEqual({r['split'] for r in provenance if r['fruit_group']!='EMPTY'},
                             {'train','val','test'})
            self.assertEqual(len(provenance),4)

    def test_capture_requires_human_review(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            paths=save_samples({'camara_1':Image.new('RGB',(1280,720))},'F1','L1',
                {'camara_1':(QualityResult(False,('imagen_borrosa',),{}),
                             PositionResult(False,'yolo','fruta_ausente',{}))},root)
            record=json.loads(paths[0].with_suffix('.json').read_text(encoding='utf-8'))
            self.assertFalse(record['reviewed']); self.assertIsNone(record['boxes'])
            self.assertEqual(record['fruit_group'],'L1__F1')
            with self.assertRaises(ValueError): export_dataset(root,root/'dataset')

    def test_split_groups_both_cameras_and_is_persistent(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); raw=root/'raw'; raw.mkdir()
            for fruit in range(10):
                for camera in ('camara_0','camara_1'):
                    name=f'f{fruit}_{camera}'
                    Image.new('RGB',(640,480)).save(raw/(name+'.png'))
                    (raw/(name+'.json')).write_text(json.dumps({'image':name+'.png',
                        'fruit_group':f'fruit_{fruit}','camera':camera,'reviewed':True,
                        'boxes':[[200,100,400,300]]}),encoding='utf-8')
            # Unreviewed failed detections must not become negative training labels.
            (raw/'unknown.json').write_text(json.dumps({'image':'missing.png','fruit_group':'unknown',
                'reviewed':False,'boxes':None}),encoding='utf-8')
            # A reviewed exclusion must not read its image or contaminate a split.
            (raw/'excluded.json').write_text(json.dumps({'image':'missing_excluded.png',
                'fruit_group':'ambiguous_identity','reviewed':True,'boxes':[],
                'training_exclusion':'identity_not_confirmed'}),encoding='utf-8')
            export_dataset(raw,root/'v1')
            provenance=json.loads((root/'v1/provenance.json').read_text(encoding='utf-8'))
            for fruit in {r['fruit_group'] for r in provenance}:
                self.assertEqual(len({r['split'] for r in provenance if r['fruit_group']==fruit}),1)
            self.assertEqual({r['split'] for r in provenance},{'train','val','test'})
            self.assertEqual(len(provenance),20)
            export_dataset(raw,root/'v2')
            self.assertEqual((root/'v1/provenance.json').read_bytes(),(root/'v2/provenance.json').read_bytes())
            with self.assertRaises(ValueError): export_dataset(raw,root/'v1')

    def test_train_passes_rotation_invariance_arguments(self):
        calls = []

        class FakeYOLO:
            def __init__(self, model_path):
                self.model_path = model_path

            def train(self, **kwargs):
                calls.append(kwargs)

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            data = root / "data.yaml"
            model = root / "yolov8n.pt"
            data.write_text("names: {0: orange}\n", encoding="utf-8")
            model.write_bytes(b"weights")
            with fake_ultralytics(FakeYOLO), \
                 patch.object(sys, "argv", [
                     "train_detector", "train", "--data", str(data), "--model", str(model), "--epochs", "5"
                 ]):
                train_main()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["degrees"], 180.0)
        self.assertEqual(calls[0]["flipud"], 0.5)
        self.assertEqual(calls[0]["fliplr"], 0.5)
        self.assertEqual(calls[0]["hsv_h"], 0.12)
        self.assertEqual(calls[0]["hsv_s"], 0.7)
        self.assertEqual(calls[0]["hsv_v"], 0.5)
        self.assertEqual(calls[0]["optimizer"], "AdamW")
        self.assertEqual(calls[0]["lr0"], 0.0005)
        self.assertEqual(calls[0]["freeze"], 10)
        self.assertEqual(calls[0]["erasing"], 0.0)


if __name__=='__main__': unittest.main()
