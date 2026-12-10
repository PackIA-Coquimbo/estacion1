"""Verificación del transporte a E2/E5 sobre la LAN."""

import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from src.verificar_red import check_channel, check_host, check_lock, verdict


class ChannelTests(unittest.TestCase):
    def test_a_working_channel_passes_every_check(self):
        with tempfile.TemporaryDirectory() as temp:
            result = check_channel(Path(temp) / 'canal', payload_bytes=2048, views=3)
        self.assertTrue(result['ok'])
        self.assertTrue(result['reemplazo_atomico'])
        self.assertTrue(result['lectura_coincide'])
        self.assertTrue(result['inbox_creable'])

    def test_the_inbox_that_e2_reads_is_created(self):
        with tempfile.TemporaryDirectory() as temp:
            channel = Path(temp) / 'canal'
            check_channel(channel, payload_bytes=512)
            self.assertTrue((channel / 'estacion2_inbox').is_dir())
            self.assertTrue((channel / 'estacion2_results').is_dir())

    def test_the_test_file_is_cleaned_up(self):
        """Dejar basura en el inbox haría que E2 intente procesarla."""
        with tempfile.TemporaryDirectory() as temp:
            channel = Path(temp) / 'canal'
            check_channel(channel, payload_bytes=512)
            self.assertEqual(list((channel / 'estacion2_inbox').iterdir()), [])

    def test_estimated_time_scales_with_the_number_of_views(self):
        with tempfile.TemporaryDirectory() as temp:
            result = check_channel(Path(temp) / 'canal', payload_bytes=1024, views=3)
        self.assertAlmostEqual(result['ms_por_captura_estimado'],
                               result['ms_por_vista'] * 3, places=1)

    def test_a_share_without_atomic_replace_is_reported_not_assumed(self):
        """Algunos servidores SMB no garantizan os.replace."""
        with tempfile.TemporaryDirectory() as temp:
            with patch('src.verificar_red.os.replace', side_effect=OSError('no soportado')):
                result = check_channel(Path(temp) / 'canal', payload_bytes=512)
        self.assertFalse(result['reemplazo_atomico'])
        self.assertFalse(result['ok'])
        self.assertTrue(any('reemplazo' in error for error in result['errores']))

    def test_an_unreachable_channel_is_reported_not_raised(self):
        with patch('pathlib.Path.mkdir', side_effect=OSError('ruta de red no disponible')):
            result = check_channel(r'\\192.168.0.99\no-existe')
        self.assertFalse(result['existe'])
        self.assertFalse(result.get('ok', False))
        self.assertTrue(result['errores'])


class LockTests(unittest.TestCase):
    def test_lock_can_be_taken_on_a_working_channel(self):
        with tempfile.TemporaryDirectory() as temp:
            result = check_lock(temp)
        self.assertTrue(result['ok'])


class HostTests(unittest.TestCase):
    def test_a_listening_port_is_reachable(self):
        import socket
        with socket.socket() as server:
            server.bind(('127.0.0.1', 0))
            server.listen(1)
            port = server.getsockname()[1]
            result = check_host('127.0.0.1', port)
        self.assertTrue(result['alcanzable'])
        self.assertIn('ms', result)

    def test_a_closed_port_reports_the_error(self):
        result = check_host('127.0.0.1', 1, timeout=0.5)
        self.assertFalse(result['alcanzable'])
        self.assertIn('error', result)


class VerdictTests(unittest.TestCase):
    def good_channel(self):
        return {'canal': 'C:/canal', 'ok': True, 'reemplazo_atomico': True,
                'errores': [], 'ms_por_captura_estimado': 120.0}

    def test_everything_working_is_ready_but_still_warns_about_the_contract(self):
        ready, notes = verdict(self.good_channel(), {'ok': True, 'errores': []}, [])
        self.assertTrue(ready)
        self.assertTrue(any('contrato' in note for note in notes))

    def test_a_broken_channel_blocks_delivery(self):
        channel = self.good_channel() | {'ok': False, 'errores': ['permiso denegado']}
        ready, notes = verdict(channel, {'ok': True, 'errores': []}, [])
        self.assertFalse(ready)
        self.assertTrue(any('permiso denegado' in note for note in notes))

    def test_non_atomic_replace_warns_about_half_written_files(self):
        channel = self.good_channel() | {'reemplazo_atomico': False}
        ready, notes = verdict(channel, {'ok': True, 'errores': []}, [])
        self.assertFalse(ready)
        self.assertTrue(any('medio escribir' in note for note in notes))

    def test_a_slow_share_suggests_background_delivery(self):
        channel = self.good_channel() | {'ms_por_captura_estimado': 4200.0}
        _, notes = verdict(channel, {'ok': True, 'errores': []}, [])
        self.assertTrue(any('segundo plano' in note for note in notes))

    def test_an_unreachable_station_points_at_firewall_and_switch(self):
        hosts = [{'host': '192.168.0.10', 'puerto': 8000, 'alcanzable': False,
                  'error': 'timed out'}]
        ready, notes = verdict(None, None, hosts)
        self.assertFalse(ready)
        joined = '\n'.join(notes)
        self.assertIn('firewall', joined)
        self.assertIn('switch', joined)

    def test_a_failing_lock_warns_about_mixed_packets(self):
        ready, notes = verdict(self.good_channel(), {'ok': False, 'errores': ['bloqueado']}, [])
        self.assertFalse(ready)
        self.assertTrue(any('mezclarse' in note for note in notes))


if __name__ == '__main__':
    unittest.main()
