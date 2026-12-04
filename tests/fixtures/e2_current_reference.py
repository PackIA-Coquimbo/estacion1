# Pinned E2 protocol reference, 1901d1ea6407c75146ceab6a97467b4c385d2c94.
# AST-equivalent classes from src/station_listener.py, source commit retained.
# Classifier, E5 sender and servo dependencies are stubs; no remote requests.
from pathlib import Path
from typing import *
from datetime import datetime, timezone
import json, os, re, sys, tempfile, time
import cv2
import numpy as np
HAS_OPENCV=True
QualityPredictor=E5Client=E5AsyncSender=DeflectorController=object
DEFAULT_PHOTO_TIMEOUT_SEC=2.0
EXPECTED_PHOTOS_PER_ORANGE=2
ORANGE_PHOTO_NAME_FORMAT='{uid}-{orange}.{photo}'
ORANGE_PHOTO_PATTERN=re.compile(r'^(?P<uid>.+)-(?P<orange>\d+)\.(?P<photo>\d+)$')
ORANGE_ID_FORMAT='{uid}-{orange}'
IMAGE_EXTENSIONS={'.jpg','.jpeg','.png','.bmp','.webp','.tif','.tiff'}
VISUAL_QUALITY_MAP={'buen_estado':'alta','marginalmente_buena':'media','mal_estado':'baja'}
DEFECTS_MAP={'buen_estado':[],'marginalmente_buena':['defecto_leve'],'mal_estado':['defecto_visible']}
def utc_timestamp_iso() -> str:
    """Retorna el timestamp actual en formato ISO 8601 UTC con zona horaria ('Z')."""
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

def map_prediction_to_e2_datos(predicted_class: str, confidence: Optional[float]=None, confidence_percent: Optional[float]=None, defects: Optional[List[str]]=None) -> Dict[str, Any]:
    """
    Mapea la salida del modelo de Estación 2 al objeto `datos` del contrato v3 de E5.

    - `calidad_visual`: 'alta' | 'media' | 'baja'
    - `confianza_visual`: float en rango [0.0, 1.0]
    - `defectos_detectados`: lista de strings
    """
    if predicted_class not in VISUAL_QUALITY_MAP:
        raise ValueError(f"Clase predicha '{predicted_class}' no tiene mapeo v3 en VISUAL_QUALITY_MAP ({list(VISUAL_QUALITY_MAP.keys())}).")
    if confidence is not None:
        conf_val = float(confidence)
    elif confidence_percent is not None:
        conf_val = float(confidence_percent) / 100.0
    else:
        raise ValueError("Se requiere 'confidence' o 'confidence_percent' para calcular confianza_visual.")
    conf_val = round(max(0.0, min(1.0, conf_val)), 4)
    if defects is not None:
        detected_defects = list(defects)
    else:
        detected_defects = list(DEFECTS_MAP.get(predicted_class, []))
    return {'calidad_visual': VISUAL_QUALITY_MAP[predicted_class], 'confianza_visual': conf_val, 'defectos_detectados': detected_defects}

def build_e2_payload(id_lote: str, id_fruta: str, predicted_class: str, confidence: Optional[float]=None, confidence_percent: Optional[float]=None, defects: Optional[List[str]]=None, timestamp: Optional[str]=None) -> Dict[str, Any]:
    """Construye el mensaje completo de ingesta E2 conforme al contrato v3 de E5."""
    if not id_lote or not id_fruta:
        raise ValueError('id_lote e id_fruta son obligatorios para construir el payload v3 de E2.')
    return {'id_lote': str(id_lote), 'id_fruta': str(id_fruta), 'estacion': 'E2', 'timestamp': timestamp or utc_timestamp_iso(), 'datos': map_prediction_to_e2_datos(predicted_class=predicted_class, confidence=confidence, confidence_percent=confidence_percent, defects=defects)}

def format_orange_photo_name(uid: str, orange_number: int, photo_number: int, ext: str='.jpg') -> str:
    """Construye el nombre de archivo de una foto: format_orange_photo_name('7712323', 1, 2) -> '7712323-1.2.jpg'."""
    return ORANGE_PHOTO_NAME_FORMAT.format(uid=uid, orange=orange_number, photo=photo_number) + ext

def make_orange_id(uid: str, orange_number: int) -> str:
    """Identificador de la naranja: make_orange_id('7712323', 1) -> '7712323-1'."""
    return ORANGE_ID_FORMAT.format(uid=uid, orange=orange_number)

def parse_orange_photo_name(path: Union[str, Path]) -> Optional[Tuple[str, int, int]]:
    """
    Extrae (uid, numero_naranja, numero_foto) del nombre de archivo.
    Acepta nombres con o sin extensión de imagen: '7712323-1.2.jpg' o '7712323-1.2'.
    Retorna None si el nombre no sigue la convención.
    """
    name = Path(path).name
    if Path(name).suffix.lower() in IMAGE_EXTENSIONS:
        name = Path(name).stem
    match = ORANGE_PHOTO_PATTERN.match(name)
    if match is None:
        return None
    return (match.group('uid'), int(match.group('orange')), int(match.group('photo')))

def group_photos_by_orange(paths: Sequence[Union[str, Path]]) -> Tuple[Dict[Tuple[str, int], List[Path]], List[Path]]:
    """
    Agrupa rutas de fotos por naranja (uid, numero_naranja), ordenadas por número de foto.
    Retorna (grupos, rutas_que_no_siguen_la_convencion).
    """
    groups: Dict[Tuple[str, int], List[Tuple[int, Path]]] = {}
    unmatched: List[Path] = []
    for raw_path in paths:
        path = Path(raw_path)
        parsed = parse_orange_photo_name(path)
        if parsed is None:
            unmatched.append(path)
            continue
        uid, orange_number, photo_number = parsed
        groups.setdefault((uid, orange_number), []).append((photo_number, path))
    ordered = {key: [path for _, path in sorted(items)] for key, items in sorted(groups.items())}
    return (ordered, unmatched)

def build_orange_payload(uid: str, orange_number: int, orange_result: Dict[str, Any], expected_photos: int=EXPECTED_PHOTOS_PER_ORANGE) -> Dict[str, Any]:
    """Arma el JSON estandarizado de salida por naranja (CLI y servicio inter-estaciones)."""
    return {'station_id': 2, 'timestamp': round(time.time(), 3), 'uid': uid, 'orange_number': orange_number, 'orange_id': make_orange_id(uid, orange_number), 'predicted_class': orange_result['predicted_class'], 'confidence_percent': orange_result['confidence_percent'], 'probabilities': orange_result['probabilities'], 'photos_count': orange_result['photos_count'], 'expected_photos': expected_photos, 'complete': orange_result['photos_count'] == expected_photos, 'photos_agree': orange_result['photos_agree'], 'photos': orange_result['photos'], 'latency_preprocess_ms': orange_result['latency_preprocess_ms'], 'latency_inference_ms': orange_result['latency_inference_ms'], 'latency_total_ms': orange_result['latency_ms']}

def get_default_shm_dir() -> Path:
    """
    Retorna el directorio de memoria compartida en RAM.
    En Linux/Raspberry Pi utiliza /dev/shm (tmpfs en memoria RAM física).
    En otros entornos (desarrollo/Windows), utiliza el directorio temporal en memoria.
    """
    linux_shm = Path('/dev/shm')
    if linux_shm.exists() and linux_shm.is_dir():
        return linux_shm
    fallback = Path(tempfile.gettempdir()) / 'estacion_shm'
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback

class StationCommunicator:
    """
    Controlador del canal de intercambio de datos en RAM entre Estación 1 y Estación 2.
    Gestiona la escritura/lectura de frames y archivos de control sin tocar la MicroSD.
    """

    def __init__(self, shm_dir: Optional[Union[str, Path]]=None):
        self.shm_dir = Path(shm_dir) if shm_dir is not None else get_default_shm_dir()
        self.shm_dir.mkdir(parents=True, exist_ok=True)
        self.frame_path = self.shm_dir / 'estacion_frame.jpg'
        self.trigger_path = self.shm_dir / 'estacion_trigger.flag'
        self.manifest_path = self.shm_dir / 'estacion_manifest.json'
        self.result_path = self.shm_dir / 'estacion2_result.json'
        self.ack_path = self.shm_dir / 'estacion_ack.flag'
        self.inbox_dir = self.shm_dir / 'estacion2_inbox'
        self.results_dir = self.shm_dir / 'estacion2_results'
        self.inbox_dir.mkdir(parents=True, exist_ok=True)
        self.results_dir.mkdir(parents=True, exist_ok=True)

    def send_orange_photos_from_station1(self, uid: str, orange_number: int, frames_bgr: Sequence[np.ndarray], quality: int=95, id_lote: Optional[str]=None, id_fruta: Optional[str]=None) -> List[Path]:
        """
        Usado por la Estación 1 (o simulador): deja las fotos de una naranja en la bandeja
        como <uid>-<naranja>.<n_foto>.jpg. Cada archivo se escribe primero como .tmp y luego
        se renombra, por lo que la Estación 2 nunca lee una imagen a medio escribir.
        """
        if not HAS_OPENCV:
            raise RuntimeError('OpenCV no está disponible para codificar la imagen.')
        written: List[Path] = []
        if id_lote is not None or id_fruta is not None:
            self.write_orange_manifest(uid, orange_number, id_lote, id_fruta)
        encode_param = [int(cv2.IMWRITE_JPEG_QUALITY), quality]
        for photo_number, frame in enumerate(frames_bgr, start=1):
            success, encoded_img = cv2.imencode('.jpg', frame, encode_param)
            if not success:
                raise RuntimeError('Fallo al codificar frame BGR a formato JPEG.')
            final_path = self.inbox_dir / format_orange_photo_name(uid, orange_number, photo_number)
            tmp_path = final_path.with_name(final_path.name + '.tmp')
            with open(tmp_path, 'wb') as f:
                f.write(encoded_img.tobytes())
            tmp_path.replace(final_path)
            written.append(final_path)
        return written

    def orange_manifest_path(self, uid: str, orange_number: int) -> Path:
        """Manifiesto opcional de E1 por naranja: inbox/<uid>-<naranja>.json"""
        return self.inbox_dir / f'{make_orange_id(uid, orange_number)}.json'

    def write_orange_manifest(self, uid: str, orange_number: int, id_lote: Optional[str], id_fruta: Optional[str]) -> Path:
        path = self.orange_manifest_path(uid, orange_number)
        tmp = path.with_name(path.name + '.tmp')
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump({'id_lote': id_lote, 'id_fruta': id_fruta}, f)
        tmp.replace(path)
        return path

    def read_orange_manifest(self, uid: str, orange_number: int) -> Dict[str, Optional[str]]:
        path = self.orange_manifest_path(uid, orange_number)
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(data, dict):
                return {'id_lote': data.get('id_lote'), 'id_fruta': data.get('id_fruta')}
        except (OSError, json.JSONDecodeError):
            pass
        return {'id_lote': None, 'id_fruta': None}

    def list_pending_oranges(self) -> Dict[Tuple[str, int], List[Path]]:
        """Agrupa por naranja las fotos terminadas en la bandeja (ignora archivos .tmp u otros)."""
        files = [p for p in self.inbox_dir.iterdir() if p.is_file()]
        groups, _ = group_photos_by_orange(files)
        return groups

    def read_photos(self, paths: Sequence[Path]) -> Tuple[List[np.ndarray], List[str], float]:
        """Lee y decodifica fotos desde RAM. Retorna (frames, nombres, latencia_ms) de las legibles."""
        t0 = time.perf_counter()
        frames: List[np.ndarray] = []
        names: List[str] = []
        for path in paths:
            try:
                buf = path.read_bytes()
            except FileNotFoundError:
                continue
            frame = cv2.imdecode(np.frombuffer(buf, dtype=np.uint8), cv2.IMREAD_COLOR)
            if frame is not None:
                frames.append(frame)
                names.append(path.name)
        return (frames, names, (time.perf_counter() - t0) * 1000.0)

    def remove_photos(self, paths: Sequence[Path]) -> None:
        for path in paths:
            try:
                path.unlink()
            except FileNotFoundError:
                pass

    def write_orange_result(self, payload: Dict[str, Any]) -> Path:
        """Escribe de forma atómica el resultado de una naranja en results/<orange_id>.json."""
        result_path = self.results_dir / f"{payload['orange_id']}.json"
        tmp_path = result_path.with_name(result_path.name + '.tmp')
        with open(tmp_path, 'w', encoding='utf-8') as f:
            json.dump(payload, f, indent=2)
        tmp_path.replace(result_path)
        return result_path

    def wait_for_orange_result_in_station1(self, orange_id: str, timeout_sec: float=5.0) -> Optional[Dict[str, Any]]:
        """
        Usado por la Estación 1: espera el resultado de la naranja <uid>-<n>, lo retorna
        y lo elimina de la carpeta de resultados. Retorna None si se agota el tiempo.
        """
        result_path = self.results_dir / f'{orange_id}.json'
        t_expire = time.time() + timeout_sec
        while time.time() < t_expire:
            if result_path.exists():
                try:
                    with open(result_path, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    result_path.unlink()
                    return data
                except (json.JSONDecodeError, PermissionError, FileNotFoundError):
                    pass
            time.sleep(0.001)
        return None

    def send_frame_from_station1(self, frame_bgr: np.ndarray, quality: int=95, id_lote: Optional[str]=None, id_fruta: Optional[str]=None) -> float:
        """
        Método utilizado por la Estación 1 (o simulador) para enviar un frame a la Estación 2 vía RAM.
        Retorna el tiempo de escritura en RAM en milisegundos.
        """
        if not HAS_OPENCV:
            raise RuntimeError('OpenCV no está disponible para codificar la imagen.')
        t0 = time.perf_counter()
        if self.ack_path.exists():
            self.ack_path.unlink()
        if id_lote is not None or id_fruta is not None:
            with open(self.manifest_path, 'w', encoding='utf-8') as f:
                json.dump({'id_lote': id_lote, 'id_fruta': id_fruta}, f)
        elif self.manifest_path.exists():
            self.manifest_path.unlink()
        encode_param = [int(cv2.IMWRITE_JPEG_QUALITY), quality]
        success, encoded_img = cv2.imencode('.jpg', frame_bgr, encode_param)
        if not success:
            raise RuntimeError('Fallo al codificar frame BGR a formato JPEG.')
        with open(self.frame_path, 'wb') as f:
            f.write(encoded_img.tobytes())
        with open(self.trigger_path, 'w', encoding='utf-8') as f:
            f.write(str(time.time()))
        write_latency_ms = (time.perf_counter() - t0) * 1000.0
        return write_latency_ms

    def read_frame_in_station2(self) -> Tuple[bool, Optional[np.ndarray], float]:
        """
        Lee el frame compartido desde la memoria RAM (/dev/shm).
        Retorna (exito, frame_bgr, latencia_lectura_ms).
        """
        if not self.frame_path.exists():
            return (False, None, 0.0)
        t0 = time.perf_counter()
        with open(self.frame_path, 'rb') as f:
            buf = f.read()
        arr = np.frombuffer(buf, dtype=np.uint8)
        frame_bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        read_latency_ms = (time.perf_counter() - t0) * 1000.0
        if frame_bgr is None:
            return (False, None, read_latency_ms)
        return (True, frame_bgr, read_latency_ms)

    def read_manifest_in_station2(self) -> Dict[str, Optional[str]]:
        """Lee id_lote/id_fruta del manifiesto E1 (o de un JSON embebido en el trigger)."""
        for candidate in (self.manifest_path, self.trigger_path):
            if candidate.exists():
                try:
                    raw = candidate.read_text(encoding='utf-8').strip()
                    if raw.startswith('{'):
                        data = json.loads(raw)
                        if isinstance(data, dict):
                            return {'id_lote': data.get('id_lote'), 'id_fruta': data.get('id_fruta')}
                except (json.JSONDecodeError, OSError):
                    pass
        return {'id_lote': None, 'id_fruta': None}

    def write_result_from_station2(self, result_dict: Dict[str, Any]) -> None:
        """Escribe el resultado estructurado JSON en /dev/shm y levanta el flag de ACK."""
        temp_result = self.shm_dir / 'estacion2_result.tmp'
        with open(temp_result, 'w', encoding='utf-8') as f:
            json.dump(result_dict, f, indent=2)
        temp_result.replace(self.result_path)
        if self.trigger_path.exists():
            self.trigger_path.unlink()
        with open(self.ack_path, 'w', encoding='utf-8') as f:
            f.write(str(time.time()))

    def wait_for_result_in_station1(self, timeout_sec: float=2.0) -> Optional[Dict[str, Any]]:
        """Espera a que la Estación 2 complete el análisis y retorne el JSON."""
        t_expire = time.time() + timeout_sec
        while time.time() < t_expire:
            if self.ack_path.exists() and self.result_path.exists():
                try:
                    with open(self.result_path, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    return data
                except (json.JSONDecodeError, PermissionError):
                    time.sleep(0.001)
            time.sleep(0.001)
        return None

    def cleanup(self) -> None:
        """Limpia los archivos temporales creados en /dev/shm."""
        paths = [self.frame_path, self.trigger_path, self.manifest_path, self.result_path, self.ack_path]
        for folder in (self.inbox_dir, self.results_dir):
            if folder.exists():
                paths.extend((p for p in folder.iterdir() if p.is_file()))
        for p in paths:
            if p.exists():
                try:
                    p.unlink()
                except Exception:
                    pass

class StationListener:
    """
    Servicio de escucha de eventos (Listener) de la Estación 2.
    Espera señales de la Estación 1, lee la imagen en RAM (/dev/shm),
    ejecuta la predicción de calidad visual y entrega el resultado estandarizado.
    """

    def __init__(self, predictor: QualityPredictor, shm_dir: Optional[Union[str, Path]]=None, poll_interval_sec: float=0.002, expected_photos: int=EXPECTED_PHOTOS_PER_ORANGE, photo_timeout_sec: float=DEFAULT_PHOTO_TIMEOUT_SEC, e5_client: Optional[E5Client]=None, e5_async: bool=False, deflector: Optional[DeflectorController]=None):
        self.predictor = predictor
        self.e5_client = e5_client if e5_client is not None and e5_client.enabled else None
        self.e5_sender = E5AsyncSender(self.e5_client) if self.e5_client and e5_async else None
        self.communicator = StationCommunicator(shm_dir=shm_dir)
        self.poll_interval = poll_interval_sec
        self.expected_photos = expected_photos
        self.photo_timeout_sec = photo_timeout_sec
        self.deflector = deflector
        self.running = False
        self.processed_count = 0
        self._first_seen: Dict[Tuple[str, int], float] = {}

    def _send_to_e5(self, payload: Dict[str, Any], id_lote, id_fruta, predicted_class, confidence) -> None:
        """Arma el mensaje v3 y lo envía a E5 (en segundo plano si e5_async=True)."""
        if self.e5_client is None:
            return
        if not id_lote or not id_fruta:
            print('[E5 WARN] Sin id_lote/id_fruta; se omite POST /api/v1/ingest/e2.', flush=True)
            return
        e5_payload = build_e2_payload(id_lote=id_lote, id_fruta=id_fruta, predicted_class=predicted_class, confidence=confidence, timestamp=payload.get('timestamp_iso'))
        if self.e5_sender is not None:
            self.e5_sender.submit(e5_payload)
            payload['e5_sync'] = {'queued': True}
        else:
            res = self.e5_client.send_e2_ingest(e5_payload)
            payload['e5_sync'] = res
            if not res.get('ok'):
                print(f"[E5 WARN] Fallo al enviar fruta={id_fruta} lote={id_lote}: status={res.get('status_code')} error={res.get('error')}", flush=True)

    def process_pending_oranges(self) -> List[Dict[str, Any]]:
        """
        Califica las naranjas listas en la bandeja de fotos:
        - Completa: llegaron `expected_photos` fotos legibles -> se procesa de inmediato.
        - Incompleta: si pasaron `photo_timeout_sec` desde que el servicio vio la naranja
          por primera vez, se califica con las fotos disponibles (campo "complete": false).
          Si ninguna es legible, se entrega un resultado con "error" para que la
          Estación 1 no quede esperando.
        Las fotos procesadas se eliminan de la bandeja.
        """
        results: List[Dict[str, Any]] = []
        now = time.time()
        pending = self.communicator.list_pending_oranges()
        for key in list(self._first_seen):
            if key not in pending:
                del self._first_seen[key]
        for (uid, orange_number), paths in pending.items():
            first_seen = self._first_seen.setdefault((uid, orange_number), now)
            timed_out = now - first_seen >= self.photo_timeout_sec
            if len(paths) < self.expected_photos and (not timed_out):
                continue
            t_cycle_start = time.perf_counter()
            frames, names, read_latency_ms = self.communicator.read_photos(paths)
            if len(frames) < len(paths) and (not timed_out):
                continue
            if not frames:
                payload: Dict[str, Any] = {'station_id': 2, 'timestamp': round(time.time(), 3), 'uid': uid, 'orange_number': orange_number, 'orange_id': make_orange_id(uid, orange_number), 'error': 'Ninguna foto de la naranja pudo decodificarse.', 'photos_count': 0, 'expected_photos': self.expected_photos, 'complete': False}
            else:
                orange_res = self.predictor.predict_orange(frames, photo_names=names)
                payload = build_orange_payload(uid, orange_number, orange_res, self.expected_photos)
                payload['latency_read_shm_ms'] = round(read_latency_ms, 2)
                payload['latency_total_ms'] = round((time.perf_counter() - t_cycle_start) * 1000.0, 2)
                e2_datos = map_prediction_to_e2_datos(predicted_class=orange_res['predicted_class'], confidence=orange_res['confidence'])
                payload.update(e2_datos)
                payload['timestamp_iso'] = utc_timestamp_iso()
                manifest = self.communicator.read_orange_manifest(uid, orange_number)
                payload['id_lote'] = manifest['id_lote'] or uid
                payload['id_fruta'] = manifest['id_fruta'] or payload['orange_id']
            self.communicator.write_orange_result(payload)
            self.communicator.remove_photos(paths)
            self.communicator.remove_photos([self.communicator.orange_manifest_path(uid, orange_number)])
            if 'error' not in payload:
                if self.deflector is not None:
                    payload['servo_action'] = self.deflector.evaluate_prediction(predicted_class=orange_res['predicted_class'], confidence=orange_res['confidence'])
                self._send_to_e5(payload, payload['id_lote'], payload['id_fruta'], orange_res['predicted_class'], orange_res['confidence'])
            self._first_seen.pop((uid, orange_number), None)
            self.processed_count += 1
            results.append(payload)
        return results

    def process_pending_event(self) -> Optional[Dict[str, Any]]:
        """Procesa un evento pendiente si el archivo trigger existe."""
        if not self.communicator.trigger_path.exists():
            return None
        t_cycle_start = time.perf_counter()
        manifest = self.communicator.read_manifest_in_station2()
        success, frame_bgr, read_latency_ms = self.communicator.read_frame_in_station2()
        if not success or frame_bgr is None:
            return None
        pred_res, _ = self.predictor.predict_cv2(frame_bgr)
        t_cycle_end = time.perf_counter()
        total_transfer_infer_ms = (t_cycle_end - t_cycle_start) * 1000.0
        result_payload = {'station_id': 2, 'timestamp': round(time.time(), 3), 'predicted_class': pred_res['predicted_class'], 'confidence_percent': pred_res['confidence_percent'], 'probabilities': pred_res['probabilities'], 'latency_read_shm_ms': round(read_latency_ms, 2), 'latency_preprocess_ms': pred_res['latency_preprocess_ms'], 'latency_inference_ms': pred_res['latency_inference_ms'], 'latency_total_ms': round(total_transfer_infer_ms, 2), 'timestamp_iso': utc_timestamp_iso()}
        result_payload.update(map_prediction_to_e2_datos(predicted_class=pred_res['predicted_class'], confidence=pred_res['confidence']))
        if manifest['id_lote']:
            result_payload['id_lote'] = manifest['id_lote']
        if manifest['id_fruta']:
            result_payload['id_fruta'] = manifest['id_fruta']
        self.communicator.write_result_from_station2(result_payload)
        self.processed_count += 1
        if self.deflector is not None:
            result_payload['servo_action'] = self.deflector.evaluate_prediction(predicted_class=pred_res['predicted_class'], confidence=pred_res['confidence'])
        self._send_to_e5(result_payload, manifest['id_lote'], manifest['id_fruta'], pred_res['predicted_class'], pred_res['confidence'])
        return result_payload

    def start_listening(self, max_events: Optional[int]=None) -> None:
        """Bucle continuo de escucha de eventos inter-estación."""
        self.running = True
        print('=' * 70)
        print('ESTACIÓN 2: SERVICIO DE ESCUCHA INTER-ESTACIONES (RAM /dev/shm)')
        print(f'Canal de memoria compartida: {self.communicator.shm_dir}')
        print(f'Bandeja de fotos por naranja:  {self.communicator.inbox_dir} ({self.expected_photos} fotos/naranja, espera máx. {self.photo_timeout_sec:.1f}s)')
        print(f'Resultados por naranja:        {self.communicator.results_dir}')
        print(f"Envío a E5:                    {(self.e5_client.ingest_url if self.e5_client else 'DESACTIVADO')}")
        print('Estado: Esperando señales de captura desde Estación 1...')
        print('=' * 70)
        try:
            while self.running:
                handled = False
                result = self.process_pending_event()
                if result is not None:
                    handled = True
                    print(f"[EVENTO #{self.processed_count:04d}] Calidad: {result['predicted_class'].upper():<20} ({result['confidence_percent']:5.1f}%) | Lectura RAM: {result['latency_read_shm_ms']:.2f}ms | Inf: {result['latency_inference_ms']:.2f}ms | Total: {result['latency_total_ms']:.2f}ms")
                for orange in self.process_pending_oranges():
                    handled = True
                    if 'error' in orange:
                        print(f"[NARANJA {orange['orange_id']}] ERROR: {orange['error']}")
                        continue
                    print(f"[NARANJA {orange['orange_id']}] Calidad promedio: {orange['predicted_class'].upper():<20} ({orange['confidence_percent']:5.1f}%) | Fotos: {orange['photos_count']}/{orange['expected_photos']}{('' if orange['photos_agree'] else ' (no coinciden)')} | Total: {orange['latency_total_ms']:.2f}ms", flush=True)
                if max_events is not None and self.processed_count >= max_events:
                    print(f'[INFO] Límite de {max_events} eventos procesados alcanzado.')
                    break
                if not handled:
                    time.sleep(self.poll_interval)
        except KeyboardInterrupt:
            print('\n[INFO] Detención del servicio solicitada por el usuario.')
        finally:
            self.running = False
            if self.deflector is not None:
                self.deflector.close()
            if self.e5_sender is not None:
                self.e5_sender.flush(timeout_sec=10.0)
            print(f'[INFO] Servicio finalizado. Total de frutas analizadas: {self.processed_count}')
