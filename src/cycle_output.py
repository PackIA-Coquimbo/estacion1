"""Prepare a three-view package once; seal readiness separately from image capture."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import time

from .capture_cycle import CAMERAS
from .client_e2 import _atomic_bytes, encode_jpeg, safe_id
from .output_image import prepare_output


def dump(path, value):
    _atomic_bytes(Path(path), json.dumps(value, ensure_ascii=False, indent=2,
                                        allow_nan=False).encode('utf-8'))


def snapshot(cycle, configs, model_version):
    """Call from the controller thread after selection, before starting the writer."""
    return {'capture_id': cycle.capture_id, 'lot_id': cycle.lot_id, 'fruit_id': cycle.fruit_id,
            'cameras': list(getattr(cycle, 'cameras', CAMERAS)),
            'started_at': cycle.started_at, 'deadline': cycle.deadline,
            'timeout': cycle.settings.timeout, 'selected': dict(cycle.selected or {}),
            'candidate_counts': dict(cycle.counts),
            'position_seen': dict(cycle.position_seen),
            'rejected_counts': dict(cycle.rejected_counts),
            'rejection_reasons': {c: dict(v) for c, v in cycle.reasons.items()},
            'latency_capture_ms': (max(0., (cycle.capture_closed_at or cycle.selected_at or cycle.capture_finished_at
                                           or cycle.capture_opened_at)-cycle.capture_opened_at)*1000
                                   if cycle.capture_opened_at is not None else 0.),
            'latency_detection_ms': cycle.detection_ms, 'latency_selection_ms': cycle.selection_ms,
            'model_version': model_version, 'configs': dict(configs),
            'force_incomplete': cycle.state == 'INCOMPLETE',
            'request_id': getattr(cycle, 'request_id', cycle.capture_id)}


def prepare_capture(data, output_dir, evidence_dir, clock=time.monotonic):
    """No inference here. Late/incomplete packages never receive a readiness seal.

    The seal queues an already prepared package for delivery. Telemetry and that
    delivery handoff are outside the measured capture/preparation interval.
    """
    begin = clock()
    lot, fruit, capture = (safe_id(data[k]) for k in ('lot_id', 'fruit_id', 'capture_id'))
    number = int(re.search(r'(\d+)$', fruit).group(1)) if re.search(r'(\d+)$', fruit) else 1
    basename = f'naranja{number}'
    stage = Path(evidence_dir)/'ciclos'/lot/fruit/capture
    target = Path(output_dir)/lot/basename/capture
    if target.exists():
        raise FileExistsError(target)
    stage.mkdir(parents=True, exist_ok=False)
    views, images = [], []
    cameras = tuple(data.get('cameras') or CAMERAS)
    for index, camera in enumerate(cameras, 1):
        selected = data['selected'].get(camera)
        item = {'camera_id': camera, 'external_camera_number': index,
                'image_filename': None, 'image_valid': False,
                'position_correct': data.get('position_seen', {}).get(camera, False),
                'candidate_count': data['candidate_counts'][camera], 'selected_image_index': None,
                'rejected_candidate_count': data.get('rejected_counts', {}).get(camera, 0),
                'image_width': None, 'image_height': None, 'detection_confidence': None,
                'sharpness': None, 'brightness': None, 'contrast': None, 'quality_score': None}
        if selected is not None:
            config = data['configs'][camera]
            prepared, framing, box = prepare_output(selected.image, selected.position.subject_bounds,
                                                   config.roi, 'fruit')
            filename = f'Camara{index}{basename}.jpg'
            encoded = encode_jpeg(prepared)
            _atomic_bytes(stage/filename, encoded)
            digest = hashlib.sha256(encoded).hexdigest()
            metrics = selected.quality.metrics
            item.update(image_filename=filename, image_valid=True, position_correct=True,
                        selected_image_index=selected.ticket.index, image_width=480, image_height=640,
                        detection_confidence=selected.position.metrics.get('confianza_yolo'),
                        sharpness=metrics.get('nitidez_laplaciano'), brightness=metrics.get('brillo'),
                        contrast=metrics.get('contraste'), quality_score=round(selected.score, 4), sha256=digest)
            views.append({'camara': camera, 'imagen': filename, 'sha256': digest,
                          'imagen_valida': True, 'posicion_correcta': True, 'metodo_posicion': 'yolo',
                          'metricas_calidad': metrics, 'metricas_posicion': selected.position.metrics,
                          'resolucion_origen_px': list(selected.image.size),
                          'resolucion_guardada_px': [480, 640], 'encuadre_salida': framing,
                          'recorte_origen_xyxy': list(box), 'indice_candidata': selected.ticket.index})
        images.append(item)
    missing = [c for c in cameras if c not in data['selected']]
    views_complete = not missing and len(views) == len(cameras)
    complete = views_complete and not data.get('force_incomplete')
    metadata = {'version_interfaz': 3, 'id_lote': lot, 'id_fruta': fruit, 'id_captura': capture,
                'cycle_id': data.get('request_id', capture),
                'capture_status': 'PREPARING', 'estado_captura': 'preparando',
                'fruit_number': number, 'timestamp': datetime.now(timezone.utc).isoformat(),
                'capture_complete': False, 'vistas_incompletas': not views_complete,
                'camaras_esperadas': list(cameras), 'vistas': views, 'images': images,
                'missing_cameras': missing, 'rejection_reasons': data['rejection_reasons'],
                'model_version': data['model_version'], 'cycle_budget_ms': data['timeout']*1000,
                'delivery_status': 'not_ready', 'readiness_file': basename+'.ready'}
    manifest = stage/(basename+'.json')
    dump(manifest, metadata)
    if complete and clock() <= data['deadline']:
        metadata.update(capture_status='READY', estado_captura='aceptada', capture_complete=True,
                        delivery_status='pending')
        dump(manifest, metadata)
        if clock() <= data['deadline']:
            target.parent.mkdir(parents=True, exist_ok=True)
            os.rename(stage, target)
            manifest = target/manifest.name
    finished = clock()
    ready = complete and manifest.parent == target and finished <= data['deadline']
    if not ready:
        metadata.update(capture_status='INCOMPLETE', estado_captura='incompleta', capture_complete=False,
                        delivery_status='not_ready')
        if finished > data['deadline']:
            metadata['rejection_reasons']['cycle'] = {'plazo_excedido': 1}
        dump(manifest, metadata)
    payload = {'station_id': 1, 'timestamp': datetime.now(timezone.utc).isoformat(),
               'lot_id': lot, 'fruit_id': fruit, 'capture_id': capture,
               'capture_status': 'READY' if ready else 'INCOMPLETE',
               'camera_count': len(cameras), 'expected_images': len(cameras), 'valid_images': len(views), 'capture_complete': ready,
               'images': images, 'missing_cameras': missing,
               'rejection_reasons': metadata['rejection_reasons'],
               'latency_capture_ms': round(data['latency_capture_ms'], 3),
               'latency_detection_ms': round(data['latency_detection_ms'], 3),
               'latency_selection_ms': round(data['latency_selection_ms'], 3),
               'latency_save_ms': round((finished-begin)*1000, 3),
               'latency_total_ms': round((finished-data['started_at'])*1000, 3),
               'delivery_status': 'pending' if ready else 'not_ready', 'model_version': data['model_version']}
    from .telemetry import validate_result
    validate_result(payload)
    if ready:
        dump(manifest.parent/metadata['readiness_file'],
             {'capture_id': capture, 'manifest_sha256': hashlib.sha256(manifest.read_bytes()).hexdigest(),
              'completed_within_budget': True, 'result_payload': payload})
    dump(manifest.parent/'result_e6.json', payload)
    return {'manifest': str(manifest), 'result_payload': payload, 'capture_complete': ready,
            'completed_at': finished}


def load_ready(manifest):
    manifest = Path(manifest)
    metadata = json.loads(manifest.read_text(encoding='utf-8'))
    if metadata.get('version_interfaz') != 3:
        return metadata
    if not metadata.get('capture_complete') or metadata.get('capture_status') != 'READY':
        raise ValueError('Captura incompleta o todavía preparando')
    seal_path = manifest.parent/Path(metadata['readiness_file']).name
    seal = json.loads(seal_path.read_text(encoding='utf-8'))
    if (seal['capture_id'] != metadata['id_captura'] or not seal['completed_within_budget']
            or hashlib.sha256(manifest.read_bytes()).hexdigest() != seal['manifest_sha256']
            or seal['result_payload']['latency_total_ms'] > metadata['cycle_budget_ms']
            or len(metadata['vistas']) != len(metadata.get('camaras_esperadas', CAMERAS))
            or ({v['camara'] for v in metadata['vistas']}
                != set(metadata.get('camaras_esperadas', CAMERAS)))):
        raise ValueError('Sello de captura o grupo de cámaras no válido')
    return metadata
