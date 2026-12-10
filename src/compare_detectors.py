"""Compare station localization on exported held-out groups, including negatives."""
import argparse
import hashlib
import json
from pathlib import Path
import statistics
import time

from PIL import Image

from .config import CaptureConfig
from .image_quality import quality_for_position
from .yolo_detector import YoloOrangeDetector
from .cycle_output import dump


def overlap(a, b):
    if a is None:
        return 0.
    intersection = max(0., min(a[2], b[2])-max(a[0], b[0])) * max(0., min(a[3], b[3])-max(a[1], b[1]))
    union = (a[2]-a[0])*(a[3]-a[1])+(b[2]-b[0])*(b[3]-b[1])-intersection
    return intersection/max(1., union)


def compare(dataset, baseline, candidate, thresholds=(.45, .5, .55), factory=YoloOrangeDetector):
    dataset = Path(dataset)
    if not thresholds or any(not 0 < value <= 1 for value in thresholds):
        raise ValueError('Umbrales fuera de rango')
    provenance = json.loads((dataset/'provenance.json').read_text(encoding='utf-8'))
    groups = {}
    for row in provenance:
        groups.setdefault(row['fruit_group'], set()).add(row['split'])
    if any(len(splits) != 1 for splits in groups.values()):
        raise ValueError('Fuga de datos: un ejemplar aparece en varios conjuntos')
    test = [row for row in provenance if row['split'] == 'test']
    if not test:
        raise ValueError('El dataset no tiene conjunto de prueba')
    evaluated = []
    positive = negative = multiple = 0
    for row in test:
        name = Path(row['image']).name
        path = dataset/'images/test'/name
        with Image.open(path) as image:
            width, height = image.size
        labels = (dataset/'labels/test'/(Path(name).stem+'.txt')).read_text(encoding='utf-8').splitlines()
        boxes = []
        for line in labels:
            if not line.strip():
                continue
            label, cx, cy, w, h = map(float, line.split())
            if label != 0 or not (0 < w <= 1 and 0 < h <= 1):
                raise ValueError('Las etiquetas deben usar solo la clase orange=0 y cuadros normalizados')
            boxes.append(((cx-w/2)*width, (cy-h/2)*height, (cx+w/2)*width, (cy+h/2)*height))
        positive += len(boxes) == 1
        negative += not boxes
        multiple += len(boxes) > 1
        evaluated.append((row, path, boxes))
    report = {'task': 'station_localization_and_image_gates', 'positive_single_images': positive,
              'negative_images': negative, 'multiple_orange_images': multiple,
              'physical_test_groups': sorted({row['fruit_group'] for row in test}),
              'annotation_independence': 'not verified by this command', 'iou_threshold': .5,
              'automatic_model_adoption': False, 'results': {}}
    for name, model in [('baseline', Path(baseline)), ('candidate', Path(candidate))]:
        detector = factory(model, .55)
        report['results'][name] = {}
        for threshold in thresholds:
            rows = []
            for source, path, boxes in evaluated:
                with Image.open(path) as opened:
                    image = opened.convert('RGB')
                start = time.monotonic()
                config = CaptureConfig(min_contrast=10, yolo_confidence=threshold)
                position = detector(image, None, config)
                detection_ms = (time.monotonic()-start)*1000
                quality = quality_for_position(image, config, position)
                localized = len(boxes) == 1 and position.correct and overlap(position.subject_bounds, boxes[0]) >= .5
                rows.append({'image': source['image'], 'camera': source['camera'],
                             'fruit_group': source['fruit_group'], 'ground_truth_count': len(boxes),
                             'localized': bool(localized),
                             'false_positive_on_negative': not boxes and bool(position.correct),
                             'unsafe_single_accept_on_multiple': len(boxes) > 1 and bool(position.correct),
                             'position_reason': position.reason, 'quality_reasons': list(quality.reasons),
                             'image_accepted': bool(localized and quality.accepted),
                             'latency_detection_ms': round(detection_ms, 3)})
            report['results'][name][str(threshold)] = {
                'localized_positive_images': sum(r['localized'] for r in rows),
                'accepted_positive_images': sum(r['image_accepted'] for r in rows),
                'false_positives_on_negatives': sum(r['false_positive_on_negative'] for r in rows),
                'false_positive_rate': (sum(r['false_positive_on_negative'] for r in rows)/negative if negative else None),
                'unsafe_single_accept_on_multiple': sum(r['unsafe_single_accept_on_multiple'] for r in rows),
                'median_detection_ms': round(statistics.median(r['latency_detection_ms'] for r in rows), 3),
                'per_image': rows}
        report['results'][name]['model_sha256'] = hashlib.sha256(model.read_bytes()).hexdigest() if model.exists() else None
    report['limitations'] = ['No automatic acceptance decision; review held-out objects and false positives',
                             'Multiple-orange scenes are reported separately; station expects one physical orange']
    if not negative:
        report['limitations'].append('No negatives: cannot assess the cost of reducing confidence')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset', type=Path, required=True)
    parser.add_argument('--baseline', type=Path, default=Path('models/yolov8n.pt'))
    parser.add_argument('--candidate', type=Path, required=True)
    parser.add_argument('--thresholds', type=float, nargs='+', default=[.45, .5, .55])
    parser.add_argument('--output', type=Path, default=Path('logs/comparacion_modelos.json'))
    parser.add_argument('--threads', type=int, default=4)
    args = parser.parse_args()
    if args.threads < 1:
        parser.error('--threads debe ser positivo')
    import torch
    torch.set_num_threads(args.threads)
    result = compare(args.dataset, args.baseline, args.candidate, args.thresholds)
    dump(args.output, result)
    print(args.output)


if __name__ == '__main__':
    main()
