"""Configuración centralizada de Pi-Telescope.

Pi-Telescope es un servidor web que controla una cámara astronómica y un
telescopio a través del protocolo INDI (Instrument Neutral Distributed
Interface). INDI es un protocolo estándar en astronomía para comunicarse
con instrumentos (cámaras CCD, monturas, focuser, etc.) a través de un
servidor central.

Este módulo carga toda la configuración desde variables de entorno, con
valores por defecto razonables para desarrollo y pruebas con simuladores.

Todas las variables se pueden sobrescribir por entorno con el prefijo
``PISERVER_``. Las de conexión INDI también aceptan ``INDI_HOST`` /
``INDI_PORT`` (usados en Docker).

Examples
--------
En Docker, el archivo docker-compose.yml define:

    environment:
      - INDI_HOST=indiserver
      - PISERVER_CAMERA_DEVICE=ZWO ASI294

En nativo, se puede usar directamente:

    $ PISERVER_PORT=9090 python3 src/app.py
"""

import os

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
"""str: Raíz del proyecto (el código está en ``src/``). Las rutas relativas de
datos y grabaciones se resuelven aquí, no en el directorio desde el que se
lance la app, para que siempre acaben en el mismo sitio."""


def _env(*names, default):
    """Busca el primer valor disponible entre varias variables de entorno.

    Función helper que permite definir múltiples nombres alternativos para
    una misma configuración (útil para compatibilidad Docker vs. nativo).

    Parameters
    ----------
    *names : str
        Nombres de variables de entorno a consultar, en orden de prioridad.
        El primer valor encontrado se devuelve.
    default : str
        Valor por defecto si ninguna variable está definida.

    Returns
    -------
    str
        El valor de la primera variable encontrada, o ``default``.

    Examples
    --------
    >>> # Si PISERVER_PORT no está definido:
    >>> os.environ.pop("PISERVER_PORT", None)
    >>> _env("PISERVER_PORT", default="8080")
    '8080'

    >>> # Si la variable está definida:
    >>> os.environ["PISERVER_PORT"] = "9090"
    >>> _env("PISERVER_PORT", default="8080")
    '9090'

    >>> # Múltiples nombres (prioridad por orden):
    >>> os.environ["INDI_HOST"] = "192.168.1.100"
    >>> _env("PISERVER_INDI_HOST", "INDI_HOST", default="127.0.0.1")
    '192.168.1.100'
    """
    for name in names:
        val = os.environ.get(name)
        if val is not None:
            return val
    return default


# ------------------------------------------------------------------ servidor web

HOST = "0.0.0.0"
"""str: Dirección de escucha del servidor web. 0.0.0.0 acepta conexiones
de cualquier interfaz de red (necesario en Docker)."""

PORT = int(_env("PISERVER_PORT", default="8080"))
"""int: Puerto del servidor web Flask. Por defecto 8080.

Se puede cambiar con: ``PISERVER_PORT=9090 python3 src/app.py``
"""

WEB_THREADS = int(_env("PISERVER_WEB_THREADS", default="12"))
"""int: Hilos de waitress. Cada navegador abierto ocupa 2 de forma
continua (canal de eventos + petición de frame en espera)."""

API_TOKEN = _env("PISERVER_API_TOKEN", default="")
"""str: Token de acceso. Si está vacío, la API es abierta (red local de
confianza). Si se define, la API, el video y las descargas exigen el token
(cabecera ``X-Api-Token``, ``?token=`` o la cookie que pone ``/api/login``).
"""

PUBLIC_VIEW = _env("PISERVER_PUBLIC_VIEW", default="0").lower() in ("1", "true", "yes", "on")
"""bool: Con token, deja abiertos sin él los datos de la página de
espectadores (``/ver``): el vídeo y la ficha del objeto, sin ningún control. Para divulgación: el
público mira y solo quien tiene el token maneja el equipo. Sin token todo
está abierto igualmente."""

VIEWER_TIMEOUT = 15.0
"""float: Segundos sin noticias de una página de espectador para dejar de
contarla (la página pregunta cada 5 s)."""

DATA_DIR = os.path.join(PROJECT_DIR, _env("PISERVER_DATA_DIR", default="data"))
"""str: Directorio de datos persistentes (``settings.json`` con los
ajustes elegidos por el usuario: dispositivos, exposiciones, gain...)."""

# --------------------------------------------------------------- servidor INDI

INDI_HOST = _env("INDI_HOST", "PISERVER_INDI_HOST", default="127.0.0.1")
"""str: Dirección del servidor INDI.

En Docker con docker-compose.yml, el servidor INDI corre en un contenedor
separado y se accede por ``indiserver``. En nativo, es ``127.0.0.1``.

El servidor INDI (indiserver) es un proceso externo que maneja la
comunicación directa con el hardware. Este proyecto NO lanza indiserver;
solo se conecta a él por TCP.
"""

INDI_PORT = int(_env("INDI_PORT", "PISERVER_INDI_PORT", default="7624"))
"""int: Puerto TCP del servidor INDI. Por defecto 7624 (estándar INDI).

El protocolo INDI usa XML sobre TCP. Los mensajes son documentos XML
completos concatenados en el mismo socket.
"""

INDI_CONNECT_TIMEOUT = float(_env("PISERVER_INDI_CONNECT_TIMEOUT", default="5.0"))
"""float: Timeout de conexión al servidor INDI (segundos).

Si el servidor INDI no responde en este tiempo, se lanza INDIError.
"""

INDI_RECONNECT_DELAY = float(_env("PISERVER_INDI_RECONNECT_DELAY", default="3.0"))
"""float: Pausa entre intentos de reconexión automática (segundos).

Cuando se pierde la conexión con INDI, el cliente espera este tiempo
antes de intentar reconectar. Evita saturar el servidor con reintentos.
"""

# ---------------------------------------------------- dispositivos (por driver)

CAMERA_DEVICE = _env("PISERVER_CAMERA_DEVICE", default="CCD Simulator")
"""str: Nombre del dispositivo de cámara a usar en INDI.

En el simulador INDI, el nombre por defecto es ``CCD Simulator``. Con
hardware real, suele ser algo como ``ZWO ASI294`` o ``QHY CCD``.

Si el dispositivo configurado no existe, la aplicación intenta
auto-detectar uno que tenga propiedades de cámara (CCD1, CCD_EXPOSURE).
"""

TELESCOPE_DEVICE = _env("PISERVER_TELESCOPE_DEVICE", default="Telescope Simulator")
"""str: Nombre del dispositivo de telescopio/montura a usar en INDI.

En el simulador, ``Telescope Simulator``. Con hardware real, puede ser
``EQMod Mount``, ``Celestron AVX``, ``SkyWatcher HEQ5``, etc.

Si el dispositivo configurado no existe, se auto-detecta uno con
propiedades de montura (EQUATORIAL_EOD_COORD, TELESCOPE_MOTION_NS).
"""

# -------------------------------------------------------------- cámara / stream

STREAM_EXPOSURE = float(_env("PISERVER_STREAM_EXPOSURE", default="0.1"))
"""float: Exposición por frame del streaming en vivo (segundos).

Controla cuánto tiempo expone el sensor CCD por cada frame del video
en vivo. Valores bajos (~0.1s) dan más FPS pero menos sensibilidad.
Valores altos (~1.0s) dan menos ruido pero menos frames por segundo.

Este valor se envía a la propiedad INDI ``STREAMING_EXPOSURE``.
"""

STREAM_FPS_LIMIT = int(_env("PISERVER_STREAM_FPS_LIMIT", default="30"))
"""int: Límite máximo de frames por segundo del preview.

Se envía a la propiedad INDI ``LIMITS`` > ``LIMITS_PREVIEW_FPS``.
El driver puede ignorar este límite si es demasiado alto para el hardware.
"""

SNAPSHOT_EXPOSURE = float(_env("PISERVER_SNAPSHOT_EXPOSURE", default="1.0"))
"""float: Exposición por defecto para capturas individuales (segundos).

Las capturas (snapshots) usan la propiedad ``CCD_EXPOSURE`` y entregan
una imagen en formato FITS (Flexible Image Transport System), el formato
estándar en astronomía. El streaming usa una exposición separada.
"""

# ---------------------------------------------------------------- grabación

RECORDINGS_DIR = os.path.join(PROJECT_DIR, _env("PISERVER_RECORDINGS_DIR", default="recordings"))
"""str: Directorio donde se guardan las grabaciones AVI y snapshots FITS.

Se crea automáticamente si no existe. En Docker, se puede montar un
volumen para persistir las grabaciones entre reinicios.
"""

RECORD_EXT = "avi"
"""str: Extensión de los archivos de grabación.

El formato es AVI con contenedor RIFF y video MJPEG. Es un formato
estándar reproducible en VLC, navegadores y la mayoría de reproductores.
Se escribe con código propio, sin dependencias externas.
"""

# ----------------------------------------------------------------- montura

TELESCOPE_DEFAULT_RATE = _env("PISERVER_TELESCOPE_RATE", default="FIND")
"""str: Tasa de slew (velocidad de movimiento) por defecto.

INDI define varias tasas de slew: GUIDE (lenta, para guiado),
CENTERING (media), FIND (rápida) y MAX (máxima). Los drivers las
nombran de formas distintas; este valor se normaliza internamente.
"""

TELESCOPE_PREFERRED_RATES = ["GUIDE", "CENTERING", "FIND", "MAX"]
"""list[str]: Tasas preferidas en orden de prioridad.

Cuando se solicita una tasa que el driver no soporta, se intenta
con la primera alternativa disponible de esta lista.
"""

TELESCOPE_MOTION_TIMEOUT = float(_env("PISERVER_TELESCOPE_MOTION_TIMEOUT", default="1.0"))
"""float: Segundos sin latido del navegador tras los que se para un
movimiento manual.

Mientras se mantiene pulsado un botón de dirección, la web repite
``/api/telescope/move`` cada ~300 ms. Si el latido se corta (red caída,
pestaña cerrada, ``pointerup`` perdido) el servidor para la montura solo.
"""
