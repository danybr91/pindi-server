import collections
import logging
import os
import threading
from logging.handlers import RotatingFileHandler

LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
LOG_FILE = os.path.join(LOG_DIR, "pi-telescope.log")
WEB_LOG_FILE = os.path.join(LOG_DIR, "web.log")
MAX_BYTES = 2 * 1024 * 1024
BACKUP_COUNT = 3

_FMT = "%(asctime)s | %(levelname)-7s | %(name)-10s | %(message)s"

_configured = False


class _MemoryHandler(logging.Handler):
    """Almacena líneas formateadas en un deque con tamaño máximo en bytes."""

    def __init__(self, max_bytes=MAX_BYTES):
        super().__init__()
        self._max_bytes = max_bytes
        self._lines = collections.deque()
        self._size = 0
        self._lock = threading.Lock()

    def emit(self, record):
        try:
            line = self.format(record) + "\n"
            with self._lock:
                self._lines.append(line)
                self._size += len(line.encode("utf-8", errors="replace"))
                while self._size > self._max_bytes and self._lines:
                    old = self._lines.popleft()
                    self._size -= len(old.encode("utf-8", errors="replace"))
        except Exception:
            pass

    def get_lines(self, n=500):
        with self._lock:
            lines = list(self._lines)
        return "".join(lines[-n:])

    def clear(self):
        with self._lock:
            self._lines.clear()
            self._size = 0


_memory_handler = _MemoryHandler()


def setup(level=logging.INFO):
    """Configura el logger raíz con tres destinos:
      - consola (solo lógica/INDI)
      - pi-telescope.log en disco (persiste entre instancias)
      - web.log en disco (werkzeug/Flask HTTP)
      - buffer en memoria (para el panel web, se borra al arrancar)
    """
    global _configured
    if _configured:
        return
    _configured = True
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
    except OSError:
        pass

    formatter = logging.Formatter(_FMT, datefmt="%Y-%m-%d %H:%M:%S")

    root = logging.getLogger()
    root.setLevel(level)

    # 1. Consola — solo lógica
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    root.addHandler(stream_handler)

    # 2. Fichero pi-telescope.log — solo lógica (persiste entre instancias)
    file_handler = RotatingFileHandler(
        LOG_FILE, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    # 3. Buffer en memoria — solo lógica (para el panel web, se borra al arrancar)
    _memory_handler.setFormatter(formatter)
    root.addHandler(_memory_handler)

    # 4. Fichero web.log — solo werkzeug/Flask HTTP (persiste entre instancias)
    web_handler = RotatingFileHandler(
        WEB_LOG_FILE, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8"
    )
    web_handler.setFormatter(formatter)
    web_logger = logging.getLogger("werkzeug")
    web_logger.setLevel(logging.DEBUG)
    web_logger.addHandler(web_handler)
    web_logger.propagate = False


def get_logger(name):
    return logging.getLogger(name)


def read_tail(lines=500):
    """Devuelve las últimas `lines` líneas del buffer en memoria."""
    return _memory_handler.get_lines(lines)


def clear_buffer():
    """Borra el buffer en memoria (para el botón 'Limpiar' del panel web)."""
    _memory_handler.clear()
