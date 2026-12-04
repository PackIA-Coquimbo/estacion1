"""Three-camera cycle runner, replayable without hardware and with bounded queues."""
import hashlib
import json
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Thread
import time

from PIL import Image

from .async_capture import Evaluator, Frame, LatestCamera
from .camera import frame_to_image, open_camera
from .capture_cycle import ACTIVE, CAMERAS, CaptureCycle, CycleSettings
from .cycle_output import prepare_capture, snapshot, load_ready
from .cycle_output import dump
from .cycle_trigger import TriggerInbox
from .paired_capture import next_fruit_id, rotate_image


class BackgroundWriter:
    def __init__(self, writer):
        self.writer = writer
        self.jobs, self.results = Queue(maxsize=2), Queue()
        self.thread = Thread(target=self._run)
        self.thread.start()

    def submit(self, data):
        try:
            self.jobs.put_nowait(data)
            return True
        except Full:
            return False

    def _run(self):
        while True:
            data = self.jobs.get()
            if data is None:
                return
            try:
                result = self.writer(data)
            except Exception as exc:
                result = {'capture_complete': False, 'completed_at': time.monotonic(),
                          'error': type(exc).__name__ + ': ' + str(exc)}
            self.results.put((data['capture_id'], result))

    def close(self):
        # Capture deadlines don't wait for this; explicit shutdown drains evidence.
        self.jobs.put(None)
        self.thread.join()


class DuplicateFruitError(RuntimeError):
    pass


class CycleRunner:
    def __init__(self, detector, configs, output, evidence, model_version='unknown', settings=None,
                 references=None, clock=time.monotonic, writer=None, requests=None):
        if set(configs) != set(CAMERAS):
            raise ValueError('El ciclo exige tres cámaras diferentes')
        self.clock, self.configs = clock, configs
        self.output, self.evidence, self.model_version = Path(output), Path(evidence), model_version
        self.settings = settings or CycleSettings()
        self.evaluator = Evaluator(detector, configs, references, clock)
        self.writer = BackgroundWriter(writer or (lambda data: prepare_capture(
                            data, self.output, self.evidence, clock=self.clock)))
        self.cycle, self.save_enqueued = None, False
        self.reported_errors = set()
        self.completed = []
        self.completed_count = 0
        self.requests = requests
        self.request_limit = None
        self.requests_started = 0
        self.ready_fruits = {}
        for path in self.output.rglob('naranja*.json'):
            try:
                metadata = load_ready(path)
                if metadata.get('version_interfaz') == 3:
                    self.ready_fruits[(metadata['id_lote'], metadata['id_fruta'])] = metadata['id_captura']
            except (OSError, ValueError, KeyError):
                continue

    def start(self, lot_id, fruit_id, capture_id=None):
        self._collect_outputs()
        if (lot_id, fruit_id) in self.ready_fruits:
            raise DuplicateFruitError('Esta naranja ya tiene captura lista; usa N para la siguiente')
        if self.cycle is not None and (self.cycle.state in ACTIVE or not self.save_enqueued):
            raise RuntimeError('Termina el ciclo actual antes de iniciar otro')
        if (self.cycle is not None and self.cycle.lot_id == lot_id and self.cycle.fruit_id == fruit_id
                and self.cycle.result is None):
            raise RuntimeError('Espera el resultado del guardado antes de reintentar la misma naranja')
        self.cycle = CaptureCycle(lot_id, fruit_id, self.clock(), self.settings, capture_id)
        self.save_enqueued, self.reported_errors = False, set()
        self.evaluator.set_cycle(self.cycle.capture_id)
        return self.cycle

    def poll(self, frames, errors=None):
        self._collect_outputs()
        self._start_request()
        cycle = self.cycle
        if cycle is None:
            return
        for result in self.evaluator.drain():
            ticket, image, quality, position, duration, _, error = result
            cycle.accept(ticket, image, quality, position, duration, self.clock(), error)
        now = self.clock()
        cycle.tick(now)
        for camera, reason in (errors or {}).items():
            if reason and (camera, reason) not in self.reported_errors:
                cycle.reasons[camera][reason] += 1
                self.reported_errors.add((camera, reason))
        if cycle.state == 'CAPTURING':
            # Missing cameras get first chance; one outstanding job per camera.
            order = sorted(CAMERAS, key=lambda c: (bool(cycle.candidates[c]), cycle.counts[c]))
            for camera in order:
                frame = frames.get(camera)
                if frame is None:
                    continue
                ticket = cycle.reserve(camera, frame.sequence, frame.captured_at, now)
                if ticket is None:
                    continue
                image = frame.pixels if isinstance(frame.pixels, Image.Image) else frame_to_image(frame.pixels)
                image = rotate_image(image, self.configs[camera].rotation)
                if not self.evaluator.submit(ticket, image, cycle.selection_end):
                    cycle.release(ticket)
                    cycle.reasons[camera]['cola_inferencia_llena'] += 1
        if cycle.can_select(now):
            begin = self.clock()
            cycle.select(now)
            cycle.selection_ms = max(0., self.clock()-begin)*1000
        if cycle.selected is not None and not self.save_enqueued:
            self.save_enqueued = self.writer.submit(snapshot(cycle, self.configs, self.model_version))
        self._collect_outputs()
        cycle.tick(self.clock())

    def _collect_outputs(self):
        while True:
            try:
                capture_id, result = self.writer.results.get_nowait()
            except Empty:
                break
            self.completed.append((capture_id, result))
            self.completed = self.completed[-32:]
            self.completed_count += 1
            if self.requests is not None:
                self.requests.completed(capture_id, result)
            if result.get('capture_complete'):
                payload = result['result_payload']
                self.ready_fruits[(payload['lot_id'], payload['fruit_id'])] = capture_id
            if self.cycle is not None and capture_id == self.cycle.capture_id:
                self.cycle.finish(result, result['completed_at'])
                if result.get('error'):
                    self.cycle.state = 'ERROR'

    def _start_request(self):
        if self.requests is None:
            return
        if self.request_limit is not None and self.requests_started >= self.request_limit:
            return
        if self.cycle is not None and (self.cycle.state in ACTIVE or not self.save_enqueued):
            return
        request = self.requests.peek()
        if request is not None:
            previous = self.ready_fruits.get((request.lot_id, request.fruit_id))
            if previous:
                self.requests.rejected(request, previous)
                return
            if (self.cycle is not None and self.cycle.fruit_id == request.fruit_id
                    and self.cycle.lot_id == request.lot_id and self.cycle.result is None):
                return
            cycle = self.start(request.lot_id, request.fruit_id)
            cycle.request_id = request.event_id
            self.requests.started(request, cycle.capture_id)
            self.requests_started += 1

    def close(self):
        if self.cycle is not None and self.cycle.selected is None:
            self.cycle.abort()
            self.cycle.select(self.clock())
        if self.cycle is not None and not self.save_enqueued:
            # Only shutdown may wait on backpressure, to preserve already captured data.
            self.writer.jobs.put(snapshot(self.cycle, self.configs, self.model_version))
            self.save_enqueued = True
        self.evaluator.close()
        self.writer.close()


def settings_from_args(args):
    return CycleSettings(stabilization=args.stabilization, burst=args.cycle_burst,
                         timeout=args.cycle_timeout, max_candidates=args.cycle_candidates,
                         interval=args.burst_interval_ms/1000,
                         sharpness_ratio=args.burst_min_sharpness_ratio)


def run(args, configs, references):
    settings = settings_from_args(args)
    warmup_started = time.monotonic()
    print('Preparando el detector antes de iniciar los ciclos...', flush=True)
    if hasattr(args.position_detector, 'warmup'):
        args.position_detector.warmup((args.capture_width, args.capture_height))
    print(f'Detector preparado en {(time.monotonic()-warmup_started):.2f}s. Ciclo disponible.', flush=True)
    model_version = args.yolo_model.name + ':' + hashlib.sha256(args.yolo_model.read_bytes()).hexdigest()[:16]
    requests = TriggerInbox(args.trigger_dir, args.evidence/'eventos') if args.trigger_dir else None
    runner = CycleRunner(args.position_detector, configs, args.output, args.evidence,
                         model_version, settings, references, requests=requests)
    if args.image:
        runner.request_limit = args.max_cycles
    try:
        if args.image:
            return replay(args, runner)
        return live(args, runner)
    finally:
        runner.close()


def replay(args, runner):
    sources = {}
    for camera, path in zip(CAMERAS, (args.image, args.image_2, args.image_3)):
        with Image.open(path) as image:
            sources[camera] = image.convert('RGB')
    if runner.requests is None:
        runner.start(args.lot, args.fruit)
    sequence = 0
    # Replay refreshes timestamps, not image contents. It does not simulate USB performance.
    while True:
        now = runner.clock(); sequence += 1
        runner.poll({c: Frame(sequence, now, image) for c, image in sources.items()})
        cycle = runner.cycle
        if cycle and cycle.result is not None and (runner.requests is None or runner.completed_count >= args.max_cycles):
            print(json.dumps(cycle.result, ensure_ascii=False))
            return 0 if cycle.state == 'READY' else 2
        if runner.requests is None and cycle and cycle.state == 'INCOMPLETE' and runner.clock() > cycle.deadline + .1:
            print('INCOMPLETE: plazo agotado; se conservan las evidencias pendientes')
            return 2
        time.sleep(.01)


def live(args, runner):
    import cv2
    import numpy as np
    from .paired_capture import _fit_preview
    sources = {}
    try:
        for camera, index in zip(CAMERAS, (args.camera, args.camera_2, args.camera_3)):
            sources[camera] = LatestCamera(lambda i=index: open_camera(
                                    'opencv', i, args.capture_width, args.capture_height)).start()
        session = args.evidence/'sesiones'/(args.lot+'.json')
        fruit = args.fruit
        if session.exists() and not args.fruit_explicit and runner.requests is None:
            fruit = json.loads(session.read_text(encoding='utf-8'))['fruit_id']
        if runner.requests is None:
            dump(session, {'fruit_id': fruit})
        print('C: iniciar/reintentar ciclo de 4s | N: siguiente naranja física | Q: guardar y salir')
        print('Solo local. La señal real de cinta y el transporte se conectan por contrato.')
        announced = None
        while True:
            frames, errors = {}, {}
            for camera, source in sources.items():
                frame, error = source.snapshot()
                if frame is not None:
                    frames[camera] = frame
                errors[camera] = error
            runner.poll(frames, errors)
            cycle = runner.cycle
            if cycle and runner.requests is not None:
                fruit = cycle.fruit_id
            state = cycle.state if cycle else 'WAITING'
            identity = (cycle.capture_id, state) if cycle else None
            if cycle and state in {'READY', 'INCOMPLETE', 'ERROR'} and identity != announced:
                print(f'{fruit}: {state} | {cycle.result or cycle.reasons}')
                announced = identity
            tiles = []
            for number, camera in enumerate(CAMERAS, 1):
                if camera in frames:
                    image = frame_to_image(frames[camera].pixels)
                    image = rotate_image(image, runner.configs[camera].rotation)
                    pixels = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR)
                    tile, _ = _fit_preview(pixels, 400, 280)
                else:
                    tile = np.zeros((280, 400, 3), np.uint8)
                age = runner.clock()-frames[camera].captured_at if camera in frames else float('inf')
                label = f'Camara {number}: ' + ('SIN SENAL' if errors[camera] or age > .5 else 'CONECTADA')
                cv2.putText(tile, label, (10, 25), cv2.FONT_HERSHEY_SIMPLEX, .55, (0, 220, 255), 1)
                if cycle:
                    cv2.putText(tile, f'{cycle.counts[camera]} candidatas, {len(cycle.candidates[camera])} validas',
                                (10, 252), cv2.FONT_HERSHEY_SIMPLEX, .5, (255, 255, 255), 1)
                tiles.append(tile)
            display = cv2.hconcat(tiles)
            remaining = max(0., cycle.deadline-runner.clock()) if cycle and state in ACTIVE else 0.
            cv2.putText(display, f'{fruit}  {state}  {remaining:.1f}s | C:ciclo N:siguiente Q:salir',
                        (10, 277), cv2.FONT_HERSHEY_SIMPLEX, .55, (255, 255, 255), 1)
            cv2.imshow('PackIA - Ciclo de tres camaras', display)
            key = cv2.waitKey(15) & 0xff
            if key in (ord('q'), 27) or cv2.getWindowProperty('PackIA - Ciclo de tres camaras', cv2.WND_PROP_VISIBLE) < 1:
                return 0
            if key == ord('c'):
                try:
                    if runner.requests is None:
                        runner.start(args.lot, fruit)
                    else:
                        print('Esperando evento en la bandeja de prueba; C no cambia su identidad')
                except RuntimeError as exc:
                    print(exc)
            if key == ord('n') and runner.requests is None:
                if cycle and cycle.state in ACTIVE:
                    print('Termina el ciclo antes de cambiar de naranja')
                else:
                    fruit = next_fruit_id(fruit)
                    dump(session, {'fruit_id': fruit})
    finally:
        for source in sources.values():
            source.close()
        cv2.destroyAllWindows()
