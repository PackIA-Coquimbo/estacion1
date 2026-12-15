"""PackIA estación 1: una fruta, una vista por cámara, un manifiesto de entrega."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import time
from uuid import uuid4

from PIL import Image, ImageOps

from .burst import AutoBurst, BurstCollector
from .camera import frame_to_image, open_camera
from .camera_settings import CameraSettings, describe_report, unsupported
from .client_e2 import publish, safe_id
from .config import CaptureConfig, VALID_ROTATIONS
from .detector import evaluate_position
from .image_quality import quality_for_position, roi_bounds
from .output_image import prepare_output
from .training_samples import save_samples


def rotate_image(image: Image.Image, degrees: int) -> Image.Image:
    """Rota una imagen PIL en sentido horario (0, 90, 180 o 270 grados)."""
    if degrees not in VALID_ROTATIONS:
        raise ValueError("La rotación debe ser 0, 90, 180 o 270 grados")
    if degrees == 90:
        return image.transpose(Image.Transpose.ROTATE_270)
    if degrees == 180:
        return image.transpose(Image.Transpose.ROTATE_180)
    if degrees == 270:
        return image.transpose(Image.Transpose.ROTATE_90)
    return image


def rotate_frame(frame, degrees: int):
    """Rota un fotograma OpenCV BGR en sentido horario (0, 90, 180 o 270 grados)."""
    if degrees not in VALID_ROTATIONS:
        raise ValueError("La rotación debe ser 0, 90, 180 o 270 grados")
    if degrees == 0:
        return frame
    import cv2
    codes = {
        90: cv2.ROTATE_90_CLOCKWISE,
        180: cv2.ROTATE_180,
        270: cv2.ROTATE_90_COUNTERCLOCKWISE,
    }
    return cv2.rotate(frame, codes[degrees])


def _fit_preview(frame, preview_w: int, preview_h: int):
    """Ajusta el fotograma dentro del panel de vista previa sin deformar la fruta."""
    import cv2
    import numpy as np

    height, width = frame.shape[:2]
    scale = min(preview_w / width, preview_h / height)
    resized_w = max(1, round(width * scale))
    resized_h = max(1, round(height * scale))
    resized = cv2.resize(frame, (resized_w, resized_h))
    if resized_w == preview_w and resized_h == preview_h:
        return resized, (0, 0, preview_w, preview_h)
    canvas = np.full((preview_h, preview_w, 3), 24, dtype=frame.dtype)
    offset_x = (preview_w - resized_w) // 2
    offset_y = (preview_h - resized_h) // 2
    canvas[offset_y:offset_y + resized_h, offset_x:offset_x + resized_w] = resized
    return canvas, (offset_x, offset_y, resized_w, resized_h)


def _best_auto_rotation(raw_image: Image.Image, reference: Image.Image | None,
                        config: CaptureConfig, position_detector,
                        current_rotation: int = 0):
    """Elige entre 0/90/270/180 grados la orientación que mejor detecta la naranja."""
    order = (current_rotation, *(deg for deg in (0, 90, 270, 180) if deg != current_rotation))
    candidates = []
    for deg in order:
        rotated = rotate_image(raw_image, deg)
        position = (position_detector or evaluate_position)(rotated, reference, config)
        quality = quality_for_position(rotated, config, position)
        if deg == current_rotation and position.correct and quality.accepted:
            return deg, rotated, quality, position
        confidence = float(position.metrics.get(
            "confianza_yolo", position.metrics.get("mejor_confianza_yolo", 0.0)
        ))
        sharpness = float(quality.metrics.get("nitidez_laplaciano", 0.0))
        candidates.append((deg, rotated, quality, position, confidence, sharpness))
    best = max(
        candidates,
        key=lambda item: (
            1 if (item[3].correct and item[2].accepted) else 0,
            1 if item[3].correct else 0,
            round(item[4], 4),
            item[5],
        ),
    )
    current_entry = next(item for item in candidates if item[0] == current_rotation)
    if best[0] != current_rotation and not best[3].correct and best[4] <= current_entry[4]:
        return current_entry[0], current_entry[1], current_entry[2], current_entry[3]
    if best[0] != current_rotation and not best[3].correct and best[4] < 0.25:
        return current_entry[0], current_entry[1], current_entry[2], current_entry[3]
    return best[0], best[1], best[2], best[3]


def process_capture(images: dict[str, Image.Image], lot_id: str, fruit_id: str,
                    configs: dict[str, CaptureConfig], output_dir: Path, evidence_dir: Path,
                    references: dict[str, Image.Image] | None = None,
                    manual_confirmed: bool = False,
                    output_framing: str = "crop",
                    burst_id: str | None = None, burst_index: int | None = None,
                    burst_total: int | None = None,
                    position_detector=None, expected_cameras=None) -> tuple[dict, dict[str, Path], Path]:
    """Valida cada vista. Si alguna falla, ninguna se ofrece a estación 2."""
    safe_id(lot_id)
    safe_id(fruit_id)
    if not 1 <= len(images) <= 3 or images.keys() != configs.keys():
        raise ValueError("Se necesitan entre una y tres imágenes con configuración correspondiente")
    references = references or {}
    normalized = {camera: ImageOps.exif_transpose(image).convert("RGB")
                  for camera, image in images.items()}
    views = []
    all_reasons = []
    accepted = True
    needs_review = False
    subject_bounds = {}
    for camera, image in normalized.items():
        safe_id(camera)
        config = configs[camera]
        position = (position_detector or evaluate_position)(image, references.get(camera), config, manual_confirmed)
        subject_bounds[camera] = position.subject_bounds
        quality = quality_for_position(image, config, position)
        reasons = list(quality.reasons)
        if position.reason:
            reasons.append(position.reason)
        if position.reason in {"confirmar_posicion_o_calibrar_fondo", "referencia_resolucion_distinta"}:
            needs_review = True
        accepted &= quality.accepted and position.correct
        all_reasons.extend(f"{camera}:{reason}" for reason in reasons)
        views.append({
            "camara": camera,
            "imagen_valida": quality.accepted,
            "posicion_correcta": position.correct,
            "metodo_posicion": position.method,
            "metricas_calidad": quality.metrics,
            "metricas_posicion": position.metrics,
            "motivos": reasons,
        })

    incomplete = bool(expected_cameras and set(images) != set(expected_cameras))
    accepted &= not incomplete
    now = datetime.now(timezone.utc)
    metadata = {
        "version_interfaz": 2,
        "estacion_origen": 1,
        "estacion_destino": 2 if accepted else None,
        "id_lote": lot_id,
        "id_fruta": fruit_id,
        "id_captura": f"captura_{now.strftime('%Y%m%dT%H%M%S%fZ')}_{uuid4().hex[:8]}",
        "timestamp": now.isoformat().replace("+00:00", "Z"),
        "estado_captura": "aceptada" if accepted else ("incompleta" if incomplete else ("revision_manual" if needs_review else "repetir_captura")),
        "vistas": views,
        "camaras_esperadas": list(expected_cameras or images.keys()),
        "vistas_incompletas": incomplete,
        "motivos": all_reasons,
    }
    if burst_id is not None:
        metadata.update(id_rafaga=safe_id(burst_id), indice_rafaga=burst_index,
                        total_rafaga=burst_total)
    saved_images = {}
    for view in views:
        camera = view["camara"]
        source = normalized[camera]
        if accepted:
            saved, framing, box = prepare_output(
                source, subject_bounds[camera], configs[camera].roi, output_framing
            )
        else:
            saved, framing, box = source, "original_evidencia", None
        saved_images[camera] = saved
        view["resolucion_origen_px"] = list(source.size)
        view["resolucion_guardada_px"] = list(saved.size)
        view["encuadre_salida"] = framing
        view["recorte_origen_xyxy"] = list(box) if box else None
    target = output_dir if accepted else evidence_dir / "rechazadas"
    photos, manifest = publish(saved_images, metadata, target)
    return metadata, photos, manifest


def _save_burst_rejects(rejected_items: list[dict], lot_id: str, fruit_id: str,
                        burst_id: str, configs: dict[str, CaptureConfig],
                        evidence_dir: Path) -> int:
    """Persist discarded burst candidates to evidence_dir/rechazadas for auditing."""
    saved_count = 0
    for item in rejected_items:
        camera = safe_id(item["camera"])
        source = item["image"].convert("RGB")
        quality = item["quality"]
        position = item["position"]
        reason = item["reason"]
        now = datetime.now(timezone.utc)
        metadata = {
            "version_interfaz": 2,
            "estacion_origen": 1,
            "estacion_destino": None,
            "id_lote": safe_id(lot_id),
            "id_fruta": safe_id(fruit_id),
            "id_rafaga": burst_id,
            "id_captura": f"descarte_{now.strftime('%Y%m%dT%H%M%S%fZ')}_{uuid4().hex[:8]}",
            "timestamp": now.isoformat().replace("+00:00", "Z"),
            "estado_captura": "descartada_rafaga",
            "puntaje_calidad": round(float(item["score"]), 2),
            "vistas": [{
                "camara": camera,
                "imagen_valida": quality.accepted,
                "posicion_correcta": position.correct,
                "metodo_posicion": position.method,
                "metricas_calidad": quality.metrics,
                "metricas_posicion": position.metrics,
                "motivos": [reason],
                "resolucion_origen_px": list(source.size),
                "resolucion_guardada_px": list(source.size),
                "encuadre_salida": "original_evidencia",
                "recorte_origen_xyxy": None,
            }],
            "camaras_esperadas": list(configs.keys()),
            "vistas_incompletas": len(configs) > 1,
            "motivos": [f"{camera}:{reason}"],
        }
        publish({camera: source}, metadata, evidence_dir / "rechazadas")
        saved_count += 1
    return saved_count


def process_burst(pairs: list[dict[str, Image.Image]], lot_id: str, fruit_id: str,
                  configs: dict[str, CaptureConfig], output_dir: Path, evidence_dir: Path,
                  references: dict[str, Image.Image], output_framing: str = "crop",
                  position_detector=None, rejected_items: list[dict] | None = None,
                  min_events: int | None = None) -> int:
    """Publish selected synchronized views under one fruit and one burst ID."""
    if not pairs:
        print("Ráfaga sin vistas válidas; gira o centra la fruta dentro de las guías")
        return 0
    required_events = (1 if rejected_items is not None else (2 if position_detector else 1)) if min_events is None else min_events
    if len(pairs) < required_events:
        print("Ráfaga insuficiente: se requieren más vistas válidas; repetir fruta")
        return 0
    burst_id = f"rafaga_{uuid4().hex[:12]}"
    accepted = 0
    accepted_photos = 0
    for index, images in enumerate(pairs, 1):
        metadata, photos, manifest = process_capture(
            images, lot_id, fruit_id, {camera: configs[camera] for camera in images}, output_dir, evidence_dir,
            references, output_framing=output_framing,
            burst_id=burst_id, burst_index=index, burst_total=len(pairs),
            position_detector=position_detector, expected_cameras=tuple(configs)
        )
        _report(metadata, photos, manifest)
        if metadata["estado_captura"] == "aceptada":
            accepted += 1
            accepted_photos += len(photos)
    rejected_count = _save_burst_rejects(rejected_items or [], lot_id, fruit_id, burst_id, configs, evidence_dir)
    print(f"Ráfaga {burst_id}: {accepted}/{len(pairs)} eventos ({accepted_photos} fotos aceptadas) para {fruit_id}; {rejected_count} fotos descartadas en rechazadas")
    return accepted


MODELS_DIR = Path(__file__).resolve().parents[1] / "models"
ARTIFICIAL_ORANGE_MODEL = MODELS_DIR / "naranjas_artificiales.pt"
BASE_YOLO_MODEL = MODELS_DIR / "yolov8n.pt"


def default_yolo_model() -> Path:
    """Usa el modelo propio de naranjas artificiales si existe; si no, el genérico base."""
    return ARTIFICIAL_ORANGE_MODEL if ARTIFICIAL_ORANGE_MODEL.is_file() else BASE_YOLO_MODEL


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="PackIA estación 1: captura por fruta en cinta")
    parser.add_argument("--detector", choices=("yolo", "background"), default="yolo")
    parser.add_argument("--yolo-model", type=Path, default=default_yolo_model())
    parser.add_argument("--yolo-confidence", type=float, default=0.55)
    parser.add_argument("--yolo-confidence-2", type=float, default=None,
                        help="Umbral independiente de cámara 1; no bajarlo sin validar")
    parser.add_argument("--yolo-confidence-3", type=float, default=None,
                        help="Umbral independiente de cámara 2; no bajarlo sin validar")
    parser.add_argument("--auto-ciclo", dest="auto_ciclo", action="store_true",
                        help="Modo automático: captura cada naranja una sola vez, la envía, "
                             "y espera a que salga de su lugar antes de buscar la siguiente")
    parser.add_argument("--auto-intentos", dest="auto_intentos", type=int, default=3,
                        help="Intentos con la misma naranja si la captura sale incompleta "
                             "(por defecto 3)")
    parser.add_argument("--auto-sensibilidad", dest="auto_sensibilidad", type=float,
                        default=1.,
                        help="Porcentaje de la zona de la cinta que debe cambiar entre cuadros "
                             "para contar como movimiento (por defecto 1)")
    parser.add_argument("--auto-quietud", dest="auto_quietud", type=float, default=.4,
                        help="Segundos quieta la escena antes de capturar (por defecto 0,4)")
    parser.add_argument("--auto-movimiento", dest="auto_movimiento", type=int, default=6,
                        help="Cuadros en movimiento que indican que la cinta avanzó "
                             "(por defecto 6)")
    parser.add_argument("--enviar-e5", dest="enviar_e5", default=None,
                        help="Base HTTP de E5 (ej. http://192.168.0.10:8000). Con esto el "
                             "ciclo entrega cada captura completa a E5 en segundo plano")
    parser.add_argument("--e5-timeout", dest="e5_timeout", type=float, default=3.,
                        help="Segundos de espera por petición a E5 (por defecto 3)")
    parser.add_argument("--e5-vistas", dest="e5_vistas", choices=("mejor", "todas"),
                        default="mejor",
                        help="Cuántas fotos subir a E5: 'mejor' una por naranja (trazabilidad, "
                             "lo que E5 pide) o 'todas' una por cámara")
    parser.add_argument("--multi-fruta", action="store_true",
                        help="Cinta con varias naranjas en la zona: fotografía la mejor "
                             "candidata en vez de rechazar el fotograma")
    parser.add_argument("--aumento-inferencia", action="store_true",
                        help="Reintento final con aumento en inferencia (TTA): más recall "
                             "con naranjas distintas a las de entrenamiento, más lento")
    parser.add_argument("--clases-fruta", action="store_true",
                        help="Aceptar también clases COCO de fruta parecida (apple, lemon). "
                             "Sube el recall con frutos atípicos y acepta manzanas: validar antes")
    parser.add_argument("--nms-iou", type=float, default=None,
                        help="IoU de NMS (ej. 0.45). Más bajo separa frutas que se tocan")
    parser.add_argument("--min-edge-margin", type=int, default=5,
                        help="Píxeles libres exigidos entre la fruta y el borde del fotograma")
    parser.add_argument("--min-sharpness-2", type=float, default=None)
    parser.add_argument("--min-sharpness-3", type=float, default=None)
    parser.add_argument("--min-contrast-2", type=float, default=None)
    parser.add_argument("--min-contrast-3", type=float, default=None)
    parser.add_argument("--training-dir", type=Path, default=Path('dataset_naranjas/raw'))
    parser.add_argument("--collect-training", action='store_true',
                        help='Solo ejemplos: T guarda y N cambia el ID de fruta, sin capturas automáticas')
    parser.add_argument("--min-sharpness", type=float, default=65.0)
    parser.add_argument("--min-brightness", type=float, default=40.0,
                        help="Brillo mínimo dentro de la fruta (40 permite naranjas oscuras/manchadas)")
    parser.add_argument("--min-contrast", type=float, default=None,
                        help="Contraste mínimo dentro de la fruta (10 en YOLO, 28 en background)")
    parser.add_argument("--lot", required=True, help="Identificador de lote")
    parser.add_argument("--fruit", default=None, help="ID inicial de fruta; en ciclo se conserva hasta N")
    parser.add_argument("--camera", type=camera_source, default=0,
                        help="Índice o dispositivo de la primera cámara")
    parser.add_argument("--camera-2", type=camera_source,
                        help="Índice o dispositivo de la segunda cámara, opcional")
    parser.add_argument("--camera-3", type=camera_source,
                        help="Índice o dispositivo de la tercera cámara, opcional")
    parser.add_argument("--rotate", type=int, choices=VALID_ROTATIONS, default=0,
                        help="Rotación horaria en grados para cámara 1 (0, 90, 180 o 270)")
    parser.add_argument("--rotate-2", type=int, choices=VALID_ROTATIONS, default=0,
                        help="Rotación horaria en grados para cámara 2 (0, 90, 180 o 270)")
    parser.add_argument("--rotate-3", type=int, choices=VALID_ROTATIONS, default=0,
                        help="Rotación horaria en grados para cámara 3 (0, 90, 180 o 270)")
    parser.add_argument("--auto-rotate", action="store_true",
                        help="Probar rotaciones 0/90/270/180 automáticamente si YOLO no detecta naranja")
    parser.add_argument("--capture-width", type=int, default=1280,
                        help="Ancho solicitado a cada cámara (por defecto 1280)")
    parser.add_argument("--capture-height", type=int, default=720,
                        help="Alto solicitado a cada cámara (por defecto 720)")
    parser.add_argument("--fps", type=float, default=None,
                        help="FPS solicitados a la cámara (ej. 30). Súbelos si la fruta "
                             "cruza la zona en pocos fotogramas")
    parser.add_argument("--exposicion", type=float, default=None,
                        help="Exposición manual. Windows: log2 de segundos (-7 ≈ 1/128 s). "
                             "Linux V4L2: unidades de 100 µs (40 ≈ 1/250 s). Más corta = "
                             "menos arrastre en fruta en movimiento; medir con la cinta andando")
    parser.add_argument("--ganancia", type=float, default=None,
                        help="Ganancia del sensor, para recuperar brillo tras acortar la exposición")
    parser.add_argument("--sin-autofoco", action="store_true",
                        help="Fijar el foco: evita que la cámara busque foco al entrar cada fruta")
    parser.add_argument("--foco", type=float, default=None,
                        help="Valor de foco fijo; usar junto a --sin-autofoco")
    parser.add_argument("--sin-balance-auto", action="store_true",
                        help="Fijar el balance de blancos: evita que el color de la fruta cambie entre tomas")
    parser.add_argument("--balance-blancos", type=float, default=None,
                        help="Temperatura de color fija en kelvin (ej. 4600)")
    parser.add_argument("--buffer", type=int, default=1,
                        help="Fotogramas en cola del driver. 1 evita analizar una posición ya pasada")
    parser.add_argument("--descartar-fotogramas", type=int, default=0,
                        help="Fotogramas a descartar antes de cada lectura, para drivers que "
                             "ignoran el tamaño de buffer")
    parser.add_argument("--brillo-arranque", dest="brillo_arranque", type=float,
                        default=5.0,
                        help="Brillo mínimo (0-255) exigido para dar por lista una "
                             "cámara al arrancar. Bájalo si la sala está oscura")
    parser.add_argument("--backend", default=None,
                        help="Backend de captura: dshow, msmf, any. Usa el que indique "
                             "src.escanear_camaras si las cámaras no entregan imagen")
    parser.add_argument("--sin-mjpg", dest="force_mjpg", action="store_false", default=True,
                        help="No forzar MJPG; en MSMF puede dejar la cámara sin fotogramas")
    parser.add_argument("--image", type=Path, help="Probar con una foto, sin cámara")
    parser.add_argument("--image-2", type=Path, help="Segunda foto de la misma fruta")
    parser.add_argument("--image-3", type=Path, help="Tercera foto de la misma fruta")
    parser.add_argument("--reference", type=Path, help="Cinta vacía de cámara 1")
    parser.add_argument("--reference-2", type=Path, help="Cinta vacía de cámara 2")
    parser.add_argument("--reference-3", type=Path, help="Cinta vacía de cámara 3")
    parser.add_argument("--roi", default="0.25,0.20,0.75,0.80", help="Zona de detección cámara 1: x1,y1,x2,y2")
    parser.add_argument("--roi-2", default="0.25,0.20,0.75,0.80", help="Zona de detección cámara 2")
    parser.add_argument("--roi-3", default="0.25,0.20,0.75,0.80", help="Zona de detección cámara 3")
    parser.add_argument("--guide-roi", default="0.36,0.25,0.64,0.75",
                        help="Cuadro visible cámara 1: x1,y1,x2,y2")
    parser.add_argument("--guide-roi-2", default="0.36,0.25,0.64,0.75",
                        help="Cuadro visible cámara 2")
    parser.add_argument("--guide-roi-3", default="0.36,0.25,0.64,0.75",
                        help="Cuadro visible cámara 3")
    parser.add_argument("--confirm-position", action="store_true", help="Confirmación visual del operador")
    parser.add_argument("--auto", action="store_true", help="Ráfaga por fruta al pasar; calibración B solo con detector background")
    parser.add_argument('--timed-cycle', action='store_true', help='Ciclo temporizado iniciado con C; repetición offline con --image/2/3')
    parser.add_argument('--cycle-timeout', type=float, default=4.)
    parser.add_argument('--stabilization', type=float, default=.4)
    parser.add_argument('--cycle-burst', type=float, default=2.4)
    parser.add_argument('--cycle-candidates', type=int, default=15)
    parser.add_argument('--inference-threads', type=int, default=4)
    parser.add_argument('--trigger-dir', type=Path, help='Bandeja optativa de eventos de cinta simulados')
    parser.add_argument('--max-cycles', type=int, default=1, help='Ciclos en repetición offline con eventos')
    parser.add_argument("--gap-frames", type=int, default=3, help="Fotogramas sin fruta para cerrar o rearmar")
    parser.add_argument("--burst-count", type=int, default=10,
                        help="Máximo de candidatas por cámara en ráfaga (1 a 32; por defecto 10)")
    parser.add_argument("--burst-keep", type=int, default=1,
                        help="Mejores vistas por cámara (por defecto 1 = tres fotos; 0 conserva todas en modo legado)")
    parser.add_argument("--burst-duration", type=float, default=1.6,
                        help="Duración máxima de captura automática por fruta en segundos (por defecto 1.6)")
    parser.add_argument("--burst-interval-ms", type=int, default=100,
                        help="Intervalo mínimo entre candidatas (por defecto 100 ms)")
    parser.add_argument("--burst-min-change", type=float, default=0.0,
                        help="Cambio visual mínimo entre vistas (0 por defecto para fruta quieta)")
    parser.add_argument("--burst-min-sharpness-ratio", type=float, default=0.7,
                        help="Nitidez mínima relativa frente a la mejor toma de la cámara (0.7; 0 desactiva)")
    parser.add_argument("--output", type=Path, default=Path("salidas_estacion2"))
    parser.add_argument("--output-framing", choices=("crop", "pad", "fruit"), default="fruit",
                        help="Recortar alrededor de la fruta o conservar todo con bordes")
    parser.add_argument("--evidence", type=Path, default=Path("evidencia_estacion1"))
    args = parser.parse_args()
    args.fruit_explicit = args.fruit is not None
    args.fruit = args.fruit or ('N001' if args.timed_cycle else f'fruta_{uuid4().hex[:8]}_001')
    return args


def camera_source(value: str) -> int | str:
    return int(value) if value.isdecimal() else value


def next_fruit_id(fruit_id: str) -> str:
    match = re.fullmatch(r"(.*?)(\d+)", fruit_id)
    if match:
        return f"{match.group(1)}{int(match.group(2)) + 1:0{len(match.group(2))}d}"
    return f"{fruit_id}_002"


def _report(metadata: dict, photos: dict[str, Path], manifest: Path) -> None:
    print(json.dumps({
        "id_fruta": metadata["id_fruta"],
        "estado": metadata["estado_captura"],
        "motivos": metadata["motivos"],
        "imagenes": {camera: str(path) for camera, path in photos.items()},
        "manifiesto": str(manifest),
    }, ensure_ascii=False))


def camera_settings_from_args(args: argparse.Namespace) -> CameraSettings:
    """Ajustes de obturación, foco y buffer para fruta en movimiento."""
    return CameraSettings(
        fps=getattr(args, "fps", None),
        exposure=getattr(args, "exposicion", None),
        gain=getattr(args, "ganancia", None),
        autofocus=False if getattr(args, "sin_autofoco", False) else None,
        focus=getattr(args, "foco", None),
        auto_white_balance=False if getattr(args, "sin_balance_auto", False) else None,
        white_balance=getattr(args, "balance_blancos", None),
        buffer_size=getattr(args, "buffer", 1),
        drain_frames=getattr(args, "descartar_fotogramas", 0),
    )


def camera_loop(args: argparse.Namespace, configs: dict[str, CaptureConfig],
                references: dict[str, Image.Image]) -> int:
    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError("Falta opencv-python: instala requirements.txt") from exc
    indices = {"camara_0": args.camera}
    camera_2 = getattr(args, "camera_2", None)
    camera_3 = getattr(args, "camera_3", None)
    if camera_2 is not None:
        indices["camara_1"] = camera_2
    if camera_3 is not None:
        if camera_2 is None:
            raise ValueError("--camera-3 requiere --camera-2")
        indices["camara_2"] = camera_3
    if len(set(indices.values())) != len(indices):
        raise ValueError("Las cámaras deben tener índices distintos")
    position_detector = getattr(args, "position_detector", None)
    captures = {}
    try:
        settings = camera_settings_from_args(args)
        # Apertura tolerante: con cámaras USB intermitentes, abortar porque una no
        # respondió deja la estación muerta en plena prueba. Se sigue con las que
        # respondan y se dice claramente cuáles faltan.
        failed = []
        for camera, index in indices.items():
            try:
                captures[camera] = open_camera("opencv", index, args.capture_width,
                                               args.capture_height, settings,
                                               getattr(args, "backend", None),
                                               getattr(args, "force_mjpg", True))
            except Exception as error:
                failed.append(camera)
                print(f"ADVERTENCIA: {camera} (dispositivo {index}) no abrió: {error}")
                continue
            actual_width = round(captures[camera].get(cv2.CAP_PROP_FRAME_WIDTH))
            actual_height = round(captures[camera].get(cv2.CAP_PROP_FRAME_HEIGHT))
            print(f"{camera} (dispositivo {index}): captura {actual_width}×{actual_height} px; "
                  "JPG aceptado 480×640 px")
            report = getattr(captures[camera], "settings_report", {})
            if report:
                print(f"{camera}: {describe_report(report)}")
                rejected = unsupported(report)
                if rejected:
                    print(f"ADVERTENCIA {camera}: el driver no aceptó {', '.join(rejected)}; "
                          "verifica el valor con la cinta en marcha antes de calibrar")
        if not captures:
            raise RuntimeError(
                "Ninguna cámara abrió. Revisa con src.escanear_camaras antes de seguir.")
        if failed:
            print(f"ADVERTENCIA: la estación arranca SIN {', '.join(failed)}. "
                  "Los paquetes van a quedar incompletos y E2 no los va a aceptar; "
                  "sirve para probar el resto del flujo, no para entregar.")
            indices = {name: index for name, index in indices.items()
                       if name in captures}
            configs = {name: config for name, config in configs.items()
                       if name in captures}
        cameras = tuple(indices)
        rotations = {camera: getattr(configs[camera], "rotation", 0) for camera in cameras}
        auto_rotate = bool(getattr(args, "auto_rotate", False))
        last_auto_rotate = {camera: 0.0 for camera in cameras}
        interval = args.burst_interval_ms / 1000
        burst_keep = getattr(args, "burst_keep", 0)
        burst_duration = getattr(args, "burst_duration", None)
        min_sharpness_ratio = getattr(args, "burst_min_sharpness_ratio", 0.0)
        def new_auto_burst():
            return AutoBurst(cameras, args.gap_frames, args.burst_count,
                             interval, args.burst_min_change,
                             require_all=not bool(position_detector),
                             max_duration_seconds=burst_duration)
        auto_burst = new_auto_burst()
        manual_burst = None
        collection_mode = getattr(args, 'collect_training', False)
        successful = 0
        read_failures = 0
        silent_cameras: dict[str, int] = {}
        window_name = "PackIA - Estacion 1 - frutas en cinta"
        window_seen_visible = False
        print("C: foto | R: ráfaga | T: ejemplo | N: siguiente fruta | 1/2/3: rotar cámara | A: auto-orientar | Q: salir")
        if args.auto:
            print("Automático: una fruta a la vez; captura ráfaga acotada y conserva las mejores vistas")

        def save_burst(pairs: list[dict[str, Image.Image]], collector: BurstCollector | None = None) -> None:
            nonlocal successful
            rejected_items = []
            selected_pairs = pairs
            min_events = None
            if collector is not None and (burst_keep > 0 or min_sharpness_ratio > 0):
                selected_pairs, rejected_items = collector.select_best(burst_keep, min_sharpness_ratio)
                min_events = 1
            accepted = process_burst(selected_pairs, args.lot, args.fruit, configs,
                                     args.output, args.evidence, references,
                                     args.output_framing, position_detector=position_detector,
                                     rejected_items=rejected_items if collector is not None else None,
                                     min_events=min_events)
            successful += accepted
            if accepted:
                args.fruit = next_fruit_id(args.fruit)

        def flush_pending_burst() -> None:
            nonlocal manual_burst
            if manual_burst is not None:
                save_burst(manual_burst.pairs, manual_burst)
                manual_burst = None
            elif args.auto and auto_burst.collector.pairs:
                save_burst(auto_burst.collector.pairs, auto_burst.collector)

        while True:
            raw_frames = {}
            for camera, cap in captures.items():
                ok, frame = cap.read()
                if not ok:
                    # Una cámara que falla un fotograma no invalida a las demás:
                    # se omite esa vista y se sigue. Antes se descartaba la vuelta
                    # entera y, tras 20 seguidas, se caía la estación.
                    silent_cameras[camera] = silent_cameras.get(camera, 0) + 1
                    continue
                silent_cameras.pop(camera, None)
                raw_frames[camera] = frame
            for camera, count in sorted(silent_cameras.items()):
                if count and count % 100 == 0:
                    print(f"ADVERTENCIA: {camera} lleva {count} lecturas sin entregar "
                          "imagen. La estación sigue con las demás.")
            if not raw_frames:
                read_failures += 1
                if read_failures % 100 == 0:
                    print(f"ADVERTENCIA: ninguna cámara entrega imagen "
                          f"({read_failures} intentos). Revisa la conexión USB; "
                          "la estación sigue intentando.")
                time.sleep(0.05)
                continue
            read_failures = 0
            frames = {camera: rotate_frame(frame, rotations[camera]) for camera, frame in raw_frames.items()}
            images = {camera: frame_to_image(frame) for camera, frame in frames.items()}
            results = {}
            for camera, image in images.items():
                position = (position_detector or evaluate_position)(image, references.get(camera), configs[camera])
                quality = quality_for_position(image, configs[camera], position)
                results[camera] = quality, position

            if auto_rotate and position_detector and manual_burst is None and not auto_burst.active:
                now = time.monotonic()
                for camera in cameras:
                    quality, position = results[camera]
                    if position.correct or now - last_auto_rotate[camera] < 1.0:
                        continue
                    last_auto_rotate[camera] = now
                    raw_image = frame_to_image(raw_frames[camera])
                    best_rot, best_img, best_qual, best_pos = _best_auto_rotation(
                        raw_image, references.get(camera), configs[camera], position_detector, rotations[camera]
                    )
                    if best_rot != rotations[camera]:
                        rotations[camera] = best_rot
                        frames[camera] = rotate_frame(raw_frames[camera], best_rot)
                        images[camera] = best_img
                        results[camera] = best_qual, best_pos
                        print(f"{camera}: orientación ajustada automáticamente a {best_rot}°")

            if args.auto and not collection_mode and (position_detector or all(camera in references for camera in indices)):
                selected = auto_burst.observe(images, results, time.monotonic())
                if selected is not None:
                    save_burst(selected, auto_burst.last_collector)

            previews = []
            preview_w, preview_h = (480, 270) if len(frames) >= 3 else (640, 360)
            for camera, frame in frames.items():
                preview, (ox, oy, rw, rh) = _fit_preview(frame, preview_w, preview_h)
                config = configs[camera]
                x1, y1, x2, y2 = roi_bounds((rw, rh), config.guide_roi)
                quality, position = results[camera]
                ready = quality.accepted if collection_mode else (quality.accepted and position.correct)
                color = (40, 220, 40) if ready else (0, 180, 255)
                cv2.rectangle(preview, (ox + x1, oy + y1), (ox + x2, oy + y2), color, 2)
                if position.subject_bounds and position.method == 'yolo':
                    bx1, by1, bx2, by2 = position.subject_bounds
                    cv2.rectangle(
                        preview,
                        (ox + round(bx1 * rw / frame.shape[1]), oy + round(by1 * rh / frame.shape[0])),
                        (ox + round(bx2 * rw / frame.shape[1]), oy + round(by2 * rh / frame.shape[0])),
                        color,
                        2,
                    )
                if collection_mode:
                    status = "DATOS OK (T)" if ready else "REVISAR FOCO/LUZ"
                    reasons = list(quality.reasons)
                else:
                    status = "LISTA" if ready else ("CALIBRAR/CONFIRMAR" if not position_detector and camera not in references else "AJUSTAR")
                    reasons = list(quality.reasons)
                    if position.reason:
                        reasons.append(position.reason)
                rot_label = f" ({rotations[camera]}°)" if rotations[camera] else ""
                cv2.putText(preview, f"{camera}{rot_label}: {status}", (10, 27),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.60, color, 2)
                cv2.putText(preview, ",".join(reasons)[:55], (10, 52),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.43, color, 1)
                confidence = position.metrics.get('confianza_yolo', position.metrics.get('mejor_confianza_yolo', 0))
                cv2.putText(preview, f"YOLO {confidence:.2f}  foco {quality.metrics['nitidez_laplaciano']:.0f}  luz {quality.metrics['brillo']:.0f}",
                            (10, 75), cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1)
                previews.append(preview)
            display = cv2.hconcat(previews) if len(previews) > 1 else previews[0]
            collector = auto_burst.collector if args.auto else manual_burst
            if collector and not collector.require_all:
                for index, camera in enumerate(cameras):
                    cv2.putText(display, f"{camera}: {collector.camera_counts[camera]}/{args.burst_count}",
                                (10 + index * preview_w, preview_h - 40), cv2.FONT_HERSHEY_SIMPLEX, .5, (255, 255, 255), 1)
            if collection_mode:
                mode = "DATOS"
            elif args.auto:
                if auto_burst.awaiting_exit:
                    mode = "RETIRAR FRUTA (LISTO)"
                elif auto_burst.active and burst_duration and auto_burst.started_at is not None:
                    elapsed = max(0.0, time.monotonic() - auto_burst.started_at)
                    mode = f"CAPTURANDO {elapsed:.1f}/{burst_duration:.1f}s"
                else:
                    mode = "AUTO"
            elif manual_burst:
                mode = "RAFAGA"
            else:
                mode = "LISTO"
            cv2.putText(display, args.fruit, (10, preview_h - 64), cv2.FONT_HERSHEY_SIMPLEX, .5, (255, 255, 255), 1)
            controls = (
                'DATOS T:guardar N:fruta 1/2/3:rotar A:auto-rot Q:salir'
                if collection_mode
                else f"{mode} C:foto R:rafaga T:dato N:fruta 1/2/3:rotar A:auto-rot Q:salir"
            )
            cv2.putText(display, controls,
                        (10, preview_h - 15),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 2)
            cv2.imshow(window_name, display)
            key = cv2.waitKey(1) & 0xFF
            window_closed = False
            try:
                visible = cv2.getWindowProperty(window_name, cv2.WND_PROP_VISIBLE)
                if visible >= 1:
                    window_seen_visible = True
                elif window_seen_visible:
                    window_closed = True
            except cv2.error:
                window_closed = window_seen_visible
            if key in (ord("1"), ord("2"), ord("3")):
                cam_index = key - ord("1")
                if cam_index < len(cameras):
                    target_cam = cameras[cam_index]
                    rotations[target_cam] = (rotations[target_cam] + 90) % 360
                    manual_burst = None
                    auto_burst = new_auto_burst()
                    print(f"{target_cam}: rotación {rotations[target_cam]}° (horario)")
            if key == ord("a") and position_detector:
                manual_burst = None
                auto_burst = new_auto_burst()
                for camera in cameras:
                    raw_image = frame_to_image(raw_frames[camera])
                    best_rot, _, _, _ = _best_auto_rotation(
                        raw_image, references.get(camera), configs[camera], position_detector, rotations[camera]
                    )
                    rotations[camera] = best_rot
                print("Orientaciones actuales:", {cam: f"{rot}°" for cam, rot in rotations.items()})
            if key == ord('t'):
                paths = save_samples(images, args.fruit, args.lot, results,
                                     getattr(args, 'training_dir', Path('dataset_naranjas/raw')))
                print(f'Ejemplos guardados para revisión ({args.fruit}): {paths}')
            if key == ord('n'):
                if manual_burst is None and (collection_mode or not auto_burst.active):
                    args.fruit = next_fruit_id(args.fruit)
                    print(f'Siguiente fruta física: {args.fruit}')
                else:
                    print('Termina la ráfaga o retira la fruta antes de cambiar ID; usa recolectar_ejemplos.bat para datos')
            if key in (ord("q"), 27) or window_closed:
                flush_pending_burst()
                break
            if key == ord("b") and manual_burst is not None:
                print("Termina la ráfaga con R antes de calibrar el fondo vacío")
            elif key == ord("b"):
                if args.auto and auto_burst.collector.pairs:
                    save_burst(auto_burst.collector.pairs, auto_burst.collector)
                args.evidence.mkdir(parents=True, exist_ok=True)
                for camera, image in images.items():
                    references[camera] = image.copy()
                    image.save(args.evidence / f"fondo_vacio_{camera}.jpg", quality=95)
                auto_burst = new_auto_burst()
                print("Fondos de cinta vacía calibrados; retirar frutas antes de pulsar B")
            if key == ord("r") and not args.auto and not collection_mode:
                if manual_burst is not None:
                    save_burst(manual_burst.pairs, manual_burst)
                    manual_burst = None
                elif position_detector or all(camera in references for camera in cameras):
                    manual_burst = BurstCollector(cameras, args.burst_count,
                                                  interval, args.burst_min_change,
                                                  require_all=not bool(position_detector))
                    print(f"Ráfaga iniciada para {args.fruit}; gira la naranja y pulsa R para terminar")
                else:
                    print("Calibra primero el fondo vacío con B para usar ráfaga")
            capture_single = key == ord("c") and not args.auto and not collection_mode and manual_burst is None
            if manual_burst is not None:
                manual_burst.offer(images, results, time.monotonic())
                if manual_burst.full:
                    save_burst(manual_burst.pairs, manual_burst)
                    manual_burst = None
            if capture_single:
                metadata, photos, manifest = process_capture(
                    images, args.lot, args.fruit, configs, args.output, args.evidence, references,
                    manual_confirmed=not all(camera in references for camera in indices),
                    output_framing=args.output_framing, position_detector=position_detector
                )
                _report(metadata, photos, manifest)
                successful += metadata["estado_captura"] == "aceptada"
                if metadata["estado_captura"] == "aceptada":
                    args.fruit = next_fruit_id(args.fruit)
        return 0 if successful else 1
    finally:
        for cap in captures.values():
            cap.release()
        cv2.destroyAllWindows()


def main() -> int:
    args = parse_args()
    try:
        if not 0 < args.yolo_confidence <= 1:
            raise ValueError("Confianza YOLO debe estar entre 0 y 1")
        if args.capture_width < 640 or args.capture_height < 480:
            raise ValueError("La captura solicitada debe ser al menos 640×480")
        if (not 1 <= args.burst_count <= 32 or args.burst_interval_ms < 1
                or args.burst_min_change < 0 or args.burst_keep < 0
                or args.burst_duration <= 0 or not 0 <= args.burst_min_sharpness_ratio <= 1):
            raise ValueError("Ráfaga: parámetros fuera de rango válido")
        if args.image_2 and not args.image:
            raise ValueError("--image-2 requiere --image")
        if args.image_3 and not (args.image and args.image_2):
            raise ValueError("--image-3 requiere --image y --image-2")
        if args.camera_3 is not None and args.camera_2 is None:
            raise ValueError("--camera-3 requiere --camera-2")
        if args.reference_2 and not (args.camera_2 is not None or args.image_2):
            raise ValueError("--reference-2 requiere segunda cámara o imagen")
        if args.reference_3 and not (args.camera_3 is not None or args.image_3):
            raise ValueError("--reference-3 requiere tercera cámara o imagen")
        if args.timed_cycle:
            from .timed_capture import settings_from_args
            settings_from_args(args)
            if args.collect_training or args.auto or args.detector != 'yolo':
                raise ValueError('--timed-cycle usa YOLO y disparo de ciclo; no combinar con --auto o --collect-training')
            configured = (sum(1 for path in (args.image, args.image_2, args.image_3) if path)
                          if args.image else
                          sum(1 for index in (args.camera, args.camera_2, args.camera_3)
                              if index is not None))
            if configured < 1:
                raise ValueError('El ciclo requiere al menos una cámara o imagen')
            print(f'Estación configurada con {configured} cámaras: una foto por '
                  f'cámara, {configured} por naranja. E2 debe esperar ese mismo '
                  f'número (--expected-photos {configured}).')
            if not 1 <= args.inference_threads <= 32:
                raise ValueError('--inference-threads debe estar entre 1 y 32')
            if args.max_cycles < 1:
                raise ValueError('--max-cycles debe ser positivo')
            if not args.image and len({args.camera, args.camera_2, args.camera_3}) != 3:
                raise ValueError('Cada cámara debe tener un índice distinto')
            if args.auto_rotate:
                raise ValueError('Fija --rotate/2/3 antes del ciclo; --auto-rotate pertenece al modo legado')
            import torch
            torch.set_num_threads(args.inference_threads)
        elif args.trigger_dir:
            raise ValueError('--trigger-dir requiere --timed-cycle')
        args.position_detector = None
        if args.detector == "yolo" and not (args.collect_training and not args.image):
            from .yolo_detector import YoloOrangeDetector
            args.position_detector = YoloOrangeDetector(
                args.yolo_model, args.yolo_confidence,
                multi_fruit=getattr(args, 'multi_fruta', False),
                test_time_augment=getattr(args, 'aumento_inferencia', False),
                accept_fruit_classes=getattr(args, 'clases_fruta', False),
                nms_iou=getattr(args, 'nms_iou', None))
        if args.image:
            count = 3 if args.image_3 else (2 if args.image_2 else 1)
        else:
            count = 3 if args.camera_3 is not None else (2 if args.camera_2 is not None else 1)
        names = tuple(f"camara_{i}" for i in range(count))
        configs = {}
        references = {}
        default_contrast = 10.0 if args.detector == "yolo" else 28.0
        base_contrast = default_contrast if args.min_contrast is None else args.min_contrast
        sharpness_overrides = {
            "camara_1": args.min_sharpness_2,
            "camara_2": args.min_sharpness_3,
        }
        contrast_overrides = {
            "camara_1": args.min_contrast_2,
            "camara_2": args.min_contrast_3,
        }
        yolo_overrides = {
            "camara_1": args.yolo_confidence_2,
            "camara_2": args.yolo_confidence_3,
        }
        for camera, roi_text, guide_text, path, rotation in zip(
                names, (args.roi, args.roi_2, args.roi_3),
                (args.guide_roi, args.guide_roi_2, args.guide_roi_3),
                (args.reference, args.reference_2, args.reference_3),
                (args.rotate, args.rotate_2, args.rotate_3)):
            roi = tuple(float(value) for value in roi_text.split(","))
            guide_roi = tuple(float(value) for value in guide_text.split(","))
            if len(roi) != 4 or len(guide_roi) != 4:
                raise ValueError("ROI y guía requieren cuatro valores")
            cam_sharpness = sharpness_overrides.get(camera)
            cam_contrast = contrast_overrides.get(camera)
            configs[camera] = CaptureConfig(
                roi=roi,
                guide_roi=guide_roi,
                min_brightness=args.min_brightness,
                min_sharpness=args.min_sharpness if cam_sharpness is None else cam_sharpness,
                min_contrast=base_contrast if cam_contrast is None else cam_contrast,
                yolo_confidence=yolo_overrides.get(camera),
                rotation=rotation,
                multi_fruit=getattr(args, 'multi_fruta', False),
                min_edge_margin_px=getattr(args, 'min_edge_margin', 5),
            )
            if path:
                with Image.open(path) as opened:
                    references[camera] = rotate_image(opened.copy(), rotation)
        if args.timed_cycle:
            from .timed_capture import run
            return run(args, configs, references)
        if args.collect_training and not args.image:
            from .training_capture import run
            return run(args, configs)
        if args.image:
            images = {}
            for camera, path in zip(names, (args.image, args.image_2, args.image_3)):
                with Image.open(path) as opened:
                    raw_img = opened.copy()
                if args.auto_rotate and args.position_detector and configs[camera].rotation == 0:
                    _, rotated_img, _, _ = _best_auto_rotation(
                        raw_img, references.get(camera), configs[camera], args.position_detector, 0
                    )
                    images[camera] = rotated_img
                else:
                    images[camera] = rotate_image(raw_img, configs[camera].rotation)
            metadata, photos, manifest = process_capture(
                images, args.lot, args.fruit, configs, args.output, args.evidence,
                references, args.confirm_position, args.output_framing,
                position_detector=args.position_detector
            )
            _report(metadata, photos, manifest)
            return 0 if metadata["estado_captura"] == "aceptada" else 2
        return camera_loop(args, configs, references)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"ERROR: {exc}")
        return 1
    except KeyboardInterrupt:
        print('Captura detenida; se conservan los guardados pendientes')
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
