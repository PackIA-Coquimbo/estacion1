"""Entrega a E5 según su contrato actual (lote activo, id_fruta único en su base).

Estas pruebas hablan HTTP de verdad con `src.e5_simulado`, que imita la API de
estacion5. Cubren los dos cambios de E5 que habrían hecho fallar todos los
envíos: el lote que responde es el suyo, y un id_fruta repetido de otra sesión
se rechaza con 409.
"""

import json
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


class ErroresE5Tests(unittest.TestCase):
    """Errores de E1 a E5 (POST /api/v1/ingest/e1/error, guía de E5 del 15-dic)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.raiz = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def reporter(self, url, **kwargs):
        from src.e5_errores import ErrorReporter
        r = ErrorReporter(self.raiz / 'out', url, timeout=1., log=lambda *_: None, **kwargs)
        return r

    def test_el_error_llega_con_el_contrato_de_e5(self):
        e5 = E5Local(self.raiz / 'e5'); self.addCleanup(e5.cerrar)
        r = self.reporter(e5.url)
        self.assertTrue(r.report('captura_incompleta', 'Captura incompleta de N001 (camara_1: fruta ausente)',
                                 'alerta', id_fruta='L-N001', detalle={'id_captura': 'c1'}))
        r.flush()
        self.assertEqual(r.pendientes_count(), 0)
        (error,) = e5.estado.errores
        self.assertEqual(error['tipo'], 'captura_incompleta')
        self.assertEqual(error['id_fruta'], 'L-N001')
        self.assertIn('+00:00', error['timestamp'])  # con zona horaria, como exige E5

    def test_el_mismo_error_no_se_repite_en_cada_ciclo(self):
        r = self.reporter('http://127.0.0.1:1')
        self.assertTrue(r.report('camara_no_disponible', 'La cámara camara_1 dejó de entregar imagen', 'falla', clave='camara_1'))
        for _ in range(50):
            self.assertFalse(r.report('camara_no_disponible', 'La cámara camara_1 dejó de entregar imagen', 'falla', clave='camara_1'))
        # Si cambia el motivo, sí se informa.
        self.assertTrue(r.report('camara_no_disponible', 'La cámara camara_1 entrega imagen negra', 'falla', clave='camara_1'))
        self.assertEqual(r.pendientes_count(), 2)

    def test_con_e5_caida_queda_en_cola_y_sale_al_volver(self):
        libre = socket.socket(); libre.bind(('127.0.0.1', 0)); puerto = libre.getsockname()[1]; libre.close()
        r = self.reporter(f'http://127.0.0.1:{puerto}')
        r.report('captura_error', 'El ciclo de captura de N004 terminó con error', 'falla')
        r.flush()
        self.assertEqual(r.pendientes_count(), 1)
        # E5 vuelve (en otro puerto: se apunta el mismo reportero allá) y se envía una sola vez.
        e5 = E5Local(self.raiz / 'e5'); self.addCleanup(e5.cerrar)
        r.base_url = e5.url
        r.flush(); r.flush()
        self.assertEqual(r.pendientes_count(), 0)
        self.assertEqual(len(e5.estado.errores), 1)

    def test_reenviar_el_mismo_archivo_es_duplicado_no_otro_error(self):
        e5 = E5Local(self.raiz / 'e5'); self.addCleanup(e5.cerrar)
        from src.e5_errores import crear_error
        from src.send_e5 import post_error
        error = crear_error('otro', 'prueba')
        self.assertFalse(post_error(e5.url, error)[1]['duplicado'])
        self.assertTrue(post_error(e5.url, error)[1]['duplicado'])

    def test_un_error_mal_formado_no_se_reintenta_para_siempre(self):
        e5 = E5Local(self.raiz / 'e5'); self.addCleanup(e5.cerrar)
        r = self.reporter(e5.url)
        r.report('otro', 'x')
        ruta = next(r.pendientes.glob('*.json'))
        malo = json.loads(ruta.read_text(encoding='utf-8')); malo['campo_raro'] = 1
        ruta.write_text(json.dumps(malo), encoding='utf-8')
        r.flush()
        self.assertEqual(r.pendientes_count(), 0)
        self.assertEqual(len(list(r.rechazados.glob('*.json'))), 1)

    def test_detalle_grande_se_resume_bajo_4_kib(self):
        from src.e5_errores import crear_error
        error = crear_error('otro', 'x', detalle={'motivos': {f'k{i}': 'y' * 200 for i in range(60)}, 'id_captura': 'c'})
        self.assertLessEqual(len(json.dumps(error['detalle'], ensure_ascii=False).encode()), 4096)

    def test_tipos_y_mensajes_fuera_de_contrato_no_se_envian(self):
        from src.e5_errores import crear_error
        with self.assertRaises(ValueError):
            crear_error('camara_rota', 'x')
        self.assertEqual(len(crear_error('otro', 'a' * 500)['mensaje']), 300)

    def test_el_lanzador_informa_si_no_hay_camaras(self):
        e5 = E5Local(self.raiz / 'e5'); self.addCleanup(e5.cerrar)
        from src.windows_camera_launcher import informar_camaras_a_e5
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()):
            informar_camaras_a_e5(['--enviar-e5', e5.url, '--output', str(self.raiz / 'out')],
                                  'Se detectaron 1 cámaras; se necesitan al menos 2.')
        (error,) = e5.estado.errores
        self.assertEqual((error['tipo'], error['severidad']), ('camara_no_disponible', 'falla'))
