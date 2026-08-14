"""Arranque de MediaMTX junto con la aplicación.

La app comprueba si el puerto ya está escuchando (p. ej. por un arranque
anterior o porque el usuario los lanzó a mano) y, si no, los lanza en segundo
plano con su salida volcada a logs/<nombre>.log.
"""

import atexit
import os
import shlex
import shutil
import socket
import subprocess
import time

import config
from log import get_logger

logger = get_logger("servers")

LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
_procs = []


def _port_open(host, port, timeout=0.4):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _spawn(cmd, name, log_name):
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
    except OSError:
        pass
    logf = open(os.path.join(LOG_DIR, log_name), "ab")
    proc = subprocess.Popen(
        cmd, stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    _procs.append(proc)
    logger.info("%s lanzado: %s (pid %s)", name, " ".join(cmd), proc.pid)
    return proc


def _wait_port(host, port, tries=40, delay=0.15, name="servicio"):
    for _ in range(tries):
        if _port_open(host, port):
            logger.info("%s listo en %s:%s", name, host, port)
            return True
        time.sleep(delay)
    logger.warning("%s arrancado pero no abre el puerto %s:%s", name, host, port)
    return False


def start_mediamtx():
    host, port = config.MEDIAMTX_HOST, config.MEDIAMTX_RTSP_PORT
    if _port_open(host, port):
        logger.info("MediaMTX ya está escuchando en %s:%s", host, port)
        return True
    cmd = shlex.split(config.MEDIAMTX_CMD)
    if not cmd:
        logger.warning("MEDIAMTX_CMD vacío; el directo solo saldrá por HTTP/MJPEG")
        return False
    bin_ = shutil.which(cmd[0])
    if bin_ is None:
        logger.warning(
            "Binario de MediaMTX no encontrado ('%s'); el directo solo saldrá por "
            "HTTP/MJPEG", cmd[0],
        )
        return False
    _spawn([bin_] + cmd[1:], "MediaMTX", "mediamtx.log")
    return _wait_port(host, port, name="MediaMTX")


@atexit.register
def shutdown():
    for proc in _procs:
        try:
            proc.terminate()
        except Exception:
            pass
    time.sleep(0.3)
    for proc in _procs:
        if proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
