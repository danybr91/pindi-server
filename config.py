import os

HOST = "0.0.0.0"
PORT = 8080

CAMERA_DEVICE = "/dev/video0"
CAMERA_DEVICE_INDEX = 0

V4L2_CTL = os.environ.get("PISERVER_V4L2_CTL", "v4l2-ctl")

FFMPEG = os.environ.get("PISERVER_FFMPEG", "ffmpeg")

DEFAULT_MJPEG = {"format": "mjpeg", "width": 1280, "height": 720, "fps": 30}

MEDIAMTX_HOST = os.environ.get("PISERVER_MEDIAMTX_HOST", "127.0.0.1")
MEDIAMTX_RTSP_PORT = int(os.environ.get("PISERVER_MEDIAMTX_RTSP_PORT", "8554"))
MEDIAMTX_HTTP_PORT = int(os.environ.get("PISERVER_MEDIAMTX_HTTP_PORT", "8888"))
MEDIAMTX_BIN = os.environ.get("PISERVER_MEDIAMTX_BIN", "mediamtx")
# Comando completo a ejecutar para arrancar MediaMTX (ruta + opciones, si las hay).
# P. ej. "/opt/mediamtx/mediamtx". Se parsea con shlex.
MEDIAMTX_CMD = os.environ.get("PISERVER_MEDIAMTX_CMD", MEDIAMTX_BIN)
MEDIAMTX_RTSP_URL = f"rtsp://{MEDIAMTX_HOST}:{MEDIAMTX_RTSP_PORT}/live"
# Reproducción en el navegador: MediaMTX sirve HLS en su puerto HTTP.
MEDIAMTX_HLS_URL = f"http://{MEDIAMTX_HOST}:{MEDIAMTX_HTTP_PORT}/live/index.m3u8"

SERIAL_PORT = os.environ.get("PISERVER_SERIAL_PORT", "/dev/ttyUSB0")
SERIAL_BAUD = int(os.environ.get("PISERVER_SERIAL_BAUD", "9600"))
# Timeout de lectura por byte del puerto serial (pyserial).
SERIAL_TIMEOUT = float(os.environ.get("PISERVER_SERIAL_TIMEOUT", "0.5"))
# Timeout total para esperar la respuesta de un comando: el manual NexStar
# avisa de esperar hasta 3,5 s en el caso peor (consultas de posición, etc.).
SERIAL_RESPONSE_TIMEOUT = float(os.environ.get("PISERVER_SERIAL_RESPONSE_TIMEOUT", "3.5"))
# Modo de tracking del NexStar que se restaura al detener el movimiento si no se
# pudo consultar el previo: 0=off, 1=Alt/Az, 2=EQ Norte, 3=EQ Sur.
TRACKING_MODE = int(os.environ.get("PISERVER_TRACKING_MODE", "1"))

# Mueve a n/s/e/w a velocidad RATE_MAX en vez de la velocidad seleccionada
TELESCOPE_MIN_RATE = 0
TELESCOPE_MAX_RATE = 9
TELESCOPE_DEFAULT_RATE = 5
# Invierte el sentido de este/oeste (el campo se ve espejado en algunos montajes)
TELESCOPE_REVERSE_EAST_WEST = False

# Modo desarrollo: activo por defecto si la cámara no existe (útil para probar en el PC).
# Sobrescribir con PISERVER_DEV_MODE=0/1.
_DEV_MODE_ENV = os.environ.get("PISERVER_DEV_MODE")
if _DEV_MODE_ENV is None:
    DEV_MODE = not os.path.exists(CAMERA_DEVICE)
else:
    DEV_MODE = _DEV_MODE_ENV == "1"
