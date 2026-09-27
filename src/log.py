"""Sistema de logging de Pi-Telescope.

Proporciona logging estructurado a tres destinos simultáneos:

1. **Consola** (stdout): para depuración en tiempo real.
2. **Fichero pi-telescope.log**: persiste entre reinicios de la aplicación.
   Se rota automáticamente cuando alcanza 2 MB (máximo 3 copias).
3. **Buffer en memoria**: almacena las últimas ~2 MB de logs para que el
   panel web pueda mostrarlos sin acceder al disco. Se borra al reiniciar.
4. **Fichero web.log**: solo los logs de peticiones HTTP de Flask/Werkzeug.

El formato de cada línea es::

    2025-01-15 10:30:45 | INFO    | indi       | Conectado al servidor INDI en 127.0.0.1:7624

Los componentes son: fecha | nivel | módulo (10 chars) | mensaje.

Examples
--------
Para usar en cualquier módulo::

    from log import get_logger
    logger = get_logger("mi_modulo")
    logger.info("Conectando cámara: %s", device_name)
"""

import collections
import logging
import os
import threading
from logging.handlers import RotatingFileHandler

LOG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")
"""str: Directorio donde se almacenan los ficheros de log (``logs/`` en la raíz
del proyecto, junto a ``data/`` y ``recordings/``; el código está en ``src/``)."""

LOG_FILE = os.path.join(LOG_DIR, "pi-telescope.log")
"""str: Ruta completa del fichero principal de logs."""

WEB_LOG_FILE = os.path.join(LOG_DIR, "web.log")
"""str: Ruta completa del fichero de logs HTTP (Flask/Werkzeug)."""

MAX_BYTES = 2 * 1024 * 1024
"""int: Tamaño máximo del fichero de log en bytes (2 MB) antes de rotar."""

BACKUP_COUNT = 3
"""int: Número de copias de seguridad al rotar el fichero de log."""

_FMT = "%(asctime)s | %(levelname)-7s | %(name)-10s | %(message)s"
"""str: Formato de las líneas de log.

Componentes: fecha-hora | nivel (7 chars) | nombre módulo (10 chars) | mensaje.
"""


class _MemoryHandler(logging.Handler):
    """Handler de logging que almacena líneas en memoria (deque con límite de bytes).

    Es un buffer circular que guarda las últimas líneas de log para que el
    panel web pueda consultarlas sin acceder al disco. Cuando el buffer
    alcanza ``max_bytes``, se eliminan las líneas más antiguas.

    Se usa internamente por ``log.setup()`` y NO debería instanciarse
    directamente.

    Parameters
    ----------
    max_bytes : int, optional
        Tamaño máximo del buffer en bytes. Por defecto 2 MB (MAX_BYTES).
        Si se supera, se eliminan las líneas más antiguas.

    Attributes
    ----------
    _lines : collections.deque
        Buffer circular de líneas formateadas.
    _size : int
        Tamaño actual del buffer en bytes.
    _lock : threading.Lock
        Lock para acceso seguro desde múltiples hilos.

    Examples
    --------
    >>> handler = _MemoryHandler(max_bytes=1024)
    >>> handler.emit(record)  # agrega una línea
    >>> handler.get_lines(10)  # devuelve las últimas 10 líneas
    '...'
    >>> handler.clear()  # vacía el buffer
    """

    def __init__(self, max_bytes=MAX_BYTES):
        super().__init__()
        self._max_bytes = max_bytes
        self._lines = collections.deque()
        self._size = 0
        self._seq = 0
        self._lock = threading.Lock()

    def emit(self, record):
        """Procesa un registro de log y lo agrega al buffer.

        Formatea el registro con el formato configurado, lo agrega al
        buffer y elimina las líneas más antiguas si se supera el límite
        de bytes. Los errores de codificación se ignoran silenciosamente.

        Parameters
        ----------
        record : logging.LogRecord
            Registro de log a procesar. Viene del sistema de logging
            estándar de Python.

        Examples
        --------
        >>> import logging
        >>> record = logging.LogRecord(
        ...     name="test", level=logging.INFO, pathname="test.py",
        ...     lineno=1, msg="Hola", args=(), exc_info=None)
        >>> handler.emit(record)
        >>> handler.get_lines(1)
        '... | INFO    | test      | Hola\\n'
        """
        try:
            line = self.format(record) + "\n"
            with self._lock:
                # Número de secuencia por línea: cada cliente SSE pide solo
                # las posteriores a la última que recibió.
                self._seq += 1
                self._lines.append((self._seq, line))
                self._size += len(line.encode("utf-8", errors="replace"))
                while self._size > self._max_bytes and self._lines:
                    _, old = self._lines.popleft()
                    self._size -= len(old.encode("utf-8", errors="replace"))
        except Exception:
            pass

    def get_lines(self, n=500):
        """Devuelve las últimas N líneas del buffer.

        Parameters
        ----------
        n : int, optional
            Número máximo de líneas a devolver. Por defecto 500.

        Returns
        -------
        str
            Las últimas ``n`` líneas concatenadas. Si el buffer está vacío,
            devuelve una cadena vacía.

        Examples
        --------
        >>> handler = _MemoryHandler()
        >>> handler.get_lines(100)
        ''
        """
        with self._lock:
            lines = list(self._lines)
        return "".join(line for _, line in lines[-n:])

    def lines_since(self, seq, n=500):
        """Líneas posteriores al número de secuencia ``seq``.

        Returns
        -------
        tuple[int, list[str]]
            Último número de secuencia y las (como mucho ``n``) líneas nuevas.
        """
        # Se recorre desde el final y se para en la primera línea ya enviada:
        # el canal SSE pide esto varias veces por segundo por cliente, y así el
        # coste depende de las líneas nuevas, no del tamaño del buffer (~2 MB).
        new = []
        with self._lock:
            for s, line in reversed(self._lines):
                if s <= seq or len(new) >= n:
                    break
                new.append(line)
            return self._seq, new[::-1]

    def clear(self):
        """Vacía el buffer de logs.

        Se usa cuando el usuario hace clic en "Limpiar" en el panel web.
        El buffer se reinicia pero el fichero en disco NO se borra.

        Examples
        --------
        >>> handler = _MemoryHandler()
        >>> handler.emit(record)  # agregar algo
        >>> handler.clear()
        >>> handler.get_lines()
        ''
        """
        with self._lock:
            self._lines.clear()
            self._size = 0


_memory_handler = None
"""_MemoryHandler or None: Buffer del panel web. Lo crea ``setup()``; None
mientras el logging no está configurado."""


def setup(level=logging.INFO):
    """Configura el sistema de logging de la aplicación.

    Debe llamarse una sola vez al inicio de la aplicación (antes de crear
    loggers). Configura cuatro destinos simultáneos:

    1. **Consola** (StreamHandler): logs en tiempo real en la terminal.
    2. **Fichero pi-telescope.log** (RotatingFileHandler): logs persistentes
       que se rota cada 2 MB (máximo 3 copias).
    3. **Buffer en memoria** (_MemoryHandler): para el panel web.
    4. **Fichero web.log** (RotatingFileHandler): solo logs HTTP de Flask.

    Los logs de werkzeug/Flask se separan en web.log para no mezclarlos
    con la lógica de control de instrumentos.

    Parameters
    ----------
    level : int, optional
        Nivel de logging mínimo. Por defecto logging.INFO.
        Opciones: logging.DEBUG, logging.INFO, logging.WARNING,
        logging.ERROR, logging.CRITICAL.

    Examples
    --------
    >>> # Usado internamente por app.py al iniciar:
    >>> setup()  # configura todo con valores por defecto

    >>> # Para depuración verbose:
    >>> setup(level=logging.DEBUG)
    """
    global _memory_handler
    if _memory_handler is not None:
        return
    _memory_handler = _MemoryHandler()
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
    except OSError:
        pass

    formatter = logging.Formatter(_FMT, datefmt="%Y-%m-%d %H:%M:%S")

    root = logging.getLogger()
    root.setLevel(level)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    root.addHandler(stream_handler)

    file_handler = RotatingFileHandler(
        LOG_FILE, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    _memory_handler.setFormatter(formatter)
    root.addHandler(_memory_handler)

    web_handler = RotatingFileHandler(
        WEB_LOG_FILE, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8"
    )
    web_handler.setFormatter(formatter)
    web_logger = logging.getLogger("werkzeug")
    web_logger.setLevel(logging.DEBUG)
    web_logger.addHandler(web_handler)
    web_logger.propagate = False


def get_logger(name):
    """Devuelve un logger con el nombre dado.

    Es un wrapper sobre ``logging.getLogger()`` estándar de Python.
    Los logs pasan por los handlers configurados en ``setup()``.

    Parameters
    ----------
    name : str
        Nombre del módulo o componente. Se muestra en la columna de
        módulo del formato de log (recortado a 10 caracteres).

    Returns
    -------
    logging.Logger
        Logger configurado y listo para usar.

    Examples
    --------
    >>> logger = get_logger("camera")
    >>> logger.info("Cámara conectada: %s", "ZWO ASI294")
    2025-01-15 10:30:45 | INFO    | camera     | Cámara conectada: ZWO ASI294

    >>> logger = get_logger("telescope")
    >>> logger.debug("Posición: RA=%s DEC=%s", "12:30:00", "+45:00:00")
    """
    return logging.getLogger(name)


def read_tail(lines=500):
    """Devuelve las últimas N líneas del buffer en memoria.

    Se usa por el endpoint ``/api/logs`` para mostrar los logs en el
    panel web. El buffer se borra al reiniciar la aplicación, por lo
    que no contiene logs históricos.

    Parameters
    ----------
    lines : int, optional
        Número máximo de líneas a devolver. Por defecto 500.

    Returns
    -------
    str
        Las últimas ``lines`` líneas del buffer, concatenadas.
        Cada línea termina con \\n.

    Examples
    --------
    >>> read_tail(5)  # últimas 5 líneas
    '2025-01-15 10:30:45 | INFO    | camera     | Conectada\\n...'

    >>> read_tail(1)  # solo la última línea
    '...'
    """
    return _memory_handler.get_lines(lines) if _memory_handler is not None else ""


def lines_since(seq, n=500):
    """Líneas del buffer posteriores a ``seq`` (ver ``_MemoryHandler.lines_since``)."""
    return _memory_handler.lines_since(seq, n) if _memory_handler is not None else (seq, [])


def clear_buffer():
    """Vacía el buffer de logs en memoria.

    Se llama desde el endpoint ``/api/logs/clear`` cuando el usuario
    pulsa "Limpiar" en el panel web. NO borra los ficheros de log
    en disco.

    Examples
    --------
    >>> clear_buffer()  # el panel web mostrará logs vacíos
    """
    if _memory_handler is not None:
        _memory_handler.clear()
