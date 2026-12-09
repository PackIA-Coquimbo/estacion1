"""Desenfoque de movimiento sintético para entrenar con fruta en cinta.

Las muestras se toman con la naranja quieta, pero en producción la fruta pasa
en movimiento y el fotograma sale arrastrado. Un detector entrenado solo con
fotos nítidas baja mucho su recall con fruta en movimiento, aun con la misma
variedad de naranja.

Este módulo genera copias arrastradas de las imágenes de entrenamiento. Las
anotaciones no cambian: el desenfoque no mueve el objeto, solo lo difumina.

Se aplica **únicamente al conjunto de entrenamiento**. Si se aplicara también a
validación o prueba, la evaluación mediría imágenes alteradas por nosotros y no
el comportamiento real sobre la cinta.
"""

from pathlib import Path
import shutil

import numpy as np

# Largos en píxeles del arrastre. Dependen de velocidad de cinta y exposición:
# medir con la cinta en marcha y ajustar.
DEFAULT_LENGTHS = (9, 15)
# Ángulos en grados. 0 = horizontal, el caso de una cinta vista de frente;
# los otros cubren cámaras montadas de lado o en diagonal.
DEFAULT_ANGLES = (0.0, 90.0)


def motion_kernel(length: int, angle_degrees: float) -> np.ndarray:
    """Núcleo de convolución en línea recta, normalizado a suma 1."""
    if length < 2:
        raise ValueError("El largo del arrastre debe ser de al menos 2 píxeles")
    kernel = np.zeros((length, length), dtype=np.float32)
    center = (length - 1) / 2
    radians = np.deg2rad(angle_degrees)
    dx, dy = np.cos(radians), np.sin(radians)
    for step in np.linspace(-center, center, num=length * 2):
        row = int(round(center + step * dy))
        column = int(round(center + step * dx))
        if 0 <= row < length and 0 <= column < length:
            kernel[row, column] = 1.0
    total = kernel.sum()
    if total == 0:
        raise ValueError("Núcleo de desenfoque vacío")
    return kernel / total


def blur_file(source: Path, destination: Path, length: int, angle_degrees: float) -> Path:
    import cv2

    frame = cv2.imread(str(source))
    if frame is None:
        raise ValueError(f"No se pudo leer la imagen {source}")
    blurred = cv2.filter2D(frame, -1, motion_kernel(length, angle_degrees))
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(destination), blurred):
        raise ValueError(f"No se pudo escribir {destination}")
    return destination


def variant_name(stem: str, length: int, angle_degrees: float, suffix: str) -> str:
    return f"{stem}__mb{length}a{int(round(angle_degrees))}{suffix}"


def augment_training_split(images_dir, labels_dir,
                           lengths=DEFAULT_LENGTHS, angles=DEFAULT_ANGLES) -> list[Path]:
    """Agrega copias arrastradas al conjunto de entrenamiento ya exportado.

    Devuelve las imágenes creadas. Las etiquetas se copian sin modificar y las
    variantes se omiten si ya existen, para poder repetir la llamada.
    """
    images_dir, labels_dir = Path(images_dir), Path(labels_dir)
    if not images_dir.is_dir():
        raise ValueError(f"Falta la carpeta de imágenes {images_dir}")
    if not lengths or not angles:
        raise ValueError("Se requiere al menos un largo y un ángulo de arrastre")
    originals = sorted(path for path in images_dir.iterdir()
                       if path.is_file() and '__mb' not in path.stem)
    if not originals:
        raise ValueError(f"No hay imágenes originales en {images_dir}")
    created = []
    for source in originals:
        label = labels_dir / (source.stem + '.txt')
        if not label.is_file():
            raise ValueError(f"Falta la anotación {label} de {source.name}")
        for length in lengths:
            for angle in angles:
                name = variant_name(source.stem, length, angle, source.suffix)
                target = images_dir / name
                if target.exists():
                    continue
                blur_file(source, target, length, angle)
                shutil.copy2(label, labels_dir / (Path(name).stem + '.txt'))
                created.append(target)
    return created
