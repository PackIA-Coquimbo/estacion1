"""Re-run current detectors on versioned examples; no training or accuracy claims."""
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['YOLO_CONFIG_DIR'] = str(ROOT/'logs/revision_etapa1/.yolo')
import torch
import psutil
from PIL import Image
from src.config import CaptureConfig
from src.image_quality import quality_for_position
from src.yolo_detector import YoloOrangeDetector

torch.set_num_threads(4)
sources = sorted((ROOT/'evidencia_estacion1/pruebas_3angulos').glob('*/mejor_camara*.jpg'))
if not sources:
    raise SystemExit('No hay fotos locales de diagnóstico. Usa src.compare_detectors con tu dataset exportado o tools/simulate_station.py sin hardware.')
report = {'purpose': 'Diagnostic on six versioned positive views, not an independent test set',
          'negative_images': 0, 'ground_truth': 'No independent boxes or fruit IDs supplied',
          'false_positive_rate': None, 'recommended_confidence_change': False,
          'environment': {'python': sys.version, 'processor': platform.processor(),
                          'logical_cpus': psutil.cpu_count(), 'physical_cpus': psutil.cpu_count(logical=False),
                          'ram_gib': round(psutil.virtual_memory().total/1024**3, 2),
                          'cuda_available': torch.cuda.is_available(), 'torch_threads': 4}, 'models': {}}
for filename in ('yolov8n.pt', 'naranjas_artificiales.pt'):
    path = ROOT/'models'/filename
    detector = YoloOrangeDetector(path, .55)
    checkpoint = detector.model.ckpt or {}
    metadata = {key: checkpoint.get(key) for key in ('date', 'version', 'epoch', 'best_fitness', 'train_args', 'train_metrics')}
    rows = []
    # Warmup excluded from per-image diagnostics.
    with Image.open(sources[0]) as image:
        detector(image.convert('RGB'), None, CaptureConfig(min_contrast=10))
    for source in sources:
        with Image.open(source) as opened:
            image = opened.convert('RGB')
        for threshold in (.45, .50, .55):
            config = CaptureConfig(min_contrast=10, yolo_confidence=threshold)
            start = time.monotonic()
            position = detector(image, None, config)
            quality = quality_for_position(image, config, position)
            rows.append({'image': source.relative_to(ROOT).as_posix(), 'source_size': image.size,
                         'confidence_threshold': threshold, 'position_correct': position.correct,
                         'detection_reason': position.reason, 'detection_metrics': position.metrics,
                         'quality_accepted': quality.accepted, 'quality_reasons': quality.reasons,
                         'quality_metrics': quality.metrics,
                         'operationally_accepted': position.correct and quality.accepted,
                         'detection_plus_quality_ms': round((time.monotonic()-start)*1000, 2)})
    # Same-shape groups of three are a timing experiment, not the retry/quality pipeline.
    batch_samples = []
    for parent in sorted({p.parent for p in sources}):
        images = []
        for source in [p for p in sources if p.parent == parent]:
            with Image.open(source) as opened:
                images.append(opened.convert('RGB'))
        start = time.monotonic()
        outputs = detector.model.predict(images, classes=detector.orange_ids, conf=.15, imgsz=640, verbose=False)
        batch_samples.append({'source_group': parent.name, 'images': len(images),
                              'predict_batch_ms': round((time.monotonic()-start)*1000, 2),
                              'results': len(outputs)})
    summary = {}
    for threshold in (.45, .50, .55):
        selected = [r for r in rows if r['confidence_threshold'] == threshold]
        summary[str(threshold)] = {'views': len(selected),
              'position_correct': sum(r['position_correct'] for r in selected),
              'quality_accepted_with_position': sum(r['operationally_accepted'] for r in selected),
              'median_detection_plus_quality_ms': round(statistics.median(r['detection_plus_quality_ms'] for r in selected), 2)}
    report['models'][filename] = {'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
              'class_names': detector.model.names, 'checkpoint_metadata': metadata,
              'summary': summary, 'per_image': rows, 'batch_timing': batch_samples}
    print(filename, json.dumps(summary), flush=True)
output = ROOT/'logs/revision_etapa1/diagnostico_modelos.json'
output.parent.mkdir(parents=True, exist_ok=True)
output.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
print('Report:', output)
