"""Errores de la estación 1 hacia E5, para que el operador los vea en el dashboard.

Contrato de E5: POST /api/v1/ingest/e1/error (docs/integracion/integracion-e1.md
del repositorio estacion5, 15 de diciembre). Se siguen sus recomendaciones:

- No frenar la captura: cada error se guarda primero como JSON en una cola en
  disco y un hilo aparte lo envía. Si E5 no responde, se reintenta solo, y lo
  que quedó en la cola se envía también en el próximo arranque.
- La hora se fija al crear el error, no al enviarlo: un reintento es el mismo
  mensaje y E5 lo reconoce como duplicado en vez de guardarlo dos veces.
- El mismo error no se repite en cada ciclo: se vuelve a enviar solo si cambia
  el mensaje o, como mucho, una vez por minuto.
"""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
import time
import uuid

TIPOS = ('camara_no_disponible', 'captura_incompleta', 'captura_error', 'entrega_fallida', 'otro')
SEVERIDADES = ('info', 'alerta', 'falla')
MAX_MENSAJE = 300
MAX_DETALLE_BYTES = 3800  # E5 acepta 4096; se deja margen


def acotar_detalle(detalle):
    """El detalle no puede pasar de 4 KiB en JSON: si se pasa, se resume."""
    if not detalle:
        return None
    texto = json.dumps(detalle, ensure_ascii=False, default=str)
    if len(texto.encode('utf-8')) <= MAX_DETALLE_BYTES:
        return json.loads(texto)
    resumen = {}
    for clave, valor in detalle.items():
        valor = json.loads(json.dumps(valor, ensure_ascii=False, default=str))
        if len(json.dumps(valor, ensure_ascii=False).encode('utf-8')) > 600:
            valor = json.dumps(valor, ensure_ascii=False)[:600] + '…'
        resumen[clave] = valor
        if len(json.dumps(resumen, ensure_ascii=False).encode('utf-8')) > MAX_DETALLE_BYTES:
            resumen.pop(clave)
            resumen['resumido'] = True
            break
    return resumen


def crear_error(tipo, mensaje, severidad='alerta', id_fruta=None, detalle=None, ahora=None):
    if tipo not in TIPOS:
        raise ValueError(f'tipo de error no admitido por E5: {tipo}')
    if severidad not in SEVERIDADES:
        raise ValueError(f'severidad no admitida por E5: {severidad}')
    mensaje = ' '.join(str(mensaje).split())[:MAX_MENSAJE] or tipo
    error = {'estacion': 'E1',
             'timestamp': (ahora or datetime.now(timezone.utc)).isoformat(),
             'tipo': tipo, 'severidad': severidad, 'mensaje': mensaje}
    if id_fruta:
        error['id_fruta'] = str(id_fruta)[:100]
    detalle = acotar_detalle(detalle)
    if detalle:
        error['detalle'] = detalle
    return error


def _escribir(ruta, contenido):
    temporal = ruta.with_suffix('.parcial')
    temporal.write_text(json.dumps(contenido, ensure_ascii=False, indent=1), encoding='utf-8')
    os.replace(temporal, ruta)


class ErrorReporter:
    """Cola en disco + hilo de envío. `report` nunca bloquea ni lanza por red."""

    def __init__(self, outbox, base_url, timeout=3., retry_every=10., throttle=60.,
                 clock=time.monotonic, log=print, sender=None):
        self.base_url, self.timeout = base_url, timeout
        self.retry_every, self.throttle = retry_every, throttle
        self.clock, self.log = clock, log
        carpeta = Path(outbox) / '.e5_errores'
        self.pendientes = carpeta / 'pendientes'
        self.rechazados = carpeta / 'rechazados'
        self.pendientes.mkdir(parents=True, exist_ok=True)
        if sender is None:
            from .send_e5 import post_error as sender
        self._sender = sender
        self._ultimo = {}
        self._lock = threading.Lock()
        self._despertar = threading.Event()
        self._parar = threading.Event()
        self._sin_ruta_avisado = False
        self.enviados = 0
        self._hilo = None

    def start(self):
        self._hilo = threading.Thread(target=self._run, daemon=True)
        self._hilo.start()
        return self

    def report(self, tipo, mensaje, severidad='alerta', id_fruta=None, detalle=None, clave=None):
        """Encola un error. Devuelve False si se omitió por repetido."""
        try:
            error = crear_error(tipo, mensaje, severidad, id_fruta, detalle)
        except ValueError as exc:
            self.log(f'Error de E1 no válido, no se envía: {exc}')
            return False
        llave = (tipo, id_fruta, clave)
        ahora = self.clock()
        with self._lock:
            anterior = self._ultimo.get(llave)
            if anterior and anterior[0] == error['mensaje'] and ahora - anterior[1] < self.throttle:
                return False
            self._ultimo[llave] = (error['mensaje'], ahora)
            nombre = f"{time.strftime('%Y%m%dT%H%M%S')}_{uuid.uuid4().hex[:8]}.json"
            _escribir(self.pendientes / nombre, error)
        self._despertar.set()
        return True

    def pendientes_count(self):
        return len(list(self.pendientes.glob('*.json')))

    def flush(self, deadline=None):
        """Intenta enviar la cola en orden. Se detiene al primer corte de red."""
        from .send_e5 import E5Rejected
        for ruta in sorted(self.pendientes.glob('*.json')):
            if deadline is not None and self.clock() > deadline:
                return
            try:
                error = json.loads(ruta.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            try:
                status, _ = self._sender(self.base_url, error, self.timeout)
            except E5Rejected as exc:
                if exc.status == 422:
                    # El contenido no cumple el contrato: reintentarlo no sirve.
                    self.rechazados.mkdir(parents=True, exist_ok=True)
                    os.replace(ruta, self.rechazados / ruta.name)
                    self.log(f'E5 rechazó un error de E1 (422): {exc.detail}')
                    continue
                if exc.status == 404 and not self._sin_ruta_avisado:
                    self._sin_ruta_avisado = True
                    self.log('E5 no tiene la ruta de errores (404): su Raspberry tiene una '
                             'versión anterior. Los errores quedan guardados para cuando la tenga.')
                return
            except Exception:
                return  # sin red o E5 caída: queda en la cola
            if status in (200, 201):
                try:
                    ruta.unlink()
                except OSError:
                    pass
                self.enviados += 1

    def _run(self):
        while not self._parar.is_set():
            self.flush()
            self._despertar.wait(self.retry_every if self.pendientes_count() else 3600)
            self._despertar.clear()

    def close(self, wait=3.):
        """Al cerrar, un último intento breve: lo que no salga queda en la cola."""
        self._parar.set()
        self._despertar.set()
        if self._hilo is not None:
            self._hilo.join(timeout=wait)
        self.flush(deadline=self.clock() + wait)
