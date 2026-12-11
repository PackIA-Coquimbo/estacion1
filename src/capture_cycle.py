"""Clock-driven capture of one physical orange; independent of GUI and transport."""
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
import math
from uuid import uuid4

from .burst import quality_score
from .client_e2 import safe_id

CAMERAS = ('camara_0', 'camara_1', 'camara_2')
ACTIVE = {'STABILIZING', 'CAPTURING', 'SELECTING', 'PREPARING'}


@dataclass(frozen=True)
class CycleSettings:
    stabilization: float = .4
    burst: float = 2.4
    timeout: float = 4.
    interval: float = .1
    max_candidates: int = 15
    selection_grace: float = .6
    max_frame_age: float = .5
    sharpness_ratio: float = .7

    def __post_init__(self):
        values = (self.stabilization, self.burst, self.timeout, self.interval,
                  self.selection_grace, self.max_frame_age, self.sharpness_ratio)
        if (not all(math.isfinite(v) for v in values) or self.stabilization < 0
                or min(self.burst, self.timeout, self.interval, self.max_frame_age) <= 0
                or self.selection_grace < 0 or self.stabilization + self.burst >= self.timeout
                or not 1 <= self.max_candidates <= 32 or not 0 <= self.sharpness_ratio <= 1):
            raise ValueError('Presupuesto del ciclo o límites de candidatas no válidos')


@dataclass(frozen=True)
class Ticket:
    capture_id: str
    camera: str
    index: int
    sequence: int
    captured_at: float


@dataclass(frozen=True)
class Candidate:
    ticket: Ticket
    image: object
    quality: object
    position: object
    score: float
    detection_ms: float


class CaptureCycle:
    """Only a new request changes physical identity; missed detections never do."""
    def __init__(self, lot_id, fruit_id, started_at, settings=None, capture_id=None,
                 cameras=CAMERAS):
        self.lot_id, self.fruit_id = safe_id(lot_id), safe_id(fruit_id)
        self.capture_id = safe_id(capture_id or ('captura_' + uuid4().hex))
        self.settings = settings or CycleSettings()
        self.started_at = started_at
        self.capture_start = started_at + self.settings.stabilization
        self.capture_end = self.capture_start + self.settings.burst
        self.deadline = started_at + self.settings.timeout
        self.selection_end = min(self.capture_end + self.settings.selection_grace, self.deadline)
        self.state = 'STABILIZING'
        self.pending = {}
        # Las cámaras que esta estación usa realmente. Con dos conectadas, una
        # captura de dos vistas está completa: lo contrario marcaba todo como
        # incompleto y nada se podía entregar.
        self.cameras = tuple(cameras)
        self.counts = {c: 0 for c in self.cameras}
        self.reasons = {c: Counter() for c in self.cameras}
        self.candidates = {c: [] for c in self.cameras}
        self.position_seen = {c: False for c in self.cameras}
        self.rejected_counts = {c: 0 for c in self.cameras}
        self.last_sequence = {}
        self.last_scheduled_at = {}
        self.detection_ms = 0.
        self.selected = None
        self.selected_at = None
        self.selection_ms = 0.
        self.capture_finished_at = None
        self.capture_opened_at = None
        self.capture_closed_at = None
        self.result = None

    def tick(self, now):
        if self.state not in ACTIVE:
            return self.state
        if now >= self.deadline:
            self.state = 'INCOMPLETE'
            self.capture_finished_at = now
            return self.state
        if self.state == 'STABILIZING' and now >= self.capture_start:
            self.state = 'CAPTURING'
            self.capture_opened_at = now
        if self.state == 'CAPTURING' and now >= self.capture_end:
            self.state = 'SELECTING'
            self.capture_closed_at = now
        return self.state

    def reserve(self, camera, sequence, captured_at, now):
        self.tick(now)
        if camera not in self.cameras or self.state != 'CAPTURING' or camera in self.pending:
            return None
        if self.counts[camera] >= self.settings.max_candidates:
            return None
        if not self.capture_start <= captured_at < self.capture_end or captured_at > now:
            return None
        if now - captured_at > self.settings.max_frame_age:
            self.reasons[camera]['fotograma_antiguo'] += 1
            return None
        if sequence <= self.last_sequence.get(camera, -1):
            return None
        if now - self.last_scheduled_at.get(camera, float('-inf')) < self.settings.interval:
            return None
        self.counts[camera] += 1
        ticket = Ticket(self.capture_id, camera, self.counts[camera], sequence, captured_at)
        self.pending[camera] = ticket
        self.last_sequence[camera] = sequence
        self.last_scheduled_at[camera] = now
        return ticket

    def release(self, ticket):
        if self.pending.get(ticket.camera) == ticket:
            del self.pending[ticket.camera]

    def accept(self, ticket, image, quality, position, detection_ms, now, error=None):
        if ticket.capture_id != self.capture_id or self.pending.get(ticket.camera) != ticket:
            return False
        self.release(ticket)
        self.tick(now)
        self.detection_ms += max(0., detection_ms)
        if self.state not in {'CAPTURING', 'SELECTING'} or now >= self.selection_end:
            self.rejected_counts[ticket.camera] += 1
            self.reasons[ticket.camera]['inferencia_fuera_de_plazo'] += 1
            return False
        if error:
            self.rejected_counts[ticket.camera] += 1
            self.reasons[ticket.camera]['error_inferencia'] += 1
            return False
        self.position_seen[ticket.camera] |= position.correct
        if not position.correct or position.subject_bounds is None or not quality.accepted:
            self.rejected_counts[ticket.camera] += 1
            for reason in (*quality.reasons, *([position.reason] if position.reason else [])):
                self.reasons[ticket.camera][reason] += 1
            return False
        score = quality_score(quality, position)
        if not math.isfinite(score):
            self.rejected_counts[ticket.camera] += 1
            self.reasons[ticket.camera]['metricas_invalidas'] += 1
            return False
        self.candidates[ticket.camera].append(Candidate(ticket, image.copy(), deepcopy(quality),
                    deepcopy(position), score, detection_ms))
        return True

    def can_select(self, now):
        self.tick(now)
        return (self.state == 'SELECTING' and (not self.pending or now >= self.selection_end)
                or self.state == 'INCOMPLETE' and self.selected is None)

    def select(self, now):
        if self.selected is not None:
            return self.selected
        self.tick(now)
        if self.state not in {'SELECTING', 'INCOMPLETE'}:
            raise RuntimeError('La ráfaga todavía no ha terminado')
        self.selected = {}
        self.selected_at = now
        for camera, items in self.candidates.items():
            best_focus = max((float(c.quality.metrics.get('nitidez_laplaciano', 0.)) for c in items), default=0.)
            valid = [c for c in items if float(c.quality.metrics.get('nitidez_laplaciano', 0.))
                     >= best_focus * self.settings.sharpness_ratio]
            if valid:
                self.selected[camera] = max(valid, key=lambda c: (c.score, -c.ticket.index))
            elif not self.reasons[camera]:
                self.reasons[camera]['sin_fotograma_valido'] += 1
        if self.state != 'INCOMPLETE':
            self.state = 'PREPARING'
        return self.selected

    def finish(self, result, completed_at):
        self.result = result
        self.capture_finished_at = completed_at
        self.state = ('READY' if result.get('capture_complete') and completed_at <= self.deadline
                      else 'INCOMPLETE')

    def abort(self, reason='ciclo_cancelado'):
        for camera in self.cameras:
            self.reasons[camera][reason] += 1
        self.state = 'INCOMPLETE'

    @property
    def missing_cameras(self):
        return [c for c in self.cameras if not self.candidates[c]]
