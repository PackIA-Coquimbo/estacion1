"""Track separate fruit detections within one camera's capture zone.

Sobre una cinta la fruta avanza entre fotogramas, así que comparar la caja nueva
con la última posición conocida no alcanza: si la naranja se mueve más que el
margen de emparejamiento, cada fotograma crea una fruta nueva y la estación cree
que pasaron diez naranjas donde pasó una.

Por eso cada fruta guarda su velocidad estimada y se empareja contra la posición
**predicha**, no contra la última vista. Eso también cubre el caso de una
detección perdida un instante: la fruta reaparece donde la predicción la espera,
aunque haya avanzado el doble.
"""

from dataclasses import dataclass, field

# Margen de emparejamiento como fracción del tamaño de la fruta. 0.55 corresponde
# al montaje con fruta quieta; en cinta conviene más holgura (ver cinta.py).
DEFAULT_MATCH_FACTOR = 0.55
# Peso de la medición nueva al actualizar la velocidad. Suaviza el ruido de las
# cajas sin retrasar demasiado la estimación.
VELOCITY_SMOOTHING = 0.6


def _center(box):
    x1, y1, x2, y2 = box
    return ((x1 + x2) / 2, (y1 + y2) / 2)


def _shift(box, dx, dy):
    x1, y1, x2, y2 = box
    return (x1 + dx, y1 + dy, x2 + dx, y2 + dy)


def _match_score(old, new, match_factor=DEFAULT_MATCH_FACTOR):
    ox, oy = _center(old)
    nx, ny = _center(new)
    distance = ((ox - nx) ** 2 + (oy - ny) ** 2) ** 0.5
    old_size = max(old[2] - old[0], old[3] - old[1])
    new_size = max(new[2] - new[0], new[3] - new[1])
    if min(old_size, new_size) == 0 or max(old_size, new_size) / min(old_size, new_size) > 2:
        return None
    max_distance = max(35, match_factor * max(old_size, new_size))
    if distance > max_distance:
        return None
    return 1 - distance / max_distance


@dataclass
class FruitTrack:
    track_id: int
    box: tuple
    first_seen: float
    last_seen: float
    photographed: bool = False
    best_frame: object = None
    best_box: tuple = None
    best_score: float = -1.0
    # Píxeles por segundo, estimados del propio recorrido de la fruta.
    velocity: tuple = field(default=(0.0, 0.0))

    def predicted_box(self, now: float) -> tuple:
        """Dónde debería estar la fruta ahora, según su velocidad."""
        elapsed = max(0.0, now - self.last_seen)
        if not elapsed or self.velocity == (0.0, 0.0):
            return self.box
        return _shift(self.box, self.velocity[0] * elapsed, self.velocity[1] * elapsed)


class FruitTracker:
    def __init__(self, missing_seconds=1.5, match_factor=DEFAULT_MATCH_FACTOR,
                 smoothing=VELOCITY_SMOOTHING):
        if missing_seconds <= 0:
            raise ValueError("missing_seconds debe ser mayor que cero")
        if match_factor <= 0:
            raise ValueError("match_factor debe ser mayor que cero")
        if not 0 < smoothing <= 1:
            raise ValueError("smoothing debe estar entre 0 y 1")
        self.missing_seconds = missing_seconds
        self.match_factor = match_factor
        self.smoothing = smoothing
        self.tracks = {}
        self.next_id = 1

    def update(self, boxes, now):
        """Return (track, box) pairs for currently detected fruits."""
        self.tracks = {
            track_id: track for track_id, track in self.tracks.items()
            if now - track.last_seen < self.missing_seconds
        }
        options = []
        for track_id, track in self.tracks.items():
            # Emparejar contra la posición predicha: en cinta la fruta ya se movió.
            reference = track.predicted_box(now)
            for box_index, box in enumerate(boxes):
                score = _match_score(reference, box, self.match_factor)
                if score is not None:
                    options.append((score, track_id, box_index))
        matched_tracks = set()
        matched_boxes = set()
        assignments = []
        for _, track_id, box_index in sorted(options, reverse=True):
            if track_id in matched_tracks or box_index in matched_boxes:
                continue
            matched_tracks.add(track_id)
            matched_boxes.add(box_index)
            assignments.append((self.tracks[track_id], boxes[box_index]))
        for box_index, box in enumerate(boxes):
            if box_index not in matched_boxes:
                track = FruitTrack(self.next_id, box, now, now)
                self.tracks[self.next_id] = track
                self.next_id += 1
                assignments.append((track, box))
        for track, box in assignments:
            self._advance(track, box, now)
        return assignments

    def _advance(self, track, box, now):
        elapsed = now - track.last_seen
        if elapsed > 0:
            old_x, old_y = _center(track.box)
            new_x, new_y = _center(box)
            measured = ((new_x - old_x) / elapsed, (new_y - old_y) / elapsed)
            if track.velocity == (0.0, 0.0):
                track.velocity = measured
            else:
                weight = self.smoothing
                track.velocity = (
                    weight * measured[0] + (1 - weight) * track.velocity[0],
                    weight * measured[1] + (1 - weight) * track.velocity[1])
        track.box = box
        track.last_seen = now
