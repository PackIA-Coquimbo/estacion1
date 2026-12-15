"""Entrega a E5 según su contrato actual (lote activo, id_fruta único en su base).

Estas pruebas hablan HTTP de verdad con `src.e5_simulado`, que imita la API de
estacion5. Cubren los dos cambios de E5 que habrían hecho fallar todos los
envíos: el lote que responde es el suyo, y un id_fruta repetido de otra sesión
se rechaza con 409.
"""

import socket
import tempfile
import threading
import time
from pathlib import Path
import unittest
from urllib.request import Request, urlopen

from src import e5_simulado
from src.cycle_output import prepare_capture, snapshot
from src.send_e5 import E5Rejected, drain, e5_fruit_id
from src.timed_capture import E5Sender, e5_reachability
from tests.test_capture_cycle import CONFIGS, selected_cycle


class E5Local:
    def __init__(self, carpeta, lote_activo=True):
        self.estado = e5_simulado.EstadoE5(carpeta, lote_activo=lote_activo)
        self.servidor = e5_simulado.ThreadingHTTPServer(
            ('127.0.0.1', 0), e5_simulado.handler_para(self.estado))
        self.url = f'http://127.0.0.1:{self.servidor.server_address[1]}'
        threading.Thread(target=self.servidor.serve_forever, daemon=True).start()

    def iniciar_lote(self):
        urlopen(Request(self.url + '/api/v1/lotes', method='POST')).read()

    def cerrar(self):
        self.servidor.shutdown()
        self.servidor.server_close()


class EntregaE5Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.raiz = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def captura(self, lote='Lote_A'):
        cycle = selected_cycle()
        cycle.lot_id = lote
        prepare_capture(snapshot(cycle, CONFIGS, 'test'), self.raiz / 'out',
                        self.raiz / 'ev', clock=lambda: 3.1)
        return lote

    @staticmethod
    def fotos_recibidas(e5):
        return (sum(len(r['fotos']) for r in e5.estado.frutas.values())
                + e5.estado.duplicados)

    def e5(self, **kwargs):
        e5 = E5Local(self.raiz / 'e5', **kwargs)
        self.addCleanup(e5.cerrar)
        return e5

    def test_id_de_fruta_unico_entre_sesiones(self):
        self.assertNotEqual(e5_fruit_id('Lote_20261215_093012', 'N001'),
                            e5_fruit_id('Lote_20261215_101500', 'N001'))

    def test_envio_completo_con_lote_de_e5_y_sin_duplicados(self):
        e5 = self.e5()
        lote = self.captura()
        self.assertEqual(drain(self.raiz / 'out', lote, e5.url, views='todas'), 1)
        recibidas = self.fotos_recibidas(e5)
        # Una foto por cámara. (Las imágenes de ejemplo son iguales en todas
        # las cámaras, así que E5 marca las repetidas: por eso se cuentan todas.)
        self.assertEqual(recibidas, len(CONFIGS))
        self.assertEqual(drain(self.raiz / 'out', lote, e5.url, views='todas'), 0)
        self.assertEqual(self.fotos_recibidas(e5), recibidas)  # nada se reenvía
        frutas = e5.estado.frutas
        self.assertEqual(list(frutas), [f'{lote}-N001'])
        # E5 guardó todo bajo su lote activo, no el de la estación.
        self.assertTrue(frutas[f'{lote}-N001']['lote'].startswith('LOTE-SIM'))

    def test_sin_lote_activo_el_error_dice_que_hacer(self):
        e5 = self.e5(lote_activo=False)
        lote = self.captura()
        with self.assertRaises(E5Rejected) as caso:
            drain(self.raiz / 'out', lote, e5.url, views='todas')
        self.assertEqual(caso.exception.status, 409)
        self.assertIn('lote activo', str(caso.exception))

    def test_tras_iniciar_el_lote_se_envia_lo_pendiente(self):
        e5 = self.e5(lote_activo=False)
        lote = self.captura()
        with self.assertRaises(E5Rejected):
            drain(self.raiz / 'out', lote, e5.url, views='todas')
        e5.iniciar_lote()
        self.assertEqual(drain(self.raiz / 'out', lote, e5.url, views='todas'), 1)
        self.assertEqual(self.fotos_recibidas(e5), len(CONFIGS))

    def test_el_enviador_reintenta_solo(self):
        e5 = self.e5(lote_activo=False)
        lote = self.captura()
        avisos = []
        sender = E5Sender(self.raiz / 'out', e5.url, 2., 'todas', retry_every=.2,
                          log=avisos.append)
        sender.nudge(lote)
        time.sleep(.6)
        self.assertIn('reintentando', sender.status())
        e5.iniciar_lote()
        limite = time.monotonic() + 5
        while sender.sent == 0 and time.monotonic() < limite:
            time.sleep(.05)
        sender.close()
        self.assertEqual(sender.sent, 1)
        self.assertEqual(sender.status(), 'E5: 1 enviadas')
        self.assertTrue(any('lote activo' in a for a in avisos))
        self.assertTrue(any('volvió a responder' in a for a in avisos))

    def test_e2_puede_listar_y_descargar_lo_que_envio_e1(self):
        """E2 saca las fotos de E5 con GET /api/v1/imagenes-e1 (código de estacion2)."""
        import json
        e5 = self.e5()
        lote = self.captura()
        drain(self.raiz / 'out', lote, e5.url, views='todas')
        lista = json.load(urlopen(e5.url + '/api/v1/imagenes-e1?limit=20'))
        self.assertEqual({i['id_fruta'] for i in lista['imagenes']}, {f'{lote}-N001'})
        for clave in ('id_imagen', 'id_lote', 'id_fruta', 'mime_type', 'size_bytes', 'recibida_en', 'url'):
            self.assertIn(clave, lista['imagenes'][0])
        foto = urlopen(e5.url + lista['imagenes'][0]['url']).read()
        self.assertTrue(foto.startswith(b'\xff\xd8\xff'))

    def test_aviso_de_arranque(self):
        e5 = self.e5()
        self.assertIn('E5 responde', e5_reachability(e5.url))
        libre = socket.socket(); libre.bind(('127.0.0.1', 0))
        puerto = libre.getsockname()[1]; libre.close()
        self.assertIn('AVISO', e5_reachability(f'http://127.0.0.1:{puerto}', timeout=.5))


class E5SimuladoTests(unittest.TestCase):
    """El simulado debe rechazar lo mismo que E5 real, o las pruebas mienten."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.e5 = e5_simulado.EstadoE5(self.tmp.name)

    def registro(self, fruta='L-N001'):
        return {'id_lote': 'X', 'id_fruta': fruta, 'estacion': 'E1',
                'timestamp': '2026-12-15T12:00:00+00:00',
                'datos': {'validez_imagen': True, 'estado_captura': 'aceptada',
                          'posicion_correcta': True}}

    def test_foto_sin_registro_previo_es_404(self):
        codigo, _ = self.e5.foto({'id_fruta': 'L-N001'}, ('image/jpeg', b'\xff\xd8\xff' + b'x' * 10))
        self.assertEqual(codigo, 404)

    def test_mismo_id_en_otro_lote_es_409(self):
        self.assertEqual(self.e5.registrar(self.registro())[0], 201)
        self.e5.nuevo_lote()
        time.sleep(1.1)  # el nombre del lote simulado lleva la hora en segundos
        self.e5.nuevo_lote()
        self.assertEqual(self.e5.registrar({**self.registro(), 'timestamp': '2026-12-15T12:00:01+00:00'})[0], 409)

    def test_foto_repetida_se_marca_duplicada(self):
        self.e5.registrar(self.registro())
        foto = ('image/jpeg', b'\xff\xd8\xff' + b'x' * 10)
        self.assertFalse(self.e5.foto({'id_fruta': 'L-N001', 'camara': 'camara_0'}, foto)[1]['duplicado'])
        self.assertTrue(self.e5.foto({'id_fruta': 'L-N001', 'camara': 'camara_0'}, foto)[1]['duplicado'])
        self.assertEqual(self.e5.duplicados, 1)

    def test_formato_no_admitido_es_415(self):
        self.e5.registrar(self.registro())
        self.assertEqual(self.e5.foto({'id_fruta': 'L-N001'}, ('image/gif', b'GIF89a'))[0], 415)


if __name__ == '__main__':
    unittest.main()
