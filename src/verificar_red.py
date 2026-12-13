"""Comprobar que la entrega a E2/E5 funciona sobre la LAN antes de la prueba.

La entrega a E2 se hace por **carpeta de canal**: `estacion2_inbox`, un lock y
escritura atómica con `os.replace`. En disco local eso es seguro. Sobre un
recurso de red (`\\\\192.168.0.20\\packia\\canal`) no se puede dar por hecho:
algunos servidores SMB no garantizan el reemplazo atómico, y los archivos de
bloqueo se comportan distinto cuando dos equipos compiten por ellos.

La entrega a E5 es por HTTP (`src/send_e5.py`), que sobre LAN es directa.

Este módulo prueba la ruta real con datos del tamaño real, en vez de suponer que
funciona. Se corre apenas esté el switch y la carpeta o el host de destino.

Lo que **no** prueba: que E2 o E5 acepten el contrato. Eso requiere que el otro
equipo esté escuchando; esto solo verifica el transporte.
"""

import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
import uuid

# Tamaño típico de una vista JPEG 480x640 de la estación. Probar con 1 KB no
# dice nada: lo que puede fallar sobre red es el volumen real.
TYPICAL_VIEW_BYTES = 90_000
# El montaje entrega una foto por cámara y usa dos cámaras.
VIEWS_PER_CAPTURE = 2


# Direcciones acordadas en el plan de red del proyecto. El switch lo administra
# E5; esta estación es la .11 y E2 la .12. Son el punto de partida del
# diagnóstico, no una verdad: si el router entrega otra cosa, el informe lo dice.
LAN_PREFIX = '192.168.0.'
EXPECTED_SELF = '192.168.0.11'
PROJECT_HOSTS = (
    ('192.168.0.1', 'router / switch'),
    ('192.168.0.10', 'estación 5'),
    ('192.168.0.12', 'estación 2'),
)


def local_addresses() -> list[str]:
    """IPv4 propias, sin depender de que haya salida a internet.

    `gethostbyname` devuelve una sola dirección y en Windows suele ser la del
    adaptador equivocado cuando hay Wi-Fi y cable a la vez, que es justo el caso
    de esta estación. Por eso se consulta la lista completa.
    """
    found = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            address = info[4][0]
            if address not in found:
                found.append(address)
    except socket.gaierror:
        pass
    # Un socket UDP no envía nada, pero obliga al sistema a elegir el adaptador
    # con el que saldría hacia la LAN; delata el cable aunque el nombre del
    # equipo no resuelva.
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect((LAN_PREFIX + '1', 9))
        address = probe.getsockname()[0]
        if address not in found:
            found.append(address)
    except OSError:
        pass
    finally:
        probe.close()
    return found


def ping(host: str, timeout_ms: int = 1000, runner=subprocess.run) -> dict:
    """ICMP, porque una estación puede estar en la red sin ningún puerto abierto.

    `check_host` pregunta por un servicio; esto pregunta solo si el equipo
    contesta. Distinguirlo evita el diagnóstico equivocado de dar por ausente a
    una máquina encendida cuyo servidor todavía no arrancó.
    """
    result = {'host': host, 'responde': False}
    if sys.platform.startswith('win'):
        command = ['ping', '-n', '1', '-w', str(timeout_ms), host]
    else:
        command = ['ping', '-c', '1', '-W', str(max(1, timeout_ms // 1000)), host]
    try:
        completed = runner(command, capture_output=True, text=True,
                           timeout=timeout_ms / 1000 + 4)
    except (OSError, subprocess.SubprocessError) as error:
        result['error'] = str(error)
        return result
    output = (completed.stdout or '') + (completed.stderr or '')
    # El código de salida de ping en Windows es 0 incluso cuando contesta
    # "Host de destino inaccesible", así que se mira también el texto.
    unreachable = ('inaccesible' in output.casefold()
                   or 'unreachable' in output.casefold())
    result['responde'] = completed.returncode == 0 and not unreachable
    match = re.search(r'(?:tiempo|time)[=<]\s*(\d+)', output, re.IGNORECASE)
    if match:
        result['ms'] = int(match.group(1))
    return result


def diagnose_lan(hosts=PROJECT_HOSTS, addresses=None, pinger=ping) -> dict:
    """Lo primero que hay que saber con el cable recién puesto: ¿qué IP tengo?"""
    addresses = local_addresses() if addresses is None else list(addresses)
    on_lan = [address for address in addresses if address.startswith(LAN_PREFIX)]
    report = {'direcciones_propias': addresses, 'en_la_lan': on_lan,
              'ip_esperada': EXPECTED_SELF, 'es_la_ip_esperada': EXPECTED_SELF in addresses,
              'equipos': [], 'observaciones': []}

    if not addresses:
        report['observaciones'].append(
            'No se pudo leer ninguna IPv4 propia. Revisa que el cable esté puesto en '
            'el switch y que el adaptador Ethernet esté habilitado.')
    elif not on_lan:
        apipa = [a for a in addresses if a.startswith('169.254.')]
        if apipa:
            report['observaciones'].append(
                f'La dirección {apipa[0]} es de autoasignación: hay cable pero nadie '
                'entregó IP. Enciende el router del switch o fija la IP a mano '
                f'({EXPECTED_SELF}, máscara 255.255.255.0, puerta {LAN_PREFIX}1).')
        else:
            report['observaciones'].append(
                f'Ninguna de tus direcciones ({", ".join(addresses)}) está en la red '
                f'{LAN_PREFIX}0/24 del proyecto. Si estás por Wi-Fi, el cable no tomó '
                'IP todavía.')
    elif not report['es_la_ip_esperada']:
        report['observaciones'].append(
            f'Estás en la red correcta como {on_lan[0]}, no como {EXPECTED_SELF}. '
            'Funciona igual para probar, pero avisa a E5 la IP real o pide que '
            'registren la MAC de este equipo para que te asigne siempre la misma.')

    for host, label in hosts:
        measured = dict(pinger(host))
        measured['rol'] = label
        report['equipos'].append(measured)
        if not measured['responde']:
            report['observaciones'].append(
                f'No contesta {host} ({label}). Si es la estación 5, puede estar '
                'apagada o su Raspberry no haber arrancado; el switch sigue '
                'pasando tráfico igual.')
    report['listo'] = bool(on_lan)
    return report


def check_channel(channel, payload_bytes=TYPICAL_VIEW_BYTES,
                  views=VIEWS_PER_CAPTURE, clock=time.monotonic) -> dict:
    """Escribe, reemplaza atómicamente y lee de vuelta en el canal real."""
    channel = Path(channel)
    result = {'canal': str(channel), 'existe': False, 'escribible': False,
              'reemplazo_atomico': False, 'lectura_coincide': False,
              'inbox_creable': False, 'errores': []}
    try:
        channel.mkdir(parents=True, exist_ok=True)
        result['existe'] = True
    except Exception as error:
        result['errores'].append(f'no se pudo crear el canal: {error}')
        return result

    for name in ('estacion2_inbox', 'estacion2_results'):
        try:
            (channel / name).mkdir(parents=True, exist_ok=True)
            result['inbox_creable'] = True
        except Exception as error:
            result['errores'].append(f'no se pudo crear {name}: {error}')

    payload = os.urandom(payload_bytes)
    target = channel / 'estacion2_inbox' / f'.prueba_red_{uuid.uuid4().hex}.bin'
    temporary = target.with_suffix('.parcial')
    started = clock()
    try:
        temporary.write_bytes(payload)
        result['escribible'] = True
        # Mismo mecanismo que usa la entrega real.
        os.replace(temporary, target)
        result['reemplazo_atomico'] = True
        result['lectura_coincide'] = target.read_bytes() == payload
    except Exception as error:
        result['errores'].append(f'escritura o reemplazo: {error}')
    finally:
        elapsed_ms = (clock() - started) * 1000
        for path in (temporary, target):
            try:
                if path.exists():
                    path.unlink()
            except Exception:
                result['errores'].append(f'no se pudo borrar {path.name}')
    # El estimado se deriva del valor ya redondeado para que el informe sea
    # internamente consistente: 0,1 ms por vista debe dar 0,3 ms por captura.
    result['ms_por_vista'] = round(elapsed_ms, 1)
    result['ms_por_captura_estimado'] = round(result['ms_por_vista'] * views, 1)
    result['ok'] = bool(result['escribible'] and result['reemplazo_atomico']
                        and result['lectura_coincide'] and result['inbox_creable'])
    return result


def check_lock(channel) -> dict:
    """El lock del canal debe poder tomarse y soltarse en el recurso de red."""
    from .channel_lock import ChannelLock

    path = Path(channel) / 'estacion1_sender.lock'
    result = {'bloqueo': str(path), 'ok': False, 'errores': []}
    try:
        with ChannelLock(path):
            result['tomado'] = True
        result['ok'] = True
    except Exception as error:
        result['errores'].append(str(error))
    return result


def check_host(host, port, timeout=3.0, clock=time.monotonic) -> dict:
    """Alcance TCP a otra estación (E5, E2) por la LAN."""
    result = {'host': host, 'puerto': port, 'alcanzable': False}
    started = clock()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            result['alcanzable'] = True
    except Exception as error:
        result['error'] = str(error)
    result['ms'] = round((clock() - started) * 1000, 1)
    return result


def verdict(channel_result, lock_result, host_results, budget_ms=1000.0) -> tuple:
    """Veredicto conservador: ante la duda, no dar la ruta por buena."""
    notes = []
    ready = True
    if channel_result is not None:
        if not channel_result['ok']:
            ready = False
            notes.append(
                f"El canal {channel_result['canal']} no sirve para entregar: "
                + ('; '.join(channel_result['errores']) or 'falló una comprobación.'))
        elif not channel_result['reemplazo_atomico']:
            ready = False
            notes.append(
                'El reemplazo atómico falló en este recurso de red. E2 puede leer '
                'un archivo a medio escribir.')
        estimated = channel_result.get('ms_por_captura_estimado', 0)
        if estimated > budget_ms:
            notes.append(
                f'Escribir las vistas tarda ~{estimated:.0f} ms sobre la red. '
                'Va después del ciclo de 4 s, pero si la cinta no espera, conviene '
                'entregar en segundo plano.')
    if lock_result is not None and not lock_result['ok']:
        ready = False
        notes.append(
            'No se pudo tomar el lock del canal: con dos equipos escribiendo, los '
            'paquetes pueden mezclarse. ' + '; '.join(lock_result['errores']))
    for host in host_results:
        if not host['alcanzable']:
            ready = False
            notes.append(
                f"No se alcanza {host['host']}:{host['puerto']} — {host.get('error', '')}. "
                'Revisa que el equipo esté encendido, en la misma red del switch y '
                'con el firewall abierto en ese puerto.')
    if ready and not notes:
        notes.append('Transporte correcto. Falta confirmar que el otro extremo '
                     'acepte el contrato: esto solo prueba que los datos llegan.')
    return ready, notes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--canal', type=Path, default=None,
                        help=r'Carpeta de canal de E2, local o de red (\\192.168.0.20\packia\canal)')
    parser.add_argument('--host', action='append', default=[],
                        help='Equipo a comprobar como host:puerto (ej. 192.168.0.10:8000). '
                             'Se puede repetir')
    parser.add_argument('--vistas', type=int, default=VIEWS_PER_CAPTURE)
    parser.add_argument('--bytes-por-vista', dest='payload', type=int,
                        default=TYPICAL_VIEW_BYTES)
    parser.add_argument('--informe', type=Path, default=None)
    parser.add_argument('--sin-lan', action='store_true',
                        help='Omitir el diagnóstico de LAN (IP propia y equipos del proyecto)')
    args = parser.parse_args()

    lan = None
    if not args.sin_lan:
        print('Diagnóstico de LAN…')
        lan = diagnose_lan()
        print(f"  IPv4 propias: {', '.join(lan['direcciones_propias']) or 'ninguna'}")
        for equipo in lan['equipos']:
            estado = 'responde' if equipo['responde'] else 'sin respuesta'
            detalle = f" ({equipo['ms']} ms)" if equipo.get('ms') is not None else ''
            print(f"  {equipo['host']:<14} {equipo['rol']:<18} {estado}{detalle}")
        for nota in lan['observaciones']:
            print(f'  - {nota}')
        print()

    channel_result = lock_result = None
    if args.canal:
        print(f'Probando el canal {args.canal} con {args.vistas} vistas '
              f'de {args.payload} bytes…')
        channel_result = check_channel(args.canal, args.payload, args.vistas)
        print(json.dumps(channel_result, ensure_ascii=False, indent=2))
        lock_result = check_lock(args.canal)
        print(json.dumps(lock_result, ensure_ascii=False, indent=2))

    host_results = []
    for entry in args.host:
        host, _, port = entry.partition(':')
        if not port.isdigit():
            parser.error(f'Formato host:puerto inválido: {entry}')
        print(f'Probando alcance a {host}:{port}…')
        measured = check_host(host, int(port))
        host_results.append(measured)
        print(json.dumps(measured, ensure_ascii=False))

    ready, notes = verdict(channel_result, lock_result, host_results)
    if lan is not None and not lan['listo']:
        # Sin IP en la red del proyecto no hay nada que entregar, por muy bien
        # que se comporte una carpeta local.
        ready = False
        notes = lan['observaciones'] + notes
    if channel_result is None and not host_results:
        notes.append('Solo se revisó la LAN. Para probar la entrega agrega '
                     '--canal (carpeta de E2) o --host 192.168.0.10:8000.')
    print('\n' + ('TRANSPORTE LISTO' if ready else 'TRANSPORTE NO LISTO'))
    for note in notes:
        print(f'- {note}')
    if args.informe:
        args.informe.parent.mkdir(parents=True, exist_ok=True)
        args.informe.write_text(json.dumps(
            {'lan': lan, 'canal': channel_result, 'bloqueo': lock_result,
             'hosts': host_results, 'listo': ready, 'observaciones': notes},
            ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'Informe guardado en {args.informe}')
    return 0 if ready else 1


if __name__ == '__main__':
    raise SystemExit(main())
