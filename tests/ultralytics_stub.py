"""Módulo `ultralytics` simulado para las pruebas.

`patch('ultralytics.YOLO', ...)` necesita que el paquete real esté instalado,
aunque la prueba no lo use: importa torch y pesa cientos de MB. Con este stub las
pruebas de los argumentos de entrenamiento corren en cualquier entorno, que es lo
que se quiere comprobar: qué argumentos se pasan, no que Ultralytics entrene.
"""

from contextlib import contextmanager
import sys
import types
from unittest.mock import patch


@contextmanager
def fake_ultralytics(yolo_class):
    """Instala un `ultralytics` falso cuyo `YOLO` es `yolo_class`."""
    if 'ultralytics' in sys.modules:
        with patch('ultralytics.YOLO', yolo_class):
            yield
        return
    module = types.ModuleType('ultralytics')
    module.YOLO = yolo_class
    with patch.dict(sys.modules, {'ultralytics': module}):
        yield
