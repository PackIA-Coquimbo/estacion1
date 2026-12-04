"""Summarize a capture run against an independently recorded list of physical IDs."""
from collections import Counter
from pathlib import Path
import json
import statistics

from .capture_cycle import CAMERAS
from .telemetry import validate_result


def summarize(root, reference):
    expected = reference['fruit_ids']
    if not expected or len(expected) != len(set(expected)):
        raise ValueError('La lista de entrada debe tener IDs únicos')
    mode = reference['mode']
    if mode not in {'simulation', 'physical'}:
        raise ValueError('Indica simulation o physical')
    if mode == 'physical' and not reference.get('confirmed_unseen_in_training'):
        raise ValueError('Confirma que los ejemplares físicos no se usaron para entrenar')
    captures = {}
    for path in Path(root).rglob('result_e6.json'):
        payload = json.loads(path.read_text(encoding='utf-8'))
        if payload['lot_id'] != reference['lot_id']:
            continue
        validate_result(payload)
        previous = captures.get(payload['capture_id'])
        if previous is not None and previous != payload:
            raise ValueError('Copias divergentes del mismo capture_id')
        captures[payload['capture_id']] = payload
    unexpected = sorted({p['fruit_id'] for p in captures.values()}-set(expected))
    by_fruit = {fruit: sorted((p for p in captures.values() if p['fruit_id'] == fruit),
                              key=lambda p: p['timestamp']) for fruit in expected}
    first = [attempts[0] for attempts in by_fruit.values() if attempts]
    success = lambda p: p['capture_complete'] and p['latency_total_ms'] <= 4000
    first_success = sum(success(p) for p in first)
    after_retry = sum(any(success(p) for p in attempts) for attempts in by_fruit.values())
    reasons = Counter()
    for payload in captures.values():
        for camera, counts in payload['rejection_reasons'].items():
            reasons.update({camera+':'+key: value for key, value in counts.items()})
    latencies = [p['latency_total_ms'] for p in first]
    detection = {camera: sum(any(image['camera_id'] == camera and image['position_correct']
                                 for image in p['images']) for p in first)/len(expected)
                 for camera in CAMERAS}
    report = {'mode': mode, 'physical_oranges_measured': len(expected) if mode == 'physical' else 0,
              'expected_fruits': len(expected), 'observed_fruits': len(first), 'attempts': len(captures),
              'lost_fruit_ids': [fruit for fruit, attempts in by_fruit.items() if not attempts],
              'unexpected_fruit_ids': unexpected,
              'first_cycle_complete_within_4s': first_success,
              'first_cycle_complete_within_4s_rate': first_success/len(expected),
              'complete_after_retries': after_retry,
              'duplicate_ready_fruit_ids': [f for f, a in by_fruit.items() if sum(p['capture_complete'] for p in a) > 1],
              'detection_rate_per_camera_first_cycle': detection,
              'rejected_or_missing_selected_views': sum(not image['image_valid'] for p in first for image in p['images']),
              'rejected_candidate_images': sum(image.get('rejected_candidate_count', 0)
                                               for p in captures.values() for image in p['images']),
              'rejection_reasons': dict(reasons),
              'mean_first_cycle_ms': statistics.mean(latencies) if latencies else None,
              'max_first_cycle_ms': max(latencies) if latencies else None,
              'physical_target_validated': mode == 'physical' and len(expected) >= 30
                     and first_success/len(expected) >= .95 and not unexpected
                     and not any(sum(p['capture_complete'] for p in a)>1 for a in by_fruit.values())}
    if mode == 'simulation':
        report['notice'] = 'Synthetic cycle clocks and classifier: these rates are NOT physical detection or timing results.'
    return report


def main():
    import argparse
    from .cycle_output import dump
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--reference', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=Path('logs/validacion_resumen.json'))
    args = parser.parse_args()
    result = summarize(args.root, json.loads(args.reference.read_text(encoding='utf-8')))
    dump(args.output, result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
