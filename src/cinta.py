"""Seguimiento de cada naranja a lo largo de la cinta.

`PassageSelector` cierra un evento cuando la cámara principal deja de ver fruta.
Sobre una cinta con flujo continuo eso no sirve: siempre hay alguna naranja en la
zona, así que el evento no se cierra nunca o mete varias frutas en uno solo. El
resultado es el que ya se conocía como límite: una fruta fotografiada dos veces y
otra ninguna.

`BeltSelector` sigue cada fruta por separado con `FruitTracker` y cierra el evento
**por fruta**, cuando esa naranja sale de la zona. Cada evento lleva el `track_id`
de la fruta, de modo que el identificador de fruta se deriva del seguimiento y no
de un contador que el operador tenga que recordar.

Límite que NO resuelve: la asociación entre cámaras. El seguimiento ocurre en la
cámara principal; las otras dos ven la misma fruta pero no se sabe qué caja
corresponde a qué naranja. Cuando hay más de una fruta viva a la vez, la vista de
las cámaras secundarias se marca como ambigua en `vistas_ambiguas` y queda
registrada como tal, en vez de darla por buena.
"""

from dataclasses import dataclass, field

from PIL import Image

from .detector import PositionResult
from .image_quality import QualityResult
from .tracker import FruitTracker


def frame_score(quality: QualityResult, position: PositionResult) -> float:
    """Misma puntuación que el paso anterior: posición, calidad y nitidez."""
    metrics = quality.metrics
    return (1_000_000 * position.correct + 100_000 * quality.accepted
            + float(metrics["nitidez_laplaciano"])
            + 5 * float(metrics["contraste"])
            - abs(float(metrics["brillo"]) - 130))


@dataclass
class BeltEvent:
    """Una naranja física que terminó de pasar por la zona."""

    track_id: int
    frames: dict[str, Image.Image]
    scores: dict[str, float]
    frames_seen: int
    ambiguous_views: tuple[str, ...]
    first_seen: float
    last_seen: float

    @property
    def passage_seconds(self) -> float:
        return max(0.0, self.last_seen - self.first_seen)

    def as_metrics(self) -> dict:
        return {
            "id_seguimiento": self.track_id,
            "fotogramas_en_zona": self.frames_seen,
            "segundos_en_zona": round(self.passage_seconds, 3),
            "camaras": sorted(self.frames),
            "vistas_ambiguas": list(self.ambiguous_views),
        }


@dataclass
class _Candidate:
    """Estado acumulado de una fruta mientras cruza la zona."""

    frames_seen: int = 0
    first_seen: float = 0.0
    last_seen: float = 0.0
    best: dict[str, tuple[float, Image.Image]] = field(default_factory=dict)
    ambiguous: set = field(default_factory=set)


# Margen de emparejamiento en cinta, como fracción del tamaño de la fruta. Más
# holgado que el de fruta quieta porque la naranja avanza entre fotogramas. Si la
# fruta se mueve más que `BELT_MATCH_FACTOR` veces su propio tamaño por fotograma,
# el problema no es este valor: faltan FPS, y con tan pocos fotogramas por paso
# tampoco hay de dónde elegir la mejor vista.
BELT_MATCH_FACTOR = 1.2


class BeltSelector:
    """Cierra un evento por fruta, no por fotograma vacío.

    `min_frames` descarta detecciones de un solo fotograma, que en una cinta son
    casi siempre ruido: una fruta real aparece en varios fotogramas seguidos.
    """

    def __init__(self, cameras: tuple[str, ...], missing_seconds: float = 0.4,
                 min_frames: int = 2, match_factor: float = BELT_MATCH_FACTOR):
        if not cameras:
            raise ValueError("Se requiere al menos una cámara")
        if missing_seconds <= 0:
            raise ValueError("missing_seconds debe ser mayor que cero")
        if min_frames < 1:
            raise ValueError("min_frames debe ser al menos 1")
        self.cameras = cameras
        self.primary = cameras[0]
        self.min_frames = min_frames
        self.tracker = FruitTracker(missing_seconds=missing_seconds,
                                    match_factor=match_factor)
        self.pending: dict[int, _Candidate] = {}
        self.discarded_short = 0

    def observe(self, frames: dict[str, Image.Image],
                results: dict[str, tuple[QualityResult, PositionResult]],
                now: float) -> list[BeltEvent]:
        """Procesa un fotograma de cada cámara y devuelve las frutas que salieron."""
        primary_quality, primary_position = results[self.primary]
        boxes = list(primary_position.candidate_boxes)
        if not boxes and primary_position.subject_bounds:
            # Detector sin lista de candidatas (modo fondo calibrado).
            boxes = [primary_position.subject_bounds]
        assignments = self.tracker.update(boxes, now)
        # Vivas = las que el seguidor todavía mantiene, no solo las vistas en este
        # fotograma: una detección perdida un instante no debe partir una naranja
        # en dos eventos. El seguidor las descarta tras `missing_seconds`.
        alive = set(self.tracker.tracks)
        # Con más de una fruta en el fotograma no se puede saber qué caja de las
        # cámaras secundarias corresponde a cuál naranja.
        ambiguous = len(assignments) > 1

        for track, box in assignments:
            candidate = self.pending.setdefault(track.track_id, _Candidate(first_seen=now))
            candidate.frames_seen += 1
            candidate.last_seen = now
            for camera in self.cameras:
                quality, position = results[camera]
                if camera == self.primary:
                    # La caja seguida es la de esta fruta: puntuar su propia vista.
                    score = frame_score(quality, position)
                else:
                    if not position.correct:
                        continue
                    score = frame_score(quality, position)
                    if ambiguous:
                        candidate.ambiguous.add(camera)
                if camera not in candidate.best or score > candidate.best[camera][0]:
                    candidate.best[camera] = (score, frames[camera].copy())

        return self._close(alive)

    def _close(self, alive: set) -> list[BeltEvent]:
        events = []
        for track_id in sorted(set(self.pending) - alive):
            candidate = self.pending.pop(track_id)
            if candidate.frames_seen < self.min_frames or not candidate.best:
                self.discarded_short += 1
                continue
            events.append(BeltEvent(
                track_id=track_id,
                frames={camera: value[1] for camera, value in candidate.best.items()},
                scores={camera: round(value[0], 2) for camera, value in candidate.best.items()},
                frames_seen=candidate.frames_seen,
                ambiguous_views=tuple(sorted(candidate.ambiguous)),
                first_seen=candidate.first_seen,
                last_seen=candidate.last_seen))
        return events

    def flush(self) -> list[BeltEvent]:
        """Cierra las frutas que quedaron en zona al terminar la corrida."""
        return self._close(set())

    @property
    def active_fruits(self) -> int:
        return len(self.pending)
