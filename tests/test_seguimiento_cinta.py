"""Seguimiento por fruta sobre la cinta: sin duplicados, sin frutas perdidas."""

import unittest

from PIL import Image

from src.cinta import BeltSelector
from src.detector import PositionResult
from src.diagnostico_cinta import advice, summarise
from src.image_quality import QualityResult
from src.passage import PassageSelector

CAMERAS = ('camara_0', 'camara_1')
METRICS = {'nitidez_laplaciano': 150.0, 'contraste': 40.0, 'brillo': 130.0}


def result(boxes, correct=True, sharpness=150.0):
    """PositionResult con todas las candidatas de la zona."""
    candidates = tuple((box, 0.8) for box in boxes)
    metrics = dict(METRICS, nitidez_laplaciano=sharpness)
    return (QualityResult(correct, () if correct else ('imagen_borrosa',), metrics),
            PositionResult(correct and bool(boxes), 'yolo',
                           None if (correct and boxes) else 'fruta_ausente',
                           {}, boxes[0] if boxes else None, candidates))


def frames(cameras=CAMERAS):
    return {camera: Image.new('RGB', (1280, 720)) for camera in cameras}


def moving(start, step, count, y=300, size=200):
    """Cajas de una fruta que avanza por la cinta."""
    return [(start + step * index, y, start + step * index + size, y + size)
            for index in range(count)]


class ContinuousBeltTests(unittest.TestCase):
    def test_previous_selector_never_closes_an_event_on_a_full_belt(self):
        """Motivo del cambio: con fruta siempre en zona, nunca se publicaba nada."""
        selector = PassageSelector(CAMERAS, gap_frames=3)
        emitted = []
        for box in moving(100, 60, 20):
            emitted.append(selector.observe(frames(), {camera: result([box])
                                                       for camera in CAMERAS}))
        self.assertTrue(all(value is None for value in emitted))

    def test_each_fruit_becomes_one_event(self):
        selector = BeltSelector(CAMERAS, missing_seconds=0.4, min_frames=2)
        events = []
        now = 0.0
        # Primera naranja cruza, luego hueco, luego la segunda.
        for box in moving(200, 120, 4):
            events += selector.observe(frames(), {c: result([box]) for c in CAMERAS}, now)
            now += 0.05
        for _ in range(12):
            events += selector.observe(frames(), {c: result([]) for c in CAMERAS}, now)
            now += 0.05
        for box in moving(200, 120, 4):
            events += selector.observe(frames(), {c: result([box]) for c in CAMERAS}, now)
            now += 0.05
        events += selector.flush()
        self.assertEqual(len(events), 2)
        self.assertEqual(len({event.track_id for event in events}), 2)
        for event in events:
            self.assertEqual(event.frames_seen, 4)
            self.assertEqual(sorted(event.frames), list(CAMERAS))

    def test_two_fruits_at_once_produce_two_events_not_one(self):
        selector = BeltSelector(CAMERAS, missing_seconds=0.4, min_frames=2)
        first = moving(150, 110, 5)
        second = moving(700, 110, 5)
        now = 0.0
        for box_a, box_b in zip(first, second):
            selector.observe(frames(), {c: result([box_a, box_b]) for c in CAMERAS}, now)
            now += 0.05
        events = selector.flush()
        self.assertEqual(len(events), 2)
        self.assertEqual(len({event.track_id for event in events}), 2)

    def test_a_momentary_detection_miss_does_not_split_one_fruit(self):
        """Un fotograma sin detección no debe convertir una naranja en dos eventos."""
        selector = BeltSelector(CAMERAS, missing_seconds=0.4, min_frames=2)
        boxes = moving(200, 80, 6)
        now = 0.0
        for index, box in enumerate(boxes):
            visible = [] if index == 3 else [box]
            selector.observe(frames(), {c: result(visible) for c in CAMERAS}, now)
            now += 0.05
        events = selector.flush()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].frames_seen, 5)

    def test_single_frame_noise_is_discarded(self):
        selector = BeltSelector(CAMERAS, missing_seconds=0.1, min_frames=2)
        selector.observe(frames(), {c: result([(300, 300, 500, 500)]) for c in CAMERAS}, 0.0)
        for step in range(1, 6):
            selector.observe(frames(), {c: result([]) for c in CAMERAS}, step * 0.05)
        self.assertEqual(selector.flush(), [])
        self.assertEqual(selector.discarded_short, 1)

    def test_secondary_views_are_flagged_when_two_fruits_share_the_frame(self):
        """No se sabe qué caja de la cámara 2 es cuál fruta: hay que decirlo."""
        selector = BeltSelector(CAMERAS, missing_seconds=0.4, min_frames=2)
        first, second = moving(150, 110, 4), moving(700, 110, 4)
        now = 0.0
        for box_a, box_b in zip(first, second):
            selector.observe(frames(), {c: result([box_a, box_b]) for c in CAMERAS}, now)
            now += 0.05
        for event in selector.flush():
            self.assertEqual(event.ambiguous_views, ('camara_1',))
            self.assertNotIn('camara_0', event.ambiguous_views)

    def test_lone_fruit_has_no_ambiguous_views(self):
        selector = BeltSelector(CAMERAS, missing_seconds=0.4, min_frames=2)
        now = 0.0
        for box in moving(200, 100, 4):
            selector.observe(frames(), {c: result([box]) for c in CAMERAS}, now)
            now += 0.05
        events = selector.flush()
        self.assertEqual(events[0].ambiguous_views, ())

    def test_sharpest_frame_of_the_passage_is_kept(self):
        selector = BeltSelector(CAMERAS, missing_seconds=0.4, min_frames=2)
        boxes = moving(200, 90, 4)
        sharpness = [40.0, 300.0, 60.0, 50.0]
        now = 0.0
        for box, value in zip(boxes, sharpness):
            selector.observe(frames(), {c: result([box], sharpness=value) for c in CAMERAS}, now)
            now += 0.05
        event = selector.flush()[0]
        best = 1_000_000 + 100_000 + 300.0 + 5 * 40.0
        self.assertEqual(event.scores['camara_0'], round(best, 2))

    def test_metrics_report_the_passage_for_the_manifest(self):
        selector = BeltSelector(CAMERAS, missing_seconds=0.4, min_frames=2)
        now = 0.0
        for box in moving(200, 100, 3):
            selector.observe(frames(), {c: result([box]) for c in CAMERAS}, now)
            now += 0.1
        metrics = selector.flush()[0].as_metrics()
        self.assertEqual(metrics['fotogramas_en_zona'], 3)
        self.assertAlmostEqual(metrics['segundos_en_zona'], 0.2, places=3)
        self.assertEqual(metrics['camaras'], list(CAMERAS))

    def test_background_detector_without_candidates_still_tracks(self):
        """El detector por fondo no entrega lista de candidatas, solo una caja."""
        selector = BeltSelector(('camara_0',), missing_seconds=0.4, min_frames=2)
        now = 0.0
        for box in moving(200, 100, 3):
            position = PositionResult(True, 'fondo_calibrado', None, {}, box)
            selector.observe(frames(('camara_0',)),
                             {'camara_0': (QualityResult(True, (), METRICS), position)}, now)
            now += 0.05
        self.assertEqual(len(selector.flush()), 1)

    def test_active_count_is_visible_while_fruit_is_in_the_zone(self):
        selector = BeltSelector(CAMERAS, missing_seconds=0.4, min_frames=2)
        selector.observe(frames(), {c: result([(300, 300, 500, 500)]) for c in CAMERAS}, 0.0)
        self.assertEqual(selector.active_fruits, 1)

    def test_a_belt_too_fast_for_the_frame_rate_is_not_hidden(self):
        """Si la fruta salta más que el margen, se cuenta de más: hay que notarlo."""
        selector = BeltSelector(CAMERAS, missing_seconds=0.4, min_frames=2,
                                match_factor=0.2)
        now = 0.0
        for box in moving(100, 300, 4):
            selector.observe(frames(), {c: result([box]) for c in CAMERAS}, now)
            now += 0.05
        selector.flush()
        self.assertGreater(selector.discarded_short, 1)

    def test_constructor_validates_its_arguments(self):
        for kwargs in ({'cameras': ()}, {'cameras': CAMERAS, 'missing_seconds': 0},
                       {'cameras': CAMERAS, 'min_frames': 0}):
            with self.assertRaises(ValueError):
                BeltSelector(**kwargs)


class DiagnosticSummaryTests(unittest.TestCase):
    def test_passage_length_is_the_headline_number(self):
        summary = summarise([4, 6, 9], 19, 30, {}, 0, 0)
        self.assertEqual(summary['fotogramas_por_fruta']['mediana'], 6)
        self.assertEqual(summary['frutas_seguidas'], 3)
        self.assertAlmostEqual(summary['tasa_deteccion'], 0.6333, places=3)

    def test_short_passages_are_called_out_before_tuning_the_detector(self):
        notes = advice(summarise([2, 3, 3], 8, 30, {}, 0, 0))
        self.assertTrue(any('fotogramas en mediana' in note for note in notes))

    def test_blurry_frames_point_at_exposure_not_the_model(self):
        notes = advice(summarise([8, 9], 20, 30, {'imagen_borrosa': 12}, 0, 0))
        self.assertTrue(any('exposicion' in note for note in notes))

    def test_ambiguous_events_are_surfaced(self):
        notes = advice(summarise([8, 9], 25, 30, {}, 2, 0))
        self.assertTrue(any('ambiguas' in note or 'asociar' in note for note in notes))

    def test_clean_run_produces_no_false_alarms(self):
        self.assertEqual(advice(summarise([12, 14, 13], 29, 30, {}, 0, 0)), [])

    def test_empty_run_does_not_divide_by_zero(self):
        summary = summarise([], 0, 0, {}, 0, 0)
        self.assertEqual(summary['tasa_deteccion'], 0.0)
        self.assertNotIn('fotogramas_por_fruta', summary)


if __name__ == '__main__':
    unittest.main()


class TrackerPredictionTests(unittest.TestCase):
    """El seguidor debe emparejar contra la posición predicha, no la última vista."""

    def test_fruit_moving_further_than_the_old_margin_keeps_its_identity(self):
        from src.tracker import FruitTracker
        tracker = FruitTracker(missing_seconds=0.4, match_factor=1.2)
        identifiers = set()
        now = 0.0
        for box in moving(100, 150, 5):
            for track, _ in tracker.update([box], now):
                identifiers.add(track.track_id)
            now += 0.05
        self.assertEqual(len(identifiers), 1)

    def test_velocity_is_estimated_from_the_fruit_itself(self):
        from src.tracker import FruitTracker
        tracker = FruitTracker(missing_seconds=0.4, match_factor=1.2)
        now = 0.0
        for box in moving(100, 100, 4):
            tracker.update([box], now)
            now += 0.1
        track = next(iter(tracker.tracks.values()))
        # 100 px cada 0.1 s = 1000 px/s hacia la derecha, sin componente vertical.
        self.assertAlmostEqual(track.velocity[0], 1000.0, delta=1.0)
        self.assertAlmostEqual(track.velocity[1], 0.0, delta=1.0)

    def test_prediction_covers_a_frame_where_the_fruit_was_not_detected(self):
        from src.tracker import FruitTracker
        tracker = FruitTracker(missing_seconds=0.4, match_factor=0.6)
        now = 0.0
        boxes = moving(100, 100, 3)
        for box in boxes:
            tracker.update([box], now)
            now += 0.05
        # Hueco de un fotograma: la fruta reaparece 200 px más adelante.
        now += 0.05
        after = moving(100 + 100 * 4, 0, 1)[0]
        assignments = tracker.update([after], now)
        self.assertEqual(len(tracker.tracks), 1)
        self.assertEqual(assignments[0][0].track_id, 1)

    def test_static_fruit_behaviour_is_unchanged(self):
        """El flujo de una naranja quieta usa el margen original."""
        from src.tracker import DEFAULT_MATCH_FACTOR, FruitTracker
        self.assertEqual(FruitTracker().match_factor, DEFAULT_MATCH_FACTOR)
        tracker = FruitTracker()
        tracker.update([(300, 300, 500, 500)], 0.0)
        tracker.update([(310, 300, 510, 500)], 0.1)
        self.assertEqual(len(tracker.tracks), 1)

    def test_tracker_validates_its_arguments(self):
        from src.tracker import FruitTracker
        for kwargs in ({'missing_seconds': 0}, {'match_factor': 0}, {'smoothing': 0},
                       {'smoothing': 1.5}):
            with self.assertRaises(ValueError):
                FruitTracker(**kwargs)


class VideoDiagnosticTests(unittest.TestCase):
    """El diagnóstico debe leer un video real y contar las frutas que pasaron."""

    def test_counts_fruit_in_a_synthetic_belt_video(self):
        import tempfile
        from pathlib import Path
        import cv2
        import numpy as np
        from src.config import CaptureConfig
        from src.diagnostico_cinta import run_video

        with tempfile.TemporaryDirectory() as temp:
            video = Path(temp) / 'cinta.mp4'
            writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*'mp4v'),
                                     30.0, (1280, 720))
            self.assertTrue(writer.isOpened())
            positions = []
            # Dos naranjas cruzando la zona, separadas por un hueco.
            for fruit in range(2):
                for step in range(10):
                    frame = np.full((720, 1280, 3), 200, dtype=np.uint8)
                    x = 300 + step * 60
                    cv2.circle(frame, (x, 360), 110, (40, 140, 240), -1)
                    positions.append((x - 110, 250, x + 110, 470))
                    writer.write(frame)
                for _ in range(20):
                    writer.write(np.full((720, 1280, 3), 200, dtype=np.uint8))
                    positions.append(None)
            writer.release()

            index = {'value': 0}

            class CircleDetector:
                """Detector simulado: devuelve el círculo que dibujamos."""

                def __call__(self, image, reference, config, manual_confirmed=False):
                    box = positions[index['value']] if index['value'] < len(positions) else None
                    index['value'] += 1
                    if box is None:
                        return PositionResult(False, 'yolo', 'fruta_ausente',
                                              {'frutas_detectadas': 0})
                    return PositionResult(True, 'yolo', None, {'frutas_detectadas': 1},
                                          box, ((box, 0.9),))

            summary = run_video(video, CircleDetector(),
                                CaptureConfig(roi=(0, 0, 1, 1), multi_fruit=True),
                                min_frames=2, missing_seconds=0.4)

        self.assertEqual(summary['frutas_seguidas'], 2)
        self.assertEqual(summary['fotogramas_por_fruta']['mediana'], 10)
        self.assertEqual(summary['fotogramas_con_deteccion'], 20)
        self.assertEqual(summary['fotogramas_analizados'], 60)
        self.assertEqual(summary['eventos_con_vistas_ambiguas'], 0)
