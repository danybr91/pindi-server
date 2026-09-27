"""Control de la cámara CCD a través de INDI.

Una cámara CCD (Charge-Coupled Device) es un sensor de imagen usado en
astronomía para capturar fotos del cielo. Este módulo controla la cámara
exclusivamente a través del protocolo INDI, sin acceder directamente al
hardware.

**Flujo de video en vivo (streaming):**

El video en vivo llega como BLOBs (datos binarios) de la propiedad ``CCD1``
con formato ``.stream_jpg``. Cada BLOB es un frame JPEG comprimido por el
driver de la cámara. Para activar el streaming:

1. Conectar: ``CONNECTION`` > ``CONNECT``
2. Configurar encoder MJPEG: ``CCD_STREAM_ENCODER`` > ``MJPEG``
3. Ajustar exposición por frame: ``STREAMING_EXPOSURE``
4. Iniciar streaming: ``CCD_VIDEO_STREAM`` > ``STREAM_ON``

**Capturas individuales (snapshots):**

Las capturas usan ``CCD_EXPOSURE`` y entregan el BLOB en formato FITS
(Flexible Image Transport System), el estándar en astronomía. El FITS
contiene metadatos del telescopio (coordenadas, fecha, etc.).

En INDI, escribir ``CCD_EXPOSURE`` **inicia** una exposición (y su valor
es la cuenta atrás). Por eso la "exposición de captura" es un ajuste
local del controlador (``snapshot_exposure``) que solo se envía al
driver al pedir una instantánea.

Frames de video y capturas llegan por el mismo BLOB ``CCD1``; se
distinguen por el atributo ``format`` (``.stream_jpg`` frente a ``.fits``).

**Capturas en segundo plano:**

Una exposición astronómica puede durar minutos, más de lo que aguanta una
petición HTTP. ``start_snapshot()`` lanza la captura en un hilo y
``capture_status()`` informa del progreso (cuenta atrás real del driver en
``CCD_EXPOSURE``). ``abort_snapshot()`` la cancela con
``CCD_ABORT_EXPOSURE``.

**Operaciones exclusivas:**

Conectar, desconectar, arrancar/parar/reiniciar el stream, capturar y
cambiar de dispositivo se serializan con un lock: el watchdog no puede
reiniciar el stream en mitad de una captura ni dos peticiones pisarse.

**Ajustes persistentes:**

La exposición de captura, la del stream, gain, offset y binning se guardan
por dispositivo en ``persist`` y se re-aplican al conectar.

**Perfiles (agnóstico al driver):**

La app solo usa propiedades INDI estándar. Las propias de un driver que el
video o una captura necesiten las elige el usuario (``set_presets``) y se
aplican al arrancar el stream o antes de exponer; tras la captura se
restaura lo que el driver haya cambiado por su cuenta.

**Watchdog de streaming:**

Un hilo monitoriza si el stream entrega frames. Si no llega ningún frame
en 5 segundos, reinicia automáticamente el streaming (máximo 5 veces).
Esto previene problemas comunes con drivers que se "congelan".

**Propiedades INDI de cámara (estándar):**

- ``CONNECTION``: conectar/desconectar la cámara.
- ``CCD_EXPOSURE``: exposición para capturas individuales.
- ``CCD_VIDEO_STREAM``: iniciar/detener streaming.
- ``CCD_STREAM_ENCODER``: formato del stream (MJPEG, RAW, etc.).
- ``STREAMING_EXPOSURE``: exposición por frame del streaming.
- ``LIMITS``: límites de FPS del preview.
- ``CCD1``: BLOB con la imagen (frame JPEG o FITS).
- ``CCD_GAIN``: ganancia del sensor.
- ``CCD_OFFSET``: offset del sensor.
- ``CCD_BINNING``: agrupación de píxeles.
- ``CCD_FRAME``: región de interés (WIDTH/HEIGHT).
- ``CCD_FRAME_TYPE``: tipo de frame (LIGHT, DARK, FLAT, BIAS).
- ``CCD_TEMPERATURE``: temperatura del sensor.

Examples
--------
Uso básico del controlador::

    from indi import INDIClient
    from camera import CameraController

    client = INDIClient().start()
    cam = CameraController(client, device="CCD Simulator")

    # Conectar e iniciar streaming
    cam.connect()
    # El streaming se inicia automáticamente al conectar

    # Obtener un frame
    frame = cam.wait_frame(timeout=5.0)
    if frame:
        with open("frame.jpg", "wb") as f:
            f.write(frame)

    # Captura individual (FITS)
    path = cam.snapshot(exposure=2.0)
    print(f"Guardado en: {path}")

    cam.disconnect()
    client.stop()
"""

import functools
import os
import threading
import time

import config
import persist
from indi import CCD_INTERFACE, STATE_ALERT, STATE_BUSY, driver_interface
from log import get_logger

logger = get_logger("camera")

CONNECTION = "CONNECTION"
"""str: Nombre de la propiedad INDI de conexión de la cámara."""

CONNECT_ELEM = "CONNECT"
"""str: Elemento para conectar la cámara (switch)."""

DISCONNECT_ELEM = "DISCONNECT"
"""str: Elemento para desconectar la cámara (switch)."""

CCD_EXPOSURE = "CCD_EXPOSURE"
"""str: Propiedad de exposición para capturas individuales."""

CCD_EXPOSURE_ELEM = "CCD_EXPOSURE_VALUE"
"""str: Elemento que contiene el valor de exposición (segundos)."""

CCD_ABORT = "CCD_ABORT_EXPOSURE"
"""str: Propiedad para abortar una exposición en curso."""

STREAMING = "CCD_VIDEO_STREAM"
"""str: Propiedad para iniciar/detener el streaming de video."""

STREAM_ON_ELEM = "STREAM_ON"
"""str: Elemento para activar el streaming."""

STREAM_OFF_ELEM = "STREAM_OFF"
"""str: Elemento para desactivar el streaming."""

STREAM_ENCODER = "CCD_STREAM_ENCODER"
"""str: Propiedad del codificador de video (MJPEG, RAW, etc.)."""

STREAM_EXPOSURE_PROP = "STREAMING_EXPOSURE"
"""str: Propiedad de exposición por frame del streaming."""

STREAM_EXPOSURE_ELEM = "STREAMING_EXPOSURE_VALUE"
"""str: Elemento que contiene la exposición del streaming."""

FPS_LIMIT_PROP = "LIMITS"
"""str: Propiedad de límites de FPS del preview."""

FPS_LIMIT_ELEM = "LIMITS_PREVIEW_FPS"
"""str: Elemento que contiene el límite de FPS."""

CCD_GAIN = "CCD_GAIN"
"""str: Propiedad de ganancia del sensor."""

CCD_OFFSET = "CCD_OFFSET"
"""str: Propiedad de offset del sensor."""

CCD_BINNING = "CCD_BINNING"
"""str: Propiedad de binning (agrupación de píxeles)."""

CCD_FRAME = "CCD_FRAME"
"""str: Propiedad de región de interés (WIDTH/HEIGHT)."""

CCD_STREAM_FRAME = "CCD_STREAM_FRAME"
"""str: Región del sensor que se envía en el streaming (X, Y, WIDTH, HEIGHT)."""

CCD_INFO = "CCD_INFO"
"""str: Información del sensor (``CCD_MAX_X``/``CCD_MAX_Y``: tamaño completo)."""

CCD_FRAME_TYPE = "CCD_FRAME_TYPE"
"""str: Propiedad de tipo de frame (LIGHT, DARK, FLAT, BIAS)."""

CCD_TEMPERATURE = "CCD_TEMPERATURE"
"""str: Propiedad de temperatura del sensor."""

CCD_TEMPERATURE_ELEM = "CCD_TEMPERATURE_VALUE"
"""str: Elemento que contiene la temperatura."""

CCD1 = "CCD1"
"""str: Propiedad BLOB que contiene la imagen (frame o FITS)."""

STREAM_STALL_TIMEOUT = 5.0
"""float: Segundos sin frames antes de reiniciar el stream automáticamente."""

_WATCHDOG_INTERVAL = 2.0
"""float: Intervalo del watchdog en segundos."""

_WATCHDOG_MAX_RESTARTS = 5
"""int: Máximo de reinicios automáticos del watchdog."""

_RECONNECT_BACKOFF = 10.0
"""float: Segundos entre intentos de reconexión automática tras una caída."""

_OP_TIMEOUT = 15.0
"""float: Segundos que una operación espera a que termine otra antes de
fallar con "Cámara ocupada"."""

_SAVED_NUMBERS = ("gain", "offset", "binning")
"""tuple: Ajustes INDI que se guardan y se re-aplican al conectar."""

NUMERIC_SETTINGS = {
    "gain": (CCD_GAIN, "CCD_GAIN_VALUE"),
    "offset": (CCD_OFFSET, "CCD_OFFSET_VALUE"),
    "temperature": (CCD_TEMPERATURE, CCD_TEMPERATURE_ELEM),
}
"""dict: Mapeo de nombres de ajuste a (propiedad INDI, elemento preferido).

El nombre de elemento puede variar según el driver. Por ejemplo, el
simulador usa "GAIN" pero otros drivers usan "CCD_GAIN_VALUE". Si el
elemento preferido no existe, se usa el primero de la propiedad.
"""

PRESET_MODES = ("stream", "snapshot")
"""tuple: Modos con perfil de propiedades INDI propio (video e instantánea)."""

_PRESET_SETTLE = 2.0
"""float: Segundos que se vigila si el driver deshace un valor recién aplicado."""

APP_MANAGED = frozenset({CONNECTION, CCD_EXPOSURE, CCD_ABORT, STREAMING})
"""frozenset: Propiedades que maneja la propia app: no pueden ir en un perfil
y no se restauran tras una captura (cambian a propósito durante ella)."""

_RESTORE_SKIP = APP_MANAGED | {CCD_TEMPERATURE}
"""frozenset: Propiedades que no se restauran tras una captura. La
temperatura refleja una lectura del sensor, no un ajuste."""


def has_camera_props(props):
    """True si las propiedades INDI de un dispositivo son las de una cámara.

    Se usa la interfaz que anuncia el driver y, si no la da (drivers
    antiguos), las propiedades estándar de cámara.
    """
    if driver_interface(props) & CCD_INTERFACE:
        return True
    return "CCD1" in props or CCD_EXPOSURE in props


def _is_video_format(fmt):
    """True si el ``format`` de un BLOB ``CCD1`` es un frame de video.

    Los frames del streaming llegan como ``.stream_jpg`` (o ``.stream``);
    las capturas individuales como ``.fits``, ``.xisf``, etc.
    """
    fmt = (fmt or "").lower()
    return fmt.startswith(".stream") or fmt in (".jpg", ".jpeg")


def _elem_name(prop, preferred):
    """Resuelve el nombre del elemento a usar en una propiedad.

    Los drivers nombran los elementos de formas distintas. Este helper
    intenta el elemento preferido primero; si no existe, usa el primero
    disponible.

    Parameters
    ----------
    prop : Property
        Propiedad INDI a consultar.
    preferred : str
        Nombre del elemento preferido (ej: "CCD_GAIN_VALUE").

    Returns
    -------
    str or None
        Nombre del elemento a usar, o None si la propiedad no tiene
        elementos.

    Examples
    --------
    >>> from indi import Property, Element
    >>> prop = Property("dev", "GAIN", "number")
    >>> prop.elements["GAIN"] = Element("GAIN", 100.0)
    >>> _elem_name(prop, "CCD_GAIN_VALUE")  # no existe el preferido
    'GAIN'
    >>> _elem_name(prop, "GAIN")  # existe el preferido
    'GAIN'
    """
    if preferred in prop.elements:
        return preferred
    if prop.elements:
        return next(iter(prop.elements))
    return None


def _exclusive(method):
    """Ejecuta el método con el lock de operaciones de la cámara."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        # RLock (reentrante): connect() llama a start_stream() y snapshot() a
        # stop/start_stream() con el lock ya tomado. Con timeout para que una
        # petición HTTP no se quede colgada durante una captura larga.
        if not self._op_lock.acquire(timeout=_OP_TIMEOUT):
            busy = " (captura en curso)" if self._capture_active() else ""
            raise CameraError("Cámara ocupada%s" % busy)
        try:
            return method(self, *args, **kwargs)
        finally:
            self._op_lock.release()
    return wrapper


class CameraError(Exception):
    """Error específico de la cámara.

    Se lanza cuando:
    - La cámara no está disponible en INDI.
    - No se pudo conectar/desconectar.
    - El streaming no arrancó.
    - No se recibió imagen tras una exposición.
    - Se intenta un ajuste no soportado.

    Examples
    --------
    >>> raise CameraError("La cámara no expone CCD_EXPOSURE")
    Traceback (most recent call last):
        ...
    camera.CameraError: La cámara no expone CCD_EXPOSURE
    """


class CameraController:
    """Controlador de cámara CCD a través de INDI.

    Gestiona la conexión, streaming de video, capturas, ajustes y el
    watchdog de recuperación automática del stream.

    Parameters
    ----------
    indi : INDIClient
        Cliente INDI conectado. El controlador registra un listener
        de propiedades para recibir frames y cambios de estado.
    device : str, optional
        Nombre del dispositivo de cámara en INDI. Por defecto
        ``config.CAMERA_DEVICE``.

    Attributes
    ----------
    device : str
        Nombre del dispositivo actual.
    latest_frame : bytes or None
        Último frame JPEG recibido del streaming.
    last_frame_time : float
        Timestamp del último frame recibido (time.time()).
    streaming : bool
        True si el streaming está activo.
    connected : bool
        True si la cámara está conectada.
    last_error : str
        Último error de la cámara.
    frame_listeners : list
        Lista de callbacks ``callback(bytes)`` que se ejecutan
        con cada nuevo frame.

    Examples
    --------
    >>> cam = CameraController(indi, device="ZWO ASI294")
    >>> cam.connect()
    >>> cam.start_stream()
    >>> frame = cam.wait_frame(timeout=5.0)
    >>> cam.disconnect()
    """

    def __init__(self, indi, device=None):
        self.indi = indi
        self.device = device or persist.get("camera_device") or config.CAMERA_DEVICE
        self._load_saved()
        self._op_lock = threading.RLock()
        self.capture = {"state": "idle"}
        self._capture_cancel = False
        self.latest_frame = None
        self.last_frame_time = 0.0
        self.last_frame_format = ""
        self._capture = None
        self._capture_format = ""
        self._capture_seq = 0
        self._frame_cond = threading.Condition()
        self.frame_listeners = []
        self.streaming = False
        self._stream_requested = False
        self.connected = False
        self._want_connected = False
        self._reconnect_at = 0.0
        self.last_error = ""
        self._watchdog_stop = threading.Event()
        self._watchdog_restarts = 0
        self._watchdog_thread = None
        self._stream_since = 0.0
        indi.add_property_listener(self._on_property)

    def _saved(self):
        """Ajustes guardados del dispositivo actual."""
        return persist.get("camera:" + self.device, {})

    def _save(self, **values):
        """Guarda ajustes del dispositivo actual."""
        persist.update(**{"camera:" + self.device: {**self._saved(), **values}})

    def _load_saved(self):
        """Carga las exposiciones guardadas del dispositivo actual."""
        saved = self._saved()
        self.snapshot_exposure = saved.get("exposure", config.SNAPSHOT_EXPOSURE)
        self.stream_exposure = saved.get("stream_exposure", config.STREAM_EXPOSURE)

    def _apply_saved(self):
        """Re-aplica gain/offset/binning guardados (si el driver los expone)."""
        saved = self._saved()
        for name in _SAVED_NUMBERS:
            if name not in saved:
                continue
            prop_name = {"gain": CCD_GAIN, "offset": CCD_OFFSET, "binning": CCD_BINNING}[name]
            if self.indi.wait_property(self.device, prop_name, timeout=3.0) is None:
                continue
            try:
                self.set_property_value(name, saved[name])
            except Exception as exc:
                logger.warning("No se pudo re-aplicar %s=%s: %s", name, saved[name], exc)

    def detect_device(self):
        """Busca automáticamente un dispositivo cámara en INDI.

        Por la interfaz que anuncia el driver (``DRIVER_INFO``) o las
        propiedades estándar (CCD1, CCD_EXPOSURE), nunca por el nombre del
        driver.

        Returns
        -------
        str or None
            Nombre del dispositivo encontrado, o None si no hay cámaras.

        Examples
        --------
        >>> cam = CameraController(indi)
        >>> name = cam.detect_device()
        >>> if name:
        ...     print(f"Cámara encontrada: {name}")
        Cámara encontrada: CCD Simulator
        """
        devices = self.indi.list_devices()
        logger.debug("Cámara detectando entre: %s", devices)
        for name in devices:
            if has_camera_props(self.indi.properties(name)):
                logger.info("Cámara auto-detectada: %s", name)
                return name
        return None

    @_exclusive
    def set_device(self, device):
        """Cambia el dispositivo de cámara activo.

        Si la cámara anterior estaba conectada, la desconecta primero.
        Resetea el estado de streaming y frames.

        Parameters
        ----------
        device : str
            Nombre del nuevo dispositivo de cámara en INDI.

        Examples
        --------
        >>> cam.set_device("ZWO ASI294")
        >>> cam.device
        'ZWO ASI294'
        """
        if self.connected:
            self.disconnect()
        self.device = device
        self._load_saved()
        persist.update(camera_device=device)
        self.connected = False
        self.streaming = False
        self.last_frame_time = 0
        self.latest_frame = None
        logger.info("Cámara cambiada a: %s", device)

    # --------------------------------------------------------- estado

    def _on_property(self, device, prop):
        """Callback del listener de propiedades INDI.

        Procesa cambios en las propiedades de la cámara:
        - ``CONNECTION``: actualiza ``self.connected``. Si el dispositivo
          pasa a conectado (también si ya lo estaba al arrancar la app),
          registra los BLOBs para no quedarse sin video.
        - ``CCD_VIDEO_STREAM``: actualiza ``self.streaming``.
        - ``CCD1`` (blob): un frame de video (se notifica a los
          listeners) o una captura individual (para ``snapshot()``).

        Se ejecuta en el hilo de red INDI: no debe bloquear.
        """
        if device != self.device:
            return
        if prop.name == CONNECTION:
            was = self.connected
            self.connected = prop.switch(CONNECT_ELEM)
            if self.connected and not was:
                # Solo envía mensajes (no espera respuesta): seguro dentro del
                # hilo de red. Cubre el caso de que el driver ya estuviera
                # conectado al arrancar la app.
                self._enable_blobs()
            elif not self.connected:
                self.streaming = False
        elif prop.name == STREAMING:
            was = self.streaming
            self.streaming = prop.switch(STREAM_ON_ELEM)
            if self.streaming and not was:
                self._stream_since = time.time()
        elif prop.name == CCD1 and prop.kind == "blob":
            elem = prop.get(CCD1)
            if elem is None or not elem.value:
                return
            blob = elem.value
            fmt = elem.attrs.get("format", "")
            # logger.debug con argumentos (no con "%" ya formateado): con el
            # nivel INFO no se formatea nada, y esto se ejecuta ~10 veces/s.
            logger.debug("CCD1 blob recibido: size=%d format=%s", len(blob), fmt)
            # Video y capturas comparten el BLOB CCD1; el atributo format los
            # distingue (.stream_jpg frente a .fits).
            video = _is_video_format(fmt)
            with self._frame_cond:
                if video:
                    self.latest_frame = blob
                    self.last_frame_time = time.time()
                    self.last_frame_format = fmt
                    self._watchdog_restarts = 0
                else:
                    self._capture = blob
                    self._capture_format = fmt
                    # Número de secuencia: snapshot() espera una captura
                    # posterior a la que había al empezar, nunca una antigua.
                    self._capture_seq += 1
                # Despierta a los que esperan en wait_frame()/_wait_capture():
                # sin sondeo, el frame llega al navegador en cuanto entra.
                self._frame_cond.notify_all()
            # Los listeners (la grabación) reciben el JPEG tal cual: no se
            # decodifica ni recomprime nada en la Pi.
            if video:
                for listener in self.frame_listeners:
                    try:
                        listener(blob)
                    except Exception:
                        logger.exception("Error en listener de frames")

    def status(self):
        """Devuelve el estado completo de la cámara para la interfaz.

        Returns
        -------
        dict
            Diccionario con:

            - ``device``: nombre del dispositivo.
            - ``connected``: bool, si está conectada.
            - ``streaming``: bool, si el streaming está activo.
            - ``exposure``: float, exposición de las capturas (segundos).
            - ``stream_exposure``: float o None, exposición del stream.
            - ``fps_limit``: int o None, límite de FPS.
            - ``frame_age``: float o None, segundos desde el último frame.
            - ``frame_size``: int, tamaño del último frame en bytes.
            - ``sensor_temperature``: float o None, temperatura actual.
            - ``message``: str, último mensaje del driver.
            - ``capture``: dict, estado de la captura (``capture_status()``).
            - ``stream_frame``: dict o None, recorte del stream (``stream_frame()``).
            - ``last_error``: str, último error.

        Examples
        --------
        >>> cam.status()
        {'device': 'CCD Simulator', 'connected': True, ...}
        """
        return {
            "device": self.device,
            "connected": self.connected,
            "streaming": self.streaming,
            "exposure": self.snapshot_exposure,
            "stream_exposure": self._streaming_exposure(),
            "fps_limit": self._fps_limit(),
            "frame_age": round(time.time() - self.last_frame_time, 2)
            if self.last_frame_time else None,
            "frame_size": len(self.latest_frame) if self.latest_frame else 0,
            "sensor_temperature": self._sensor_temperature(),
            "message": self.indi.messages.get(self.device, ""),
            "capture": self.capture_status(),
            "stream_frame": self.stream_frame() if self.connected else None,
            "last_error": self.last_error,
        }

    def _sensor_temperature(self):
        """Temperatura actual del sensor (°C), o None."""
        prop = self.indi.get_property(self.device, CCD_TEMPERATURE)
        return prop.value(_elem_name(prop, CCD_TEMPERATURE_ELEM)) if prop else None

    # -------------------------------------------------------- conexión

    @_exclusive
    def connect(self, timeout=None):
        """Conecta la cámara y arranca el streaming automáticamente.

        Si la cámara no está conectada, envía ``CONNECT`` y espera a que
        el driver confirme. En ambos casos (también si ya estaba
        conectada, p. ej. tras reiniciar la app) sube el límite de FPS,
        registra los BLOBs, arranca el watchdog y el streaming.

        Parameters
        ----------
        timeout : float, optional
            Timeout de conexión en segundos. Si es None, usa el
            timeout por defecto de INDI.

        Raises
        ------
        CameraError
            Si la cámara no está disponible o no se pudo conectar.

        Examples
        --------
        >>> cam.connect()
        >>> cam.connected
        True

        >>> # Con timeout explícito:
        >>> cam.connect(timeout=10.0)
        """
        logger.info("Conectando cámara: %s", self.device)
        prop = self.indi.wait_property(self.device, CONNECTION, timeout=timeout)
        if prop is None:
            raise CameraError("La cámara '%s' no está disponible en INDI" % self.device)
        if not prop.switch(CONNECT_ELEM):
            self.indi.set_switch(self.device, CONNECTION, CONNECT_ELEM)
            prop = self.indi.wait_property(
                self.device, CONNECTION, state="Ok", timeout=timeout,
                check=lambda p: p.switch(CONNECT_ELEM))
            if prop is None:
                self.last_error = "No se pudo conectar la cámara"
                raise CameraError(self.last_error)
        self.connected = True
        self._want_connected = True
        self.last_error = ""
        self._raise_fps_limit()
        self._enable_blobs()
        self._apply_saved()
        self._start_watchdog()
        logger.info("Cámara conectada: %s", self.device)
        try:
            self.start_stream(timeout=timeout or 10)
        except CameraError as exc:
            logger.warning("No se pudo auto-iniciar stream: %s", exc)

    @_exclusive
    def disconnect(self):
        """Desconecta la cámara y detiene el streaming.

        Si hay streaming activo, lo detiene primero. Envía el comando
        ``DISCONNECT`` al driver si está conectado.

        Examples
        --------
        >>> cam.disconnect()
        >>> cam.connected
        False
        """
        self._want_connected = False
        self.stop_stream()
        self.connected = False
        prop = self.indi.get_property(self.device, CONNECTION)
        if prop is not None and prop.switch(CONNECT_ELEM):
            self.indi.set_switch(self.device, CONNECTION, DISCONNECT_ELEM)
        logger.info("Cámara desconectada: %s", self.device)

    # ------------------------------------------------------- streaming

    def _enable_blobs(self):
        """Registra los BLOBs de la cámara para recibir frames de video.

        Algunos drivers ignoran ``enableBLOB(*, *)`` para el envío de
        frames, así que hay que registrarse por el par exacto
        ``(device, name)``. Se hace después de conectar porque registrar
        el par antes puede impedir que el driver defina las propiedades
        de streaming.

        Registra los BLOBs conocidos de CCD (CCD1, CCD2, GUIDE_CCD1)
        por si el ``defBLOBVector`` aún no ha llegado. Solo envía
        mensajes (no bloquea), así que es seguro llamarlo desde el
        listener de propiedades.
        """
        props = self.indi.properties(self.device)
        names = {name for name, prop in props.items() if prop.kind == "blob"}
        names.update({"CCD1", "CCD2", "GUIDE_CCD1"})
        for name in sorted(names):
            try:
                self.indi.enable_blob(self.device, name, "Also")
            except Exception:
                logger.exception("No se pudo registrar BLOB '%s'", name)

    def _start_watchdog(self):
        """Inicia el hilo watchdog si no está corriendo."""
        if self._watchdog_thread and self._watchdog_thread.is_alive():
            return
        self._watchdog_stop.clear()
        self._watchdog_thread = threading.Thread(
            target=self._watchdog_loop, name="camera-watchdog", daemon=True)
        self._watchdog_thread.start()

    def _watchdog_loop(self):
        """Loop del watchdog que monitorea el streaming.

        Cada ``_WATCHDOG_INTERVAL`` segundos, verifica si el stream
        está entregando frames. Si no llega ningún frame en
        ``STREAM_STALL_TIMEOUT`` segundos, reinicia el stream
        automáticamente (máximo ``_WATCHDOG_MAX_RESTARTS`` veces).

        Si se alcanza el máximo de reinicios, el watchdog se desactiva
        para no generarlogs excesivos.
        """
        while not self._watchdog_stop.wait(_WATCHDOG_INTERVAL):
            # Driver caído y relanzado por indiserver (desconectado): reconectar.
            if self._want_connected and not self.connected:
                self._auto_reconnect()
                continue
            if not self._stream_requested or not self.connected:
                self._watchdog_restarts = 0
                continue
            now = time.time()
            # Si el último frame es anterior al arranque del stream (p. ej. tras
            # una instantánea), se cuenta desde el arranque: si no, se
            # reiniciaría en bucle sin dar tiempo al driver a enviar el primero.
            # Hay drivers que a veces no envían nada en el primer arranque
            # tras una exposición o una reconexión, y un parar/arrancar lo
            # arregla: por eso el margen es el de un frame más el de un atasco.
            if self.last_frame_time > self._stream_since:
                stale = now - self.last_frame_time > STREAM_STALL_TIMEOUT
            else:
                stale = now - self._stream_since > STREAM_STALL_TIMEOUT + self.stream_exposure
            if stale:
                if self._watchdog_restarts >= _WATCHDOG_MAX_RESTARTS:
                    if self._watchdog_restarts == _WATCHDOG_MAX_RESTARTS:
                        logger.error(
                            "Stream sin frames tras %d reinicios; desactivando watchdog",
                            _WATCHDOG_MAX_RESTARTS)
                        self._watchdog_restarts += 1
                    continue
                # Si hay otra operación en marcha (una captura, un clic en
                # "Conectar"...) el watchdog no interviene: lo intenta después.
                if not self._op_lock.acquire(blocking=False):
                    continue
                logger.warning(
                    "Stream sin frames; reiniciando (%d/%d) (último frame %s)",
                    self._watchdog_restarts + 1, _WATCHDOG_MAX_RESTARTS,
                    "hace %.1fs" % (now - self.last_frame_time) if self.last_frame_time else "ninguno")
                self._watchdog_restarts += 1
                try:
                    self.restart_stream()
                except Exception:
                    logger.exception("No se pudo reiniciar el stream")
                finally:
                    self._op_lock.release()

    def _auto_reconnect(self):
        """Reconecta la cámara si se desconectó sin pedirlo el usuario.

        ``indi_v4l2_ccd`` 1.9.9 se cae (y indiserver lo relanza
        desconectado) cuando otro cliente INDI se conecta mientras emite
        video. Se reintenta cada ``_RECONNECT_BACKOFF`` segundos.
        """
        if time.time() < self._reconnect_at:
            return
        if self.indi.get_property(self.device, CONNECTION) is None:
            return
        if not self._op_lock.acquire(blocking=False):
            return
        try:
            logger.warning("La cámara se desconectó sola (¿driver reiniciado?); reconectando")
            self.connect(timeout=10)
            self._reconnect_at = 0.0
        except Exception as exc:
            self._reconnect_at = time.time() + _RECONNECT_BACKOFF
            logger.warning("Reconexión automática fallida: %s", exc)
        finally:
            self._op_lock.release()

    @_exclusive
    def ensure_stream(self):
        """Garantiza que el streaming está activo y entregando frames.

        Si no está activo, lo inicia. Si está activo pero sin frames
        recientes, lo reinicia. Este método es seguro de llamar en
        cualquier momento.

        Examples
        --------
        >>> cam.ensure_stream()
        >>> # Ahora el streaming está activo y produciendo frames
        """
        if not self.streaming:
            if self.connected:
                self.start_stream()
            else:
                self.connect()
            return
        if not self.last_frame_time \
                or time.time() - self.last_frame_time > STREAM_STALL_TIMEOUT:
            self.restart_stream()

    @_exclusive
    def restart_stream(self):
        """Reinicia el streaming de video.

        Detiene el stream, espera medio segundo, re-registra los BLOBs y lo
        re-inicia. Si el driver está en estado "Alert", reconecta
        completamente la cámara (``connect()`` arranca el stream).

        Examples
        --------
        >>> cam.restart_stream()
        >>> # El streaming se ha reiniciado
        """
        st = self.indi.get_property(self.device, STREAMING)
        if st is not None and st.state == STATE_ALERT:
            logger.warning("Driver en estado Alert; reconectando dispositivo")
            self.disconnect()
            time.sleep(2.0)
            self.connect()
            return
        self.stop_stream()
        # Arrancar justo después de parar deja a veces el driver sin enviar
        # frames (el watchdog tiene que rescatarlo). Medio segundo basta con
        # el simulador (10 de 10) y es la pausa que usa Ekos para lo mismo.
        time.sleep(0.5)
        self._enable_blobs()
        self.start_stream()

    def _raise_fps_limit(self):
        """Sube el límite de FPS al valor configurado."""
        prop = self.indi.get_property(self.device, FPS_LIMIT_PROP)
        if prop is not None and FPS_LIMIT_ELEM in prop.elements:
            self.indi.set_number(self.device, FPS_LIMIT_PROP, {FPS_LIMIT_ELEM: config.STREAM_FPS_LIMIT})

    def _streaming_exposure(self):
        """Devuelve la exposición actual del streaming (segundos), o None."""
        prop = self.indi.get_property(self.device, STREAM_EXPOSURE_PROP)
        return prop.value(STREAM_EXPOSURE_ELEM) if prop else None

    def _fps_limit(self):
        """Devuelve el límite actual de FPS, o None."""
        prop = self.indi.get_property(self.device, FPS_LIMIT_PROP)
        return prop.value(FPS_LIMIT_ELEM) if prop else None

    @_exclusive
    def start_stream(self, timeout=10):
        """Inicia el streaming de video de la cámara.

        Realiza los siguientes pasos:

        1. Garantiza conexión (``connect()`` ya arranca el stream).
        2. Espera la propiedad ``CCD_VIDEO_STREAM``.
        3. Fuerza el codificador MJPEG (si está disponible).
        4. Establece la exposición por frame (``self.stream_exposure``,
           que conserva el último valor elegido por el usuario).
        5. Envía ``STREAM_ON`` y espera confirmación.

        Parameters
        ----------
        timeout : float, optional
            Timeout para cada operación en segundos. Por defecto 10.

        Raises
        ------
        CameraError
            Si el dispositivo no soporta streaming o si el stream no
            arrancó.

        Notes
        -----
        El driver mantiene ``CCD_VIDEO_STREAM`` en estado "Busy" mientras
        transmite, así que no se espera el estado "Ok". Se espera solo
        el eco con ``STREAM_ON`` activo.

        Examples
        --------
        >>> cam.start_stream()
        >>> cam.streaming
        True
        >>> cam.wait_frame(timeout=5.0)  # obtener un frame
        b'\\xff\\xd8\\xff...'
        """
        if not self.connected:
            self.connect(timeout=timeout)
            if self.streaming:
                return
        self._stream_requested = True
        st = self.indi.wait_property(self.device, STREAMING, timeout=timeout)
        if st is None:
            raise CameraError("El dispositivo no soporta streaming (sin %s)" % STREAMING)
        # Perfil de video del usuario: propiedades propias del driver que
        # el stream necesita (ver apply_preset).
        self.apply_preset("stream", timeout)
        enc = self.indi.wait_property(self.device, STREAM_ENCODER, timeout=timeout)
        if enc is None:
            raise CameraError("El dispositivo no soporta codificadores (sin %s)" % STREAM_ENCODER)
        # MJPEG: el driver entrega cada frame ya comprimido en JPEG. La app
        # lo reenvía al navegador y lo mete en el AVI sin decodificarlo, así
        # que la Pi no gasta CPU en video (~15 % para 1280x720 a 9 fps).
        if "MJPEG" in enc.elements and not enc.switch("MJPEG"):
            self.indi.set_switch(self.device, STREAM_ENCODER, "MJPEG")
            if self.indi.wait_property(self.device, STREAM_ENCODER, timeout=timeout,
                                       check=lambda p: p.switch("MJPEG")) is None:
                logger.warning("El driver no aplicó MJPEG en %s", STREAM_ENCODER)
        # Se aplica la última exposición elegida por el usuario (no la de
        # config), para no perderla tras una instantánea o un reinicio.
        if self.indi.get_property(self.device, STREAM_EXPOSURE_PROP) is not None:
            self._apply_stream_exposure(self.stream_exposure)
        if not st.switch(STREAM_ON_ELEM):
            self.indi.set_switch(self.device, STREAMING, STREAM_ON_ELEM)
            st = self.indi.wait_property(self.device, STREAMING, timeout=min(timeout, 5.0),
                                         check=lambda p: p.switch(STREAM_ON_ELEM))
        self.streaming = st is not None
        if not self.streaming:
            self.last_error = "El streaming no arrancó"
            raise CameraError(self.last_error)
        self._stream_since = time.time()
        self._reapply_live_exposure()
        logger.info("Streaming iniciado en %s", self.device)

    # ------------------------------------------------------------ perfiles

    def presets(self):
        """Perfiles de propiedades INDI del dispositivo actual.

        Returns
        -------
        dict
            ``{"stream": {prop: {elem: valor}}, "snapshot": {...}}``.
        """
        saved = self._saved().get("presets") or {}
        return {mode: dict(saved.get(mode) or {}) for mode in PRESET_MODES}

    def set_presets(self, presets):
        """Guarda los perfiles del dispositivo actual (ver ``apply_preset``).

        Raises
        ------
        CameraError
            Si el formato no es ``{modo: {propiedad: {elemento: valor}}}``.
        """
        if not isinstance(presets, dict) or set(presets) - set(PRESET_MODES):
            raise CameraError("Los perfiles son %s" % ", ".join(PRESET_MODES))
        clean = {}
        for mode in PRESET_MODES:
            props = presets.get(mode) or {}
            if not isinstance(props, dict):
                raise CameraError("Perfil %s: se espera {propiedad: {elemento: valor}}" % mode)
            for name, values in props.items():
                if name in APP_MANAGED:
                    raise CameraError("Perfil %s: %s la gestiona la app" % (mode, name))
                if not isinstance(values, dict) or not values or not all(
                        isinstance(v, (str, int, float)) for v in values.values()):
                    raise CameraError("Perfil %s: %s necesita {elemento: valor}" % (mode, name))
            clean[mode] = props
        self._save(presets=clean)
        return self.presets()

    def apply_preset(self, mode, timeout=10):
        """Aplica el perfil ``mode`` ("stream" o "snapshot").

        Cada driver tiene propiedades propias que el video o una captura
        pueden necesitar (formato de captura, modo de exposición...). La
        app no conoce ninguna: el usuario las elige para su equipo desde el
        panel INDI y se guardan por dispositivo. Ejemplo para una webcam
        ``indi_v4l2_ccd`` 1.9.9, que no da frames en YUYV y se cuelga al
        exponer en Motion-JPEG::

            {"stream":   {"V4L2_FORMAT": {"Motion-JPEG": "On"}},
             "snapshot": {"V4L2_FORMAT": {"YUYV 4:2:2": "On"}}}
        """
        preset = self.presets()[mode]
        if preset:
            self._apply_values(preset, timeout, "perfil %s" % mode)

    def _matches(self, name, values):
        """True si la propiedad ya tiene esos valores (o no existe)."""
        prop = self.indi.get_property(self.device, name)
        if prop is None:
            return True
        for elem, want in values.items():
            e = prop.get(elem)
            if e is None:
                continue
            if prop.kind == "switch":
                if (e.value == "On") != (want in (True, 1, "On")):
                    return False
            elif prop.kind == "number":
                try:
                    if abs(float(e.value) - float(want)) > 1e-6 * max(1.0, abs(float(want))):
                        return False
                except (TypeError, ValueError):
                    return False
            elif str(e.value) != str(want):
                return False
        return True

    def _send(self, name, values):
        """Envía ``{elemento: valor}`` a una propiedad según su tipo."""
        prop = self.indi.get_property(self.device, name)
        if prop.kind == "switch":
            if prop.rule == "OneOfMany":
                # Basta con el elemento a activar: el driver apaga el resto.
                values = {n: v for n, v in values.items() if v in (True, 1, "On")} or values
            self.indi.set_switch(self.device, name, values)
        elif prop.kind == "number":
            self.indi.set_number(self.device, name, {n: float(v) for n, v in values.items()})
        elif prop.kind == "text":
            self.indi.set_text(self.device, name, {n: str(v) for n, v in values.items()})

    def _apply_values(self, values, timeout, what):
        """Aplica ``{propiedad: {elemento: valor}}`` en orden y comprueba el eco.

        Algunos drivers cambian otras propiedades como efecto de una (por
        ejemplo, resetean la resolución al cambiar el formato de captura), a
        veces un poco después de confirmar. Tras enviar se vigila durante
        ``_PRESET_SETTLE`` si alguno de los valores se deshace, y se hace una
        segunda pasada con lo que no quedó como se pidió.
        """
        for attempt in range(2):
            pending = [n for n, v in values.items() if not self._matches(n, v)]
            if not pending:
                return
            for name in pending:
                prop = self.indi.get_property(self.device, name)
                if prop is None or prop.perm == "ro":
                    continue
                try:
                    self._send(name, values[name])
                except Exception as exc:
                    logger.warning("%s: no se pudo enviar %s: %s", what, name, exc)
                    continue
                if self.indi.wait_property(self.device, name, timeout=timeout,
                                           check=lambda p, n=name: self._matches(n, values[n])) is None:
                    logger.warning("%s: el driver no aplicó %s=%s", what, name, values[name])
            logger.info("%s aplicado: %s", what, ", ".join(pending))
            if attempt == 0:
                self._settle(values)
        left = [n for n, v in values.items() if not self._matches(n, v)]
        if left:
            logger.warning("%s: el driver no mantiene %s", what, ", ".join(left))

    def _settle(self, values):
        """Espera hasta ``_PRESET_SETTLE`` s a que el driver deshaga algún valor."""
        end = time.time() + _PRESET_SETTLE
        version = self.indi.version
        while time.time() < end:
            if any(not self._matches(n, v) for n, v in values.items()):
                return
            version = self.indi.wait_change(version, end - time.time())

    @_exclusive
    def stop_stream(self):
        """Detiene el streaming de video.

        Envía ``STREAM_OFF`` al driver y resetea los flags internos.
        El watchdog se detendrá automáticamente al detectar que
        ``_stream_requested`` es False.

        Examples
        --------
        >>> cam.stop_stream()
        >>> cam.streaming
        False
        """
        self._stream_requested = False
        self.streaming = False
        st = self.indi.get_property(self.device, STREAMING)
        if st is not None and st.switch(STREAM_ON_ELEM):
            self.indi.set_switch(self.device, STREAMING, STREAM_OFF_ELEM)
            logger.info("Streaming detenido en %s", self.device)

    def wait_frame(self, timeout=10):
        """Espera el PRÓXIMO frame nuevo y lo retorna.

        A diferencia de leer ``latest_frame`` directamente, este método
        espera activamente hasta que llegue un frame nuevo (no devuelve
        el mismo frame dos veces). Esto es importante para el streaming
        MJPEG, donde un consumidor rápido haría un bucle sin pausa
        si simplemente leyera ``latest_frame``.

        Parameters
        ----------
        timeout : float, optional
            Tiempo máximo de espera en segundos. Por defecto 10.

        Returns
        -------
        bytes or None
            El frame JPEG como bytes, o None si no hay frames
            disponibles. Si el timeout expira, devuelve el último
            frame disponible (puede no ser nuevo).

        Examples
        --------
        >>> frame = cam.wait_frame(timeout=5.0)
        >>> if frame:
        ...     print(f"Frame recibido: {len(frame)} bytes")
        Frame recibido: 12345 bytes

        >>> # Usado internamente por el endpoint /stream/mjpeg:
        >>> while True:
        ...     frame = cam.wait_frame(timeout=3)
        ...     if frame is None:
        ...         continue
        ...     yield (b"--frame\\r\\n" + frame + b"\\r\\n")
        """
        with self._frame_cond:
            # Espera el SIGUIENTE frame (distinto del último visto): así el
            # long-polling de /stream/frame?next=1 nunca devuelve el mismo
            # frame dos veces y no gira en vacío.
            deadline = time.monotonic() + timeout
            last = self.last_frame_time
            while self.last_frame_time == last:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return self.latest_frame
                self._frame_cond.wait(remaining)
            return self.latest_frame

    # ------------------------------------------------------- ajustes

    def set_exposure(self, value):
        """Establece la exposición para capturas individuales.

        Solo guarda el valor: en INDI, escribir ``CCD_EXPOSURE`` inicia
        una exposición, así que se envía al driver en ``snapshot()``.

        Parameters
        ----------
        value : float
            Tiempo de exposición en segundos (ej: 0.1, 1.0, 30.0).

        Raises
        ------
        ValueError
            Si el valor no es un número positivo.

        Examples
        --------
        >>> cam.set_exposure(2.0)  # 2 segundos de exposición
        """
        value = float(value)
        if value < 0:
            raise ValueError("La exposición no puede ser negativa")
        logger.info("Cámara: exposición de captura → %ss", value)
        self.snapshot_exposure = value
        self._save(exposure=value)

    def set_stream_exposure(self, value):
        """Establece la exposición por frame del streaming.

        Parameters
        ----------
        value : float
            Tiempo de exposición por frame en segundos.

        Raises
        ------
        CameraError
            Si la cámara no expone ``STREAMING_EXPOSURE``.

        Notes
        -----
        El valor se recuerda y se vuelve a aplicar en cada
        ``start_stream()`` (reinicios del watchdog, tras una captura...).

        Si el vídeo está en marcha, se reinicia para que el cambio se note:
        el gestor de stream estándar de INDI lee ``STREAMING_EXPOSURE`` solo
        al arrancar el vídeo, así que sin reiniciar la imagen seguiría con la
        exposición anterior.

        Examples
        --------
        >>> cam.set_stream_exposure(0.05)  # 50ms por frame
        """
        changed = float(value) != self.stream_exposure
        self._apply_stream_exposure(value)
        if changed and self.streaming:
            self.restart_stream()

    def _apply_stream_exposure(self, value):
        """Envía la exposición de stream al driver y la recuerda (sin reiniciar)."""
        logger.info("Cámara: exposición streaming → %ss", value)
        self._set_number(STREAM_EXPOSURE_PROP, STREAM_EXPOSURE_ELEM, value)
        self.stream_exposure = float(value)
        self._save(stream_exposure=self.stream_exposure)

    def set_gain(self, value):
        """Establece la ganancia del sensor.

        La ganancia amplifica la señal del sensor. Valores altos dan
        más sensibilidad pero más ruido. El rango varía según la cámara.

        Parameters
        ----------
        value : float
            Valor de ganancia.

        Raises
        ------
        CameraError
            Si la cámara no expone ``CCD_GAIN``.

        Examples
        --------
        >>> cam.set_gain(100)  # ganancia media
        """
        logger.info("Cámara: gain → %s", value)
        self._set_number(CCD_GAIN, "CCD_GAIN_VALUE", value)
        self._save(gain=float(value))

    def set_offset(self, value):
        """Establece el offset del sensor.

        El offset ajusta el nivel base de la señal. Valores negativos
        reducen el ruido pero pueden recortar sombras.

        Parameters
        ----------
        value : float
            Valor de offset.

        Raises
        ------
        CameraError
            Si la cámara no expone ``CCD_OFFSET``.

        Examples
        --------
        >>> cam.set_offset(30)
        """
        logger.info("Cámara: offset → %s", value)
        self._set_number(CCD_OFFSET, "CCD_OFFSET_VALUE", value)
        self._save(offset=float(value))

    def set_temperature(self, value):
        """Establece la temperatura objetivo del sensor (si tiene refrigeración).

        Parameters
        ----------
        value : float
            Temperatura objetivo en grados Celsius (ej: -10.0).

        Raises
        ------
        CameraError
            Si la cámara no expone ``CCD_TEMPERATURE``.

        Notes
        -----
        Solo funciona con cámaras refrigeradas. Las cámaras sin
        refrigeración no tienen esta propiedad.

        Examples
        --------
        >>> cam.set_temperature(-10.0)  # enfriar a -10°C
        """
        logger.info("Cámara: temperatura → %s", value)
        self._set_number(CCD_TEMPERATURE, CCD_TEMPERATURE_ELEM, value)

    def _set_number(self, prop_name, elem_name, value):
        """Helper para establecer una propiedad numérica de la cámara.

        Parameters
        ----------
        prop_name : str
            Nombre de la propiedad INDI.
        elem_name : str
            Nombre del elemento preferido.
        value : float
            Valor a establecer.

        Raises
        ------
        CameraError
            Si la propiedad o el elemento no existen.
        """
        prop = self.indi.get_property(self.device, prop_name)
        if prop is None:
            raise CameraError("La cámara no expone %s" % prop_name)
        elem = _elem_name(prop, elem_name)
        if elem is None:
            raise CameraError("La cámara no expone %s" % prop_name)
        self.indi.set_number(self.device, prop_name, {elem: value})

    def set_binning(self, value):
        """Establece el binning (agrupación de píxeles).

        El binning agrupa píxeles adyacentes para aumentar la
        sensibilidad a costa de resolución. Un binning de 2x2 agrupa
        4 píxeles en 1, cuadruplicando la sensibilidad.

        Parameters
        ----------
        value : float
            Factor de binning (1, 2, 3, 4...). Se aplica a todos los
            ejes de la propiedad ``CCD_BINNING``.

        Raises
        ------
        CameraError
            Si la cámara no expone ``CCD_BINNING``.

        Examples
        --------
        >>> cam.set_binning(2)  # binning 2x2
        """
        prop = self.indi.get_property(self.device, CCD_BINNING)
        if prop is None or not prop.elements:
            raise CameraError("La cámara no expone CCD_BINNING")
        names = list(prop.elements)
        self.indi.set_number(self.device, CCD_BINNING, {n: value for n in names})
        self._save(binning=float(value))

    def set_frame_type(self, name):
        """Establece el tipo de frame (LIGHT, DARK, FLAT, BIAS).

        Parameters
        ----------
        name : str
            Tipo de frame. Se acepta con o sin prefijo "FRAME_":
            - ``"LIGHT"`` o ``"FRAME_LIGHT"``: imagen normal del cielo.
            - ``"DARK"`` o ``"FRAME_DARK"``: imagen con cubierta.
            - ``"FLAT"`` o ``"FRAME_FLAT"``: imagen de campo plano.
            - ``"BIAS"`` o ``"FRAME_BIAS"``: exposición cero.

        Raises
        ------
        CameraError
            Si la cámara no expone ``CCD_FRAME_TYPE`` o el tipo no es
            válido.

        Examples
        --------
        >>> cam.set_frame_type("LIGHT")
        >>> cam.set_frame_type("FRAME_DARK")
        """
        name = str(name).upper()
        prop = self.indi.get_property(self.device, CCD_FRAME_TYPE)
        if prop is None:
            raise CameraError("La cámara no expone CCD_FRAME_TYPE")
        match = [n for n in prop.elements
                 if n == name or n.endswith(name)]
        if not match:
            raise CameraError("Tipo de frame inválido: %s" % name)
        self.indi.set_switch(self.device, CCD_FRAME_TYPE, match[0])

    def set_resolution(self, width, height):
        """Establece la región de interés (ancho y alto en píxeles).

        Parameters
        ----------
        width : int
            Ancho en píxeles.
        height : int
            Alto en píxeles.

        Raises
        ------
        CameraError
            Si la cámara no expone ``CCD_FRAME`` o no tiene
            ``WIDTH``/``HEIGHT``.

        Examples
        --------
        >>> cam.set_resolution(1920, 1080)
        """
        prop = self.indi.get_property(self.device, CCD_FRAME)
        if prop is None:
            raise CameraError("La cámara no expone CCD_FRAME")
        values = {}
        if "WIDTH" in prop.elements:
            values["WIDTH"] = width
        if "HEIGHT" in prop.elements:
            values["HEIGHT"] = height
        if not values:
            raise CameraError("CCD_FRAME no tiene WIDTH/HEIGHT")
        self.indi.set_number(self.device, CCD_FRAME, values)

    def stream_frame(self):
        """Recorte actual del stream y tamaño del sensor, o None si no hay ROI.

        Returns
        -------
        dict or None
            ``x``, ``y``, ``width``, ``height`` y ``max_width``/``max_height``.
        """
        prop = self.indi.get_property(self.device, CCD_STREAM_FRAME)
        if prop is None or any(prop.value(n) is None for n in ("X", "Y", "WIDTH", "HEIGHT")):
            return None
        info = self.indi.get_property(self.device, CCD_INFO)
        max_w = info.value("CCD_MAX_X") if info is not None else None
        max_h = info.value("CCD_MAX_Y") if info is not None else None
        # Sin CCD_INFO, el máximo que anuncia el propio elemento.
        max_w = max_w or float(prop.get("WIDTH").attrs.get("max", 0)) or prop.value("WIDTH")
        max_h = max_h or float(prop.get("HEIGHT").attrs.get("max", 0)) or prop.value("HEIGHT")
        return {"x": prop.value("X"), "y": prop.value("Y"), "width": prop.value("WIDTH"),
                "height": prop.value("HEIGHT"), "max_width": max_w, "max_height": max_h}

    def set_stream_roi(self, fx=0.0, fy=0.0, fw=1.0, fh=1.0):
        """Recorta el stream a una parte de lo que se ve ahora (ROI).

        En planetaria el objeto ocupa una parte pequeña del sensor: enviar
        solo ese trozo reduce lo que viaja por INDI y, en muchas cámaras, sube
        los fps. Se usa ``CCD_STREAM_FRAME`` (estándar); cada driver decide si
        lo respeta.

        Parameters
        ----------
        fx, fy, fw, fh : float
            Rectángulo en fracciones (0-1) del frame que se ve ahora, así la
            interfaz no necesita conocer el sensor. Sin argumentos, vuelve al
            sensor completo.
        """
        cur = self.stream_frame()
        if cur is None:
            raise CameraError("La cámara no expone %s" % CCD_STREAM_FRAME)
        if (fx, fy, fw, fh) == (0.0, 0.0, 1.0, 1.0):
            values = {"X": 0, "Y": 0, "WIDTH": cur["max_width"], "HEIGHT": cur["max_height"]}
        else:
            fx, fy = max(0.0, min(1.0, fx)), max(0.0, min(1.0, fy))
            fw, fh = max(0.0, min(1.0 - fx, fw)), max(0.0, min(1.0 - fy, fh))
            # Ancho y alto pares: muchos formatos de vídeo (YUV, Bayer) los exigen.
            w = max(16, int(cur["width"] * fw) // 2 * 2)
            h = max(16, int(cur["height"] * fh) // 2 * 2)
            values = {"X": int(cur["x"] + cur["width"] * fx), "Y": int(cur["y"] + cur["height"] * fy),
                      "WIDTH": w, "HEIGHT": h}
        logger.info("Cámara: recorte del stream → %s", values)
        self.indi.set_number(self.device, CCD_STREAM_FRAME, values)
        return values

    # ------------------------------------------- propiedades fijadas

    def pinned(self):
        """Propiedades del driver que el usuario fija en la pestaña Cámara.

        Accesos directos a ajustes propios del driver que se usan a menudo
        (p. ej. el modo de exposición automática de una webcam). La app no
        conoce ninguno: el usuario los elige con 📌 en la pestaña INDI.
        """
        return list(self._saved().get("pinned") or [])

    def set_pinned(self, names):
        """Guarda la lista (ordenada) de propiedades fijadas.

        Raises
        ------
        CameraError
            Si no es una lista de nombres.
        """
        if not isinstance(names, list) or not all(isinstance(n, str) and n for n in names):
            raise CameraError("Se espera una lista de nombres de propiedad")
        self._save(pinned=list(dict.fromkeys(names)))  # sin repetidos, en el orden dado
        return self.pinned()

    # ---------------------------------------------- exposición en vivo

    def live_exposure(self):
        """Control del driver elegido para cambiar la exposición en vivo.

        ``STREAMING_EXPOSURE`` solo la leen los drivers al arrancar el vídeo
        (cambiarla obliga a reiniciarlo). Muchos drivers tienen además un
        control propio que se aplica al momento (en ZWO, ``CCD_CONTROLS`` →
        ``Exposure``). La app no conoce ninguno: el usuario elige cuál en la
        pestaña INDI, igual que los perfiles.

        Returns
        -------
        dict or None
            ``{"prop", "elem", "label", "available"}`` y, si el driver lo
            expone ahora, ``value``/``min``/``max``. None si no hay ninguno
            elegido.
        """
        sel = self._saved().get("live_exposure")
        if not sel:
            return None
        out = {"prop": sel["prop"], "elem": sel["elem"], "label": sel["elem"], "available": False}
        prop = self.indi.get_property(self.device, sel["prop"])
        elem = prop.elements.get(sel["elem"]) if prop is not None and prop.kind == "number" else None
        if elem is not None:
            out.update(available=True, label="%s · %s" % (prop.label or sel["prop"], elem.label or sel["elem"]),
                       value=elem.value,
                       min=float(elem.attrs.get("min", 0)), max=float(elem.attrs.get("max", 0)))
        return out

    def set_live_exposure_control(self, prop_name=None, elem_name=None):
        """Elige (o, sin argumentos, quita) el control de exposición en vivo.

        Raises
        ------
        CameraError
            Si no es un elemento numérico escribible del driver, o es una
            propiedad que gestiona la app (``CCD_EXPOSURE`` inicia una
            exposición al escribirla).
        """
        if not prop_name:
            saved = self._saved()
            saved.pop("live_exposure", None)
            persist.update(**{"camera:" + self.device: saved})
            return None
        if prop_name in APP_MANAGED or prop_name == STREAM_EXPOSURE_PROP:
            raise CameraError("%s la gestiona la app" % prop_name)
        prop = self.indi.get_property(self.device, prop_name)
        if prop is None or prop.kind != "number" or prop.perm == "ro":
            raise CameraError("%s no es una propiedad numérica escribible" % prop_name)
        if elem_name not in prop.elements:
            raise CameraError("%s no tiene el elemento %s" % (prop_name, elem_name))
        self._save(live_exposure={"prop": prop_name, "elem": elem_name})
        logger.info("Cámara: exposición en vivo con %s.%s", prop_name, elem_name)
        return self.live_exposure()

    def set_live_exposure(self, value):
        """Cambia la exposición con el control en vivo (sin reiniciar el vídeo)."""
        info = self.live_exposure()
        if info is None or not info["available"]:
            raise CameraError("No hay control de exposición en vivo disponible")
        value = float(value)
        if info["max"] > info["min"]:
            value = min(info["max"], max(info["min"], value))
        logger.info("Cámara: exposición en vivo %s.%s → %s", info["prop"], info["elem"], value)
        self.indi.set_number(self.device, info["prop"], {info["elem"]: value})
        self._save(live_exposure={"prop": info["prop"], "elem": info["elem"], "value": value})

    def _reapply_live_exposure(self):
        """Tras arrancar el vídeo, vuelve a poner la última exposición en vivo.

        Algunos drivers (ZWO) fijan la exposición del sensor desde
        ``STREAMING_EXPOSURE`` al arrancar: sin esto se perdería el ajuste.
        Solo envía (no espera respuesta).
        """
        sel = self._saved().get("live_exposure") or {}
        if "value" in sel and self.indi.get_property(self.device, sel["prop"]) is not None:
            self.indi.set_number(self.device, sel["prop"], {sel["elem"]: sel["value"]})

    def set_property_value(self, name, value):
        """Router genérico: nombre de ajuste → setter INDI correspondiente.

        Mapea nombres amigables de la interfaz a los métodos internos
        de la cámara. Soporta ajustes como "exposure", "gain", "offset",
        "temperature", "binning", "frame_type", "resolution".

        Parameters
        ----------
        name : str
            Nombre del ajuste (ej: "exposure", "gain", "resolution").
        value : any
            Valor del ajuste. El tipo depende del ajuste:
            - exposure, gain, offset, temperature, binning: float
            - frame_type: str
            - resolution: dict {"width": int, "height": int}

        Raises
        ------
        CameraError
            Si el ajuste es desconocido o el valor es inválido.

        Examples
        --------
        >>> cam.set_property_value("exposure", 2.0)
        >>> cam.set_property_value("gain", 100)
        >>> cam.set_property_value("resolution", {"width": 1920, "height": 1080})
        """
        def frame_size():
            prop = self.indi.get_property(self.device, CCD_FRAME)
            if prop is None:
                raise CameraError("La cámara no expone CCD_FRAME")
            return prop.value("WIDTH"), prop.value("HEIGHT")

        setters = {
            "exposure":          self.set_exposure,
            "stream_exposure":   self.set_stream_exposure,
            "live_exposure":     self.set_live_exposure,
            "gain":              self.set_gain,
            "offset":            self.set_offset,
            "temperature":       self.set_temperature,
            "binning":           self.set_binning,
            "frame_type":        self.set_frame_type,
            "resolution":        lambda v: self.set_resolution(int(v["width"]), int(v["height"])),
            "resolution_width":  lambda v: self.set_resolution(int(v), int(frame_size()[1])),
            "resolution_height": lambda v: self.set_resolution(int(frame_size()[0]), int(v)),
        }
        setter = setters.get(name)
        if setter is None:
            raise CameraError("Ajuste desconocido: %s" % name)
        setter(value)

    def settings(self):
        """Devuelve el estado de los ajustes principales para la interfaz.

        Cada ajuste numérico incluye ``value/min/max/step`` (rango INDI)
        para que la UI construya los controles dinámicamente sin
        hardcodear rangos.

        Returns
        -------
        dict
            Diccionario ``{"properties": {ajuste: info}}`` donde ``info`` es:

            - Para numéricos: ``{"value", "min", "max", "step", "label"}``.
            - Para switches: ``{"value": [activo], "options": {elem: label}}``.

            Los ajustes que la cámara no expone no aparecen.

        Examples
        --------
        >>> info = cam.settings()
        >>> info["properties"]["exposure"]["value"]
        0.1
        >>> info["properties"]["exposure"]["min"]
        0.001
        """
        out = {"properties": {}}

        def _num(prop_name, elem_name=None):
            """Serializa una propiedad numérica con value/min/max/step/label."""
            prop = self.indi.get_property(self.device, prop_name)
            if prop is None:
                return None
            ename = _elem_name(prop, elem_name)
            if ename is None:
                return None
            elem = prop.elements.get(ename)
            if elem is None:
                return None
            a = elem.attrs
            return {
                "value": elem.value,
                "min": float(a.get("min", 0)),
                "max": float(a.get("max", 0)),
                "step": float(a.get("step", 0)),
                "label": elem.label or ename,
            }

        def _switch(prop_name):
            """Serializa un switch con sus opciones y cuál está activa."""
            prop = self.indi.get_property(self.device, prop_name)
            if prop is None:
                return None
            return {
                "value": [n for n, e in prop.elements.items() if e.value == "On"],
                "options": {n: (e.label or n) for n, e in prop.elements.items()},
            }

        props = {key: _num(prop_name, elem_name)
                 for key, (prop_name, elem_name) in NUMERIC_SETTINGS.items()}
        exposure = _num(CCD_EXPOSURE, CCD_EXPOSURE_ELEM)
        if exposure is not None:
            exposure["value"] = self.snapshot_exposure
        props["exposure"] = exposure
        props["stream_exposure"] = _num(STREAM_EXPOSURE_PROP, STREAM_EXPOSURE_ELEM)
        props["resolution_width"] = _num(CCD_FRAME, "WIDTH")
        props["resolution_height"] = _num(CCD_FRAME, "HEIGHT")
        props["binning"] = _num(CCD_BINNING)
        props["frame_type"] = _switch(CCD_FRAME_TYPE)
        out["properties"] = {k: v for k, v in props.items() if v is not None}
        out["live_exposure"] = self.live_exposure()
        return out

    # ------------------------------------------------------- snapshot

    def _capture_active(self):
        return self.capture.get("state") == "exposing"

    def start_snapshot(self, exposure=None):
        """Lanza una captura en segundo plano y devuelve su estado inicial.

        Parameters
        ----------
        exposure : float, optional
            Tiempo de exposición en segundos. Por defecto
            ``self.snapshot_exposure``.

        Returns
        -------
        dict
            ``capture_status()`` recién iniciada.

        Raises
        ------
        CameraError
            Si ya hay una captura en curso o la cámara no puede exponer.
        """
        exp = float(exposure) if exposure is not None else self.snapshot_exposure
        if exp < 0:
            raise CameraError("La exposición no puede ser negativa")
        if self.indi.get_property(self.device, CCD_EXPOSURE) is None:
            raise CameraError("La cámara no expone CCD_EXPOSURE")
        with self._frame_cond:
            if self._capture_active():
                raise CameraError("Ya hay una captura en curso")
            self._capture_cancel = False
            self.capture = {"state": "exposing", "exposure": exp, "started": time.time()}
        threading.Thread(target=self._snapshot_job, args=(exp,),
                         name="camera-snapshot", daemon=True).start()
        return self.capture_status()

    def _snapshot_job(self, exp):
        try:
            path = self.snapshot(exp)
            result = {"state": "done", "file": os.path.basename(path)}
        except Exception as exc:
            logger.warning("Captura fallida: %s", exc)
            result = {"state": "error", "error": str(exc)}
        with self._frame_cond:
            self.capture = {**self.capture, **result, "finished": time.time()}

    def abort_snapshot(self):
        """Cancela la captura en curso (``CCD_ABORT_EXPOSURE``)."""
        if not self._capture_active():
            return
        logger.info("Cámara: abortar captura")
        with self._frame_cond:
            self._capture_cancel = True
            self._frame_cond.notify_all()
        if self.indi.get_property(self.device, CCD_ABORT) is not None:
            self.indi.set_switch(self.device, CCD_ABORT, "ABORT")

    def capture_status(self):
        """Estado de la captura para la interfaz.

        Returns
        -------
        dict
            ``state`` ("idle", "exposing", "done", "error"), ``exposure``,
            ``remaining`` (segundos, cuenta atrás del driver si la da),
            ``file`` o ``error`` al terminar.
        """
        c = dict(self.capture)
        if c.get("state") == "exposing":
            prop = self.indi.get_property(self.device, CCD_EXPOSURE)
            if prop is not None and prop.state == STATE_BUSY:
                remaining = prop.value(_elem_name(prop, CCD_EXPOSURE_ELEM)) or 0.0
            else:
                remaining = c["exposure"] - (time.time() - c["started"])
            c["remaining"] = round(max(0.0, remaining), 1)
        return c

    @_exclusive
    def snapshot(self, exposure=None, filename=None):
        """Captura una imagen individual (snapshot), normalmente en FITS.

        Detiene el streaming si está activo, expone con el tiempo dado,
        espera el BLOB de la captura (uno nuevo, no uno anterior) y lo
        guarda en disco. Después, reinicia el streaming si estaba activo.

        Parameters
        ----------
        exposure : float, optional
            Tiempo de exposición en segundos. Si es None, usa
            ``self.snapshot_exposure`` (ajustable con ``set_exposure``).
        filename : str, optional
            Nombre del archivo de salida. Si es None, genera uno con
            timestamp: ``snapshot_YYYYMMDD_HHMMSS.fits`` (la extensión
            es la del formato que envía el driver).

        Returns
        -------
        str
            Ruta completa del archivo guardado.

        Raises
        ------
        CameraError
            Si la cámara no expone ``CCD_EXPOSURE`` o no se recibió la
            imagen tras la exposición.

        Notes
        -----
        El FITS (Flexible Image Transport System) es el formato estándar
        en astronomía. Contiene metadatos del telescopio y la cámara.

        Examples
        --------
        >>> path = cam.snapshot(exposure=2.0)
        >>> print(path)
        recordings/snapshot_20250115_103045.fits

        >>> # Con nombre personalizado:
        >>> path = cam.snapshot(filename="m42_lights.fits")
        """
        exp = float(exposure) if exposure is not None else self.snapshot_exposure
        prop = self.indi.get_property(self.device, CCD_EXPOSURE)
        if prop is None:
            raise CameraError("La cámara no expone CCD_EXPOSURE")
        was_streaming = self.streaming
        if was_streaming:
            self.stop_stream()
        # Algunos drivers cambian propiedades suyas al exponer y no las
        # devuelven (una webcam V4L2 se queda en exposición manual, a ~2 fps
        # de video). Se apunta el estado antes de tocar nada y al terminar se
        # restaura lo que haya cambiado, sin saber qué propiedades son.
        before = self._writable_state()
        try:
            self.apply_preset("snapshot", 10)
            # Secuencia ANTES de pedir la exposición: así una captura que
            # llegue muy rápido no se pierde ni se confunde con una anterior.
            with self._frame_cond:
                seq = self._capture_seq
            self.indi.set_number(self.device, CCD_EXPOSURE,
                                 {_elem_name(prop, CCD_EXPOSURE_ELEM): exp})
            blob, fmt = self._wait_capture(seq, timeout=exp + 30)
            if not filename:
                ext = fmt if fmt.startswith(".") else ".fits"
                filename = "snapshot_%s%s" % (time.strftime("%Y%m%d_%H%M%S"), ext)
            path = os.path.join(config.RECORDINGS_DIR, filename)
            # El BLOB ya viene como FITS del driver: se guarda tal cual.
            with open(path, "wb") as fh:
                fh.write(blob)
            logger.info("Snapshot guardado: %s (%d bytes)", path, len(blob))
            return path
        finally:
            # También si la captura falla. start_stream() aplica después el
            # perfil de video.
            self._restore_changed(before)
            if was_streaming:
                self.start_stream()

    def _writable_state(self):
        """Valores de las propiedades escribibles del dispositivo.

        Se omiten las de ``_RESTORE_SKIP`` y los switches sin ninguna opción
        activa (el driver no informa de su estado: no hay nada que restaurar).

        Returns
        -------
        dict
            ``{propiedad: {elemento: valor}}``.
        """
        out = {}
        for name, prop in self.indi.properties(self.device).items():
            if prop.perm != "rw" or name in _RESTORE_SKIP \
                    or prop.kind not in ("switch", "number", "text"):
                continue
            values = {n: e.value for n, e in prop.elements.items()}
            if prop.kind == "switch" and "On" not in values.values():
                continue
            out[name] = values
        return out

    def _restore_changed(self, before):
        """Vuelve a poner las propiedades que cambiaron desde ``before``.

        Las que el driver tiene ocupadas (``Busy``) se dejan: están en
        medio de una operación suya.
        """
        restorable = {}
        for name, values in before.items():
            prop = self.indi.get_property(self.device, name)
            if prop is not None and prop.state != STATE_BUSY:
                restorable[name] = values
        changed = [n for n, v in restorable.items() if not self._matches(n, v)]
        if changed:
            logger.info("Restaurando lo que cambió la captura: %s", ", ".join(changed))
            # Se pasa todo el estado, no solo lo cambiado: _apply_values solo
            # envía lo distinto, pero vigila todo por si restaurar una
            # propiedad hace que el driver cambie otra.
            self._apply_values(restorable, 10, "restauración")

    def _wait_capture(self, seq, timeout=15):
        """Espera un BLOB de captura posterior a ``seq``.

        Parameters
        ----------
        seq : int
            Valor de ``_capture_seq`` antes de iniciar la exposición.
        timeout : float, optional
            Tiempo máximo de espera en segundos. Por defecto 15.

        Returns
        -------
        tuple[bytes, str]
            Los datos de la imagen y su formato (ej: ``".fits"``).

        Raises
        ------
        CameraError
            Si no se recibió la imagen en el tiempo dado.
        """
        with self._frame_cond:
            done = self._frame_cond.wait_for(
                lambda: self._capture_seq != seq or self._capture_cancel, timeout)
            if self._capture_cancel:
                raise CameraError("Captura cancelada")
            if not done:
                raise CameraError("No se recibió la imagen tras la exposición")
            return self._capture, self._capture_format
