"""Barrido de umbral de confianza sobre el conjunto de prueba.

El umbral 0.55 del flujo de captura es un valor elegido a mano, no medido. Con
naranjas distintas a las de entrenamiento el umbral correcto cambia: si queda
alto se pierden frutas (`confianza_yolo_baja`), si queda bajo entran falsos
positivos que E2 tendría que clasificar.

Estas funciones comparan las predicciones contra las anotaciones revisadas y
calculan precisión, recall y F1 para varios umbrales, de modo que el punto de
operación se elija con números del propio montaje.

`fotos_sin_deteccion` es la métrica que más importa en la cinta: una fruta que
no se detecta en ninguna cámara no llega a E2.
"""

from dataclasses import dataclass

DEFAULT_THRESHOLDS = (0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.45,
                      0.50, 0.55, 0.60, 0.65, 0.70, 0.75, 0.80)


def iou(first, second) -> float:
    ax1, ay1, ax2, ay2 = first
    bx1, by1, bx2, by2 = second
    overlap_width = min(ax2, bx2) - max(ax1, bx1)
    overlap_height = min(ay2, by2) - max(ay1, by1)
    if overlap_width <= 0 or overlap_height <= 0:
        return 0.0
    intersection = overlap_width * overlap_height
    union = ((ax2 - ax1) * (ay2 - ay1)) + ((bx2 - bx1) * (by2 - by1)) - intersection
    return intersection / union if union > 0 else 0.0


def match_image(truth, predictions, iou_threshold=0.5) -> tuple[int, int, int]:
    """Empareja predicciones con anotaciones de una foto.

    `predictions` son pares (caja, confianza) ya filtrados por umbral. Se asigna
    de mayor a menor confianza y cada anotación se usa una sola vez, igual que en
    la evaluación estándar de detección. Devuelve (aciertos, falsos positivos,
    frutas no detectadas).
    """
    available = list(range(len(truth)))
    true_positives = 0
    false_positives = 0
    for box, _ in sorted(predictions, key=lambda item: item[1], reverse=True):
        best_index, best_overlap = None, iou_threshold
        for index in available:
            overlap = iou(box, truth[index])
            if overlap >= best_overlap:
                best_index, best_overlap = index, overlap
        if best_index is None:
            false_positives += 1
        else:
            available.remove(best_index)
            true_positives += 1
    return true_positives, false_positives, len(available)


@dataclass(frozen=True)
class ThresholdScore:
    threshold: float
    true_positives: int
    false_positives: int
    false_negatives: int
    images_without_detection: int
    images: int

    @property
    def precision(self) -> float:
        total = self.true_positives + self.false_positives
        return self.true_positives / total if total else 0.0

    @property
    def recall(self) -> float:
        total = self.true_positives + self.false_negatives
        return self.true_positives / total if total else 0.0

    @property
    def f1(self) -> float:
        if not (self.precision and self.recall):
            return 0.0
        return 2 * self.precision * self.recall / (self.precision + self.recall)

    def as_dict(self) -> dict:
        return {"umbral": round(self.threshold, 3),
                "precision": round(self.precision, 4),
                "recall": round(self.recall, 4),
                "f1": round(self.f1, 4),
                "aciertos": self.true_positives,
                "falsos_positivos": self.false_positives,
                "frutas_no_detectadas": self.false_negatives,
                "fotos_sin_deteccion": self.images_without_detection,
                "fotos": self.images}


def sweep(samples, thresholds=DEFAULT_THRESHOLDS, iou_threshold=0.5) -> list[ThresholdScore]:
    """Evalúa cada umbral sobre las mismas predicciones.

    `samples` es una lista de (anotaciones, predicciones) por foto, con las
    predicciones obtenidas una sola vez a confianza baja: así el barrido no
    vuelve a ejecutar el modelo por cada umbral.
    """
    if not samples:
        raise ValueError("Se requieren fotos de prueba con anotaciones revisadas")
    ordered = sorted({round(float(value), 4) for value in thresholds})
    if not ordered or ordered[0] <= 0 or ordered[-1] > 1:
        raise ValueError("Los umbrales deben estar entre 0 y 1")
    scores = []
    for threshold in ordered:
        true_positives = false_positives = false_negatives = empty = 0
        for truth, predictions in samples:
            kept = [item for item in predictions if item[1] >= threshold]
            if not kept:
                empty += 1
            matched, spurious, missed = match_image(truth, kept, iou_threshold)
            true_positives += matched
            false_positives += spurious
            false_negatives += missed
        scores.append(ThresholdScore(threshold, true_positives, false_positives,
                                     false_negatives, empty, len(samples)))
    return scores


def best_threshold(scores, min_recall=None) -> ThresholdScore:
    """Mejor F1; con `min_recall` se exige ese recall mínimo primero.

    En la cinta suele convenir fijar un recall mínimo (no perder fruta) y entre
    los umbrales que lo cumplen tomar el de mayor precisión.
    """
    if not scores:
        raise ValueError("No hay resultados que comparar")
    if min_recall is None:
        return max(scores, key=lambda score: (score.f1, score.recall, -score.threshold))
    eligible = [score for score in scores if score.recall >= min_recall]
    if not eligible:
        raise ValueError(
            f"Ningún umbral alcanza recall {min_recall:.2f}; "
            "hace falta más dataset o un modelo entrenado con estas frutas")
    return max(eligible, key=lambda score: (score.precision, score.recall, -score.threshold))


def format_table(scores) -> str:
    header = (f"{'umbral':>7} {'precision':>10} {'recall':>8} {'F1':>7} "
              f"{'aciertos':>9} {'falsos+':>8} {'perdidas':>9} {'fotos s/det':>12}")
    rows = [header, "-" * len(header)]
    for score in scores:
        rows.append(f"{score.threshold:>7.2f} {score.precision:>10.3f} {score.recall:>8.3f} "
                    f"{score.f1:>7.3f} {score.true_positives:>9} {score.false_positives:>8} "
                    f"{score.false_negatives:>9} {score.images_without_detection:>12}")
    return "\n".join(rows)
