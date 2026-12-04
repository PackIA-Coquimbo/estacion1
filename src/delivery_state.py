"""Prevent switching protocols or automatically delivering another capture of a fruit."""
import hashlib
import json

from .cycle_output import dump


def reserve_delivery(outbox, metadata, protocol):
    capture = metadata['id_captura']
    fruit_key = hashlib.sha256((metadata['id_lote']+'\0'+metadata['id_fruta']).encode()).hexdigest()
    path = outbox/'.e2_delivery'/f'{fruit_key}.json'
    choice = {'capture_id': capture, 'lot_id': metadata['id_lote'],
              'fruit_id': metadata['id_fruta'], 'protocol': protocol}
    if path.exists():
        if json.loads(path.read_text(encoding='utf-8')) != choice:
            raise ValueError('La naranja ya tiene otra captura/protocolo pendiente o entregado; revisar con E2')
    else:
        dump(path, choice)
