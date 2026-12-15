"""E5 de mentira para probar la entrega sin la red del switch.

Corre en el mismo PC y contesta como la API real de E5 (contrato v3 del
repositorio de estacion5, revisado el 14 de diciembre):

- exige un "lote activo" y reemplaza por él el id_lote que mande E1 (409 si no
  hay lote activo);
- id_fruta es único en toda la base: el mismo id en otro lote da 409;
- la foto solo se acepta si la fruta ya se registró en el lote activo (404);
- una foto repetida (misma fruta y mismo sha256) se acepta como duplicado;
- E2 lista y descarga las fotos con GET /api/v1/imagenes-e1 y
  /api/v1/imagenes-e1/{id_imagen}, y devuelve su calificación por
  POST /api/v1/ingest/e2, igual que con E5 real;
- los errores de E1 llegan por POST /api/v1/ingest/e1/error (con las mismas
  validaciones que E5) y se consultan en GET /api/v1/errores.

Además avisa en grande cualquier DUPLICADO, que es justo lo que no debe pasar,
y muestra las fotos recibidas en http://127.0.0.1:8000/ (se actualiza solo).

Uso:  python -m src.e5_simulado            (lote activo desde el arranque)
      python -m src.e5_simulado --sin-lote (para probar el 409 de E5)
"""

import argparse
from datetime import datetime
from email.parser import BytesParser
from email.policy import default as email_policy
import hashlib
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from urllib.parse import parse_qs, unquote, urlsplit
import uuid

FIRMAS = {'image/jpeg': b'\xff\xd8\xff', 'image/png': b'\x89PNG', 'image/webp': b'RIFF'}


class EstadoE5:
    def __init__(self, carpeta, lote_activo=True):
        self.carpeta = Path(carpeta)
        self.lock = threading.Lock()
        self.lote = None
        self.frutas = {}        # id_fruta -> {'lote', 'fotos': [(camara, archivo, sha)]}
        self.lecturas = set()   # hash del payload, como hace E5
        self.duplicados = 0
        self.imagenes = []      # como ImagenE1 de E5: lo que E2 consulta
        self.calificaciones = []
        self.errores = []
        self.hashes_error = set()
        if lote_activo:
            self.nuevo_lote()

    def nuevo_lote(self):
        self.lote = datetime.now().strftime('LOTE-SIM-%H%M%S')
        print(f'[E5 simulado] lote activo: {self.lote}', flush=True)
        return self.lote

    def registrar(self, payload):
        faltan = [k for k in ('id_fruta', 'estacion', 'timestamp', 'datos') if k not in payload]
        if faltan or payload.get('estacion') != 'E1':
            return 422, {'detail': f'payload inválido: faltan {faltan}' if faltan
                         else 'estacion debe ser "E1"'}
        datos = payload['datos']
        for campo in ('validez_imagen', 'estado_captura', 'posicion_correcta'):
            if campo not in datos:
                return 422, {'detail': f'datos.{campo} es obligatorio'}
        with self.lock:
            if self.lote is None:
                return 409, {'detail': 'No hay un lote activo; inicia uno desde el panel de producción'}
            payload = {**payload, 'id_lote': self.lote}
            fruta = payload['id_fruta']
            clave = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
            respuesta = {'status': 'success', 'estacion': 'E1', 'id_lote': self.lote,
                         'id_fruta': fruta, 'lectura_id': len(self.lecturas) + 1}
            if clave in self.lecturas:
                return 201, {**respuesta, 'duplicado': True}
            existente = self.frutas.get(fruta)
            if existente and existente['lote'] != self.lote:
                return 409, {'detail': 'El id_fruta ya está asociado a otro lote'}
            if existente:
                print(f'[E5 simulado] AVISO: {fruta} se registró de nuevo con otros datos', flush=True)
            self.lecturas.add(clave)
            self.frutas.setdefault(fruta, {'lote': self.lote, 'fotos': []})
        print(f'[E5 simulado] fruta registrada: {fruta}', flush=True)
        return 201, {**respuesta, 'duplicado': False}

    def foto(self, campos, archivo):
        fruta = campos.get('id_fruta', '')
        if not fruta or archivo is None:
            return 422, {'detail': 'faltan id_fruta o imagen'}
        tipo, contenido = archivo
        with self.lock:
            if self.lote is None:
                return 409, {'detail': 'No hay un lote activo; inicia uno desde el panel de producción'}
            registro = self.frutas.get(fruta)
            if registro is None or registro['lote'] != self.lote:
                return 404, {'detail': 'Registra primero la fruta E1 del lote activo antes de subir la imagen'}
            if tipo not in FIRMAS or not contenido.startswith(FIRMAS[tipo]):
                return 415, {'detail': 'Formato no admitido; usa JPEG, PNG o WebP'}
            sha = hashlib.sha256(contenido).hexdigest()
            camara = campos.get('camara', f'foto{len(registro["fotos"]) + 1}')
            if any(s == sha for _, _, s in registro['fotos']):
                self.duplicados += 1
                print(f'[E5 simulado] *** DUPLICADO *** {fruta} {camara}: esta foto ya había '
                      'llegado. La estación no debería reenviarla.', flush=True)
                return 201, {'id_fruta': fruta, 'id_lote': self.lote, 'duplicado': True}
            destino = self.carpeta / self.lote / f'{fruta}__{camara}.jpg'
            destino.parent.mkdir(parents=True, exist_ok=True)
            destino.write_bytes(contenido)
            registro['fotos'].append((camara, destino, sha))
            total = len(registro['fotos'])
            self.imagenes.append({'id_imagen': uuid.uuid4().hex, 'id_lote': self.lote,
                                  'id_fruta': fruta, 'mime_type': tipo,
                                  'size_bytes': len(contenido),
                                  'recibida_en': datetime.now().astimezone().isoformat(),
                                  'ruta': destino})
        print(f'[E5 simulado] foto {camara} de {fruta} ({len(contenido) // 1024} KB)'
              + (f'  -> {fruta} completa con {total} fotos' if total >= 2 else ''), flush=True)
        if total > 2:
            print(f'[E5 simulado] *** {fruta} ya tiene {total} fotos: se esperaban 2 ***', flush=True)
        return 201, {'id_fruta': fruta, 'id_lote': self.lote, 'duplicado': False}

    def listar_imagenes(self, limite=50):
        with self.lock:
            recientes = list(reversed(self.imagenes))[:limite]
            return {'total': len(self.imagenes), 'imagenes': [
                {k: v for k, v in i.items() if k != 'ruta'}
                | {'url': f"/api/v1/imagenes-e1/{i['id_imagen']}"} for i in recientes]}

    def imagen(self, id_imagen):
        with self.lock:
            for i in self.imagenes:
                if i['id_imagen'] == id_imagen:
                    return i['mime_type'], i['ruta'].read_bytes()
        return None

    def calificar(self, payload):
        fruta = payload.get('id_fruta')
        with self.lock:
            if self.lote is None:
                return 409, {'detail': 'No hay un lote activo; inicia uno desde el panel de producción'}
            registro = self.frutas.get(fruta)
            if registro is not None and registro['lote'] != self.lote:
                return 409, {'detail': 'El id_fruta ya está asociado a otro lote'}
            self.calificaciones.append(payload)
        datos = payload.get('datos', {})
        print(f"[E5 simulado] E2 calificó {fruta}: {datos.get('calidad_visual')} "
              f"(confianza {datos.get('confianza_visual')})"
              + ('' if registro else '  *** E1 nunca registró esta fruta ***'), flush=True)
        return 201, {'status': 'success', 'estacion': 'E2', 'id_lote': self.lote,
                     'id_fruta': fruta, 'duplicado': False}

    def error_e1(self, error):
        permitidos = {'id_lote', 'id_fruta', 'estacion', 'timestamp', 'tipo', 'severidad',
                      'mensaje', 'detalle'}
        if set(error) - permitidos:
            return 422, {'detail': f'campos no permitidos: {sorted(set(error) - permitidos)}'}
        if error.get('estacion') != 'E1':
            return 422, {'detail': 'estacion debe ser "E1"'}
        if error.get('tipo') not in ('camara_no_disponible', 'captura_incompleta', 'captura_error',
                                     'entrega_fallida', 'otro'):
            return 422, {'detail': 'tipo no admitido'}
        if error.get('severidad', 'alerta') not in ('info', 'alerta', 'falla'):
            return 422, {'detail': 'severidad no admitida'}
        mensaje = error.get('mensaje') or ''
        if not 1 <= len(mensaje) <= 300:
            return 422, {'detail': 'mensaje debe tener de 1 a 300 caracteres'}
        try:
            fecha = datetime.fromisoformat(str(error.get('timestamp')).replace('Z', '+00:00'))
        except ValueError:
            return 422, {'detail': 'timestamp inválido'}
        if fecha.tzinfo is None:
            return 422, {'detail': 'timestamp debe incluir zona horaria'}
        if len(json.dumps(error.get('detalle'), ensure_ascii=False).encode()) > 4096:
            return 422, {'detail': 'detalle no puede superar 4096 bytes en JSON'}
        clave = hashlib.sha256(json.dumps(error, sort_keys=True).encode()).hexdigest()
        with self.lock:
            if clave in self.hashes_error:
                return 201, {'duplicado': True, 'alerta': self.lote is not None}
            self.hashes_error.add(clave)
            self.errores.append(error)
        print(f"[E5 simulado] ERROR de E1 ({error.get('severidad', 'alerta')}) "
              f"{error['tipo']}: {mensaje}", flush=True)
        return 201, {'duplicado': False, 'alerta': self.lote is not None}

    def pagina(self):
        with self.lock:
            filas = []
            for fruta, r in reversed(list(self.frutas.items())):
                fotos = ''.join(
                    f'<figure><img src="/foto/{escape(r["lote"])}/{escape(p.name)}">'
                    f'<figcaption>{escape(c)}</figcaption></figure>' for c, p, _ in r['fotos'])
                marca = 'ok' if len(r['fotos']) == 2 else 'mal'
                filas.append(f'<section class="{marca}"><h2>{escape(fruta)} '
                             f'<small>{len(r["fotos"])} fotos · {escape(r["lote"])}</small></h2>'
                             f'<div>{fotos}</div></section>')
            alerta = (f'<p class="alerta">{self.duplicados} fotos duplicadas recibidas</p>'
                      if self.duplicados else '')
            alerta += ''.join(f'<p class="error">E1 · {escape(e["tipo"])}: {escape(e["mensaje"])}</p>'
                              for e in reversed(self.errores[-8:]))
            lote = escape(self.lote or 'ninguno (las estaciones reciben 409)')
        return f'''<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="3">
<title>E5 simulado</title><style>
body{{font-family:Arial,sans-serif;margin:24px;color:#073565}} small{{color:#526779;font-weight:normal}}
section{{border:2px solid #B9D8E9;border-radius:8px;padding:8px 14px;margin:10px 0}}
section.mal{{border-color:#e07000}} figure{{display:inline-block;margin:4px 10px 4px 0}}
img{{height:180px;border-radius:4px}} .alerta{{background:#c62828;color:#fff;padding:8px 12px;border-radius:6px}}
.error{{background:#fff3e0;border-left:4px solid #e07000;padding:6px 10px;margin:4px 0}}
</style><h1>E5 simulado <small>lote activo: {lote}</small></h1>{alerta}
<p>{len(self.frutas)} naranjas recibidas</p>{''.join(filas) or '<p>Esperando envíos de E1…</p>'}'''


def handler_para(estado):
    class Handler(BaseHTTPRequestHandler):
        def _responder(self, codigo, cuerpo, tipo='application/json'):
            datos = cuerpo if isinstance(cuerpo, bytes) else (
                cuerpo.encode('utf-8') if isinstance(cuerpo, str)
                else json.dumps(cuerpo, ensure_ascii=False).encode('utf-8'))
            self.send_response(codigo)
            self.send_header('Content-Type', tipo)
            self.send_header('Content-Length', str(len(datos)))
            self.end_headers()
            self.wfile.write(datos)

        def do_GET(self):
            ruta = urlsplit(self.path)
            if ruta.path == '/api/v1/imagenes-e1':
                limite = int((parse_qs(ruta.query).get('limit') or ['50'])[0])
                return self._responder(200, estado.listar_imagenes(limite))
            if ruta.path == '/api/v1/errores':
                with estado.lock:
                    return self._responder(200, {'errores': list(reversed(estado.errores))})
            if ruta.path.startswith('/api/v1/imagenes-e1/'):
                encontrada = estado.imagen(ruta.path.rsplit('/', 1)[-1])
                if encontrada:
                    return self._responder(200, encontrada[1], encontrada[0])
                return self._responder(404, {'detail': 'No existe la imagen solicitada'})
            if self.path in ('/', '/index.html'):
                return self._responder(200, estado.pagina(), 'text/html; charset=utf-8')
            if self.path.startswith('/foto/'):
                ruta = (estado.carpeta / unquote(self.path[6:])).resolve()
                if estado.carpeta.resolve() in ruta.parents and ruta.is_file():
                    return self._responder(200, ruta.read_bytes(), 'image/jpeg')
            return self._responder(404, {'detail': 'No encontrado'})

        def do_POST(self):
            largo = int(self.headers.get('Content-Length', 0))
            cuerpo = self.rfile.read(largo)
            if self.path == '/api/v1/lotes':
                return self._responder(201, {'id_lote': estado.nuevo_lote()})
            if self.path == '/api/v1/ingest/e1':
                try:
                    payload = json.loads(cuerpo)
                except ValueError:
                    return self._responder(422, {'detail': 'JSON inválido'})
                return self._responder(*estado.registrar(payload))
            if self.path == '/api/v1/ingest/e1/error':
                try:
                    payload = json.loads(cuerpo)
                except ValueError:
                    return self._responder(422, {'detail': 'JSON inválido'})
                return self._responder(*estado.error_e1(payload))
            if self.path == '/api/v1/ingest/e2':
                try:
                    payload = json.loads(cuerpo)
                except ValueError:
                    return self._responder(422, {'detail': 'JSON inválido'})
                return self._responder(*estado.calificar(payload))
            if self.path == '/api/v1/ingest/e1/imagen':
                mensaje = BytesParser(policy=email_policy).parsebytes(
                    b'Content-Type: ' + self.headers.get('Content-Type', '').encode() + b'\r\n\r\n' + cuerpo)
                campos, archivo = {}, None
                for parte in mensaje.iter_parts():
                    nombre = parte.get_param('name', header='content-disposition')
                    if parte.get_filename() is not None:
                        archivo = (parte.get_content_type(), parte.get_payload(decode=True) or b'')
                    elif nombre:
                        campos[nombre] = parte.get_content().strip()
                return self._responder(*estado.foto(campos, archivo))
            return self._responder(404, {'detail': 'Ruta desconocida'})

        def log_message(self, *args):
            pass

    return Handler


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--puerto', type=int, default=8000)
    parser.add_argument('--host', default='127.0.0.1',
                        help='127.0.0.1 = solo este PC (por defecto)')
    parser.add_argument('--carpeta', type=Path, default=Path('logs/e5_simulado'))
    parser.add_argument('--sin-lote', action='store_true',
                        help='Arrancar sin lote activo, para ver el 409 de E5')
    args = parser.parse_args(argv)
    estado = EstadoE5(args.carpeta, lote_activo=not args.sin_lote)
    servidor = ThreadingHTTPServer((args.host, args.puerto), handler_para(estado))
    print(f'[E5 simulado] escuchando en http://{args.host}:{args.puerto}/  (Ctrl+C para cerrar)',
          flush=True)
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        servidor.server_close()
        print(f'[E5 simulado] {len(estado.frutas)} naranjas, {estado.duplicados} duplicados.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
