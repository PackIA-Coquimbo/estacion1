import json
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src.capture_cycle import CAMERAS
from src.cycle_output import prepare_capture, snapshot
from src.send_e5 import drain, post_image, post_json
from test_capture_cycle import CONFIGS, selected_cycle


class E5SenderTests(unittest.TestCase):
    def test_http_payload_matches_e5_json_and_multipart_contract(self):
        requests = []

        class Response(BytesIO):
            status = 201

        def fake_urlopen(request, timeout):
            requests.append((request, timeout))
            return Response(b'{"estacion":"E1","id_lote":"L1","id_fruta":"N001"}')

        message = {'id_lote': 'L1', 'id_fruta': 'N001', 'estacion': 'E1',
                   'timestamp': '2026-12-04T12:00:00Z',
                   'datos': {'validez_imagen': True, 'estado_captura': 'aceptada',
                             'posicion_correcta': True}}
        # Conexión directa, sin el proxy de Windows: se intercepta ese abridor.
        with patch('src.send_e5._DIRECT.open', side_effect=fake_urlopen):
            post_json('http://localhost:8000', message, 3)
            post_image('http://localhost:8000', 'L1', 'N001', 'foto.jpg',
                       b'\xff\xd8\xff\xd9', 3)
        self.assertEqual(json.loads(requests[0][0].data), message)
        self.assertEqual(requests[0][0].full_url, 'http://localhost:8000/api/v1/ingest/e1')
        image_request = requests[1][0]
        self.assertEqual(image_request.full_url, 'http://localhost:8000/api/v1/ingest/e1/imagen')
        for field in (b'name="id_lote"', b'name="id_fruta"', b'name="imagen"',
                      b'filename="foto.jpg"', b'\xff\xd8\xff\xd9'):
            self.assertIn(field, image_request.data)

    def test_retries_frozen_message_and_image_without_duplicate_registration(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            prepare_capture(snapshot(selected_cycle(), CONFIGS, 'test'), root/'out', root/'evidence',
                            clock=lambda: 3.1)
            messages, photos = [], []
            fail_json, fail_image = [True], [True]

            def json_sender(url, message, timeout):
                messages.append(json.loads(json.dumps(message)))
                if fail_json[0]:
                    fail_json[0] = False
                    raise TimeoutError('respuesta E5 perdida')
                # Como E5 real: responde con SU lote activo y el id único de E1.
                return 201, {'estacion': 'E1', 'id_lote': 'LOTE-E5', 'id_fruta': 'L1-N001'}

            def image_sender(url, lot, fruit, name, data, timeout, camera=None):
                photos.append((lot, fruit, name, data))
                if fail_image[0]:
                    fail_image[0] = False
                    raise TimeoutError('imagen E5 pendiente')
                return 201, {'duplicado': True}

            # 'mejor' mantiene esta prueba enfocada en el congelado del paquete
            # entre reintentos; las tres vistas se cubren aparte.
            kwargs = {'json_sender': json_sender, 'image_sender': image_sender,
                      'views': 'mejor'}
            for _ in range(2):
                with self.assertRaises(TimeoutError):
                    drain(root/'out', 'L1', 'http://localhost:8000', **kwargs)
            self.assertEqual(drain(root/'out', 'L1', 'http://localhost:8000', **kwargs), 0)
            self.assertEqual(drain(root/'out', 'L1', 'http://localhost:8000', **kwargs), 0)
            self.assertEqual(len(messages), 2)
            self.assertEqual(messages[0], messages[1])
            self.assertEqual(messages[0]['datos'], {'validez_imagen': True,
                             'estado_captura': 'aceptada', 'posicion_correcta': True})
            self.assertEqual(len(photos), 2)
            self.assertEqual(photos[0], photos[1])
            records = list((root/'out'/'.e5_receipts').glob('*.json'))
            self.assertEqual(len(records), 1)
            vistas = json.loads(records[0].read_text())['vistas']
            self.assertEqual(len(vistas), 1)
            self.assertTrue(next(iter(vistas.values()))['enviada'])

    def test_incomplete_cycle_is_not_registered(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            result = prepare_capture(snapshot(selected_cycle(CAMERAS[:2]), CONFIGS, 'test'),
                                     root/'out', root/'evidence', clock=lambda: 3.1)
            self.assertFalse(result['capture_complete'])
            self.assertEqual(drain(root/'out', 'L1', 'http://localhost:8000',
                                   json_sender=lambda *_: self.fail('Unready was sent')), 0)

    def test_e5_is_reached_directly_even_with_a_system_proxy(self):
        """Python toma el proxy de Windows incluso para la red local.

        Así fue como el envío al E5 simulado (127.0.0.1) no llegaba: con un
        proxy configurado, la conexión no salía nunca hacia E5.
        """
        from urllib.request import ProxyHandler
        from src import send_e5
        with patch.dict('os.environ', {'http_proxy': 'http://127.0.0.1:9',
                                       'HTTP_PROXY': 'http://127.0.0.1:9'}):
            activos = [h.proxies for h in send_e5._DIRECT.handlers
                       if isinstance(h, ProxyHandler) and h.proxies]
        self.assertEqual(activos, [])

    def test_unreachable_e5_names_the_address(self):
        from src.send_e5 import E5Unreachable
        with self.assertRaisesRegex(E5Unreachable, r'no se conecta a 127\.0\.0\.1:1 '):
            post_json('http://127.0.0.1:1', {}, 2)

    def test_rejects_unexpected_e5_identity_and_preserves_pending_message(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            prepare_capture(snapshot(selected_cycle(), CONFIGS, 'test'), root/'out', root/'evidence',
                            clock=lambda: 3.1)
            with self.assertRaisesRegex(ValueError, 'identidad'):
                drain(root/'out', 'L1', 'http://localhost:8000', upload_image=False,
                      json_sender=lambda *_: (201, {'estacion': 'E1', 'id_lote': 'L1',
                                                    'id_fruta': 'N002'}))
            record = next((root/'out'/'.e5_receipts').glob('*.json'))
            self.assertFalse(json.loads(record.read_text())['json_sent'])


if __name__ == '__main__':
    unittest.main()
