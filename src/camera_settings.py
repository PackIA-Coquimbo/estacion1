"""Ajustes de cámara para fruta en movimiento sobre la cinta.

Con exposición automática la cámara alarga el tiempo de obturación en interiores
y la naranja en movimiento sale arrastrada: el detector la pierde y el filtro de
nitidez descarta la foto. Con autofoco activo la cámara además "busca" foco cada
vez que entra fruta. Estos ajustes fijan obturación, foco y balance de blancos,
y limitan el buffer para que el fotograma analizado sea el actual y no uno viejo.

Las unidades de exposición dependen del driver y NO son portables:

* Windows (DSHOW/MSMF): `CAP_PROP_EXPOSURE` es log2 de segundos. `-6` ≈ 1/64 s,
  `-7` ≈ 1/128 s, `-8` ≈ 1/256 s. Más negativo = más corto = menos arrastre.
* Linux (V4L2): `CAP_PROP_EXPOSURE` va en unidades de 100 µs. `80` ≈ 1/125 s,
  `40` ≈ 1/250 s.

Por eso no hay un valor por defecto: hay que medirlo con la cinta en marcha.
`apply_settings` devuelve lo pedido y lo que el driver aceptó realmente, porque
muchas cámaras USB ignoran silenciosamente parte de estas propiedades.
"""

from dataclasses import dataclass, fields
import os

# Valor de CAP_PROP_AUTO_EXPOSURE que significa "manual" según el driver.
# DSHOW/MSMF usan 0.25 manual / 0.75 automático; V4L2 usa 1 manual / 3 automático.
MANUAL_AUTO_EXPOSURE = 0.25 if os.name == "nt" else 1.0
AUTOMATIC_AUTO_EXPOSURE = 0.75 if os.name == "nt" else 3.0


@dataclass(frozen=True)
class CameraSettings:
    """Ajustes opcionales; `None` deja la propiedad como la entrega el driver."""

    fps: float | None = None
    exposure: float | None = None
    gain: float | None = None
    autofocus: bool | None = None
    focus: float | None = None
    auto_white_balance: bool | None = None
    white_balance: float | None = None
    # Un solo fotograma en cola: evita analizar una posición ya pasada.
    buffer_size: int | None = 1
    # Fotogramas a descartar antes de leer, para drivers que ignoran buffer_size.
    drain_frames: int = 0
    # Permite forzar el valor "manual" cuando el driver no sigue la convención.
    manual_auto_exposure: float | None = None

    def __post_init__(self) -> None:
        if self.fps is not None and self.fps <= 0:
            raise ValueError("Los FPS deben ser mayores que cero")
        if self.buffer_size is not None and self.buffer_size < 1:
            raise ValueError("El buffer debe ser de al menos un fotograma")
        if self.drain_frames < 0:
            raise ValueError("Los fotogramas a descartar no pueden ser negativos")

    @property
    def requests_manual_exposure(self) -> bool:
        return self.exposure is not None

    def is_empty(self) -> bool:
        """True si no pide nada distinto a los valores por defecto."""
        return all(getattr(self, field.name) == field.default for field in fields(self))


def _set(capture, property_id, value):
    try:
        return bool(capture.set(property_id, value))
    except Exception:
        return False


def _get(capture, property_id):
    try:
        return capture.get(property_id)
    except Exception:
        return None


def apply_settings(capture, settings: CameraSettings | None) -> dict:
    """Aplica los ajustes y devuelve {propiedad: {pedido, aplicado, aceptado}}.

    No lanza excepción si la cámara rechaza una propiedad: se informa para que el
    operador vea en pantalla qué quedó realmente fijado antes de calibrar.
    """
    if settings is None:
        return {}
    import cv2

    report: dict[str, dict] = {}

    def record(name, property_id, value):
        accepted = _set(capture, property_id, value)
        report[name] = {"pedido": value, "aplicado": _get(capture, property_id),
                        "aceptado": accepted}

    if settings.buffer_size is not None:
        record("buffer", cv2.CAP_PROP_BUFFERSIZE, settings.buffer_size)
    if settings.fps is not None:
        record("fps", cv2.CAP_PROP_FPS, settings.fps)
    # El modo manual debe fijarse antes de la exposición, o el driver la sobrescribe.
    if settings.requests_manual_exposure:
        manual = (settings.manual_auto_exposure
                  if settings.manual_auto_exposure is not None else MANUAL_AUTO_EXPOSURE)
        record("exposicion_manual", cv2.CAP_PROP_AUTO_EXPOSURE, manual)
        record("exposicion", cv2.CAP_PROP_EXPOSURE, settings.exposure)
    if settings.gain is not None:
        record("ganancia", cv2.CAP_PROP_GAIN, settings.gain)
    if settings.autofocus is not None:
        record("autofoco", cv2.CAP_PROP_AUTOFOCUS, 1 if settings.autofocus else 0)
    if settings.focus is not None:
        record("foco", cv2.CAP_PROP_FOCUS, settings.focus)
    if settings.auto_white_balance is not None:
        record("balance_blancos_auto", cv2.CAP_PROP_AUTO_WB,
               1 if settings.auto_white_balance else 0)
    if settings.white_balance is not None:
        record("balance_blancos", cv2.CAP_PROP_WB_TEMPERATURE, settings.white_balance)
    return report


def describe_report(report: dict) -> str:
    """Resumen de una línea, marcando lo que el driver no aceptó."""
    if not report:
        return "sin ajustes de cámara solicitados"
    parts = []
    for name, values in report.items():
        applied = values["aplicado"]
        shown = "?" if applied is None else (
            f"{applied:g}" if isinstance(applied, (int, float)) else str(applied))
        mark = "" if values["aceptado"] else " (rechazado)"
        parts.append(f"{name}={shown}{mark}")
    return ", ".join(parts)


def unsupported(report: dict) -> tuple[str, ...]:
    """Propiedades que el driver rechazó, para avisar antes de calibrar."""
    return tuple(name for name, values in report.items() if not values["aceptado"])
