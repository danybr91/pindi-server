import logging
import os
from logging.handlers import RotatingFileHandler

LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
LOG_FILE = os.path.join(LOG_DIR, "pi-telescope.log")
MAX_BYTES = 2 * 1024 * 1024
BACKUP_COUNT = 3

_FMT = "%(asctime)s | %(levelname)-7s | %(name)-10s | %(message)s"

_configured = False


def setup(level=logging.INFO):
    """Configura el logger raíz una sola vez (fichero rotativo + consola)."""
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

    file_handler = RotatingFileHandler(
        LOG_FILE, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    root.addHandler(stream_handler)

    # Silenciar werkzeug (logs HTTP de cada request) — solo mostrar WARNING+
    logging.getLogger("werkzeug").setLevel(logging.WARNING)


def get_logger(name):
    return logging.getLogger(name)


def read_tail(lines=300):
    """Devuelve las últimas `lines` líneas del fichero de log."""
    try:
        with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
            all_lines = f.readlines()
        return "".join(all_lines[-lines:])
    except FileNotFoundError:
        return ""
    except OSError:
        return ""
