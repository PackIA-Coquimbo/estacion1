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
from .send_e5 import e5_fruit_id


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


def _motion_sample(pixels, size=(64, 48)):
    """Reducir a gris y pequeño: comparar cuadros completos no aporta y cuesta.

    A 64x48 el ruido del sensor se promedia y queda la silueta, que es lo que
    distingue "llegó una naranja" de "cambió un poco la luz".
    """
    import cv2
    import numpy as np

    array = np.asarray(pixels)
    if array.ndim == 3:
        array = cv2.cvtColor(array, cv2.COLOR_BGR2GRAY)
    return cv2.resize(array, size, interpolation=cv2.INTER_AREA).astype('float32')


class E5Sender:
    """Entregar a E5 sin robar tiempo al ciclo.

    La cinta solo se detiene cuatro segundos y esos cuatro segundos son para
    capturar. Subir por HTTP desde el hilo del ciclo haría que una E5 lenta o
    caída se coma el plazo de la naranja siguiente, así que la subida va en un
    hilo aparte y los errores se guardan para el panel en vez de propagarse.

    `drain` de send_e5 es idempotente: lleva comprobantes por fruta y por vista,
    así que llamarlo de más no reenvía nada ni duplica registros.
    """

    def __init__(self, outbox, base_url, timeout=3., views='mejor', drainer=None,
                 retry_every=10., log=print):
        self.outbox, self.base_url = Path(outbox), base_url
        self.timeout, self.views = timeout, views
        self._drainer = drainer
        # Si E5 no responde (apagada, sin lote activo, cable suelto), las fotos
        # ya están guardadas: se reintenta solo cada `retry_every` segundos.
        # Sin esto, lo de la última naranja no se enviaba nunca.
        self.retry_every = retry_every
        self.log = log
        self.on_rejected = None
        self.pending_lot = None
        self.jobs = Queue()
        self.sent = 0
        self.errors = []
        self.thread = Thread(target=self._run, daemon=True)
        self.thread.start()

    def _drain(self, lot):
        if self._drainer is not None:
            return self._drainer(self.outbox, lot, self.base_url, self.timeout,
                                 views=self.views)
        # Importar aquí evita cargar el cliente HTTP cuando no se entrega a E5.
        from .send_e5 import drain
        return drain(self.outbox, lot, self.base_url, self.timeout, views=self.views)

    def nudge(self, lot):
        self.jobs.put(lot)

    def _run(self):
        while True:
            try:
                lot = self.jobs.get(timeout=self.retry_every)
            except Empty:
                if self.pending_lot is None:
                    continue
                lot = self.pending_lot
            if lot is None:
                return
            try:
                sent = self._drain(lot)
            except Exception as exc:
                # Una E5 caída no puede tumbar la estación: se anota y se reintenta.
                message = str(exc) or type(exc).__name__
                status = getattr(exc, 'status', None)
                sin_lote = status == 409 and 'lote activo' in str(getattr(exc, 'detail', ''))
                if status is not None and not sin_lote and self.on_rejected is not None:
                    # E5 contestó y rechazó: eso sí lo tiene que ver el operador.
                    try:
                        self.on_rejected(lot, exc)
                    except Exception:
                        pass
                if self.pending_lot is None:
                    self.log(f'E5 no recibió el envío: {message}. Las fotos quedan '
                             f'guardadas y se reintenta cada {self.retry_every:.0f} s.')
                self.pending_lot = lot
                self.errors.append(message)
                del self.errors[:-3]
                continue
            if self.pending_lot is not None:
                self.log('E5 volvió a responder: se enviaron los pendientes.')
            self.pending_lot = None
            self.errors.clear()
            self.sent += sent
            if sent:
                self.log(f'E5: recibió {sent} naranja(s) con sus fotos '
                         f'({self.sent} en esta sesión).')

    def status(self):
        if self.errors:
            return f'E5: {self.sent} enviadas | reintentando: {self.errors[-1][:52]}'
        return f'E5: {self.sent} enviadas'

    def close(self):
        self.jobs.put(None)
        self.thread.join(timeout=10)


class DuplicateFruitError(RuntimeError):
    pass


class CycleRunner:
    def __init__(self, detector, configs, output, evidence, model_version='unknown', settings=None,
                 references=None, clock=time.monotonic, writer=None, requests=None,
                 e5_base_url=None, e5_timeout=3., e5_views='mejor', e5_sender=None):
        # El montaje usa dos cámaras USB directas. Se admite cualquier
        # subconjunto configurado: si una no responde, el paquete queda marcado
        # incompleto, que es lo honesto, y el resto del flujo se prueba igual.
        unknown = set(configs) - set(CAMERAS)
        if unknown or not configs:
            raise ValueError(f'Cámaras desconocidas en el ciclo: {sorted(unknown)}'
                             if unknown else 'El ciclo requiere al menos una cámara')
        self.cameras = tuple(camera for camera in CAMERAS if camera in configs)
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
        self.ready_count = 0
        self.incomplete_count = 0
        self.requests = requests
        self.last_lot = None
        self.e5 = e5_sender
        if self.e5 is None and e5_base_url:
            self.e5 = E5Sender(self.output, e5_base_url, e5_timeout, e5_views)
        self.request_limit = None
        self.requests_started = 0
        self.allow_requests = True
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
        self.cycle = CaptureCycle(lot_id, fruit_id, self.clock(), self.settings,
                                  capture_id, self.cameras)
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
            order = sorted(self.cameras,
                           key=lambda c: (bool(cycle.candidates[c]), cycle.counts[c]))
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
            if result.get('capture_complete'):
                self.ready_count += 1
            else:
                self.incomplete_count += 1
            if self.requests is not None:
                self.requests.completed(capture_id, result)
            if result.get('capture_complete'):
                payload = result['result_payload']
                self.ready_fruits[(payload['lot_id'], payload['fruit_id'])] = capture_id
                self.last_lot = payload['lot_id']
                if self.e5 is not None:
                    self.e5.nudge(payload['lot_id'])
            if self.cycle is not None and capture_id == self.cycle.capture_id:
                self.cycle.finish(result, result['completed_at'])
                if result.get('error'):
                    self.cycle.state = 'ERROR'

    def _start_request(self):
        if self.requests is None or not self.allow_requests:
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
        if self.e5 is not None:
            # El writer ya terminó, así que lo último capturado está en el
            # outbox: un empujón final lo alcanza antes de cerrar.
            if self.last_lot:
                self.e5.nudge(self.last_lot)
            self.e5.close()


# Motivos que solo dicen "no había fruta a la vista", no que la fruta saliera mal.
SIN_FRUTA = frozenset({'fruta_ausente', 'fotograma_antiguo', 'inferencia_fuera_de_plazo',
                       'cola_inferencia_llena'})


def fruit_was_seen(cycle, cameras):
    """¿Alguna cámara vio la naranja en el ciclo, aunque fuera con la foto mala?"""
    return any(cycle.candidates[c] or set(cycle.reasons[c]) - SIN_FRUTA for c in cameras)


def detalle_ciclo(cycle):
    return {'id_captura': cycle.capture_id,
            'camaras_faltantes': [c for c in cycle.cameras if c not in (cycle.selected or {})],
            'motivos': {c: dict(r) for c, r in cycle.reasons.items() if r}}


def mensaje_incompleta(fruit, cycle):
    partes = []
    for camera in cycle.cameras:
        if camera in (cycle.selected or {}):
            continue
        motivos = cycle.reasons[camera]
        principal = motivos.most_common(1)[0][0].replace('_', ' ') if motivos else 'sin foto válida'
        partes.append(f'{camera}: {principal}')
    return f'Captura incompleta de {fruit} ({"; ".join(partes) or "sin detalle"})'


def informar(runner, tipo, mensaje, severidad, id_fruta=None, detalle=None, clave=None):
    reporter = getattr(runner, 'errores', None)
    if reporter is not None:
        reporter.report(tipo, mensaje, severidad, id_fruta=id_fruta, detalle=detalle, clave=clave)


def descartar(runner, fruit, fruta_e5, cycle, auto, se_fue=False):
    intentos = auto.attempts
    causa = ('la naranja se fue antes de completar' if se_fue
             else f'{intentos} intentos sin captura completa')
    print(f'{fruit}: {causa}; no se envía. Se espera la siguiente naranja.')
    detalle = {**detalle_ciclo(cycle), 'intentos': intentos, 'se_fue': se_fue}
    informar(runner, 'captura_incompleta',
             f'{mensaje_incompleta(fruit, cycle)}; {causa}', 'alerta',
             id_fruta=fruta_e5, detalle=detalle)


def e5_reachability(base_url, timeout=2.):
    """Al arrancar, decir si E5 contesta. Una línea, sin detener la estación."""
    import socket
    from urllib.parse import urlsplit

    parts = urlsplit(base_url)
    host, port = parts.hostname, parts.port or (443 if parts.scheme == 'https' else 80)
    try:
        socket.create_connection((host, port), timeout=timeout).close()
        return f'E5 responde en {host}:{port}.'
    except OSError as exc:
        return (f'AVISO: E5 no responde en {host}:{port} ({exc}). La estación captura '
                'igual; las fotos quedan guardadas y se envían solas cuando E5 responda.')


def settings_from_args(args):
    return CycleSettings(stabilization=args.stabilization, burst=args.cycle_burst,
                         timeout=args.cycle_timeout, max_candidates=args.cycle_candidates,
                         interval=args.burst_interval_ms/1000,
                         sharpness_ratio=args.burst_min_sharpness_ratio)


STARTUP_BRIGHTNESS = 5.0


def frame_brightness(frame):
    import numpy as np
    return float(np.mean(frame.pixels[::32, ::32]))


def camera_ready(frame, now, min_brightness=STARTUP_BRIGHTNESS):
    """Avoid starting the physical deadline on a stale or black startup frame."""
    return (frame is not None and 0 <= now-frame.captured_at < .5
            and frame_brightness(frame) > min_brightness)


def not_ready_reason(frame, now, min_brightness=STARTUP_BRIGHTNESS):
    """Por qué no arranca: sin señal, atrasada u oscura. Con el número medido."""
    if frame is None:
        return 'no entregó ningún fotograma'
    age = now - frame.captured_at
    if not 0 <= age < .5:
        return f'su último fotograma tiene {age:.2f} s de antigüedad'
    brightness = frame_brightness(frame)
    return (f'su imagen tiene brillo {brightness:.1f} y se exige más de '
            f'{min_brightness:g} (escala 0-255). Enciende luz sobre la pista, o baja '
            'el mínimo con --brillo-arranque si quieres probar igual')


def cameras_ready(frames, now, cameras=CAMERAS, min_brightness=STARTUP_BRIGHTNESS):
    """Listas las cámaras activas; con menos de tres, solo esas."""
    return all(camera_ready(frames.get(camera), now, min_brightness)
               for camera in cameras)


def status_panel(lot, fruit, state, remaining, ready_count, incomplete_count, cameras_ok,
                 manual=True, width=1200, camera_count=3, e5_status=None,
                 auto=None):
    """Compact operator summary below the camera previews.

    El ancho sigue al número de cámaras activas: con dos, un panel de tres deja
    un hueco negro y texto fuera de pantalla.
    """
    import cv2
    import numpy as np
    panel = np.full((92, width, 3), (31, 43, 38), dtype=np.uint8)
    cv2.putText(panel, f'LOTE {lot[:22]}   FRUTA {fruit[:22]}', (14, 29),
                cv2.FONT_HERSHEY_SIMPLEX, .62, (255, 255, 255), 2)
    if state in ACTIVE:
        message, color = f'CAPTURANDO  {remaining:.1f} s restantes', (0, 220, 255)
    elif state == 'READY':
        message, color = ('CAPTURA LISTA  |  N: siguiente fruta' if manual else
                          'CAPTURA LISTA  |  Esperando siguiente evento'), (100, 235, 130)
    elif state in {'INCOMPLETE', 'ERROR'}:
        action = ('C: reintentar esta fruta' if cameras_ok else 'Revisa las camaras') if manual else 'Revisar evento'
        message, color = f'CAPTURA INCOMPLETA  |  {action}', (90, 170, 255)
    elif cameras_ok:
        message, color = ('CAMARAS LISTAS  |  C: iniciar ciclo' if manual else
                          'CAMARAS LISTAS  |  Esperando evento'), (100, 235, 130)
    else:
        message, color = (f'ESPERANDO {camera_count} CAMARAS CON IMAGEN', (90, 170, 255))
    cv2.putText(panel, message, (14, 66), cv2.FONT_HERSHEY_SIMPLEX, .62, color, 2)
    summary = f'Esta sesion: {ready_count} listas  |  {incomplete_count} incompletas'
    (summary_width, _), _ = cv2.getTextSize(summary, cv2.FONT_HERSHEY_SIMPLEX, .48, 1)
    cv2.putText(panel, summary, (max(14, width - summary_width - 14), 28),
                cv2.FONT_HERSHEY_SIMPLEX, .48, (255, 255, 255), 1)
    atajos = f'{auto}  |  Q: salir' if auto else 'Q: salir'
    (quit_width, _), _ = cv2.getTextSize(atajos, cv2.FONT_HERSHEY_SIMPLEX, .46, 1)
    cv2.putText(panel, atajos, (max(14, width - quit_width - 14), 66),
                cv2.FONT_HERSHEY_SIMPLEX, .46, (255, 255, 255), 1)
    if e5_status:
        # Naranja si hay error, verde si va limpio: la entrega falla en silencio
        # si no se muestra, y el operador se enteraría recién al revisar logs.
        color = (90, 170, 255) if 'error' in e5_status else (120, 220, 120)
        (e5_width, _), _ = cv2.getTextSize(e5_status, cv2.FONT_HERSHEY_SIMPLEX, .46, 1)
        cv2.putText(panel, e5_status, (max(14, width - e5_width - 14), 47),
                    cv2.FONT_HERSHEY_SIMPLEX, .46, color, 1)
    return panel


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
                         model_version, settings, references, requests=requests,
                         e5_base_url=getattr(args, 'enviar_e5', None),
                         e5_timeout=getattr(args, 'e5_timeout', 3.),
                         e5_views=getattr(args, 'e5_vistas', 'mejor'))
    if runner.e5 is not None:
        print(f'Entrega a E5 activada: {args.enviar_e5}', flush=True)
        print(e5_reachability(args.enviar_e5), flush=True)
        from .e5_errores import ErrorReporter
        runner.errores = ErrorReporter(args.output, args.enviar_e5,
                                       timeout=getattr(args, 'e5_timeout', 3.)).start()
        runner.e5.on_rejected = lambda lot, exc: runner.errores.report(
            'entrega_fallida', f'E5 rechazó el envío de E1: {exc.detail}', 'alerta',
            detalle={'estado_http': exc.status, 'lote_estacion': lot}, clave=str(exc.status))
        pendientes = runner.errores.pendientes_count()
        if pendientes:
            print(f'Hay {pendientes} errores de sesiones anteriores por informar a E5; '
                  'se envían en segundo plano.', flush=True)
    if args.image:
        runner.request_limit = args.max_cycles
    try:
        if args.image:
            return replay(args, runner)
        return live(args, runner)
    finally:
        runner.close()
        if getattr(runner, 'errores', None) is not None:
            runner.errores.close()


def replay(args, runner):
    sources = {}
    for camera, path in zip(CAMERAS, (args.image, args.image_2, args.image_3)):
        if path is None or camera not in runner.cameras:
            continue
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
    watcher = None
    try:
        api = getattr(args, 'backend', None)
        force_mjpg = getattr(args, 'force_mjpg', True)
        for camera, index in zip(CAMERAS, (args.camera, args.camera_2, args.camera_3)):
            # Solo las cámaras que el ciclo tiene activas: con --camera-3 sin
            # valor, abrir a ciegas reventaba antes de llegar al primer ciclo.
            if index is None or camera not in runner.cameras:
                continue
            sources[camera] = LatestCamera(lambda i=index: open_camera(
                                    'opencv', i, args.capture_width, args.capture_height,
                                    None, api, force_mjpg)).start()
            minimum = getattr(args, 'brillo_arranque', STARTUP_BRIGHTNESS)
            ready_by = time.monotonic() + 10.
            frame = None
            while time.monotonic() < ready_by:
                frame, error = sources[camera].snapshot()
                if camera_ready(frame, time.monotonic(), minimum):
                    break
                time.sleep(.05)
            else:
                detail = not_ready_reason(frame, time.monotonic(), minimum)
                mensaje = (f'La cámara {index} ({camera}) no arrancó: {detail}.'
                           + (f' Error del driver: {error}' if error else ''))
                informar(runner, 'camara_no_disponible', mensaje, 'falla',
                         detalle={'camara': camera, 'indice': index, 'error': str(error or detail),
                                  'resolucion': [args.capture_width, args.capture_height]})
                raise RuntimeError(mensaje)
        session = args.evidence/'sesiones'/(args.lot+'.json')
        fruit = args.fruit
        if session.exists() and not args.fruit_explicit and runner.requests is None:
            fruit = json.loads(session.read_text(encoding='utf-8'))['fruit_id']
        if runner.requests is None:
            dump(session, {'fruit_id': fruit})
        auto = watcher = None
        pending_retry = False
        if getattr(args, 'auto_ciclo', False) and runner.requests is None:
            from .auto_station import (VERIFICANDO, AutoController, PresenceWatcher,
                                       roi_sample, spots_from_cycle)

            default_limit = getattr(args.position_detector, 'confidence', .25)
            fire_confidence = {camera: runner.configs[camera].yolo_confidence or default_limit
                               for camera in runner.cameras}
            auto = AutoController(runner.cameras, fire_confidence,
                                  stillness=args.auto_quietud,
                                  sensitivity=args.auto_sensibilidad,
                                  min_motion_frames=args.auto_movimiento,
                                  max_attempts=args.auto_intentos,
                                  clock=runner.clock)

            def to_image(camera, frame):
                image = frame.pixels if isinstance(frame.pixels, Image.Image) \
                    else frame_to_image(frame.pixels)
                return rotate_image(image, runner.configs[camera].rotation)

            watcher = PresenceWatcher(args.position_detector, runner.configs, runner.cameras,
                                      runner.evaluator.references, clock=runner.clock,
                                      to_image=to_image).start()
            print('MODO AUTOMÁTICO: captura cada naranja una sola vez y espera a que '
                  'la cinta la saque antes de buscar la siguiente.')
            print('Q: guardar y salir')
        else:
            print('C: iniciar/reintentar ciclo de 4s | N: siguiente naranja física | Q: guardar y salir')
        print('Solo local. La señal real de cinta y el transporte se conectan por contrato.')
        announced = None
        window = f'PackIA - Ciclo de {len(runner.cameras)} camaras'
        loop_errors = 0
        while True:
            frames, errors = {}, {}
            for camera, source in sources.items():
                frame, error = source.snapshot()
                if frame is not None:
                    frames[camera] = frame
                errors[camera] = error
            for camera, error in errors.items():
                if error:
                    informar(runner, 'camara_no_disponible',
                             f'La cámara {camera} dejó de entregar imagen: {error}', 'falla',
                             detalle={'camara': camera, 'error': str(error)}, clave=camera)
            runner.allow_requests = (
                cameras_ready(frames, runner.clock(), runner.cameras,
                              getattr(args, 'brillo_arranque', STARTUP_BRIGHTNESS))
                and not any(errors.values()))
            runner.poll(frames, errors)
            cycle = runner.cycle
            if cycle and runner.requests is not None:
                fruit = cycle.fruit_id
            state = cycle.state if cycle else 'WAITING'
            identity = (cycle.capture_id, state) if cycle else None
            if cycle and state in {'READY', 'INCOMPLETE', 'ERROR'} and identity != announced:
                if auto is not None:
                    validas = len(cycle.selected or {})
                    if state == 'READY':
                        print(f'{fruit}: COMPLETA ({validas}/{len(runner.cameras)} fotos)'
                              + (' -> se envía a E5' if runner.e5 else ''))
                    else:
                        motivos = {c: dict(r) for c, r in cycle.reasons.items() if r}
                        print(f'{fruit}: incompleta ({validas}/{len(runner.cameras)} fotos) '
                              f'| motivos: {motivos}')
                else:
                    print(f'{fruit}: {state} | {cycle.result or cycle.reasons}')
                announced = identity
                fruta_e5 = e5_fruit_id(args.lot, fruit)
                if state == 'ERROR':
                    informar(runner, 'captura_error',
                             f'El ciclo de captura de {fruit} terminó con error: '
                             f'{detalle_ciclo(cycle)["motivos"] or "sin detalle"}', 'falla',
                             id_fruta=fruta_e5, detalle=detalle_ciclo(cycle))
                elif state == 'INCOMPLETE' and auto is None:
                    informar(runner, 'captura_incompleta', mensaje_incompleta(fruit, cycle),
                             'alerta', id_fruta=fruta_e5, detalle=detalle_ciclo(cycle))
                if auto is not None:
                    decision = auto.cycle_finished(state == 'READY',
                                                   spots=spots_from_cycle(cycle),
                                                   saw_fruit=fruit_was_seen(cycle, runner.cameras))
                    if decision == 'verificar':
                        watcher.resume()  # mirar si la naranja sigue ahí antes de reintentar
                    elif decision == 'sin_naranja':
                        print(f'{fruit}: ninguna cámara vio naranja en el ciclo; se ignora '
                              'y se sigue esperando (no gasta número de fruta).')
                        watcher.resume()
                    else:
                        if decision == 'descartar':
                            descartar(runner, fruit, fruta_e5, cycle, auto)
                        # Cada naranja física lleva su propio id, aunque se haya
                        # descartado: así el número sigue a la fruta real.
                        fruit = next_fruit_id(fruit)
                        dump(session, {'fruit_id': fruit})
                        watcher.resume()
            if auto is not None:
                watcher.offer(frames)
                for observation in watcher.drain():
                    auto.observe(observation)
                if frames:
                    auto.motion({camera: roi_sample(
                                     frame.pixels,
                                     runner.configs[camera].roi
                                     if runner.configs[camera].rotation == 0 else None)
                                 for camera, frame in frames.items()})
                idle = cycle is None or cycle.state not in ACTIVE
                if pending_retry and idle and runner.allow_requests:
                    try:
                        runner.start(args.lot, fruit)
                        pending_retry = False
                    except RuntimeError:
                        pass  # el guardado anterior aún no termina; se intenta de nuevo
                elif idle and not pending_retry and auto.state == VERIFICANDO:
                    decision = auto.decide()
                    if decision == 'reintentar':
                        print(f'{fruit}: incompleta pero sigue en su lugar; reintento '
                              f'{auto.attempts + 1} de {auto.max_attempts}')
                        watcher.pause()
                        pending_retry = True
                    elif decision == 'descartar':
                        descartar(runner, fruit, e5_fruit_id(args.lot, fruit), cycle, auto,
                                  se_fue=True)
                        fruit = next_fruit_id(fruit)
                        dump(session, {'fruit_id': fruit})
                elif idle and not pending_retry and auto.decide() == 'iniciar':
                    if runner.allow_requests:
                        watcher.pause()
                        try:
                            runner.start(args.lot, fruit)
                            print(f'{fruit}: naranja detectada, capturando')
                        except RuntimeError as exc:
                            print(exc)
                            auto.start_failed()
                            watcher.resume()
                    else:
                        auto.start_failed()
            tiles = []
            # Solo las cámaras activas: un panel negro de una cámara que no existe
            # ocupa espacio y hace creer que falta algo por resolver.
            for number, camera in enumerate(runner.cameras, 1):
                if camera in frames:
                    image = frame_to_image(frames[camera].pixels)
                    image = rotate_image(image, runner.configs[camera].rotation)
                    pixels = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR)
                    tile, _ = _fit_preview(pixels, 400, 280)
                else:
                    tile = np.zeros((280, 400, 3), np.uint8)
                available = (camera_ready(frames.get(camera), runner.clock(),
                                          getattr(args, 'brillo_arranque',
                                                  STARTUP_BRIGHTNESS))
                             and not errors.get(camera))
                label = f'Camara {number}: ' + ('LISTA' if available else 'SIN IMAGEN')
                cv2.rectangle(tile, (0, 0), (400, 34), (31, 43, 38), -1)
                cv2.putText(tile, label, (10, 25), cv2.FONT_HERSHEY_SIMPLEX, .55,
                            (100, 235, 130) if available else (90, 170, 255), 2)
                if cycle:
                    cv2.putText(tile, f'{cycle.counts[camera]} candidatas, {len(cycle.candidates[camera])} validas',
                                (10, 252), cv2.FONT_HERSHEY_SIMPLEX, .5, (255, 255, 255), 1)
                tiles.append(tile)
            display = cv2.hconcat(tiles)
            remaining = max(0., cycle.deadline-runner.clock()) if cycle and state in ACTIVE else 0.
            panel = status_panel(args.lot, fruit, state, remaining, runner.ready_count,
                                 runner.incomplete_count, runner.allow_requests,
                                 manual=runner.requests is None,
                                 width=display.shape[1],
                                 camera_count=len(runner.cameras),
                                 e5_status=runner.e5.status() if runner.e5 else None,
                                 auto=auto.panel_text if auto else None)
            display = cv2.vconcat((display, panel))
            cv2.imshow(window, display)
            key = cv2.waitKey(15) & 0xff
            if key in (ord('q'), 27) or cv2.getWindowProperty(window, cv2.WND_PROP_VISIBLE) < 1:
                return 0
            if auto is not None and key in (ord('c'), ord('n')):
                print('Modo automático: la estación decide sola. Para manual, '
                      'arranca con --manual.')
                key = 255
            if key == ord('c'):
                try:
                    if runner.requests is None:
                        if runner.allow_requests:
                            runner.start(args.lot, fruit)
                        else:
                            print(f'Espera {len(runner.cameras)} cámaras con imagen '
                                  'reciente; el ciclo aún no inicia')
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
        if watcher is not None:
            watcher.close()
        for source in sources.values():
            source.close()
        cv2.destroyAllWindows()
