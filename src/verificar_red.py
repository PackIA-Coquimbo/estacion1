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
import json
import os
from pathlib import Path
import socket
import time
import uuid

# Tamaño típico de una vista JPEG 480x640 de la estación. Probar con 1 KB no
# dice nada: lo que puede fallar sobre red es el volumen real.
TYPICAL_VIEW_BYTES = 90_000
VIEWS_PER_CAPTURE = 3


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
                f'Escribir las tres vistas tarda ~{estimated:.0f} ms sobre la red. '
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
    args = parser.parse_args()

    if not args.canal and not args.host:
        parser.error('Indica --canal, --host o ambos')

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
    print('\n' + ('TRANSPORTE LISTO' if ready else 'TRANSPORTE NO LISTO'))
    for note in notes:
        print(f'- {note}')
    if args.informe:
        args.informe.parent.mkdir(parents=True, exist_ok=True)
        args.informe.write_text(json.dumps(
            {'canal': channel_result, 'bloqueo': lock_result, 'hosts': host_results,
             'listo': ready, 'observaciones': notes},
            ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'Informe guardado en {args.informe}')
    return 0 if ready else 1


if __name__ == '__main__':
    raise SystemExit(main())
