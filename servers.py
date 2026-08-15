"""Arranque del servidor INDI junto con la aplicación.

Si AUTO_START_INDISERVER está activo (host local) y no hay ningún servidor
escuchando en INDI_HOST:INDI_PORT, la app lanza `indiserver` con los drivers
configurados. Si ya hay uno (p. ej. en el contenedor `indiserver` de Docker),
la app simplemente se conecta a él.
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


def _wait_port(host, port, tries=60, delay=0.2, name="servicio"):
    for _ in range(tries):
        if _port_open(host, port):
            logger.info("%s listo en %s:%s", name, host, port)
            return True
        time.sleep(delay)
    logger.warning("%s arrancado pero no abre el puerto %s:%s", name, host, port)
    return False


def start_indiserver():
    """Garantiza que hay un servidor INDI escuchando y devuelve True si lo hay."""
    if _port_open(config.INDI_HOST, config.INDI_PORT):
        logger.info(
            "Servidor INDI ya escuchando en %s:%s (no se lanza otro)",
            config.INDI_HOST, config.INDI_PORT,
        )
        return True

    if not config.AUTO_START_INDISERVER:
        logger.warning(
            "No hay servidor INDI en %s:%s y AUTO_START_INDISERVER está desactivado; "
            "los dispositivos aparecerán desconectados.",
            config.INDI_HOST, config.INDI_PORT,
        )
        return False

    bin_ = shutil.which(config.INDI_BIN)
    if bin_ is None:
        logger.warning(
            "Binario de indiserver no encontrado ('%s'). Instala indi-bin "
            "o usa Docker. Los dispositivos aparecerán desconectados.", config.INDI_BIN,
        )
        return False
    if not config.INDI_DRIVERS:
        logger.warning("INDI_DRIVERS vacío; el servidor INDI arrancará sin drivers.")
    cmd = [bin_, "-p", str(config.INDI_PORT)] + config.INDI_DRIVERS
    _spawn(cmd, "indiserver", "indiserver.log")
    return _wait_port(config.INDI_HOST, config.INDI_PORT, name="indiserver")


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
