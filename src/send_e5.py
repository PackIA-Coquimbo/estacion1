"""Publish E1 captures to E5 in fruit order, using its v3 contract."""
import argparse
import hashlib
import json
from pathlib import Path
import time
from urllib.parse import urlsplit
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener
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


class E5Rejected(RuntimeError):
    """E5 contestó, pero rechazó el envío. El texto lleva su motivo."""

    def __init__(self, status, detail):
        self.status, self.detail = status, detail
        super().__init__(f'E5 respondió {status}: {detail}')


class E5Unreachable(ConnectionError):
    """No se pudo hablar con E5: apagada, IP equivocada, sin cable o firewall."""

    def __init__(self, url, reason):
        parts = urlsplit(url)
        self.address = f'{parts.hostname}:{parts.port or 80}'
        reason = getattr(reason, 'strerror', None) or str(reason)
        super().__init__(f'no se conecta a {self.address} ({reason})')


# E5 está en la red local: se le habla directo. Python toma el proxy que tenga
# configurado Windows incluso para direcciones locales, y por ahí la conexión
# a E5 (o al E5 simulado en 127.0.0.1) puede no llegar nunca.
_DIRECT = build_opener(ProxyHandler({}))


def _open(request, timeout):
    """urlopen, pero un 4xx/5xx de E5 se reporta con el motivo que da E5.

    E5 explica sus rechazos en `detail` ("No hay un lote activo; inicia uno
    desde el panel de producción"). Sin esto, en la estación solo se vería
    "HTTP Error 409" y no habría cómo saber qué hacer.
    """
    try:
        with _DIRECT.open(request, timeout=timeout) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        detail = ''
        try:
            body = json.loads(error.read().decode('utf-8', 'replace'))
            detail = body.get('detail', body) if isinstance(body, dict) else body
        except Exception:
            pass
        if isinstance(detail, list):  # errores de validación de FastAPI
            detail = '; '.join(str(item.get('msg', item)) if isinstance(item, dict) else str(item)
                               for item in detail)
        raise E5Rejected(error.code, detail or error.reason) from None
    except URLError as error:
        # Sin respuesta: se dice a qué dirección se intentó y por qué falló,
        # en vez de "<urlopen error ...>".
        raise E5Unreachable(request.full_url, error.reason) from None


def e5_fruit_id(lot, fruit):
    """Id de la fruta tal como se registra en E5: único en toda su base.

    En E5 `id_fruta` es clave en toda la base, no por lote, y E1 es quien lo
    asigna para todas las estaciones. La estación numera N001, N002... en cada
    arranque, así que enviar solo "N001" choca con la N001 de cualquier sesión
    anterior (E5 responde 409). El lote de la estación se nombra con fecha y
    hora de arranque, así que lote + número no se repite nunca.
    """
    return f'{lot}-{fruit}'


def post_json(base_url, payload, timeout):
    data = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    request = Request(_url(base_url, '/api/v1/ingest/e1'), data=data,
                      headers={'Content-Type': 'application/json'}, method='POST')
    return _open(request, timeout)


def post_error(base_url, error, timeout=3.):
    """Un error de la estación a E5 (POST /api/v1/ingest/e1/error, guía de E5)."""
    data = json.dumps(error, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    request = Request(_url(base_url, '/api/v1/ingest/e1/error'), data=data,
                      headers={'Content-Type': 'application/json'}, method='POST')
    return _open(request, timeout)


def post_image(base_url, lot, fruit, filename, content, timeout, camera=None):
    """E2 necesita saber de qué cámara viene cada vista, no solo el nombre."""
    boundary = 'packia-' + uuid4().hex
    fields = [('id_lote', lot), ('id_fruta', fruit)]
    if camera is not None:
        fields.append(('camara', camera))
    parts = []
    for name, value in fields:
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
                      f'{value}\r\n').encode('utf-8'))
    parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="imagen"; '
                  f'filename="{filename}"\r\nContent-Type: image/jpeg\r\n\r\n').encode('utf-8'))
    parts.extend((content, f'\r\n--{boundary}--\r\n'.encode('ascii')))
    request = Request(_url(base_url, '/api/v1/ingest/e1/imagen'), data=b''.join(parts),
                      headers={'Content-Type': f'multipart/form-data; boundary={boundary}'},
                      method='POST')
    return _open(request, timeout)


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
    # El número de vistas lo fija la estación, no esta validación: con dos
    # cámaras conectadas, exigir tres aquí impide enviar nada.
    expected = metadata.get('camaras_esperadas') or []
    if not expected or len(metadata['vistas']) != len(expected):
        raise ValueError(
            f"E5 solo recibe capturas completas: se esperaban {len(expected) or '?'} "
            f"vistas y hay {len(metadata['vistas'])}")
    if not metadata['capture_complete']:
        raise ValueError('E5 solo recibe capturas completas')
    return {'id_lote': metadata['id_lote'],
            'id_fruta': e5_fruit_id(metadata['id_lote'], metadata['id_fruta']), 'estacion': 'E1',
            'timestamp': metadata['timestamp'],
            'datos': {'validez_imagen': True, 'estado_captura': 'aceptada',
                      'posicion_correcta': True}}


ACK_STATUSES = (200, 201, 202)


def _check_identity(response, expected, label):
    """Acepta un acuse simple; si trae identidad, debe ser la correcta.

    E5 confirma recepción, no clasifica. Exigir un eco completo bloquea el lote
    cuando E5 responde {"ok": true}; no comprobar nada deja pasar que el acuse
    corresponda a otra fruta. Se comprueba solo lo que venga.
    """
    if not isinstance(response, dict):
        return
    for field, value in expected.items():
        if field in response and response[field] != value:
            raise ValueError(
                f'{label}: el acuse de E5 no corresponde a la identidad enviada '
                f'({field}={response[field]!r}, se envió {value!r})')


def _verify(response, status, metadata):
    if status not in ACK_STATUSES:
        raise ValueError(f'E5 respondió {status} al registrar la fruta')
    # Sin id_lote: E5 reemplaza el lote por su "lote activo" y responde con
    # ese. Exigir el propio hacía fallar todos los envíos.
    _check_identity(response, {'estacion': 'E1',
                               'id_fruta': e5_fruit_id(metadata['id_lote'],
                                                       metadata['id_fruta'])}, 'registro')


def _selected_views(metadata, mode):
    """Vistas a subir a E5, en orden de cámara.

    `mejor` (por defecto) manda una sola imagen, que es para lo que sirve este
    endpoint: la guía de E5 dice que la imagen es **opcional** y que su flujo
    «no reemplaza el mecanismo que E1 use para compartir la imagen con E2».
    E5 no reenvía nada a E2, no guarda de qué cámara viene cada archivo, y
    conserva solo las 500 imágenes más recientes: con tres por fruta eso se
    agota tres veces más rápido.

    `todas` sube una por cámara. Su endpoint las acepta (la clave de duplicado
    es id_fruta + sha256), pero las tres vistas que E2 necesita no viajan por
    aquí, sino por el canal de E1 a E2.
    """
    views = sorted(metadata['vistas'], key=lambda item: item['camara'])
    if mode == 'mejor':
        return [max(views, key=lambda item: item['metricas_calidad'].get(
            'nitidez_laplaciano', 0))]
    if mode != 'todas':
        raise ValueError(f'Modo de vistas desconocido: {mode}')
    return views


def _reserve(record_path, message, metadata, views, mode):
    """Congela el paquete de esta fruta; un reintento no puede cambiarlo."""
    planned = {view['camara']: {'sha256': view['sha256'], 'enviada': False}
               for view in views}
    if not record_path.exists():
        record = {'message': message, 'capture_id': metadata['id_captura'],
                  'modo': mode, 'json_sent': False, 'vistas': planned}
        _save(record_path, record)
        return record

    record = json.loads(record_path.read_text(encoding='utf-8'))
    if record['message'] != message or record['capture_id'] != metadata['id_captura']:
        raise ValueError('Cambió el paquete reservado para esta fruta en E5')
    if 'vistas' not in record:
        # Comprobante del formato anterior: una sola imagen, la más nítida. Se
        # marca exactamente esa cámara; comparar solo por hash marcaría las tres
        # cuando dos vistas salen idénticas.
        previous_sha = record.get('image_sha256')
        if record.get('image_sent'):
            legacy_camera = _selected_views(metadata, 'mejor')[0]['camara']
            entry = planned.get(legacy_camera)
            if entry is not None and entry['sha256'] == previous_sha:
                entry['enviada'] = True
        record = {'message': record['message'], 'capture_id': record['capture_id'],
                  'modo': mode, 'json_sent': record.get('json_sent', False),
                  'vistas': planned}
        _save(record_path, record)
        return record
    for camera, entry in planned.items():
        known = record['vistas'].get(camera)
        if known is None:
            # Se amplió de `mejor` a `todas`: se agregan las vistas que faltaban.
            record['vistas'][camera] = entry
        elif known['sha256'] != entry['sha256']:
            raise ValueError(f'Cambió la imagen reservada de {camera} para E5')
    return record


def drain(outbox, lot, base_url, timeout=3., *, upload_image=True, views='mejor',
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
            chosen = _selected_views(metadata, views)
            record = _reserve(record_path, message, metadata, chosen, views)
            pending = [view for view in chosen
                       if not record['vistas'][view['camara']]['enviada']]
            if record['json_sent'] and (not pending or not upload_image):
                continue
            if not record['json_sent']:
                status, response = json_sender(base_url, record['message'], timeout)
                _verify(response, status, metadata)
                record['json_sent'] = True
                _save(record_path, record)
                sent += 1
            if not upload_image:
                continue
            for view in pending:
                camera = view['camara']
                photo = manifest.parent/Path(view['imagen']).name
                data = photo.read_bytes()
                if hashlib.sha256(data).hexdigest() != view['sha256']:
                    raise ValueError(f'Hash incorrecto en imagen E5: {photo}')
                # El campo `camara` es informativo: hoy E5 no lo declara en su
                # endpoint y lo descarta, igual que el nombre del archivo.
                # El id registrado en E5 (ver e5_fruit_id). Se toma del mensaje
                # congelado: la foto debe colgar de la misma fruta que se registró.
                registered = record['message']['id_fruta']
                status, response = image_sender(base_url, lot, registered, photo.name, data,
                                                timeout, camera)
                if status not in ACK_STATUSES:
                    raise ValueError(
                        f'E5 respondió {status} a la vista {camera}. 404 significa que la '
                        'fruta no quedó registrada antes; 415 que el formato no se admite; '
                        '413 que supera los 10 MiB.')
                _check_identity(response, {'id_fruta': registered}, f'vista {camera}')
                # Se marca vista por vista: un corte a mitad no reenvía lo ya subido.
                record['vistas'][camera]['enviada'] = True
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
    parser.add_argument('--vistas', choices=('todas', 'mejor'), default='mejor',
                        help="Imágenes a subir a E5, que son opcionales y solo para su "
                             "trazabilidad. 'mejor' (por defecto) sube la más nítida; "
                             "'todas' sube una por cámara. Las vistas que E2 necesita "
                             "NO van por aquí: E5 no reenvía a E2")
    args = parser.parse_args(argv)
    try:
        while True:
            try:
                count = drain(args.outbox, args.lot, args.base_url, args.timeout,
                              upload_image=not args.without_image, views=args.vistas)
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
