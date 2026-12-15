"""Local orange detection. Model confidence is not a fruit quality label."""
from pathlib import Path
from .detector import PositionResult

# Clases COCO que un modelo genérico puede asignar a una naranja real.
# Solo se usan si se piden explícitamente: ampliarlas acepta manzanas como fruta.
FRUIT_CLASS_NAMES = {'orange', 'naranja', 'apple', 'manzana', 'lemon', 'limon', 'limón'}
ORANGE_CLASS_NAMES = {'orange', 'naranja'}


def _edge_margin(bounds, width, height):
    x1, y1, x2, y2 = bounds
    return min(x1, y1, width - x2, height - y2)


def _candidate_score(bounds, confidence, image_size, roi, edge_margin_px):
    """Puntúa una candidata para elegir la mejor vista cuando pasan varias frutas.

    Prioriza, en este orden: fruta completa dentro del cuadro, cercanía al centro
    de la zona de inspección y confianza. En una cinta la fruta mejor encuadrada
    es la que está entrando al centro, no la que ya se está saliendo del borde.
    """
    width, height = image_size
    x1, y1, x2, y2 = bounds
    complete = 1.0 if _edge_margin(bounds, width, height) >= edge_margin_px else 0.0
    rx1, ry1, rx2, ry2 = roi
    center_x, center_y = (rx1 + rx2) / 2, (ry1 + ry2) / 2
    fruit_x, fruit_y = (x1 + x2) / 2 / width, (y1 + y2) / 2 / height
    # Normalizado por el tamaño de la zona para que ROIs estrechas no castiguen todo.
    span_x = max(1e-6, (rx2 - rx1) / 2)
    span_y = max(1e-6, (ry2 - ry1) / 2)
    offset = (((fruit_x - center_x) / span_x) ** 2 + ((fruit_y - center_y) / span_y) ** 2) ** 0.5
    centrality = 1 / (1 + offset)
    return (100 * complete) + (10 * centrality) + confidence


class YoloOrangeDetector:
    # Valores por defecto a nivel de clase: mantienen utilizable una instancia
    # construida sin __init__ (pruebas con modelo simulado).
    multi_fruit = False
    test_time_augment = False
    nms_iou = None
    max_detections = 30
    try_flipped = True

    def __init__(self, model_path, confidence=0.55, multi_fruit=False,
                 test_time_augment=False, accept_fruit_classes=False,
                 nms_iou=None, max_detections=30, try_flipped=True):
        if not Path(model_path).is_file():
            raise RuntimeError(f"Falta el modelo local: {model_path}")
        from ultralytics import YOLO
        self.model = YOLO(str(model_path))
        self.confidence = confidence
        # En cinta pasan varias frutas a la vez: elegir la mejor en vez de rechazar.
        self.multi_fruit = multi_fruit
        # Aumento en inferencia: más recall con frutas distintas, a costa de velocidad.
        self.test_time_augment = test_time_augment
        self.nms_iou = nms_iou
        self.max_detections = max_detections
        # El modelo se entrenó con naranjas al derecho y es sensible a la
        # orientación: con la cámara montada de cabeza, una naranja con manchas
        # verdes bajó de 0,84 a 0,07. Si no la ve, se prueba la imagen girada.
        self.try_flipped = try_flipped
        wanted = FRUIT_CLASS_NAMES if accept_fruit_classes else ORANGE_CLASS_NAMES
        self.orange_ids = [i for i, name in self.model.names.items()
                           if name.lower() in wanted]
        if not self.orange_ids:
            raise RuntimeError("El modelo debe incluir la clase orange")

    def _predict_options(self, confidence_limit, augment):
        options = {'classes': self.orange_ids, 'conf': min(0.15, confidence_limit),
                   'imgsz': 640, 'verbose': False, 'max_det': self.max_detections}
        if augment:
            options['augment'] = True
        if self.nms_iou is not None:
            options['iou'] = self.nms_iou
        return options

    def warmup(self, size=(1280, 720)):
        """Load lazy inference kernels before a physical four-second cycle starts.

        Usa las mismas opciones que la inferencia real. Si el aumento en
        inferencia está activo también se precalienta esa ruta: carga kernels
        propios, y pagarlos dentro del ciclo de cuatro segundos agota el
        presupuesto en el primer reintento.
        """
        from PIL import Image
        blank = Image.new('RGB', size)
        self.model.predict(blank, **self._predict_options(0.15, False))
        if self.test_time_augment:
            self.model.predict(blank, **self._predict_options(0.15, True))

    def __call__(self, image, reference, config, manual_confirmed=False):
        confidence_limit = getattr(config, 'yolo_confidence', None) or self.confidence
        multi_fruit = bool(getattr(config, 'multi_fruit', False) or self.multi_fruit)
        edge_margin_px = max(1, int(getattr(config, 'min_edge_margin_px', 5)))
        rx1, ry1, rx2, ry2 = config.roi
        best_confidence = 0.0

        def detect(source, offset=(0, 0), crop=False, augment=False, flipped=False):
            nonlocal best_confidence
            result = self.model.predict(
                source, **self._predict_options(confidence_limit, augment))[0]
            found = []
            for row in result.boxes.data.cpu().numpy():
                x1, y1, x2, y2, confidence, _ = row
                # A cropped retry must contain the complete detected box.
                if crop and min(x1, y1, source.width - x2, source.height - y2) < 5:
                    continue
                x1, x2 = x1 + offset[0], x2 + offset[0]
                y1, y2 = y1 + offset[1], y2 + offset[1]
                if flipped:
                    # De vuelta a las coordenadas de la imagen original.
                    x1, y1, x2, y2 = (image.width - x2, image.height - y2,
                                      image.width - x1, image.height - y1)
                cx, cy = (x1 + x2) / 2 / image.width, (y1 + y2) / 2 / image.height
                if rx1 <= cx <= rx2 and ry1 <= cy <= ry2:
                    best_confidence = max(best_confidence, float(confidence))
                    if confidence >= confidence_limit:
                        found.append((tuple(int(v) for v in (x1, y1, x2, y2)), float(confidence)))
            return found

        candidates = detect(image)
        retried = False
        augmented = False
        flipped = False
        if not candidates and self.try_flipped:
            # Antes que el recorte: con la cámara de cabeza el recorte no la
            # rescataba y la imagen girada sí (9 de 9 con la naranja verde).
            from PIL import Image
            candidates = detect(image.transpose(Image.Transpose.ROTATE_180), flipped=True)
            flipped = bool(candidates)
        if not candidates:
            # Improve the effective resolution of smaller lateral fruit, without
            # lowering the acceptance threshold or treating apples as oranges.
            left, top = max(0, int((rx1 - .10) * image.width)), max(0, int((ry1 - .10) * image.height))
            right, bottom = min(image.width, int((rx2 + .10) * image.width)), min(image.height, int((ry2 + .10) * image.height))
            candidates = detect(image.crop((left, top, right, bottom)), (left, top), True)
            retried = True
        if not candidates:
            gx1, gy1, gx2, gy2 = config.guide_roi
            left, top = max(0, int((gx1 - .10) * image.width)), max(0, int((gy1 - .05) * image.height))
            right, bottom = min(image.width, int((gx2 + .10) * image.width)), min(image.height, int((gy2 + .05) * image.height))
            candidates = detect(image.crop((left, top, right, bottom)), (left, top), True)
        if not candidates and self.test_time_augment:
            # Último intento con aumento en inferencia: ayuda con frutas de color,
            # tamaño o textura distintos a los del entrenamiento.
            candidates = detect(image, augment=True)
            augmented = True

        detected = len(candidates)
        found = tuple((box, round(confidence, 4)) for box, confidence in candidates)
        if not candidates or (detected > 1 and not multi_fruit):
            reason = ('confianza_yolo_baja' if best_confidence else 'fruta_ausente') \
                if not candidates else 'varias_frutas_en_zona'
            return PositionResult(False, 'yolo', reason,
                                  {'frutas_detectadas': detected,
                                   'mejor_confianza_yolo': round(best_confidence, 4),
                                   'umbral_yolo': confidence_limit, 'reintento_zona': retried,
                                   'aumento_inferencia': augmented, 'imagen_girada': flipped},
                                  candidates=found)
        if detected == 1:
            bounds, confidence = candidates[0]
        else:
            bounds, confidence = max(
                candidates,
                key=lambda item: _candidate_score(item[0], item[1], image.size,
                                                  config.roi, edge_margin_px))
        x1, y1, x2, y2 = bounds
        reason = None
        if _edge_margin(bounds, image.width, image.height) < edge_margin_px:
            reason = 'fruta_cortada_en_borde'
        elif x2 - x1 < config.min_subject_width or y2 - y1 < config.min_subject_height:
            reason = 'fruta_demasiado_pequena'
        return PositionResult(reason is None, 'yolo', reason,
                              {'confianza_yolo': round(confidence, 4),
                               'frutas_detectadas': detected,
                               'umbral_yolo': confidence_limit, 'reintento_zona': retried,
                               'aumento_inferencia': augmented, 'imagen_girada': flipped,
                               'ancho_fruta_px': x2 - x1, 'alto_fruta_px': y2 - y1},
                              bounds, found)
