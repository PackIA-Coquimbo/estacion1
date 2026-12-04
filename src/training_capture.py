"""Responsive original-frame collection; no detector required and no implicit labels."""
from pathlib import Path
import time
from uuid import uuid4

from .async_capture import LatestCamera
from .camera import frame_to_image, open_camera
from .detector import PositionResult
from .image_quality import QualityResult
from .paired_capture import _fit_preview, next_fruit_id, rotate_image
from .timed_capture import BackgroundWriter
from .training_samples import save_samples


class TrainingCollector:
    def __init__(self, root, save=save_samples):
        self.root = Path(root)
        def write(data):
            pending = {c: (QualityResult(False, ('pendiente_revision',), {}),
                          PositionResult(False, 'anotacion_pendiente', 'pendiente_etiquetado', {}))
                       for c in data['images']}
            paths = save(data['images'], data['fruit_id'], data['lot_id'], pending, self.root)
            return {'fruit_id': data['fruit_id'], 'paths': [str(p) for p in paths]}
        self.writer = BackgroundWriter(write)

    def submit(self, images, fruit_id, lot_id):
        return self.writer.submit({'capture_id': uuid4().hex,
                    'images': {c: image.copy() for c, image in images.items()},
                    'fruit_id': fruit_id, 'lot_id': lot_id})

    def close(self):
        self.writer.close()


def run(args, configs):
    import cv2
    import numpy as np
    indices = dict(zip(configs, (args.camera, args.camera_2, args.camera_3)))
    if len(set(indices.values())) != len(indices):
        raise ValueError('No repitas índices de cámaras')
    sources = {}
    collector = TrainingCollector(args.training_dir)
    fruit = args.fruit
    saved = 0
    try:
        for camera, index in indices.items():
            sources[camera] = LatestCamera(lambda i=index: open_camera(
                                'opencv', i, args.capture_width, args.capture_height)).start()
        print('T: guardar originales, incluso vacíos | N: siguiente naranja física | Q: terminar guardados')
        print('No se ejecuta YOLO durante la recolección. Etiquetado manual pendiente.')
        while True:
            images, tiles = {}, []
            for number, (camera, source) in enumerate(sources.items(), 1):
                frame, error = source.snapshot()
                if frame is not None and not error and time.monotonic()-frame.captured_at < .5:
                    image = rotate_image(frame_to_image(frame.pixels), configs[camera].rotation)
                    images[camera] = image
                    tile, _ = _fit_preview(cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR), 400, 280)
                else:
                    tile = np.zeros((280, 400, 3), np.uint8)
                cv2.putText(tile, f'Camara {number}: '+('LISTA' if camera in images else 'SIN SENAL'),
                            (10, 25), cv2.FONT_HERSHEY_SIMPLEX, .55, (0, 220, 255), 1)
                tiles.append(tile)
            display = cv2.hconcat(tiles)
            cv2.putText(display, f'{fruit} | T:guardar N:siguiente naranja Q:salir',
                        (10, 275), cv2.FONT_HERSHEY_SIMPLEX, .55, (255, 255, 255), 1)
            cv2.imshow('PackIA - Datos de entrenamiento', display)
            key = cv2.waitKey(15) & 0xff
            if key == ord('t'):
                if images and collector.submit(images, fruit, args.lot):
                    saved += 1
                    print(f'Guardado en cola para {fruit}: {len(images)}/{len(configs)} cámaras')
                else:
                    print('No se guardó: cámara sin señal o cola de disco ocupada; reintenta T')
            if key == ord('n'):
                fruit = next_fruit_id(fruit)
            while not collector.writer.results.empty():
                _, result = collector.writer.results.get_nowait()
                print(result)
            if key in (ord('q'), 27) or cv2.getWindowProperty('PackIA - Datos de entrenamiento', cv2.WND_PROP_VISIBLE) < 1:
                return 0 if saved else 1
    finally:
        for source in sources.values():
            source.close()
        collector.close()
        cv2.destroyAllWindows()
