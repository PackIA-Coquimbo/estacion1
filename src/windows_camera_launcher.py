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
    for position in range(1, count + 1):
        while True:
            choice = input(f"Índice de la cámara USB externa {position}: ").strip()
            if (choice.isdecimal() and int(choice) in available_indices
                    and int(choice) not in selected):
                selected.append(int(choice))
                break
            print("Índice no válido; elige una cámara detectada distinta de las anteriores.")
    return tuple(selected)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Lanzador multicámara de estación 1 en Windows")
    parser.add_argument("--cameras", type=int, choices=(1, 2, 3), default=3,
                        help="Cantidad de cámaras USB a usar (por defecto 3)")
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
    if args.timed_cycle and args.cameras < 3:
        # Dos cámaras es una configuración válida: el contrato con E2 define
        # tres vistas, pero impedir el arranque deja la estación inutilizable
        # cuando el equipo no admite la tercera.
        print(f'Estación configurada con {args.cameras} cámaras. El contrato con E2 '
              f'define tres vistas: pide a esa estación --expected-photos '
              f'{args.cameras} antes de entregar en producción.')

    try:
        cameras = discover_cameras()
        if cameras:
            print("Cámaras detectadas:")
            for index, name in cameras:
                print(f"  {index}: {name}")
        else:
            print("Cámaras detectadas: ninguna")
        if args.preview and len(cameras) >= args.cameras:
            preview_cameras(cameras)
        selected = select_cameras(cameras, count=args.cameras, choose=args.choose_cameras)
    except (RuntimeError, ValueError, EOFError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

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
    if collect_training:
        command.append("--collect-training")
    command.extend(extra_args)
    return subprocess.call(command)


if __name__ == "__main__":
    raise SystemExit(main())
