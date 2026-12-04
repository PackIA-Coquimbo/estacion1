"""Publish E1 captures to E5 in fruit order, using its v3 contract."""
import argparse
import hashlib
import json
from pathlib import Path
import time
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

from .channel_lock import ChannelLock
from .client_e2 import _atomic_bytes, safe_id
from .cycle_output import load_ready


def _save(path, value):
    _atomic_bytes(path, json.dumps(value, ensure_ascii=False, indent=2,
                                  allow_nan=False).encode('utf-8'))


def _url(base_url, route):
    parsed = urlsplit(base_url)
    if parsed.scheme not in {'http', 'https'} or not parsed.netloc or parsed.path not in {'', '/'}:
        raise ValueError('La URL de E5 debe ser una base HTTP(S), sin ruta')
    return base_url.rstrip('/') + route


def post_json(base_url, payload, timeout):
    data = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    request = Request(_url(base_url, '/api/v1/ingest/e1'), data=data,
                      headers={'Content-Type': 'application/json'}, method='POST')
    with urlopen(request, timeout=timeout) as response:
        return response.status, json.load(response)


def post_image(base_url, lot, fruit, filename, content, timeout):
    boundary = 'packia-' + uuid4().hex
    parts = []
    for name, value in (('id_lote', lot), ('id_fruta', fruit)):
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
                      f'{value}\r\n').encode('utf-8'))
    parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="imagen"; '
                  f'filename="{filename}"\r\nContent-Type: image/jpeg\r\n\r\n').encode('utf-8'))
    parts.extend((content, f'\r\n--{boundary}--\r\n'.encode('ascii')))
    request = Request(_url(base_url, '/api/v1/ingest/e1/imagen'), data=b''.join(parts),
                      headers={'Content-Type': f'multipart/form-data; boundary={boundary}'},
                      method='POST')
    with urlopen(request, timeout=timeout) as response:
        return response.status, json.load(response)


def _ready_manifests(outbox, lot):
    found = []
    for manifest in (Path(outbox)/lot).rglob('naranja*.json'):
        try:
            metadata = load_ready(manifest)
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            continue
        if metadata.get('version_interfaz') != 3 or metadata.get('id_lote') != lot:
            continue
        found.append((metadata['timestamp'], metadata['id_fruta'], manifest, metadata))
    found.sort(key=lambda item: (item[0], item[1]))
    fruits = [item[1] for item in found]
    if len(set(fruits)) != len(fruits):
        raise ValueError('Hay más de una captura READY para la misma fruta física')
    return found


def _message(metadata):
    if len(metadata['vistas']) != 3 or not metadata['capture_complete']:
        raise ValueError('E5 solo recibe capturas completas de tres vistas')
    return {'id_lote': metadata['id_lote'], 'id_fruta': metadata['id_fruta'], 'estacion': 'E1',
            'timestamp': metadata['timestamp'],
            'datos': {'validez_imagen': True, 'estado_captura': 'aceptada',
                      'posicion_correcta': True}}


def _verify(response, status, metadata):
    if (status != 201 or not isinstance(response, dict)
            or response.get('estacion') != 'E1'
            or response.get('id_lote') != metadata['id_lote']
            or response.get('id_fruta') != metadata['id_fruta']):
        raise ValueError('E5 no confirmó la identidad de esta fruta')


def drain(outbox, lot, base_url, timeout=3., *, upload_image=True,
          json_sender=post_json, image_sender=post_image):
    """Send only sealed READY cycles; preserve a frozen payload across retries."""
    lot = safe_id(lot)
    if timeout <= 0:
        raise ValueError('El timeout de E5 debe ser positivo')
    _url(base_url, '/api/v1/ingest/e1')
    receipts = Path(outbox)/'.e5_receipts'
    receipts.mkdir(parents=True, exist_ok=True)
    sent = 0
    with ChannelLock(receipts/'sender.lock'):
        for _, fruit, manifest, metadata in _ready_manifests(outbox, lot):
            key = hashlib.sha256((lot+'\0'+fruit).encode('utf-8')).hexdigest()
            record_path = receipts/(key+'.json')
            message = _message(metadata)
            view = max(metadata['vistas'], key=lambda item: item['metricas_calidad'].get('nitidez_laplaciano', 0))
            photo = manifest.parent/Path(view['imagen']).name
            if record_path.exists():
                record = json.loads(record_path.read_text(encoding='utf-8'))
                if (record['message'] != message or record['capture_id'] != metadata['id_captura']
                        or record['image_sha256'] != view['sha256']):
                    raise ValueError('Cambió el paquete reservado para esta fruta en E5')
            else:
                record = {'message': message, 'capture_id': metadata['id_captura'],
                          'image_sha256': view['sha256'], 'json_sent': False, 'image_sent': False}
                _save(record_path, record)
            if record['json_sent'] and (record['image_sent'] or not upload_image):
                continue
            if not record['json_sent']:
                status, response = json_sender(base_url, record['message'], timeout)
                _verify(response, status, metadata)
                record['json_sent'] = True
                _save(record_path, record)
                sent += 1
            if upload_image and not record['image_sent']:
                data = photo.read_bytes()
                if hashlib.sha256(data).hexdigest() != view['sha256']:
                    raise ValueError(f'Hash incorrecto en imagen E5: {photo}')
                status, response = image_sender(base_url, lot, fruit, photo.name, data, timeout)
                if (status != 201 or not isinstance(response, dict)
                        or response.get('id_lote', lot) != lot
                        or response.get('id_fruta', fruit) != fruit):
                    raise ValueError('E5 no confirmó la imagen de esta fruta')
                record['image_sent'] = True
                _save(record_path, record)
    return sent


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--outbox', type=Path, default=Path('salidas_estacion2'))
    parser.add_argument('--lot', required=True, help='Lote activo de la cinta, uno por vez')
    parser.add_argument('--base-url', required=True, help='Base HTTP de E5, por ejemplo http://192.168.0.10:8000')
    parser.add_argument('--timeout', type=float, default=3.)
    parser.add_argument('--watch', action='store_true', help='Revisar nuevas capturas cada 0,2 s')
    parser.add_argument('--without-image', action='store_true', help='Registrar solo JSON, sin foto para el dashboard E5')
    args = parser.parse_args(argv)
    try:
        while True:
            try:
                count = drain(args.outbox, args.lot, args.base_url, args.timeout,
                              upload_image=not args.without_image)
                if count:
                    print(f'E5 confirmó {count} fruta(s) del lote {args.lot}', flush=True)
            except (OSError, ValueError, KeyError, TimeoutError) as exc:
                if not args.watch:
                    raise
                print(f'E5 pendiente: {exc}', flush=True)
            if not args.watch:
                return 0
            time.sleep(.2)
    except KeyboardInterrupt:
        print('Emisor E5 detenido; reservas y mensajes pendientes conservados')
        return 0


if __name__ == '__main__':
    raise SystemExit(main())
