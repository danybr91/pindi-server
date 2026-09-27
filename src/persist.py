"""Ajustes del usuario que sobreviven a un reinicio de la app.

Se guardan en ``<DATA_DIR>/settings.json`` (dispositivos elegidos,
exposiciones, gain, offset, velocidad del telescopio...). La escritura es
atómica (fichero temporal + ``os.replace``) para no corromperlo si la
Raspberry Pi se apaga a mitad.

Examples
--------
>>> import persist
>>> persist.update(stream_exposure=0.2)
>>> persist.get("stream_exposure", 0.1)
0.2
"""

import copy
import json
import os
import threading

import config
from log import get_logger

logger = get_logger("persist")

_lock = threading.Lock()
_data = None


def _path():
    return os.path.join(config.DATA_DIR, "settings.json")


def _load():
    global _data
    if _data is None:
        try:
            with open(_path(), encoding="utf-8") as fh:
                _data = json.load(fh)
            if not isinstance(_data, dict):
                _data = {}
        except FileNotFoundError:
            _data = {}
        except (OSError, ValueError) as exc:
            logger.warning("No se pudo leer %s: %s", _path(), exc)
            _data = {}
    return _data


def get(key, default=None):
    """Devuelve una copia de un ajuste guardado, o ``default`` si no existe."""
    # Copia: si se devolviera el objeto de la caché, modificarlo (p. ej. un
    # pop) cambiaría la caché sin escribir el archivo, y update() creería
    # después que no hay nada nuevo que guardar.
    with _lock:
        return copy.deepcopy(_load().get(key, default))


def update(**values):
    """Guarda uno o varios ajustes (solo escribe si algo cambia)."""
    with _lock:
        data = _load()
        if all(data.get(k) == v for k, v in values.items()):
            return
        data.update(values)
        try:
            os.makedirs(config.DATA_DIR, exist_ok=True)
            tmp = _path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, sort_keys=True)
            os.replace(tmp, _path())
        except OSError as exc:
            logger.warning("No se pudo guardar %s: %s", _path(), exc)
