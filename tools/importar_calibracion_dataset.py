"""Importa unas pocas vistas diagnósticas como ejemplos sin etiquetar."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image
from src.client_e2 import safe_id, _atomic_bytes


def import_samples(source, destination, lot, fruit, scene, per_camera=3):
    source, destination = Path(source), Path(destination)
    report = json.loads((source/'report.json').read_text(encoding='utf-8'))
    if scene not in {'orange', 'empty', 'hand', 'other'}:
        raise ValueError('Indica el tipo de escena confirmado visualmente')
    if ((report.get('fruit_id') and report['fruit_id'] != fruit)
            or (report.get('lot_id') and report['lot_id'] != lot)
            or (report.get('scene') not in (None, 'unknown', scene))):
        raise ValueError('La identidad o escena no coincide con la captura original')
    if per_camera < 1 or per_camera > 5:
        raise ValueError('Conserva entre 1 y 5 vistas por cámara y posición')
    group = safe_id(lot)+'__'+safe_id(fruit)
    destination.mkdir(parents=True, exist_ok=True)
    paths = []
    for number, camera in enumerate(report['cameras']):
        samples = camera['samples']
        if not samples:
            continue
        selected = sorted({round(i*(len(samples)-1)/max(1,per_camera-1))
                           for i in range(min(per_camera,len(samples)))})
        for index in selected:
            sample = samples[index]
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')
            stem = f'{stamp}_{uuid4().hex[:8]}_camara_{number}'
            image_path = destination/(stem+'.png')
            with Image.open(source/sample['file']) as image:
                image.convert('RGB').save(image_path)
            record = {'image': image_path.name, 'fruit_group': group,
                      'camera': f'camara_{number}', 'scene': scene,
                      'reviewed': False, 'boxes': None, 'suggested_box': None,
                      'reasons': list(sample['quality_reasons'])
                                 + ([sample['position_reason']] if sample['position_reason'] else []),
                      'detection_metrics': sample['position_metrics'],
                      'quality_metrics': sample['quality_metrics'],
                      'source_report': str(source/'report.json')}
            _atomic_bytes(image_path.with_suffix('.json'),
                          json.dumps(record, ensure_ascii=False, indent=2).encode('utf-8'))
            paths.append(image_path)
    return paths


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--destination', type=Path, default=Path('dataset_naranjas/raw'))
    parser.add_argument('--lot', required=True)
    parser.add_argument('--fruit', required=True)
    parser.add_argument('--scene', choices=('orange','empty','hand','other'), required=True)
    parser.add_argument('--per-camera', type=int, default=3)
    args = parser.parse_args()
    paths = import_samples(args.source, args.destination, args.lot,
                           args.fruit, args.scene, args.per_camera)
    print(f'{len(paths)} originales locales importados sin etiqueta; revisar antes de entrenar')
