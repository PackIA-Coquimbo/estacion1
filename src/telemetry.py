"""E1 acquisition payload validation. Classification belongs exclusively to E2."""
import math

from .capture_cycle import CAMERAS

LATENCIES = ('latency_capture_ms', 'latency_detection_ms', 'latency_selection_ms',
             'latency_save_ms', 'latency_total_ms')


def validate_result(payload):
    required = {'station_id', 'timestamp', 'fruit_id', 'lot_id', 'capture_id', 'capture_status',
                'camera_count', 'expected_images', 'valid_images', 'capture_complete', 'images',
                'missing_cameras', 'rejection_reasons', 'delivery_status', 'model_version', *LATENCIES}
    if not required <= payload.keys() or payload['station_id'] != 1:
        raise ValueError('Payload E1 incompleto o estación incorrecta')
    if payload['capture_status'] not in {'READY', 'INCOMPLETE', 'ERROR'}:
        raise ValueError('Estado de captura no final')
    if payload['delivery_status'] not in {'not_ready', 'pending', 'sending', 'delivered', 'needs_review'}:
        raise ValueError('Estado de entrega desconocido')
    for field in LATENCIES:
        value = payload[field]
        if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or value < 0:
            raise ValueError(f'Latencia no válida: {field}')
    images = payload['images']
    # El número de cámaras lo fija la estación, no esta validación: con dos
    # conectadas, exigir tres aquí deja toda captura marcada como inválida.
    expected = payload['camera_count']
    if (not isinstance(expected, int) or isinstance(expected, bool)
            or not 1 <= expected <= len(CAMERAS)):
        raise ValueError('camera_count debe ser un número de cámaras válido')
    identifiers = {image['camera_id'] for image in images}
    if (payload['expected_images'] != expected or len(images) != expected
            or len(identifiers) != expected or not identifiers <= set(CAMERAS)):
        raise ValueError(
            f'Se requieren {expected} registros de cámara diferentes y conocidos')
    valid = 0
    missing = []
    for image in images:
        if type(image['image_valid']) is not bool or type(image['position_correct']) is not bool:
            raise ValueError('Las banderas de imagen deben ser booleanos')
        if image['image_valid'] and image['position_correct']:
            valid += 1
            confidence = image['detection_confidence']
            if (not image['image_filename'] or (image['image_width'], image['image_height']) != (480, 640)
                    or not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1
                    or not 0 <= image['quality_score'] <= 100):
                raise ValueError('Métricas o formato de imagen seleccionada no válidos')
        else:
            missing.append(image['camera_id'])
    if payload['valid_images'] != valid or set(payload['missing_cameras']) != set(missing):
        raise ValueError('Conteo de vistas o cámaras faltantes incoherente')
    if type(payload['capture_complete']) is not bool:
        raise ValueError('capture_complete debe ser booleano')
    if payload['capture_complete'] != (payload['capture_status'] == 'READY'):
        raise ValueError('Una captura incompleta no puede estar READY')
    if payload['capture_complete'] and valid != expected:
        raise ValueError(f'READY requiere {expected} imágenes válidas')
    return payload
