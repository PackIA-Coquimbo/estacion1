"""Envío a E5: imágenes opcionales de trazabilidad, acuse y reintentos.

E5 **no** reenvía a E2: su guía dice que la imagen es opcional y que ese flujo no
reemplaza el mecanismo de E1 hacia E2. Por eso el modo por defecto sube una sola
vista. `todas` existe para cuando se quiera la trazabilidad completa en E5, que
acepta varias imágenes por fruta (clave de duplicado: id_fruta + sha256).
"""

import json
from pathlib import Path
import tempfile
import unittest

from src.capture_cycle import CAMERAS
from src.cycle_output import prepare_capture, snapshot
from src.send_e5 import drain

from test_capture_cycle import CONFIGS, selected_cycle

BASE = 'http://192.168.0.10:8000'


class Recorder:
    """Captura lo que el emisor manda a E5, sin red."""

    def __init__(self, image_status=201, image_body=None, json_body=None,
                 fail_cameras=()):
        self.messages = []
        self.photos = []
        self.image_status = image_status
        self.image_body = {'ok': True} if image_body is None else image_body
        self.json_body = {'ok': True} if json_body is None else json_body
        self.fail_cameras = set(fail_cameras)

    def json_sender(self, url, message, timeout):
        self.messages.append(message)
        return 201, self.json_body

    def image_sender(self, url, lot, fruit, name, data, timeout, camera=None):
        if camera in self.fail_cameras:
            self.fail_cameras.discard(camera)
            raise TimeoutError(f'E5 perdió la vista {camera}')
        self.photos.append({'lote': lot, 'fruta': fruit, 'nombre': name,
                            'camara': camera, 'bytes': len(data)})
        return self.image_status, self.image_body

    @property
    def kwargs(self):
        return {'json_sender': self.json_sender, 'image_sender': self.image_sender}


def staged(root):
    """Una captura completa de tres vistas, lista para enviar."""
    prepare_capture(snapshot(selected_cycle(), CONFIGS, 'test'), root / 'out',
                    root / 'evidence', clock=lambda: 3.1)
    return root / 'out'


def receipt(outbox):
    records = list((Path(outbox) / '.e5_receipts').glob('*.json'))
    assert len(records) == 1, records
    return json.loads(records[0].read_text(encoding='utf-8'))


class ThreeViewTests(unittest.TestCase):
    def test_one_photo_per_camera_is_sent(self):
        with tempfile.TemporaryDirectory() as temporary:
            outbox = staged(Path(temporary))
            recorder = Recorder()
            drain(outbox, 'L1', BASE, views='todas', **recorder.kwargs)
        self.assertEqual(len(recorder.photos), 3)
        self.assertEqual(sorted(photo['camara'] for photo in recorder.photos),
                         sorted(CAMERAS))

    def test_the_fruit_is_registered_only_once_for_three_photos(self):
        """Tres vistas son una fruta, no tres frutas."""
        with tempfile.TemporaryDirectory() as temporary:
            outbox = staged(Path(temporary))
            recorder = Recorder()
            sent = drain(outbox, 'L1', BASE, views='todas', **recorder.kwargs)
        self.assertEqual(len(recorder.messages), 1)
        self.assertEqual(sent, 1)

    def test_each_photo_carries_its_camera_so_e2_can_tell_them_apart(self):
        with tempfile.TemporaryDirectory() as temporary:
            outbox = staged(Path(temporary))
            recorder = Recorder()
            drain(outbox, 'L1', BASE, views='todas', **recorder.kwargs)
        for photo in recorder.photos:
            self.assertIn(photo['camara'], CAMERAS)
            self.assertEqual(photo['lote'], 'L1')
            self.assertGreater(photo['bytes'], 0)

    def test_running_again_sends_nothing(self):
        with tempfile.TemporaryDirectory() as temporary:
            outbox = staged(Path(temporary))
            recorder = Recorder()
            drain(outbox, 'L1', BASE, **recorder.kwargs)
            drain(outbox, 'L1', BASE, views='todas', **recorder.kwargs)
        self.assertEqual(len(recorder.photos), 3)
        self.assertEqual(len(recorder.messages), 1)

    def test_a_view_lost_midway_is_retried_and_the_others_are_not_resent(self):
        """Un corte en la vista 2 no debe reenviar la 1 ya aceptada."""
        with tempfile.TemporaryDirectory() as temporary:
            outbox = staged(Path(temporary))
            recorder = Recorder(fail_cameras={CAMERAS[1]})
            with self.assertRaises(TimeoutError):
                drain(outbox, 'L1', BASE, views='todas', **recorder.kwargs)
            delivered_first = [photo['camara'] for photo in recorder.photos]
            drain(outbox, 'L1', BASE, views='todas', **recorder.kwargs)
        self.assertEqual(delivered_first, [CAMERAS[0]])
        # La cámara 0 se envió una sola vez en total.
        self.assertEqual(sum(1 for photo in recorder.photos
                             if photo['camara'] == CAMERAS[0]), 1)
        self.assertEqual(sorted(photo['camara'] for photo in recorder.photos),
                         sorted(CAMERAS))

    def test_progress_is_recorded_view_by_view(self):
        with tempfile.TemporaryDirectory() as temporary:
            outbox = staged(Path(temporary))
            recorder = Recorder(fail_cameras={CAMERAS[2]})
            with self.assertRaises(TimeoutError):
                drain(outbox, 'L1', BASE, views='todas', **recorder.kwargs)
            record = receipt(outbox)
        self.assertTrue(record['vistas'][CAMERAS[0]]['enviada'])
        self.assertTrue(record['vistas'][CAMERAS[1]]['enviada'])
        self.assertFalse(record['vistas'][CAMERAS[2]]['enviada'])

    def test_best_only_mode_still_sends_a_single_view(self):
        with tempfile.TemporaryDirectory() as temporary:
            outbox = staged(Path(temporary))
            recorder = Recorder()
            drain(outbox, 'L1', BASE, views='mejor', **recorder.kwargs)
        self.assertEqual(len(recorder.photos), 1)

    def test_widening_from_best_to_all_sends_the_missing_views_only(self):
        """Si se empezó con 'mejor', al pasar a 'todas' faltan dos, no tres."""
        with tempfile.TemporaryDirectory() as temporary:
            outbox = staged(Path(temporary))
            recorder = Recorder()
            drain(outbox, 'L1', BASE, views='mejor', **recorder.kwargs)
            first = recorder.photos[0]['camara']
            drain(outbox, 'L1', BASE, views='todas', **recorder.kwargs)
        self.assertEqual(len(recorder.photos), 3)
        self.assertEqual(sum(1 for photo in recorder.photos
                             if photo['camara'] == first), 1)

    def test_an_unknown_view_mode_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            outbox = staged(Path(temporary))
            with self.assertRaises(ValueError):
                drain(outbox, 'L1', BASE, views='alguna', **Recorder().kwargs)

    def test_the_default_sends_a_single_view_because_e5_does_not_relay(self):
        """E5 no reenvía a E2 y conserva solo 500 imágenes: una por fruta basta."""
        with tempfile.TemporaryDirectory() as temporary:
            outbox = staged(Path(temporary))
            recorder = Recorder()
            drain(outbox, 'L1', BASE, **recorder.kwargs)
        self.assertEqual(len(recorder.photos), 1)


class AcknowledgementTests(unittest.TestCase):
    """E5 confirma recepción; no clasifica. El acuse puede ser mínimo."""

    def test_a_bare_ok_is_accepted(self):
        with tempfile.TemporaryDirectory() as temporary:
            outbox = staged(Path(temporary))
            recorder = Recorder(image_status=200, image_body={'ok': True},
                                json_body={'ok': True})
            self.assertEqual(drain(outbox, 'L1', BASE, views='todas',
                                   **recorder.kwargs), 1)
        self.assertEqual(len(recorder.photos), 3)

    def test_accepted_is_a_valid_acknowledgement(self):
        with tempfile.TemporaryDirectory() as temporary:
            outbox = staged(Path(temporary))
            recorder = Recorder(image_status=202)
            self.assertEqual(drain(outbox, 'L1', BASE, views='todas',
                                   **recorder.kwargs), 1)

    def test_an_error_status_names_the_camera_and_what_to_ask_e5(self):
        with tempfile.TemporaryDirectory() as temporary:
            outbox = staged(Path(temporary))
            recorder = Recorder(image_status=409)
            with self.assertRaises(ValueError) as caught:
                drain(outbox, 'L1', BASE, views='todas', **recorder.kwargs)
        message = str(caught.exception)
        self.assertIn('409', message)
        self.assertIn('404', message)

    def test_an_acknowledgement_for_another_fruit_is_rejected(self):
        """Si E5 confunde frutas, es peor dejarlo pasar que fallar."""
        with tempfile.TemporaryDirectory() as temporary:
            outbox = staged(Path(temporary))
            recorder = Recorder(image_body={'id_fruta': 'N999'})
            with self.assertRaisesRegex(ValueError, 'identidad'):
                drain(outbox, 'L1', BASE, views='todas', **recorder.kwargs)


class LegacyReceiptTests(unittest.TestCase):
    def test_an_old_single_image_receipt_is_migrated_not_resent(self):
        """Comprobantes del formato anterior no deben reenviar lo ya subido."""
        with tempfile.TemporaryDirectory() as temporary:
            outbox = staged(Path(temporary))
            recorder = Recorder()
            drain(outbox, 'L1', BASE, views='mejor', **recorder.kwargs)
            already = recorder.photos[0]['camara']
            record_path = next((Path(outbox) / '.e5_receipts').glob('*.json'))
            old = json.loads(record_path.read_text(encoding='utf-8'))
            legacy = {'message': old['message'], 'capture_id': old['capture_id'],
                      'json_sent': True, 'image_sent': True,
                      'image_sha256': old['vistas'][already]['sha256']}
            record_path.write_text(json.dumps(legacy), encoding='utf-8')

            drain(outbox, 'L1', BASE, views='todas', **recorder.kwargs)
        self.assertEqual(len(recorder.photos), 3)
        self.assertEqual(sum(1 for photo in recorder.photos
                             if photo['camara'] == already), 1)
        self.assertEqual(len(recorder.messages), 1)


if __name__ == '__main__':
    unittest.main()
