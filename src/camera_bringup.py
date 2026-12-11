"""Abrir varias cámaras USB a la vez, con diagnóstico de por qué falla.

Tres webcams USB en un mismo equipo fallan por motivos que el mensaje de OpenCV
no distingue: `isOpened()` devuelve True y después no llega ningún fotograma, o
llegan negros, o el driver acepta la resolución pedida pero entrega otra, o el
ancho de banda del controlador USB no alcanza para tres flujos y la tercera
cámara se cae sin error.

Este módulo abre las cámaras **de a una, con pausa entre cada una**, verifica que
cada una entregue fotogramas no negros, reintenta, y si con la resolución pedida
no entran las tres, baja de resolución y lo informa en vez de dejar la estación
corriendo con dos.

El diagnóstico importa más que el reintento: quien está frente a la estación
necesita saber si tiene que cambiar de puerto USB, bajar resolución o encender
más luz.
"""

from dataclasses import dataclass
import time

# Pausa entre aperturas. Abrir varias cámaras a la vez hace fallar a la segunda
# o tercera en varios drivers; la pausa es el remedio más efectivo y más barato.
DEFAULT_STAGGER_SECONDS = 0.6
# Resoluciones de respaldo, de mayor a menor. Tres flujos de 1280x720 pueden no
# caber en un mismo controlador USB aunque cada cámara funcione sola.
DEFAULT_FALLBACKS = ((848, 480), (640, 480))
# Media de píxel por debajo de la cual se considera que el fotograma es negro.
BLACK_LEVEL = 6.0


def decode_fourcc(value) -> str:
    """CAP_PROP_FOURCC llega como float; se decodifica a sus cuatro letras."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return ''
    if number <= 0:
        return ''
    return ''.join(chr((number >> shift) & 0xFF) for shift in (0, 8, 16, 24)).strip()


def frame_is_black(frame, black_level=BLACK_LEVEL) -> bool:
    """Las primeras lecturas de muchas webcams son negras hasta que exponen."""
    if frame is None:
        return True
    try:
        return float(frame.mean()) < black_level
    except Exception:
        return False


@dataclass(frozen=True)
class CameraStatus:
    name: str
    index: int
    opened: bool
    width: int = 0
    height: int = 0
    fourcc: str = ''
    good_frames: int = 0
    black_frames: int = 0
    read_failures: int = 0
    first_frame_seconds: float | None = None
    attempts: int = 1
    error: str | None = None

    @property
    def usable(self) -> bool:
        return self.opened and self.good_frames > 0

    def diagnosis(self) -> str:
        """Frase accionable para quien está frente a la estación."""
        if not self.opened:
            return (f"{self.name} (dispositivo {self.index}): no abre. "
                    "Revisa que esté enchufada y que el índice sea el correcto "
                    "(lístalos con src.probe_cameras).")
        if self.good_frames == 0 and self.black_frames:
            return (f"{self.name}: abre pero entrega fotogramas negros. "
                    "Suele ser falta de luz o exposición demasiado corta; "
                    "también pasa cuando el controlador USB está saturado.")
        if self.good_frames == 0:
            return (f"{self.name}: abre pero no entrega fotogramas. "
                    "Casi siempre es ancho de banda USB: prueba otro puerto, "
                    "preferentemente de otro controlador, o baja la resolución.")
        notes = []
        if self.fourcc and self.fourcc.upper() not in {'MJPG', 'MPEG'}:
            notes.append(
                f"entrega {self.fourcc} en vez de MJPG, que consume mucho más "
                "ancho de banda USB y puede tumbar a la tercera cámara")
        if self.black_frames:
            notes.append(f"{self.black_frames} fotogramas negros al inicio")
        if self.read_failures:
            notes.append(f"{self.read_failures} lecturas fallidas")
        if self.attempts > 1:
            notes.append(f"necesitó {self.attempts} intentos")
        if not notes:
            return f"{self.name}: {self.width}×{self.height} {self.fourcc or '?'}, correcta."
        return f"{self.name}: {self.width}×{self.height}, " + '; '.join(notes) + '.'


def _verify(capture, warmup_frames, warmup_timeout, clock, sleep, black_level):
    """Lee hasta conseguir fotogramas no negros o agotar el tiempo."""
    good = black = failures = 0
    first_good = None
    started = clock()
    while clock() - started < warmup_timeout and good < warmup_frames:
        try:
            ok, frame = capture.read()
        except Exception:
            ok, frame = False, None
        if not ok:
            failures += 1
            sleep(0.05)
            continue
        if frame_is_black(frame, black_level):
            black += 1
            sleep(0.05)
            continue
        good += 1
        if first_good is None:
            first_good = clock() - started
    return good, black, failures, first_good


def _describe(capture, cv2):
    width = height = 0
    fourcc = ''
    try:
        width = round(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = round(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fourcc = decode_fourcc(capture.get(cv2.CAP_PROP_FOURCC))
    except Exception:
        pass
    return width, height, fourcc


def _close_all(captures):
    for camera in captures.values():
        for method in ('release', 'close'):
            action = getattr(camera, method, None)
            if callable(action):
                try:
                    action()
                except Exception:
                    pass
                break


def bring_up(indices, width, height, settings=None, *, opener=None, cv2_module=None,
             api=None, force_mjpg=True,
             stagger_seconds=DEFAULT_STAGGER_SECONDS, attempts=3, warmup_frames=3,
             warmup_timeout=4.0, fallbacks=DEFAULT_FALLBACKS, black_level=BLACK_LEVEL,
             clock=time.monotonic, sleep=time.sleep):
    """Abre todas las cámaras pedidas, bajando resolución si no entran todas.

    Devuelve (captures, statuses, resolución_usada). Si no logra abrirlas todas,
    devuelve el mejor intento: el llamador decide si sigue con menos cámaras.
    """
    if not indices:
        raise ValueError('Se requiere al menos una cámara')
    if len(set(indices.values())) != len(indices):
        raise ValueError('Las cámaras deben tener índices distintos')
    if attempts < 1:
        raise ValueError('attempts debe ser al menos 1')
    if opener is None:
        from .camera import open_camera as opener
    if cv2_module is None:
        import cv2 as cv2_module

    resolutions = [(width, height)]
    for candidate in fallbacks:
        if candidate not in resolutions and candidate[0] * candidate[1] < width * height:
            resolutions.append(candidate)

    best = ({}, {}, resolutions[0])
    best_usable = -1
    for target_width, target_height in resolutions:
        captures, statuses = {}, {}
        for position, (name, index) in enumerate(indices.items()):
            if position and stagger_seconds:
                # Abrir de a una: varios drivers fallan si se abren en bloque.
                sleep(stagger_seconds)
            statuses[name] = _open_one(
                name, index, target_width, target_height, settings, opener, cv2_module,
                attempts, warmup_frames, warmup_timeout, black_level, clock, sleep,
                captures, api, force_mjpg)
        usable = sum(1 for status in statuses.values() if status.usable)
        if usable > best_usable:
            _close_all(best[0])
            best, best_usable = (captures, statuses, (target_width, target_height)), usable
        else:
            _close_all(captures)
        if usable == len(indices):
            break
    return best


def _open_one(name, index, width, height, settings, opener, cv2_module, attempts,
              warmup_frames, warmup_timeout, black_level, clock, sleep, captures,
              api=None, force_mjpg=True):
    last_error = None
    for attempt in range(1, attempts + 1):
        capture = None
        try:
            capture = opener('opencv', index, width, height, settings, api, force_mjpg)
        except Exception as error:
            last_error = str(error)
            sleep(0.3)
            continue
        good, black, failures, first = _verify(
            capture, warmup_frames, warmup_timeout, clock, sleep, black_level)
        actual_width, actual_height, fourcc = _describe(capture, cv2_module)
        if good:
            captures[name] = capture
            return CameraStatus(name, index, True, actual_width, actual_height, fourcc,
                                good, black, failures, first, attempt, None)
        _close_all({name: capture})
        last_error = 'sin fotogramas utilizables'
        status = CameraStatus(name, index, True, actual_width, actual_height, fourcc,
                              0, black, failures, None, attempt, last_error)
        if attempt == attempts:
            return status
        sleep(0.3)
    return CameraStatus(name, index, False, attempts=attempts, error=last_error)


def report_lines(statuses, resolution, requested) -> list[str]:
    """Resumen legible, con la advertencia de resolución rebajada si la hubo."""
    lines = [status.diagnosis() for status in statuses.values()]
    if resolution != requested:
        lines.append(
            f"AVISO: no entraron las {len(statuses)} cámaras a {requested[0]}×{requested[1]}; "
            f"se usó {resolution[0]}×{resolution[1]}. Es ancho de banda USB: para recuperar "
            "resolución, reparte las cámaras entre controladores distintos.")
    missing = [status.name for status in statuses.values() if not status.usable]
    if missing:
        lines.append(
            f"FALTAN {len(missing)} de {len(statuses)} cámaras: {', '.join(missing)}. "
            "E2 espera una vista por cámara; con menos, el paquete va incompleto.")
    return lines
