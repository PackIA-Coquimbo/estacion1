"""Opt-in file adapter for simulated conveyor events; real E6 contract is pending."""
from dataclasses import dataclass
import json
from pathlib import Path
from uuid import uuid4

from .client_e2 import safe_id
from .cycle_output import dump


@dataclass(frozen=True)
class CycleRequest:
    event_id: str
    lot_id: str
    fruit_id: str


class TriggerInbox:
    def __init__(self, directory, ledger):
        self.directory, self.ledger = Path(directory), Path(ledger)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.ledger.mkdir(parents=True, exist_ok=True)
        self.by_capture = {}
        for path in self.ledger.glob('*.json'):
            record = json.loads(path.read_text(encoding='utf-8'))
            self.by_capture[record['capture_id']] = path

    def peek(self):
        for path in sorted(self.directory.glob('*.json'), key=lambda p: (p.stat().st_mtime_ns, p.name)):
            record = json.loads(path.read_text(encoding='utf-8'))
            if record.get('event') != 'conveyor_stopped' or record.get('schema_version') != 1:
                raise ValueError(f'Evento de prueba no válido: {path.name}')
            request = CycleRequest(*(safe_id(record[k]) for k in ('event_id', 'lot_id', 'fruit_id')))
            receipt = self.ledger/(request.event_id+'.json')
            if receipt.exists():
                previous = json.loads(receipt.read_text(encoding='utf-8'))
                if previous['lot_id'] != request.lot_id or previous['fruit_id'] != request.fruit_id:
                    raise ValueError('Un event_id se repitió con otra naranja o lote')
                continue
            return request
        return None

    def started(self, request, capture_id):
        path = self.ledger/(request.event_id+'.json')
        if path.exists():
            raise ValueError('Evento ya iniciado; no se dispara otra captura')
        dump(path, {'event_id': request.event_id, 'lot_id': request.lot_id,
                    'fruit_id': request.fruit_id, 'capture_id': capture_id, 'status': 'started'})
        self.by_capture[capture_id] = path

    def completed(self, capture_id, result):
        path = self.by_capture.get(capture_id)
        if path:
            record = json.loads(path.read_text(encoding='utf-8'))
            record['status'] = 'prepared' if result.get('capture_complete') else 'incomplete'
            record['manifest'] = result.get('manifest')
            record['error'] = result.get('error')
            dump(path, record)

    def rejected(self, request, previous_capture):
        dump(self.ledger/(request.event_id+'.json'),
             {'event_id': request.event_id, 'lot_id': request.lot_id, 'fruit_id': request.fruit_id,
              'capture_id': previous_capture, 'status': 'duplicate_fruit_not_started'})


def emit(directory, lot_id, fruit_id, event_id=None):
    event_id = safe_id(event_id or ('sim_'+uuid4().hex))
    payload = {'schema_version': 1, 'simulation_only': True, 'event': 'conveyor_stopped',
               'event_id': event_id, 'lot_id': safe_id(lot_id), 'fruit_id': safe_id(fruit_id)}
    path = Path(directory)/(event_id+'.json')
    if path.exists():
        if json.loads(path.read_text(encoding='utf-8')) != payload:
            raise ValueError('No sobrescribir un evento con otra identidad')
        return path
    dump(path, payload)
    return path


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--lot', required=True)
    parser.add_argument('--fruit', required=True)
    parser.add_argument('--event-id')
    args = parser.parse_args()
    print(emit(args.directory, args.lot, args.fruit, args.event_id))


if __name__ == '__main__':
    main()
