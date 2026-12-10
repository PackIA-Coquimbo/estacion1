"""Parámetros de captura de cada fruta; calibrar con la cinta y cámaras reales."""

from dataclasses import dataclass
import math


VALID_ROTATIONS = (0, 90, 180, 270)


@dataclass(frozen=True)
class CaptureConfig:
    # Zona donde debe pasar una fruta individual, en fracciones del fotograma.
    roi: tuple[float, float, float, float] = (0.25, 0.20, 0.75, 0.80)
    guide_roi: tuple[float, float, float, float] = (0.36, 0.25, 0.64, 0.75)
    min_width: int = 640
    min_height: int = 480
    min_brightness: float = 40.0
    max_brightness: float = 205.0
    min_contrast: float = 28.0
    min_sharpness: float = 65.0
    max_clipped_fraction: float = 0.25
    background_difference: int = 30
    min_occupancy: float = 0.035
    max_outside_occupancy: float = 0.08
    min_subject_width: int = 100
    min_subject_height: int = 100
    yolo_confidence: float | None = None
    rotation: int = 0
    # En cinta pasan varias frutas a la vez. Con multi_fruit se fotografía la
    # mejor candidata de la zona; sin él se rechaza el fotograma completo.
    multi_fruit: bool = False
    # Píxeles libres exigidos entre la fruta y el borde del fotograma.
    min_edge_margin_px: int = 5

    def __post_init__(self) -> None:
        values = (self.min_brightness, self.max_brightness, self.min_contrast, self.min_sharpness,
                  self.max_clipped_fraction, self.min_occupancy, self.max_outside_occupancy)
        if not all(math.isfinite(v) for v in values):
            raise ValueError('Los umbrales deben ser finitos')
        if (not 0 <= self.min_brightness < self.max_brightness <= 255
                or min(self.min_contrast, self.min_sharpness) < 0
                or not 0 <= self.max_clipped_fraction <= 1
                or min(self.min_width,self.min_height,self.min_subject_width,self.min_subject_height) < 1):
            raise ValueError('Umbrales o tamaños de captura fuera de rango')
        if self.yolo_confidence is not None and not 0 < self.yolo_confidence <= 1:
            raise ValueError('Confianza por cámara debe estar entre 0 y 1')
        if self.min_edge_margin_px < 1:
            raise ValueError('El margen al borde debe ser de al menos 1 píxel')
        if self.rotation not in VALID_ROTATIONS:
            raise ValueError("La rotación debe ser 0, 90, 180 o 270 grados")
        for name, roi in (("ROI", self.roi), ("Guía", self.guide_roi)):
            x1, y1, x2, y2 = roi
            if not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1):
                raise ValueError(f"{name} debe ser x1,y1,x2,y2 entre 0 y 1")
