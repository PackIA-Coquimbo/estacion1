"""Explicit opt-in adapter to E2's pinned three-photo shared-folder protocol."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time

from .capture_cycle import CAMERAS
from .channel_lock import ChannelLock
from .client_e2 import _atomic_bytes, safe_id
from .cycle_output import dump, load_ready
from .delivery_state import reserve_delivery


def update_delivery(manifest, status):
    path = manifest.parent/'result_e6.json'
    if not path.exists():
        return
    payload = json.loads(path.read_text(encoding='utf-8'))
    if payload.get('delivery_status') != status:
        payload['delivery_status'] = status
        dump(path, payload)


def validate_response(result, identity, expected_names):
    if (result.get('station_id') != 2 or result.get('orange_id') != identity['orange_id']
            or result.get('id_lote') != identity['lot_id'] or result.get('id_fruta') != identity['fruit_id']):
        raise ValueError('Respuesta E2 con identidad distinta; pendiente conservado')
    # Se confronta contra las fotos realmente enviadas, no contra tres fijas: el
    # número de cámaras lo decide esta estación y E2 debe estar configurado igual.
    expected = len(expected_names)
    if (not result.get('complete') or result.get('expected_photos') != expected
            or result.get('photos_count') != expected
            or {p.get('image_name') for p in result.get('photos', [])} != set(expected_names)):
        raise ValueError(
            f'E2 no confirmó las {expected} fotos enviadas (respondió '
            f"expected_photos={result.get('expected_photos')}, "
            f"photos_count={result.get('photos_count')}). Configura su listener con "
            f'--expected-photos {expected}')


def drain_grouped(outbox, channel, timeout=10., clock=time.monotonic):
    """Return confirmed oranges, never individual views. No speculative re-upload.

    Configure the real receiver with --expected-photos matching this station's
    camera count (see `camaras_esperadas` in each manifest) before using this adapter.
    Retain its result files: they permit crash recovery without reclassification.
    """
    if timeout <= 0:
        raise ValueError('Timeout debe ser positivo')
    outbox, channel = Path(outbox), Path(channel)
    inbox, results = channel/'estacion2_inbox', channel/'estacion2_results'
    receipts, pending = outbox/'.e2_group_receipts', outbox/'.e2_group_pending'
    for folder in (inbox, results, receipts, pending):
        folder.mkdir(parents=True, exist_ok=True)
    confirmed = 0
    with ChannelLock(channel/'estacion1_sender.lock'):
        for manifest in sorted(outbox.rglob('naranja*.json')):
            metadata = json.loads(manifest.read_text(encoding='utf-8'))
            if metadata.get('version_interfaz') != 3 or metadata.get('capture_status') != 'READY':
                continue
            metadata = load_ready(manifest)
            reserve_delivery(outbox, metadata, 'grouped')
            capture = safe_id(metadata['id_captura'])
            identity = {'capture_id': capture, 'lot_id': safe_id(metadata['id_lote']),
                        'fruit_id': safe_id(metadata['id_fruta']),
                        'orange_id': f"{capture}-{metadata['fruit_number']}"}
            digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
            receipt_path, pending_path = receipts/(capture+'.json'), pending/(capture+'.json')
            result_path = results/(identity['orange_id']+'.json')
            if receipt_path.exists():
                receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
                if receipt.get('manifest_sha256') != digest or receipt.get('identity') != identity:
                    raise ValueError('Comprobante local no corresponde al manifiesto')
                update_delivery(manifest, 'delivered')
                continue
            views = {v['camara']: v for v in metadata['vistas']}
            cameras = metadata.get('camaras_esperadas') or list(CAMERAS)
            photos = {}
            for number, camera in enumerate(cameras, 1):
                view = views[camera]
                photo = manifest.parent/Path(view['imagen']).name
                image_data = photo.read_bytes()
                if hashlib.sha256(image_data).hexdigest() != view['sha256']:
                    raise ValueError(f'Hash incorrecto: {photo}')
                photos[f"{identity['orange_id']}.{number}.jpg"] = image_data
            envelope = {'identity': identity, 'manifest_sha256': digest, 'phase': 'staged',
                        'filenames': list(photos), 'timestamp': datetime.now(timezone.utc).isoformat()}
            existing = pending_path.exists()
            if existing:
                envelope = json.loads(pending_path.read_text(encoding='utf-8'))
                if envelope.get('identity') != identity or envelope.get('manifest_sha256') != digest:
                    raise ValueError('El pendiente conserva otra versión de la captura')
            elif result_path.exists():
                raise ValueError('Resultado remoto sin pendiente local; revisar antes de reenviar')
            else:
                dump(pending_path, envelope)
            try:
                if not result_path.exists() and envelope['phase'] != 'published':
                    # E2 may already have consumed some views. Republishing just the
                    # missing files could classify the same fruit twice after a crash.
                    if existing and envelope['phase'] == 'publishing':
                        raise RuntimeError('Entrega ambigua tras interrupción: conservar pendiente y revisar con E2')
                    stage = channel/'.estacion1_staging'/capture
                    stage.mkdir(parents=True, exist_ok=True)
                    for name, data in photos.items():
                        if (inbox/name).exists():
                            if (inbox/name).read_bytes() != data:
                                raise ValueError('El canal contiene otra imagen con el mismo ID')
                        else:
                            _atomic_bytes(stage/name, data)
                    dump(inbox/(identity['orange_id']+'.json'),
                         {'id_lote': identity['lot_id'], 'id_fruta': identity['fruit_id']})
                    envelope['phase'] = 'publishing'; dump(pending_path, envelope)
                    for name in photos:
                        if not (inbox/name).exists():
                            os.rename(stage/name, inbox/name)
                    envelope['phase'] = 'published'; dump(pending_path, envelope)
                update_delivery(manifest, 'sending')
                deadline = clock()+timeout
                while not result_path.exists():
                    if clock() >= deadline:
                        raise TimeoutError('E2 no respondió; grupo y pendiente conservados, sin volver a subir las fotos')
                    time.sleep(.005)
                result = json.loads(result_path.read_text(encoding='utf-8'))
                validate_response(result, identity, photos)
                dump(receipt_path, {'identity': identity, 'manifest_sha256': digest,
                                   'delivered_at': datetime.now(timezone.utc).isoformat(), 'result': result})
                pending_path.unlink(missing_ok=True)
                update_delivery(manifest, 'delivered')
                confirmed += 1
            except Exception as exc:
                envelope['last_error'] = str(exc)
                dump(pending_path, envelope)
                update_delivery(manifest, 'needs_review' if isinstance(exc, (ValueError, RuntimeError)) else 'pending')
                raise
    return confirmed
