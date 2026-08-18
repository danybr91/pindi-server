"""Configuración de Pi-Telescope.

Todo el control del hardware se hace exclusivamente a través del servidor INDI.
Las variables se pueden sobrescribir por entorno con el prefijo PISERVER_ (y
para el servidor INDI también con INDI_HOST / INDI_PORT, usados en Docker).
"""

import os


def _env(*names, default):
    for name in names:
        val = os.environ.get(name)
        if val is not None:
            return val
    return default


# ------------------------------------------------------------------ servidor web

HOST = "0.0.0.0"
PORT = int(_env("PISERVER_PORT", default="8080"))

# --------------------------------------------------------------- servidor INDI

INDI_HOST = _env("INDI_HOST", "PISERVER_INDI_HOST", default="127.0.0.1")
INDI_PORT = int(_env("INDI_PORT", "PISERVER_INDI_PORT", default="7624"))

# Tiempos de conexión / reconexión con el servidor INDI (segundos).
INDI_CONNECT_TIMEOUT = float(_env("PISERVER_INDI_CONNECT_TIMEOUT", default="5.0"))
INDI_RECONNECT_DELAY = float(_env("PISERVER_INDI_RECONNECT_DELAY", default="3.0"))

# ---------------------------------------------------- dispositivos (por driver)

CAMERA_DEVICE = _env("PISERVER_CAMERA_DEVICE", default="CCD Simulator")
TELESCOPE_DEVICE = _env("PISERVER_TELESCOPE_DEVICE", default="Telescope Simulator")

# -------------------------------------------------------------- cámara / stream

# Exposición por frame del streaming (segundos): propiedad STREAMING_EXPOSURE.
STREAM_EXPOSURE = float(_env("PISERVER_STREAM_EXPOSURE", default="0.1"))
# Límite de fps del preview (LIMITS > LIMITS_PREVIEW_FPS).
STREAM_FPS_LIMIT = int(_env("PISERVER_STREAM_FPS_LIMIT", default="30"))
# Exposición por defecto para captura individual (CCD_EXPOSURE, segundos).
SNAPSHOT_EXPOSURE = float(_env("PISERVER_SNAPSHOT_EXPOSURE", default="1.0"))

# ---------------------------------------------------------------- grabación

RECORDINGS_DIR = _env("PISERVER_RECORDINGS_DIR", default="recordings")
RECORD_EXT = "avi"

# ----------------------------------------------------------------- montura

# Tasa de slew por defecto (se usa la disponible de TELESCOPE_SLEW_RATE).
TELESCOPE_DEFAULT_RATE = _env("PISERVER_TELESCOPE_RATE", default="FIND")
# Tasas preferidas (en orden) a la hora de resolver la tasa configurada.
TELESCOPE_PREFERRED_RATES = ["GUIDE", "CENTERING", "FIND", "MAX"]
