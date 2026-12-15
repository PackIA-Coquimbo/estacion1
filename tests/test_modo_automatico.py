"""Modo automático: una captura por naranja, y nunca dos de la misma.

Dos niveles de prueba:

- El controlador, con relojes y observaciones falsas: rápido y exhaustivo.
- La estación completa (`timed_capture.live`) corriendo de verdad contra una
  cinta simulada: cámaras falsas que pintan naranjas, un YOLO falso que las
  "ve" por su color, y el envío a E5 contado al final. Es la única forma de
  probar el bucle real sin la sala, y es justo donde estaba el error: con la
  cinta detenida, la misma naranja se fotografiaba una y otra vez.
"""

from contextlib import redirect_stdout
import io
import math
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
import pytest

from src.async_capture import Frame
from src.auto_station import (BUSCANDO, CAPTURANDO, ESPERANDO_SALIDA, VERIFICANDO, AutoController,
                              Observation, PresenceWatcher, roi_sample,
                              spots_from_cycle)
from src.capture_cycle import CycleSettings
from src.config import CaptureConfig
from src.detector import PositionResult
from src.image_quality import QualityResult

CAMARAS = ('camara_0', 'camara_1')


# --------------------------------------------------------------------------
# Controlador
# --------------------------------------------------------------------------

class Reloj:
    def __init__(self):
        self.t = 0.

    def __call__(self):
        return self.t


def ctrl(**kwargs):
    reloj = Reloj()
    controlador = AutoController(CAMARAS, {c: .25 for c in CAMARAS}, clock=reloj, **kwargs)
    return controlador, reloj


def ver(controlador, reloj, cajas_por_camara, avance=.3):
    """Una ronda de observaciones: {cámara: [(cx, cy, conf), ...]}."""
    for camara, cajas in cajas_por_camara.items():
        reloj.t += avance
        controlador.observe(Observation(camara, reloj.t, tuple(cajas)))


def quieto(controlador, reloj, segundos=.6):
    muestra = np.zeros((48, 64), np.float32)
    pasos = int(segundos / .05)
    for _ in range(pasos):
        reloj.t += .05
        controlador.motion({c: muestra for c in CAMARAS})


def moviendo(controlador, reloj, cuadros=10):
    for i in range(cuadros):
        reloj.t += .05
        muestra = np.zeros((48, 64), np.float32)
        muestra[10:30, (i * 5) % 50:(i * 5) % 50 + 12] = 200.
        controlador.motion({c: muestra for c in CAMARAS})


EN_SU_LUGAR = {'camara_0': [(.5, .5, .6)], 'camara_1': [(.5, .5, .6)]}
VACIO = {'camara_0': [], 'camara_1': []}


class TestControlador:
    def test_naranja_presente_y_quieta_dispara(self):
        c, r = ctrl()
        ver(c, r, EN_SU_LUGAR)
        quieto(c, r)
        assert c.decide() == 'iniciar'
        assert c.state == CAPTURANDO

    def test_sin_naranja_no_dispara(self):
        c, r = ctrl()
        ver(c, r, VACIO)
        quieto(c, r, 3.)
        assert c.decide() is None

    def test_confianza_bajo_el_umbral_no_dispara(self):
        c, r = ctrl()
        ver(c, r, {'camara_0': [(.5, .5, .18)], 'camara_1': []})
        quieto(c, r)
        assert c.decide() is None

    def test_misma_naranja_quieta_no_se_vuelve_a_capturar(self):
        """El fallo reportado: cinta quieta, naranja quieta, capturas sin fin."""
        c, r = ctrl()
        ver(c, r, EN_SU_LUGAR)
        quieto(c, r)
        assert c.decide() == 'iniciar'
        assert c.cycle_finished(True) == 'siguiente'
        disparos = 0
        for _ in range(100):  # unos 60 s de la misma naranja ahí
            ver(c, r, EN_SU_LUGAR)
            quieto(c, r, .2)
            disparos += c.decide() == 'iniciar'
        assert disparos == 0
        assert c.state == ESPERANDO_SALIDA

    def test_un_fallo_suelto_de_yolo_no_cuenta_como_que_se_fue(self):
        c, r = ctrl()
        ver(c, r, EN_SU_LUGAR); quieto(c, r); c.decide(); c.cycle_finished(True)
        for _ in range(20):
            ver(c, r, {'camara_0': [], 'camara_1': [(.5, .5, .6)]})  # cámara 1 parpadea
            ver(c, r, EN_SU_LUGAR)
            c.decide()
        assert c.state == ESPERANDO_SALIDA

    def test_sacarla_con_la_mano_rearma_y_la_siguiente_se_captura(self):
        c, r = ctrl()
        ver(c, r, EN_SU_LUGAR); quieto(c, r); c.decide(); c.cycle_finished(True)
        ver(c, r, VACIO); ver(c, r, VACIO)
        c.decide()
        assert c.state == BUSCANDO
        ver(c, r, EN_SU_LUGAR)
        quieto(c, r)
        assert c.decide() == 'iniciar'

    def test_cinta_sin_huecos_la_naranja_corrida_basta(self):
        """La siguiente llega al mismo punto: nunca hay zona vacía."""
        c, r = ctrl()
        ver(c, r, EN_SU_LUGAR); quieto(c, r); c.decide(); c.cycle_finished(True)
        # En tránsito: la anterior va saliendo y la nueva entrando, ninguna en el lugar.
        ver(c, r, {'camara_0': [(.7, .5, .6), (.3, .5, .6)],
                   'camara_1': [(.72, .5, .6), (.28, .5, .6)]})
        # Llega la nueva y se detiene justo donde estaba la anterior.
        ver(c, r, EN_SU_LUGAR)
        c.decide()
        assert c.state == BUSCANDO
        quieto(c, r)
        ver(c, r, EN_SU_LUGAR)
        assert c.decide() == 'iniciar'

    def test_con_la_cinta_moviendose_basta_una_lectura_vacia(self):
        c, r = ctrl()
        ver(c, r, EN_SU_LUGAR); quieto(c, r); c.decide(); c.cycle_finished(True)
        moviendo(c, r)
        ver(c, r, VACIO)
        c.decide()
        assert c.state == BUSCANDO

    def test_parpadeo_de_luz_no_es_movimiento(self):
        c, r = ctrl()
        base = np.random.default_rng(1).uniform(50, 150, (48, 64)).astype(np.float32)
        for i in range(40):
            r.t += .05
            c.motion({cam: base + 15 * math.sin(i) for cam in CAMARAS})
        assert c.still_since is not None

    def test_si_nunca_queda_quieta_dispara_igual_tras_el_plazo(self):
        c, r = ctrl(presence_timeout=2.)
        ver(c, r, EN_SU_LUGAR)
        primera = None
        for paso in range(80):
            moviendo(c, r, 1)
            ver(c, r, {'camara_0': [(.5, .5, .6)]}, avance=.0)
            if c.decide() == 'iniciar':
                primera = paso
                break
        assert primera is not None

    def disparar(self):
        c, r = ctrl(max_attempts=3)
        ver(c, r, EN_SU_LUGAR); quieto(c, r)
        assert c.decide() == 'iniciar'
        return c, r

    def test_incompleta_con_la_naranja_aun_ahi_reintenta(self):
        c, r = self.disparar()
        assert c.cycle_finished(False, spots={'camara_0': (.5, .5)}) == 'verificar'
        assert c.state == VERIFICANDO
        ver(c, r, EN_SU_LUGAR); quieto(c, r, .2)
        assert c.decide() == 'reintentar'
        assert c.state == CAPTURANDO

    def test_incompleta_y_la_cinta_se_la_lleva_no_reintenta_en_vacio(self):
        """El fallo de la cinta real (15-dic): 26 de 196 naranjas se descartaron
        tras 3 intentos, y 51 de esos ciclos fotografiaron la cinta vacía."""
        c, r = self.disparar()
        assert c.cycle_finished(False, spots={'camara_0': (.5, .5)}) == 'verificar'
        ver(c, r, {'camara_0': [(.75, .5, .6)], 'camara_1': []})  # va saliendo
        assert c.decide() == 'descartar'
        # Ya se comprobó que se fue: a buscar la siguiente, sin esperar su salida.
        assert c.state == BUSCANDO

    def test_tras_descartar_porque_se_fue_la_siguiente_en_el_mismo_lugar_se_captura(self):
        """Si se esperaba a que 'saliera' de un lugar ya vacío, la siguiente
        naranja que llegaba a ese punto se tomaba por la anterior."""
        c, r = self.disparar()
        c.cycle_finished(False, spots={'camara_0': (.5, .5)})
        ver(c, r, VACIO, avance=.6); quieto(c, r, .2)
        assert c.decide() == 'descartar'
        ver(c, r, EN_SU_LUGAR); quieto(c, r)
        assert c.decide() == 'iniciar'

    def test_si_sigue_ahi_tras_tres_intentos_espera_que_salga(self):
        c, r = self.disparar()
        for _ in range(2):
            c.cycle_finished(False, spots={'camara_0': (.5, .5)})
            ver(c, r, EN_SU_LUGAR); quieto(c, r, .2); c.decide()
        assert c.cycle_finished(False, spots={'camara_0': (.5, .5)}) == 'descartar'
        assert c.attempts == 3
        assert c.state == ESPERANDO_SALIDA
        for _ in range(10):
            ver(c, r, EN_SU_LUGAR); quieto(c, r, .2)
            assert c.decide() is None  # misma naranja: no se vuelve a capturar

    def test_si_la_zona_queda_vacia_se_descarta_tras_el_plazo(self):
        c, r = self.disparar()
        c.cycle_finished(False, spots={'camara_0': (.5, .5), 'camara_1': (.5, .5)})
        ver(c, r, VACIO, avance=.6); quieto(c, r, .2)
        assert c.decide() == 'descartar'

    def test_nunca_mas_de_tres_intentos(self):
        c, r = self.disparar()
        for _ in range(2):
            assert c.cycle_finished(False, spots={'camara_0': (.5, .5)}) == 'verificar'
            ver(c, r, EN_SU_LUGAR); quieto(c, r, .2)
            assert c.decide() == 'reintentar'
        assert c.cycle_finished(False, spots={'camara_0': (.5, .5)}) == 'descartar'

    def test_sin_naranja_en_ninguna_camara_no_cuenta_como_fruta(self):
        c, r = self.disparar()
        assert c.cycle_finished(False, saw_fruit=False) == 'sin_naranja'
        assert c.attempts == 0

    def test_disparos_en_falso_seguidos_hacen_una_pausa(self):
        c, r = ctrl(phantom_cooldown=3.)
        for _ in range(2):
            c._arm(r()); ver(c, r, EN_SU_LUGAR); quieto(c, r)
            assert c.decide() == 'iniciar'
            assert c.cycle_finished(False, saw_fruit=False) == 'sin_naranja'
            ver(c, r, VACIO); ver(c, r, VACIO); c.decide()
        assert c.state == BUSCANDO
        ver(c, r, EN_SU_LUGAR); quieto(c, r)
        assert c.decide() is None          # en pausa
        r.t += 3.5; ver(c, r, EN_SU_LUGAR); quieto(c, r)
        assert c.decide() == 'iniciar'     # pasada la pausa, vuelve

    def test_el_lugar_de_la_foto_elegida_manda(self):
        """Si al disparar venía llegando, el lugar del disparo está corrido."""
        c, r = ctrl()
        ver(c, r, {'camara_0': [(.35, .5, .6)], 'camara_1': [(.35, .5, .6)]})
        quieto(c, r)
        c.decide()
        c.cycle_finished(True, spots={'camara_0': (.5, .5), 'camara_1': (.5, .5)})
        for _ in range(10):
            ver(c, r, EN_SU_LUGAR)
            c.decide()
        assert c.state == ESPERANDO_SALIDA

    def test_observaciones_viejas_no_cuentan(self):
        c, r = ctrl()
        r.t = 10.
        c._arm(10.)
        c.observe(Observation('camara_0', 9., ((.5, .5, .9),)))
        quieto(c, r)
        assert c.decide() is None

    @pytest.mark.parametrize('malo', [{'spot_radius': 0}, {'gone_checks': 0},
                                      {'max_attempts': 0}, {'sensitivity': 0},
                                      {'presence_timeout': 0}])
    def test_parametros_invalidos(self, malo):
        with pytest.raises(ValueError):
            ctrl(**malo)


def test_spots_from_cycle_usa_la_ultima_foto_valida():
    """La primera foto puede tener la naranja aún llegando; la última no."""
    from PIL import Image

    def candidata(indice, caja):
        return SimpleNamespace(ticket=SimpleNamespace(index=indice),
                               image=Image.new('RGB', (640, 480)),
                               position=SimpleNamespace(subject_bounds=caja))

    ciclo = SimpleNamespace(
        candidates={'camara_0': [candidata(1, (100, 190, 200, 290)),   # llegando
                                 candidata(9, (270, 190, 370, 290))]},  # detenida
        selected={'camara_0': candidata(1, (100, 190, 200, 290))})
    assert spots_from_cycle(ciclo) == {'camara_0': (0.5, 0.5)}
    assert spots_from_cycle(SimpleNamespace(candidates={}, selected=None)) == {}


def test_una_naranja_deslizandose_cuenta_como_movimiento():
    """Con el promedio de antes, esto pasaba como 'quieta' y se disparaba llegando."""
    c, r = ctrl()
    fondo = np.full((48, 64), 90., np.float32)
    for i in range(10):
        cuadro = fondo.copy()
        cuadro[18:30, 10 + i * 2:22 + i * 2] = 220.  # avanza 2 celdas por cuadro
        r.t += .05
        c.motion({cam: cuadro for cam in CAMARAS})
    assert c.still_since is None


def test_roi_sample_recorta_la_zona():
    imagen = np.zeros((480, 640, 3), np.uint8)
    imagen[:50] = 255  # "gente" arriba, fuera de la zona
    muestra = roi_sample(imagen, (.25, .2, .75, .8))
    assert muestra.shape == (48, 64)
    assert float(muestra.max()) == 0.


class TestPresenceWatcher:
    def test_pausa_espera_la_inferencia_en_curso(self):
        """YOLO no admite dos hilos: el ciclo no puede arrancar a mitad de una lectura."""
        dentro = {'n': 0, 'max': 0}

        def detector(image, reference, config):
            dentro['n'] += 1
            dentro['max'] = max(dentro['max'], dentro['n'])
            time.sleep(.15)
            dentro['n'] -= 1
            return PositionResult(False, 'yolo', 'fruta_ausente', {}, candidates=())

        configs = {c: CaptureConfig() for c in CAMARAS}
        w = PresenceWatcher(detector, configs, CAMARAS,
                            to_image=lambda cam, f: f.pixels).start()
        from PIL import Image
        secuencia = 0
        try:
            for _ in range(10):
                secuencia += 1
                w.offer({c: Frame(secuencia, time.monotonic(), Image.new('RGB', (64, 48)))
                         for c in CAMARAS})
                time.sleep(.05)
                w.pause()
                assert dentro['n'] == 0
                w.resume()
        finally:
            w.close()

    def test_entrega_observaciones_normalizadas_y_no_repite_el_mismo_cuadro(self):
        from PIL import Image

        def detector(image, reference, config):
            assert config.yolo_confidence == .15  # umbral bajo para seguir la naranja
            return PositionResult(True, 'yolo', None, {}, (270, 190, 370, 290),
                                  candidates=(((270, 190, 370, 290), .4),))

        configs = {c: CaptureConfig(yolo_confidence=.25) for c in CAMARAS}
        w = PresenceWatcher(detector, configs, CAMARAS,
                            to_image=lambda cam, f: f.pixels).start()
        try:
            w.offer({c: Frame(1, time.monotonic(), Image.new('RGB', (640, 480)))
                     for c in CAMARAS})
            time.sleep(.4)
            vistas = w.drain()
        finally:
            w.close()
        assert sorted(o.camera for o in vistas) == list(CAMARAS)
        assert vistas[0].boxes == ((.5, .5, .4),)


# --------------------------------------------------------------------------
# Estación completa contra una cinta simulada
# --------------------------------------------------------------------------

ANCHO, ALTO = 640, 480
COLOR = (0, 128, 255)  # BGR


class Mundo:
    """La sala: fondo con textura, gente, parpadeo de luz y naranjas."""

    def __init__(self, guion, fin, gente=True, parpadeo=True):
        self.guion, self.fin = guion, fin
        self.gente, self.parpadeo = gente, parpadeo
        self.fondo = np.random.default_rng(0).integers(60, 140, (ALTO, ANCHO, 3), dtype=np.uint8)
        self.t0 = time.monotonic()

    def t(self):
        return time.monotonic() - self.t0

    def cuadro(self, camara):
        import cv2

        t = self.t()
        imagen = self.fondo.copy()
        if self.parpadeo:
            imagen = np.clip(imagen.astype(np.int16) + int(12 * math.sin(t * 9)),
                             0, 255).astype(np.uint8)
        if self.gente:  # alguien camina por el fondo, arriba, fuera de la zona
            x = int(t * 260) % ANCHO
            imagen[10:85, x:x + 70] = (40, 40, 40)
        for cx in self.guion(t):
            cv2.circle(imagen, (int(cx * ANCHO), ALTO // 2), 55, COLOR, -1)
        return imagen


class YoloFalso:
    """Encuentra las naranjas por su color exacto, como YOLO las vería."""

    confidence = .25

    def __call__(self, image, reference, config, manual_confirmed=False):
        a = np.asarray(image)
        mascara = (a[..., 1] == 128) & (((a[..., 0] == 255) & (a[..., 2] == 0))
                                        | ((a[..., 0] == 0) & (a[..., 2] == 255)))
        columnas = np.where(mascara.any(axis=0))[0]
        cajas = []
        if columnas.size:
            for tramo in np.split(columnas, np.where(np.diff(columnas) > 1)[0] + 1):
                x1, x2 = int(tramo[0]), int(tramo[-1])
                filas = np.where(mascara[:, x1:x2 + 1].any(axis=1))[0]
                y1, y2 = int(filas[0]), int(filas[-1])
                cx, cy = (x1 + x2) / 2 / a.shape[1], (y1 + y2) / 2 / a.shape[0]
                rx1, ry1, rx2, ry2 = config.roi
                if rx1 <= cx <= rx2 and ry1 <= cy <= ry2:
                    cajas.append(((x1, y1, x2, y2), .6))
        limite = config.yolo_confidence or self.confidence
        cajas = [c for c in cajas if c[1] >= limite]
        if not cajas:
            return PositionResult(False, 'yolo', 'fruta_ausente', {}, candidates=())
        mejor = min(cajas, key=lambda c: abs((c[0][0] + c[0][2]) / 2 / a.shape[1] - .5))
        return PositionResult(True, 'yolo', None, {'confianza_yolo': .6}, mejor[0],
                              candidates=tuple(cajas))


def calidad_buena(image, config, position):
    return QualityResult(True, (), {'nitidez_laplaciano': 500., 'contraste': 60.,
                                    'brillo': 120., 'fraccion_saturada': 0.})


def correr_estacion(mundo, detector):
    import cv2
    from src import timed_capture

    camaras_creadas = []

    class CamaraFalsa:
        def __init__(self, opener, clock=time.monotonic):
            self.indice = len(camaras_creadas)
            camaras_creadas.append(self)
            self.secuencia = 0

        def start(self):
            return self

        def snapshot(self):
            self.secuencia += 1
            return Frame(self.secuencia, time.monotonic(), mundo.cuadro(self.indice)), None

        def close(self):
            pass

    def tecla(ms):
        time.sleep(ms / 1000)
        return ord('q') if mundo.t() > mundo.fin else 255

    with tempfile.TemporaryDirectory() as tmp:
        raiz = Path(tmp)
        configs = {c: CaptureConfig(multi_fruit=True, yolo_confidence=.25) for c in CAMARAS}
        args = SimpleNamespace(
            camera=0, camera_2=1, camera_3=None, capture_width=ANCHO, capture_height=ALTO,
            evidence=raiz / 'ev', lot='L_PRUEBA', fruit='N001', fruit_explicit=False,
            auto_ciclo=True, auto_quietud=.4, auto_sensibilidad=1., auto_movimiento=6,
            auto_intentos=3, position_detector=detector, backend=None, force_mjpg=True,
            brillo_arranque=5.)
        runner = timed_capture.CycleRunner(detector, configs, raiz / 'out', raiz / 'ev',
                                           'test', CycleSettings())
        salida = io.StringIO()
        with patch('src.timed_capture.LatestCamera', CamaraFalsa), \
             patch('src.async_capture.quality_for_position', calidad_buena), \
             patch.object(cv2, 'imshow', lambda *a: None), \
             patch.object(cv2, 'waitKey', tecla), \
             patch.object(cv2, 'getWindowProperty', lambda *a: 1.), \
             patch.object(cv2, 'destroyAllWindows', lambda: None), \
             redirect_stdout(salida):
            mundo.t0 = time.monotonic()
            timed_capture.live(args, runner)
            runner.close()

        completas = [r['result_payload']['fruit_id'] for _, r in runner.completed
                     if r.get('capture_complete')]
        incompletas = [r.get('result_payload', {}).get('fruit_id') for _, r in runner.completed
                       if not r.get('capture_complete')]

        # Lo que recibiría E5, con el emisor real y la opción del .bat (todas).
        from src.send_e5 import drain
        mensajes, fotos = [], []
        drain(raiz / 'out', 'L_PRUEBA', 'http://e5', 3., views='todas',
              json_sender=lambda url, m, t: (mensajes.append(m) or (201, {'ok': True})),
              image_sender=lambda url, lot, fruit, name, data, t, camera=None:
                  (fotos.append((fruit, camera)) or (201, {'ok': True})))
        return completas, incompletas, mensajes, fotos, salida.getvalue()


class TestEstacionCompleta(unittest.TestCase):
    """Corre en tiempo real: cada escenario dura lo que duraría en la sala."""

    def test_cinta_detenida_cada_naranja_una_sola_vez(self):
        """La prueba de la sala: se pone una naranja, se captura, y queda ahí."""
        def guion(t):
            if 1. <= t < 12.:
                return [.5]           # primera naranja, quieta 11 s
            if 13.5 <= t < 22.:
                return [.5]           # se sacó con la mano y se puso otra
            return []

        completas, incompletas, mensajes, fotos, log = correr_estacion(
            Mundo(guion, fin=22.5), YoloFalso())
        self.assertEqual(completas, ['N001', 'N002'], log)
        self.assertEqual(incompletas, [], log)
        # En E5 el id va con el lote delante: es único en toda su base.
        self.assertEqual([m['id_fruta'] for m in mensajes], ['L_PRUEBA-N001', 'L_PRUEBA-N002'])
        # Una foto por cámara por naranja: dos por naranja, nada repetido.
        self.assertEqual(sorted(fotos), [('L_PRUEBA-N001', 'camara_0'), ('L_PRUEBA-N001', 'camara_1'),
                                         ('L_PRUEBA-N002', 'camara_0'), ('L_PRUEBA-N002', 'camara_1')])

    def test_cinta_en_movimiento_sin_huecos(self):
        """Presentación: la cinta avanza sola y se detiene 4,5 s en la estación."""
        paso, mover, parada = .4, 1., 4.5

        def avance(t):
            ciclo = mover + parada
            vueltas, resto = divmod(t, ciclo)
            return paso * (vueltas + min(resto / mover, 1.))

        def guion(t):
            desplazamiento = avance(t)
            posiciones = [.1 + desplazamiento - paso * j for j in range(6)]
            return [x for x in posiciones if -.1 < x < 1.1]

        completas, incompletas, mensajes, fotos, log = correr_estacion(
            Mundo(guion, fin=3 * (mover + parada) - .3), YoloFalso())
        self.assertEqual(completas, ['N001', 'N002', 'N003'], log)
        self.assertEqual(len(fotos), 6)
        self.assertEqual(len(set(fotos)), 6)


if __name__ == '__main__':
    unittest.main()
