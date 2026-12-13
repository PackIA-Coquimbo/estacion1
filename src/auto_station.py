"""Modo automático: una captura por naranja, sin apretar nada.

El ciclo manual funcionaba, pero en automático aparece el problema de fondo:
¿cómo sabe la estación que la naranja que ve es una NUEVA? Si dispara cada vez
que ve una naranja, fotografía la misma una y otra vez y E5 recibe fotos
repetidas.

La respuesta es recordar DÓNDE estaba la naranja al capturarla. La estación no
vuelve a disparar hasta que, en todas las cámaras, ya no hay naranja en ese
lugar. Eso cubre los dos casos reales:

- En las pruebas con la cinta detenida, alguien saca la naranja con la mano.
- En la presentación, la cinta avanza y se la lleva; la siguiente llega al
  mismo punto, pero antes hubo un momento en que ese lugar quedó vacío o la
  naranja estaba desplazada.

No se usa solo el movimiento de la imagen porque en la sala pasa gente por el
fondo y la exposición automática de las cámaras parpadea: ambas cosas mueven
píxeles sin que cambie la naranja. YOLO, en cambio, dice si la naranja sigue
en su sitio.
"""

from collections import deque
from dataclasses import dataclass, replace
from threading import Event, Lock, Thread
import time


BUSCANDO = 'BUSCANDO'
CAPTURANDO = 'CAPTURANDO'
ESPERANDO_SALIDA = 'ESPERANDO_SALIDA'

ESTADOS_PANEL = {
    BUSCANDO: 'AUTO: buscando naranja',
    CAPTURANDO: 'AUTO: capturando',
    ESPERANDO_SALIDA: 'AUTO: esperando que avance',
}


@dataclass(frozen=True)
class Observation:
    """Lo que vio YOLO en una cámara: centros normalizados y su confianza."""
    camera: str
    at: float
    boxes: tuple  # ((cx, cy, confianza), ...) con cx, cy entre 0 y 1


def normalized_boxes(position, width, height):
    boxes = []
    for (x1, y1, x2, y2), confidence in getattr(position, 'candidates', ()) or ():
        boxes.append(((x1 + x2) / 2 / width, (y1 + y2) / 2 / height, float(confidence)))
    return tuple(boxes)


def roi_sample(pixels, roi=None, size=(64, 48)):
    """Gris, reducido y recortado a la zona de la cinta.

    Recortar importa: la gente que camina por el fondo cae fuera de la zona y
    deja de contar como movimiento. Lo que pasa dentro de la zona (la cinta, la
    naranja, una mano) es justo lo que interesa.
    """
    import cv2
    import numpy as np

    array = np.asarray(pixels)
    if roi is not None:
        height, width = array.shape[:2]
        x1, y1, x2, y2 = roi
        array = array[int(y1 * height):max(int(y2 * height), int(y1 * height) + 1),
                      int(x1 * width):max(int(x2 * width), int(x1 * width) + 1)]
    if array.ndim == 3:
        array = cv2.cvtColor(array, cv2.COLOR_BGR2GRAY)
    return cv2.resize(array, size, interpolation=cv2.INTER_AREA).astype('float32')


def spots_from_cycle(cycle):
    """Dónde quedó la naranja al TERMINAR el ciclo, en cada cámara.

    Se usa la última foto válida, no la elegida ni la del disparo: si el ciclo
    arrancó con la naranja todavía llegando, esas fotos la muestran corrida, y
    la estación creería que ya se fue y la fotografiaría de nuevo. Al final del
    ciclo la cinta ya está detenida.
    """
    spots = {}
    for camera, items in (getattr(cycle, 'candidates', None) or {}).items():
        valid = [c for c in items
                 if getattr(getattr(c, 'position', None), 'subject_bounds', None)]
        if valid:
            last = max(valid, key=lambda c: c.ticket.index)
            spots[camera] = _center(last)
    for camera, candidate in (getattr(cycle, 'selected', None) or {}).items():
        if camera not in spots and getattr(candidate.position, 'subject_bounds', None):
            spots[camera] = _center(candidate)
    return spots


def _center(candidate):
    width, height = candidate.image.size
    x1, y1, x2, y2 = candidate.position.subject_bounds
    return ((x1 + x2) / 2 / width, (y1 + y2) / 2 / height)


class AutoController:
    """Decide cuándo capturar. Lógica pura: no toca cámaras ni YOLO.

    Recibe observaciones (qué vio YOLO y cuándo) y muestras de movimiento, y
    responde cuándo iniciar, reintentar o pasar a la naranja siguiente.
    """

    def __init__(self, cameras, fire_confidence, *, spot_radius=.12, gone_checks=2,
                 stillness=.4, presence_timeout=2., max_attempts=3, sensitivity=1.,
                 min_motion_frames=6, clock=time.monotonic):
        if not cameras:
            raise ValueError('El modo automático necesita al menos una cámara')
        if (spot_radius <= 0 or gone_checks < 1 or stillness < 0 or presence_timeout <= 0
                or max_attempts < 1 or sensitivity <= 0 or min_motion_frames < 1):
            raise ValueError('Parámetros del modo automático fuera de rango')
        self.cameras = tuple(cameras)
        self.fire_confidence = dict(fire_confidence)
        self.spot_radius, self.gone_checks = spot_radius, gone_checks
        self.stillness, self.presence_timeout = stillness, presence_timeout
        self.max_attempts, self.sensitivity = max_attempts, sensitivity
        self.min_motion_frames = min_motion_frames
        self.clock = clock
        self.state = BUSCANDO
        self.armed_at = clock()
        self.latest = {}
        self.present_since = None
        self.still_since = None
        self.previous_samples = {}
        self.spots = {}
        self.gone_streak = {}
        self.left = set()
        self.motion_frames = 0
        self.attempts = 0

    # --- entradas ---------------------------------------------------------
    def observe(self, observation):
        if observation.at < self.armed_at:
            return  # vista antes de rearmar: pertenece a la naranja anterior
        self.latest[observation.camera] = observation
        camera = observation.camera
        if self.state != ESPERANDO_SALIDA or camera not in self.spots:
            return
        where = self._where(observation)
        if where == 'aqui':
            self.gone_streak[camera] = 0
            return
        self.gone_streak[camera] = self.gone_streak.get(camera, 0) + 1
        # Ver la naranja corrida (hay naranja, pero no en su lugar) es prueba de
        # que la cinta avanzó: basta una lectura. Ver la zona vacía puede ser un
        # fallo puntual de YOLO, así que ahí se piden lecturas seguidas, salvo
        # que además se haya visto la cinta moverse.
        if (where == 'desplazada' or self.gone_streak[camera] >= self.gone_checks
                or self.motion_frames >= self.min_motion_frames):
            self.left.add(camera)

    def motion(self, samples, now=None):
        """`samples`: muestras en gris reducidas por cámara (ver roi_sample).

        `sensitivity` es el porcentaje de la zona que debe cambiar entre dos
        cuadros para contar como movimiento.
        """
        import numpy as np

        now = self.clock() if now is None else now
        largest = 0.
        for camera, sample in samples.items():
            current = np.asarray(sample, dtype=np.float32)
            # Restar la media quita el parpadeo de exposición automática: si toda
            # la imagen se aclara un poco, no es que algo se haya movido.
            current = current - float(current.mean())
            previous = self.previous_samples.get(camera)
            self.previous_samples[camera] = current
            if previous is not None and previous.shape == current.shape:
                # Porcentaje de la zona que cambió de verdad. Un promedio no sirve:
                # una naranja deslizándose cambia poca área y el promedio la deja
                # pasar como "quieta", con lo que se disparaba en plena llegada.
                changed = float((np.abs(current - previous) > 20.).mean()) * 100.
                largest = max(largest, changed)
        if largest >= self.sensitivity:
            self.still_since = None
            if self.state == ESPERANDO_SALIDA:
                self.motion_frames += 1
        elif self.still_since is None:
            self.still_since = now

    # --- decisiones -------------------------------------------------------
    def decide(self, now=None):
        """En BUSCANDO devuelve 'iniciar' cuando corresponde; si no, None."""
        now = self.clock() if now is None else now
        if self.state == ESPERANDO_SALIDA:
            if self._left_the_spot():
                self._arm(now)
            return None
        if self.state != BUSCANDO:
            return None
        if not self._orange_present():
            self.present_since = None
            return None
        if self.present_since is None:
            self.present_since = now
        still = self.still_since is not None and now - self.still_since >= self.stillness
        # Si la escena nunca queda quieta (gente atrás, luz), no se espera para
        # siempre: pasado el plazo se captura igual, la cinta ya está detenida.
        waited = now - self.present_since >= self.presence_timeout
        if not (still or waited):
            return None
        self.spots = self._current_spots()
        self.state = CAPTURANDO
        self.attempts = 0
        return 'iniciar'

    def start_failed(self, now=None):
        """El runner no aceptó iniciar: volver a buscar sin perder la naranja."""
        self.state = BUSCANDO
        self.present_since = None

    def cycle_finished(self, complete, now=None, spots=None):
        """Tras cada ciclo: 'reintentar', 'siguiente' o 'descartar'.

        `spots` es dónde quedó la naranja al terminar el ciclo (ver
        spots_from_cycle); manda sobre lo visto al disparar.
        """
        now = self.clock() if now is None else now
        if spots:
            self.spots.update(spots)
        if complete:
            self._wait_for_exit(now)
            return 'siguiente'
        self.attempts += 1
        if self.attempts < self.max_attempts:
            return 'reintentar'
        self._wait_for_exit(now)
        return 'descartar'

    @property
    def panel_text(self):
        return ESTADOS_PANEL[self.state]

    # --- internos ---------------------------------------------------------
    def _arm(self, now):
        self.state = BUSCANDO
        self.armed_at = now
        self.latest = {}
        self.present_since = None
        self.spots = {}
        self.gone_streak = {}
        self.left = set()

    def _wait_for_exit(self, now):
        self.state = ESPERANDO_SALIDA
        self.armed_at = now  # solo cuentan observaciones posteriores al ciclo
        self.latest = {}
        self.gone_streak = {}
        self.left = set()
        self.motion_frames = 0
        self.attempts = 0
        if not self.spots:
            # Sin lugar recordado (no debería pasar): exigir que no haya
            # ninguna naranja en el centro de ninguna cámara.
            self.spots = {camera: (.5, .5) for camera in self.cameras}

    def _orange_present(self):
        for camera, observation in self.latest.items():
            limit = self.fire_confidence.get(camera, .25)
            if any(confidence >= limit for _, _, confidence in observation.boxes):
                return True
        return False

    def _current_spots(self):
        spots = {}
        for camera, observation in self.latest.items():
            if observation.boxes:
                cx, cy, _ = max(observation.boxes, key=lambda box: box[2])
                spots[camera] = (cx, cy)
        return spots

    def _where(self, observation):
        """'aqui', 'desplazada' o 'vacia' respecto del lugar recordado."""
        sx, sy = self.spots[observation.camera]
        radius = self.spot_radius
        if any(abs(cx - sx) <= radius and abs(cy - sy) <= radius
               for cx, cy, _ in observation.boxes):
            return 'aqui'
        return 'desplazada' if observation.boxes else 'vacia'

    def _left_the_spot(self):
        # Todas las cámaras deben haber dejado de verla en su lugar al menos una
        # vez. Es pegajoso a propósito: si la siguiente naranja llega al mismo
        # punto, no borra que la anterior ya se fue.
        return bool(self.spots) and all(camera in self.left for camera in self.spots)


class PresenceWatcher:
    """Hilo que pregunta a YOLO si hay naranja, solo cuando no hay ciclo.

    YOLO no es seguro de usar desde dos hilos a la vez, y durante el ciclo ya lo
    está usando el evaluador. Por eso `pause()` espera a que termine la
    inferencia en curso antes de devolver el control: así el ciclo nunca
    arranca con este hilo todavía dentro del modelo.
    """

    def __init__(self, detector, configs, cameras, references=None, floor=.15,
                 clock=time.monotonic, to_image=None):
        self.detector = detector
        # Umbral bajo a propósito: para saber si la naranja SIGUE en su lugar
        # conviene verla aunque sea con poca confianza.
        self.configs = {camera: replace(configs[camera], yolo_confidence=floor)
                        for camera in cameras}
        self.cameras = tuple(cameras)
        self.references = references or {}
        self.clock = clock
        self.to_image = to_image
        self.frames = {}
        self.checked = {}
        self.results = deque(maxlen=32)
        self.results_lock = Lock()
        self.busy = Lock()
        self.paused = Event()
        self.stop = Event()
        self.errors = deque(maxlen=3)
        self.turn = 0
        self.thread = Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def offer(self, frames):
        self.frames = dict(frames)

    def pause(self):
        self.paused.set()
        with self.busy:
            pass

    def resume(self):
        self.paused.clear()

    def drain(self):
        with self.results_lock:
            items = list(self.results)
            self.results.clear()
        return items

    def check(self, camera, frame):
        """Una lectura de YOLO sobre un cuadro. Separado para poder probarlo."""
        image = self.to_image(camera, frame)
        position = self.detector(image, self.references.get(camera), self.configs[camera])
        return Observation(camera, self.clock(), normalized_boxes(position, image.width, image.height))

    def _run(self):
        while not self.stop.is_set():
            if self.paused.is_set():
                time.sleep(.03)
                continue
            camera = self.cameras[self.turn % len(self.cameras)]
            self.turn += 1
            frame = self.frames.get(camera)
            sequence = getattr(frame, 'sequence', id(frame))
            if frame is None or self.checked.get(camera) == sequence:
                time.sleep(.02)
                continue
            with self.busy:
                if self.paused.is_set():
                    continue
                try:
                    observation = self.check(camera, frame)
                except Exception as exc:
                    self.errors.append(f'{type(exc).__name__}: {exc}')
                    time.sleep(.2)
                    continue
            self.checked[camera] = sequence
            with self.results_lock:
                self.results.append(observation)

    def close(self):
        self.stop.set()
        self.paused.clear()
        if self.thread.is_alive():
            self.thread.join(timeout=2)
