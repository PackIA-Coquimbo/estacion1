"""Bounded background I/O and one model owner; never block the preview on inference."""
from dataclasses import dataclass
from queue import Empty, Full, Queue
from threading import Event, Lock, Thread
import time

from .camera import frame_to_image
from .image_quality import quality_for_position


@dataclass(frozen=True)
class Frame:
    sequence: int
    captured_at: float
    pixels: object


class LatestCamera:
    def __init__(self, opener, clock=time.monotonic):
        self.opener, self.clock = opener, clock
        self.lock, self.stop = Lock(), Event()
        self.latest, self.error = None, None
        self.thread = Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def _run(self):
        sequence = 0
        while not self.stop.is_set():
            camera = None
            try:
                camera = self.opener()
                failures = 0
                while not self.stop.is_set():
                    ok, pixels = camera.read()
                    if not ok or pixels is None:
                        failures += 1
                        with self.lock:
                            self.error = 'camara_sin_fotograma'
                        if failures >= 5:
                            break
                        self.stop.wait(.02)
                        continue
                    failures = 0
                    # Own the buffer before another driver read can reuse its storage.
                    pixels = pixels.copy()
                    sequence += 1
                    with self.lock:
                        self.latest = Frame(sequence, self.clock(), pixels)
                        self.error = None
            except Exception as exc:
                with self.lock:
                    self.error = f'camara_desconectada:{type(exc).__name__}'
            finally:
                if camera is not None:
                    try:
                        camera.release()
                    except Exception as exc:
                        with self.lock:
                            self.error = f'error_cierre_camara:{type(exc).__name__}'
            self.stop.wait(.2)

    def snapshot(self):
        with self.lock:
            return self.latest, self.error

    def close(self):
        self.stop.set()
        self.thread.join(timeout=.2)


class Evaluator:
    """One inference thread avoids concurrent calls into a shared YOLO predictor."""
    def __init__(self, detector, configs, references=None, clock=time.monotonic):
        self.detector, self.configs = detector, configs
        self.references, self.clock = references or {}, clock
        self.jobs, self.results = Queue(maxsize=3), Queue(maxsize=6)
        self.stop = Event()
        self.capture_id = None
        self.thread = Thread(target=self._run, daemon=True)
        self.thread.start()

    def set_cycle(self, capture_id):
        self.capture_id = capture_id

    def submit(self, ticket, image, expires_at):
        try:
            self.jobs.put_nowait((ticket, image.copy(), expires_at))
            return True
        except Full:
            return False

    def _run(self):
        while not self.stop.is_set():
            try:
                ticket, image, expires_at = self.jobs.get(timeout=.05)
            except Empty:
                continue
            if ticket.capture_id != self.capture_id or self.clock() >= expires_at:
                continue
            start = self.clock()
            quality = position = error = None
            try:
                position = self.detector(image, self.references.get(ticket.camera), self.configs[ticket.camera])
                detected_at = self.clock()
                quality = quality_for_position(image, self.configs[ticket.camera], position)
            except Exception as exc:
                error = type(exc).__name__ + ': ' + str(exc)
                detected_at = self.clock()
            completed = self.clock()
            result = (ticket, image, quality, position, (detected_at-start)*1000, completed, error)
            try:
                self.results.put_nowait(result)
            except Full:
                # Old cycles may have completed while the UI was switching requests.
                try:
                    self.results.get_nowait()
                except Empty:
                    pass
                self.results.put_nowait(result)

    def drain(self):
        while True:
            try:
                yield self.results.get_nowait()
            except Empty:
                return

    def close(self):
        self.stop.set()
        self.thread.join(timeout=.2)
