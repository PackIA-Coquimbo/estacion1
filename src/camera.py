"""Camera adapters used by the offline station 1 pipeline."""

import os

import cv2
from PIL import Image

from .camera_settings import CameraSettings, apply_settings


# Backends por nombre, para poder fijar el que funcione en cada equipo.
CAPTURE_APIS = {
    "dshow": "CAP_DSHOW", "msmf": "CAP_MSMF", "any": "CAP_ANY", "v4l2": "CAP_V4L2",
}


def resolve_api(name):
    """Nombre de backend a constante de OpenCV; None deja el orden automático."""
    if name is None:
        return None
    key = str(name).lower()
    if key in ("auto", ""):
        return None
    if key not in CAPTURE_APIS:
        raise ValueError(f"Backend de cámara desconocido: {name}")
    return getattr(cv2, CAPTURE_APIS[key])


class OpenCVCamera:
    def __init__(self, index, width, height, settings: CameraSettings | None = None,
                 api=None, force_mjpg=True):
        if api is not None:
            backends = [api if isinstance(api, int) else resolve_api(api)]
        else:
            backends = ([cv2.CAP_DSHOW, cv2.CAP_MSMF, cv2.CAP_ANY]
                        if os.name == "nt" else [cv2.CAP_V4L2, cv2.CAP_ANY])
        for backend in backends:
            capture = cv2.VideoCapture(index, backend)
            if capture.isOpened():
                # MJPG mantiene los FPS de varias cámaras 1280x720 en un mismo USB.
                # En MSMF, fijar el FOURCC después de abrir puede invalidar el
                # stream y dejar la cámara sin entregar fotogramas: por eso se
                # puede desactivar.
                if force_mjpg:
                    capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
                capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
                capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
                self.capture = capture
                # Obturación, foco y balance fijos para fruta en movimiento.
                self.settings_report = apply_settings(capture, settings)
                self.drain_frames = settings.drain_frames if settings else 0
                return
            capture.release()
        raise RuntimeError(f"No se pudo abrir la camara OpenCV {index}")

    def read(self):
        # Descartar fotogramas en cola cuando el driver ignora CAP_PROP_BUFFERSIZE:
        # sobre la cinta un fotograma viejo muestra la fruta en otra posición.
        for _ in range(self.drain_frames):
            if not self.capture.grab():
                break
        return self.capture.read()

    def release(self):
        self.capture.release()

    def get(self, property_id):
        return self.capture.get(property_id)


class PiCamera2:
    def __init__(self, index, width, height, settings: CameraSettings | None = None):
        if not isinstance(index, int):
            raise RuntimeError("Picamera2 requiere un indice de camara numerico")
        try:
            from picamera2 import Picamera2 as Picamera2Library
        except ImportError as exc:
            raise RuntimeError("Picamera2 no esta instalado en esta Raspberry Pi") from exc
        self.capture = Picamera2Library(index)
        try:
            # RGB888 gives BGR byte order in Picamera2, as OpenCV expects.
            config = self.capture.create_video_configuration(
                main={"size": (width, height), "format": "RGB888"})
            self.capture.configure(config)
            self.capture.start()
            self.settings_report = self._apply_controls(settings)
        except Exception:
            self.capture.close()
            raise

    def _apply_controls(self, settings):
        """Picamera2 usa controles propios, no las propiedades de OpenCV."""
        if settings is None:
            return {}
        controls = {}
        if settings.exposure is not None:
            # Picamera2 mide la exposición en microsegundos.
            controls["ExposureTime"] = int(settings.exposure)
        if settings.gain is not None:
            controls["AnalogueGain"] = float(settings.gain)
        if settings.auto_white_balance is not None:
            controls["AwbEnable"] = bool(settings.auto_white_balance)
        if settings.fps is not None:
            frame_time = int(1_000_000 / settings.fps)
            controls["FrameDurationLimits"] = (frame_time, frame_time)
        if not controls:
            return {}
        try:
            self.capture.set_controls(controls)
            accepted = True
        except Exception:
            accepted = False
        return {name: {"pedido": value, "aplicado": value if accepted else None,
                       "aceptado": accepted} for name, value in controls.items()}

    def read(self):
        frame = self.capture.capture_array("main")
        return frame is not None, frame

    def release(self):
        self.capture.stop()
        self.capture.close()


def open_camera(backend, index, width, height, settings: CameraSettings | None = None,
                api=None, force_mjpg=True):
    if backend == "picamera2":
        return PiCamera2(index, width, height, settings)
    if backend == "opencv":
        return OpenCVCamera(index, width, height, settings, api, force_mjpg)
    if backend == "auto":
        try:
            return OpenCVCamera(index, width, height, settings, api, force_mjpg)
        except RuntimeError as opencv_error:
            if os.name == "nt":
                raise
            try:
                return PiCamera2(index, width, height, settings)
            except RuntimeError as picamera_error:
                raise RuntimeError(
                    f"OpenCV: {opencv_error}; Picamera2: {picamera_error}"
                ) from picamera_error
    raise ValueError(f"Backend de camara desconocido: {backend}")


def frame_to_image(frame):
    """Convierte BGR de OpenCV a RGB para el flujo multicámara."""
    return Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
