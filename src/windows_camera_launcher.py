"""Detect and select three available webcams before starting multi-camera capture."""

import argparse
import subprocess
import sys

from .camera import open_camera


def camera_device_names() -> list[str]:
    try:
        from pygrabber.dshow_graph import FilterGraph
    except ImportError as exc:
        raise RuntimeError(
            "Falta PyGrabber para identificar las cámaras. "
            "Instala las dependencias con: python -m pip install -r requirements.txt"
        ) from exc
    return FilterGraph().get_input_devices()


def _has_frame(capture) -> bool:
    for _ in range(10):
        ok, frame = capture.read()
        if ok and frame is not None:
            return True
    return False


def discover_cameras() -> list[tuple[int, str]]:
    cameras = []
    failures = []
    # OpenCV's DirectShow indices follow this device enumeration order.
    for index, name in enumerate(camera_device_names()):
        capture = None
        try:
            capture = open_camera("opencv", index, 1280, 720)
            if _has_frame(capture):
                cameras.append((index, name))
            else:
                failures.append(f"{index}: {name} no entregó imagen")
        except RuntimeError as exc:
            failures.append(f"{index}: {name} ({exc})")
        finally:
            if capture is not None:
                capture.release()
    for failure in failures:
        print(f"No se pudo comprobar la cámara {failure}", file=sys.stderr)
    return cameras


# Nombres con que Windows suele presentar la cámara del propio notebook. El
# montaje apunta a la cinta con cámaras USB externas, así que la integrada solo
# puede estorbar: si se cuela, una de las dos vistas enviadas a E2 es el techo
# de la sala. Se excluye por nombre y se informa, nunca en silencio.
INTEGRATED_HINTS = ('integrated', 'truevision', 'wide vision', 'built-in', 'builtin',
                    'facetime', 'internal camera', 'hp hd camera')


def is_integrated(name: str) -> bool:
    lowered = name.casefold()
    return any(hint in lowered for hint in INTEGRATED_HINTS)


def drop_integrated(cameras: list[tuple[int, str]], count: int) -> list[tuple[int, str]]:
    """Dejar fuera la webcam del notebook, salvo que sin ella no alcancen.

    Si al excluirla quedan menos de las necesarias, se devuelve la lista
    completa: más vale que el operador elija a mano que abortar el arranque a
    minutos de una prueba.
    """
    kept = [entry for entry in cameras if not is_integrated(entry[1])]
    dropped = [entry for entry in cameras if is_integrated(entry[1])]
    if not dropped:
        return cameras
    if len(kept) < count:
        print(f'Se detectó la cámara integrada ({dropped[0][1]}) pero sin ella solo '
              f'quedan {len(kept)} cámaras y se piden {count}: se deja en la lista.')
        return cameras
    for index, name in dropped:
        print(f'Se excluye la cámara integrada del notebook: {index}: {name}')
    return kept


def preview_cameras(cameras: list[tuple[int, str]]) -> None:
    """Muestra una foto rápida con el índice de cada cámara para distinguirlas aunque cambien de USB."""
    import cv2
    import numpy as np

    tiles = []
    for index, name in cameras:
        capture = None
        frame = None
        try:
            capture = open_camera("opencv", index, 640, 480)
            for _ in range(8):
                ok, sample = capture.read()
                if ok and sample is not None:
                    frame = sample
        except RuntimeError:
            frame = None
        finally:
            if capture is not None:
                capture.release()
        if frame is None:
            tile = np.full((240, 320, 3), 30, dtype=np.uint8)
            cv2.putText(tile, f"{index}: sin imagen", (12, 120),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 180, 255), 2)
        else:
            tile = cv2.resize(frame, (320, 240))
        cv2.putText(tile, f"Indice {index}: {name[:20]}", (10, 28),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.65, (40, 240, 40), 2)
        tiles.append(tile)
    if not tiles:
        return
    grid = cv2.hconcat(tiles)
    window = "PackIA - Identificar camaras USB (pulsa cualquier tecla)"
    cv2.imshow(window, grid)
    cv2.waitKey(0)
    try:
        cv2.destroyWindow(window)
    except cv2.error:
        pass


def parse_indices(raw: str, count: int) -> tuple[int, ...]:
    """Leer los índices que el operador fijó, sin tocar la cámara todavía.

    Fijar los índices a mano es la forma fiable de dejar fuera la webcam
    integrada: el orden en que Windows enumera las cámaras USB cambia entre
    arranques, y basta un reinicio para que la integrada quede primera.
    """
    pieces = [piece.strip() for piece in raw.replace(';', ',').split(',')]
    pieces = [piece for piece in pieces if piece]
    if not all(piece.isdecimal() for piece in pieces):
        raise ValueError(f'--indices espera números separados por coma, no {raw!r}')
    indices = tuple(int(piece) for piece in pieces)
    if len(indices) != count:
        raise ValueError(
            f'--indices trae {len(indices)} índices y --cameras pide {count}. '
            f'Usa --cameras {len(indices)} o corrige la lista')
    if len(set(indices)) != len(indices):
        raise ValueError(f'--indices repite un índice: {raw!r}')
    return indices


def select_cameras(cameras: list[tuple[int, str]], count: int = 3, choose: bool = False) -> tuple[int, ...]:
    if not 1 <= count <= 3:
        raise ValueError("La cantidad de cámaras debe estar entre 1 y 3.")
    if len(cameras) < count:
        raise RuntimeError(
            f"Se detectaron {len(cameras)} cámaras; se necesitan al menos {count}. "
            f"Conecta las {count} cámaras USB y cierra las aplicaciones que puedan usarlas."
        )
    if len(cameras) == count and not choose:
        return tuple(index for index, _ in cameras)

    print(
        f"Se detectaron {len(cameras)} cámaras. Elige el orden de las {count} cámaras USB "
        "(excluye la integrada, si aparece):"
    )
    for index, name in cameras:
        print(f"  {index}: {name}")

    selected = []
    available_indices = [index for index, _ in cameras]
    # Un `while True` aquí se cuelga para siempre si la entrada no es
    # interactiva: un .bat con doble clic puede devolver cadena vacía sin
    # parar, y el proceso queda girando sin que nadie lo vea.
    attempts_left = 10 * count
    for position in range(1, count + 1):
        while True:
            if attempts_left <= 0:
                raise RuntimeError(
                    "No se recibió una selección de cámaras válida. Arranca con "
                    "--indices (por ejemplo --indices 1,2) para fijarlas sin preguntar.")
            attempts_left -= 1
            choice = input(f"Índice de la cámara USB externa {position}: ").strip()
            if (choice.isdecimal() and int(choice) in available_indices
                    and int(choice) not in selected):
                selected.append(int(choice))
                break
            print("Índice no válido; elige una cámara detectada distinta de las anteriores.")
    return tuple(selected)


def informar_camaras_a_e5(extra_args: list[str], mensaje: str) -> None:
    """Si la estación no puede ni arrancar por las cámaras, que el operador lo vea en E5.

    Se encola en la misma carpeta que usa la estación: si E5 no responde ahora,
    el error se envía en el próximo arranque que sí funcione.
    """
    if "--enviar-e5" not in extra_args:
        return
    try:
        url = extra_args[extra_args.index("--enviar-e5") + 1]
        salida = (extra_args[extra_args.index("--output") + 1]
                  if "--output" in extra_args else "salidas_estacion2")
        from .e5_errores import ErrorReporter
        reporter = ErrorReporter(salida, url, timeout=2., log=lambda texto: None)
        reporter.report("camara_no_disponible", f"La estación 1 no pudo arrancar: {mensaje}",
                        "falla", detalle={"etapa": "arranque"})
        reporter.close(wait=3.)
        if reporter.enviados:
            print("Se informó el problema de cámaras a E5.")
        else:
            print("No se pudo informar a E5 ahora; queda guardado para el próximo arranque.")
    except Exception as exc:  # informar nunca debe tapar el error real
        print(f"(No se pudo preparar el aviso a E5: {exc})", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Lanzador multicámara de estación 1 en Windows")
    parser.add_argument("--cameras", type=int, choices=(1, 2, 3), default=2,
                        help="Cantidad de cámaras USB a usar (por defecto 2, el montaje actual)")
    parser.add_argument("--automatico", action="store_true",
                        help="Modo automático: no pregunta nada, nombra el lote con la fecha "
                             "y captura cada naranja sola")
    parser.add_argument("--manual", action="store_true",
                        help="Fuerza el modo manual (tecla C) aunque se pida --automatico")
    parser.add_argument("--lote", default=None,
                        help="Nombre del lote; si no se da, en automático se usa la fecha")
    parser.add_argument("--indices", default=None,
                        help="Fijar los índices sin preguntar, separados por coma (ej. 1,2). "
                             "Evita que se cuele la webcam integrada")
    parser.add_argument("--collect-training", action="store_true",
                        help="Iniciar en modo recolección de ejemplos para entrenamiento")
    parser.add_argument('--timed-cycle', action='store_true',
                        help='Ciclo de cuatro segundos con las cámaras configuradas')
    parser.add_argument("--choose-cameras", action="store_true",
                        help="Elegir manualmente el orden de los índices aunque haya exactamente 3 cámaras")
    parser.add_argument("--preview", action="store_true",
                        help="Mostrar una vista rápida con el índice de cada cámara antes de seleccionar")
    args, extra_args = parser.parse_known_args(sys.argv[1:] if argv is None else argv)
    if args.timed_cycle and args.collect_training:
        parser.error('El ciclo no se combina con la recolección de ejemplos')
    if args.timed_cycle:
        # El montaje usa dos cámaras directas a los puertos USB nativos. Lo único
        # que hay que coordinar es que E2 espere ese mismo número de fotos.
        print(f'Estación configurada con {args.cameras} cámaras: se entrega una foto '
              f'por cámara, {args.cameras} por naranja. '
              f'E2 debe correr su listener con --expected-photos {args.cameras}.')

    try:
        cameras = discover_cameras()
        if cameras:
            print("Cámaras detectadas:")
            for index, name in cameras:
                print(f"  {index}: {name}")
        else:
            print("Cámaras detectadas: ninguna")
        if not args.indices and not args.choose_cameras:
            cameras = drop_integrated(cameras, args.cameras)
        if args.preview and len(cameras) >= args.cameras:
            preview_cameras(cameras)
        if args.indices:
            selected = parse_indices(args.indices, count=args.cameras)
            print('Índices fijados por --indices: '
                  + ', '.join(str(index) for index in selected))
        else:
            selected = select_cameras(cameras, count=args.cameras,
                                      choose=args.choose_cameras)
    except (RuntimeError, ValueError, EOFError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        if isinstance(exc, RuntimeError):
            informar_camaras_a_e5(extra_args, str(exc))
        return 1

    automatic = args.automatico and not args.manual and args.timed_cycle
    if args.lote:
        lot = args.lote
    elif automatic:
        # Un lote nuevo por cada arranque: los ids de naranja empiezan en N001 y
        # no chocan con los de una sesión anterior ya enviada a E5.
        from datetime import datetime
        lot = datetime.now().strftime("Lote_%Y%m%d_%H%M%S")
        print(f"Lote: {lot}")
    else:
        lot = input("ID del lote (ej. Prueba_001) [Prueba_001]: ").strip() or "Prueba_001"
    collect_training = args.collect_training
    auto_mode = "" if collect_training or args.timed_cycle else input("¿Captura automática al pasar la fruta? (S/N) [S]: ").strip()
    command = [
        sys.executable, "-m", "src.paired_capture",
        "--lot", lot,
        "--camera", str(selected[0]),
    ]
    if len(selected) >= 2:
        command.extend(["--camera-2", str(selected[1])])
    if len(selected) >= 3:
        command.extend(["--camera-3", str(selected[2])])
    if not collect_training and not args.timed_cycle and auto_mode.lower() != "n":
        command.append("--auto")
    if args.timed_cycle:
        command.append('--timed-cycle')
    if automatic:
        command.append('--auto-ciclo')
    if collect_training:
        command.append("--collect-training")
    command.extend(extra_args)
    return subprocess.call(command)


if __name__ == "__main__":
    raise SystemExit(main())
