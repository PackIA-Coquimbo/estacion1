"""El arranque debe resistir lo que de verdad pasa en la sala.

Los dos fallos que costaron tiempo en el montaje no fueron de visión por
computador: fue la webcam del notebook colándose como primera vista, y el
lanzador pidiendo tres cámaras cuando el equipo solo admite dos. Esto los fija.
"""

import pytest

from src.verificar_red import diagnose_lan, ping
from src.windows_camera_launcher import drop_integrated, is_integrated, parse_indices


def responde_todo(host, **kwargs):
    return {'host': host, 'responde': True, 'ms': 1}


def no_responde_nada(host, **kwargs):
    return {'host': host, 'responde': False}


class TestParseIndices:
    def test_acepta_lista_simple(self):
        assert parse_indices('1,2', count=2) == (1, 2)

    def test_tolera_espacios_y_punto_y_coma(self):
        assert parse_indices(' 1 ; 2 ', count=2) == (1, 2)

    def test_respeta_el_orden_dado(self):
        # El orden decide qué vista es camara_0 y cuál camara_1 en lo que
        # recibe E2, así que no se puede normalizar.
        assert parse_indices('2,1', count=2) == (2, 1)

    def test_rechaza_cantidad_distinta_a_cameras(self):
        with pytest.raises(ValueError, match='--cameras'):
            parse_indices('1,2', count=3)

    def test_rechaza_indices_repetidos(self):
        with pytest.raises(ValueError, match='repite'):
            parse_indices('1,1', count=2)

    def test_rechaza_texto(self):
        with pytest.raises(ValueError, match='números'):
            parse_indices('a,2', count=2)


class TestWebcamIntegrada:
    @pytest.mark.parametrize('nombre', [
        'HP TrueVision HD Camera',
        'Integrated Webcam',
        'HP Wide Vision HD Camera',
        'Built-in iSight',
    ])
    def test_reconoce_nombres_de_integradas(self, nombre):
        assert is_integrated(nombre)

    @pytest.mark.parametrize('nombre', ['USB2.0 Camera', 'GENERAL WEBCAM', 'UVC Camera'])
    def test_no_confunde_una_usb_externa(self, nombre):
        assert not is_integrated(nombre)

    def test_excluye_la_integrada_cuando_sobran_camaras(self):
        detectadas = [(0, 'HP TrueVision HD Camera'),
                      (1, 'USB2.0 Camera'), (2, 'USB2.0 Camera')]
        assert drop_integrated(detectadas, count=2) == [(1, 'USB2.0 Camera'),
                                                        (2, 'USB2.0 Camera')]

    def test_conserva_la_integrada_si_sin_ella_no_alcanzan(self):
        # Vale más que el operador elija a mano que abortar antes de una prueba.
        detectadas = [(0, 'HP TrueVision HD Camera'), (1, 'USB2.0 Camera')]
        assert drop_integrated(detectadas, count=2) == detectadas

    def test_no_toca_la_lista_si_no_hay_integrada(self):
        detectadas = [(1, 'USB2.0 Camera'), (2, 'USB2.0 Camera')]
        assert drop_integrated(detectadas, count=2) == detectadas


class TestDiagnosticoLan:
    def test_ip_esperada_no_deja_observaciones(self):
        informe = diagnose_lan(addresses=['192.168.0.11'], pinger=responde_todo)
        assert informe['listo'] and informe['es_la_ip_esperada']
        assert informe['observaciones'] == []

    def test_otra_ip_de_la_misma_red_sirve_pero_se_avisa(self):
        informe = diagnose_lan(addresses=['192.168.0.25'], pinger=responde_todo)
        assert informe['listo'] and not informe['es_la_ip_esperada']
        assert '192.168.0.25' in informe['observaciones'][0]

    def test_autoasignacion_se_nombra_como_tal(self):
        # 169.254.x.x es el síntoma de "hay cable pero nadie entrega IP"; decir
        # solo "sin red" mandaría a revisar el cable equivocado.
        informe = diagnose_lan(addresses=['169.254.3.7'], pinger=no_responde_nada)
        assert not informe['listo']
        assert 'autoasignación' in informe['observaciones'][0]

    def test_sin_direcciones_apunta_al_cable(self):
        informe = diagnose_lan(addresses=[], pinger=no_responde_nada)
        assert not informe['listo']
        assert 'cable' in informe['observaciones'][0]

    def test_solo_wifi_no_se_confunde_con_estar_en_la_lan(self):
        informe = diagnose_lan(addresses=['192.168.1.40'], pinger=no_responde_nada)
        assert not informe['listo']

    def test_informa_cada_equipo_del_proyecto(self):
        informe = diagnose_lan(addresses=['192.168.0.11'], pinger=no_responde_nada)
        hosts = {equipo['host'] for equipo in informe['equipos']}
        assert hosts == {'192.168.0.1', '192.168.0.10', '192.168.0.12'}
        assert all(not equipo['responde'] for equipo in informe['equipos'])

    def test_estar_en_la_lan_no_depende_de_que_los_demas_contesten(self):
        # E5 avisó que su Raspberry puede no arrancar. Que no conteste no
        # significa que esta estación no esté en la red.
        informe = diagnose_lan(addresses=['192.168.0.11'], pinger=no_responde_nada)
        assert informe['listo']


class TestPing:
    def test_host_inaccesible_no_cuenta_como_respuesta(self):
        # ping de Windows devuelve 0 incluso al imprimir "Host de destino
        # inaccesible": hay que mirar el texto, no solo el código de salida.
        def runner(command, **kwargs):
            class Salida:
                returncode = 0
                stdout = 'Respuesta desde 192.168.0.11: Host de destino inaccesible.'
                stderr = ''
            return Salida()

        assert ping('192.168.0.10', runner=runner)['responde'] is False

    def test_respuesta_buena_rescata_el_tiempo(self):
        def runner(command, **kwargs):
            class Salida:
                returncode = 0
                stdout = 'Respuesta desde 192.168.0.10: bytes=32 tiempo=3ms TTL=64'
                stderr = ''
            return Salida()

        medido = ping('192.168.0.10', runner=runner)
        assert medido['responde'] and medido['ms'] == 3

    def test_sin_binario_ping_no_revienta(self):
        def runner(command, **kwargs):
            raise OSError('no existe ping')

        medido = ping('192.168.0.10', runner=runner)
        assert medido['responde'] is False and 'error' in medido

