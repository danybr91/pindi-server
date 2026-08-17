"""Control de la cámara a través de INDI (sin V4L2, ffmpeg ni MediaMTX).

El video en vivo llega como BLOB de la propiedad CCD1 (formato ".stream_jpg")
por la conexión INDI. Para activarlo:

  1. Conectar el dispositivo:   CONNECTION -> CONNECT
  2. Encoder MJPEG:             CCD_STREAM_ENCODER -> MJPEG
  3. Exposición por frame:      STREAMING_EXPOSURE / límite de fps en LIMITS
  4. Arrancar el streaming:     CCD_VIDEO_STREAM -> STREAM_ON

Las capturas individuales (snapshot) usan CCD_EXPOSURE y entregan el BLOB en
formato "fits".
"""

import os
import threading
import time

import config
from log import get_logger

logger = get_logger("camera")

CONNECTION = "CONNECTION"
CONNECT_ELEM = "CONNECT"
DISCONNECT_ELEM = "DISCONNECT"

CCD_EXPOSURE = "CCD_EXPOSURE"
CCD_EXPOSURE_ELEM = "CCD_EXPOSURE_VALUE"

STREAMING = "CCD_VIDEO_STREAM"
STREAM_ON_ELEM = "STREAM_ON"
STREAM_OFF_ELEM = "STREAM_OFF"
STREAM_ENCODER = "CCD_STREAM_ENCODER"
STREAM_EXPOSURE_PROP = "STREAMING_EXPOSURE"
STREAM_EXPOSURE_ELEM = "STREAMING_EXPOSURE_VALUE"
FPS_LIMIT_PROP = "LIMITS"
FPS_LIMIT_ELEM = "LIMITS_PREVIEW_FPS"

CCD_GAIN = "CCD_GAIN"
CCD_OFFSET = "CCD_OFFSET"
CCD_BINNING = "CCD_BINNING"
CCD_FRAME = "CCD_FRAME"
CCD_FRAME_TYPE = "CCD_FRAME_TYPE"
CCD_TEMPERATURE = "CCD_TEMPERATURE"
CCD_TEMPERATURE_ELEM = "CCD_TEMPERATURE_VALUE"
CCD1 = "CCD1"

# Si el stream no entrega frames en este tiempo (segundos) se reinicia solo.
STREAM_STALL_TIMEOUT = 5.0
_WATCHDOG_INTERVAL = 2.0

# Ajustes de la interfaz -> (propiedad INDI, elemento preferido). El nombre de
# elemento depende del driver (p. ej. el simulador usa "GAIN"/"OFFSET" en vez
# de "CCD_GAIN_VALUE"/"CCD_OFFSET_VALUE"); si el elemento preferido no existe se
# usa el primero de la propiedad.
NUMERIC_SETTINGS = {
    "exposure": (CCD_EXPOSURE, CCD_EXPOSURE_ELEM),
    "gain": (CCD_GAIN, "CCD_GAIN_VALUE"),
    "offset": (CCD_OFFSET, "CCD_OFFSET_VALUE"),
    "temperature": (CCD_TEMPERATURE, CCD_TEMPERATURE_ELEM),
}

FRAME_TYPE_NAMES = ("FRAME_LIGHT", "FRAME_BIAS", "FRAME_DARK", "FRAME_FLAT")


def _elem_name(prop, preferred):
    """Elemento a usar: el preferido si existe, si no el primero."""
    if preferred in prop.elements:
        return preferred
    if prop.elements:
        return next(iter(prop.elements))
    return None


class CameraError(Exception):
    pass


class CameraController:
    def __init__(self, indi, device=None):
        self.indi = indi
        self.device = device or config.CAMERA_DEVICE
        self.latest_frame = None
        self.last_frame_time = 0.0
        self.last_frame_format = ""
        self._frame_cond = threading.Condition()
        self.frame_listeners = []  # callables(bytes)
        self.streaming = False
        self._stream_requested = False
        self.connected = False
        self.last_error = ""
        self._watchdog_stop = threading.Event()
        self._watchdog_thread = None
        self._stream_since = 0.0
        indi.add_property_listener(self._on_property)

    # --------------------------------------------------------- estado

    def _on_property(self, device, prop):
        if device != self.device:
            return
        if prop.name == CONNECTION:
            self.connected = prop.switch(CONNECT_ELEM)
        elif prop.name == STREAMING:
            was = self.streaming
            self.streaming = prop.switch(STREAM_ON_ELEM)
            if self.streaming and not was:
                self._stream_since = time.time()
        elif prop.name == CCD1 and prop.kind == "blob":
            blob = prop.value(CCD1)
            if blob:
                self.latest_frame = blob
                self.last_frame_time = time.time()
                self.last_frame_format = (prop.get(CCD1).attrs or {}).get("format", "")
                with self._frame_cond:
                    self._frame_cond.notify_all()
                for listener in self.frame_listeners:
                    try:
                        listener(blob)
                    except Exception:
                        logger.exception("Error en listener de frames")

    def status(self):
        prop = self.indi.get_property(self.device, CCD_EXPOSURE)
        exposure = prop.value(CCD_EXPOSURE_ELEM) if prop else None
        stream_exp = self._streaming_exposure()
        return {
            "device": self.device,
            "connected": self.connected,
            "streaming": self.streaming,
            "exposure": exposure,
            "stream_exposure": stream_exp,
            "fps_limit": self._fps_limit(),
            "frame_age": round(time.time() - self.last_frame_time, 2)
            if self.last_frame_time else None,
            "frame_size": len(self.latest_frame) if self.latest_frame else 0,
            "last_error": self.last_error,
        }

    # -------------------------------------------------------- conexión

    def connect(self, timeout=None):
        logger.info("Conectando cámara: %s", self.device)
        prop = self.indi.wait_property(self.device, CONNECTION, timeout=timeout)
        if prop is None:
            raise CameraError("La cámara '%s' no está disponible en INDI" % self.device)
        if prop.switch(CONNECT_ELEM):
            self.connected = True
            self._start_watchdog()
            logger.info("Cámara ya conectada: %s", self.device)
            return
        self.indi.set_switch(self.device, CONNECTION, CONNECT_ELEM)
        prop = self.indi.wait_property(self.device, CONNECTION, state="Ok", timeout=timeout)
        if prop is None:
            self.last_error = "No se pudo conectar la cámara"
            raise CameraError(self.last_error)
        self.connected = True
        self._raise_fps_limit()
        self._re_enable_blobs()
        self._start_watchdog()
        logger.info("Cámara conectada: %s", self.device)

    def disconnect(self):
        if self.streaming:
            self.stop_stream()
        prop = self.indi.get_property(self.device, CONNECTION)
        if prop is None:
            return
        if prop.switch(DISCONNECT_ELEM):
            self.indi.set_switch(self.device, CONNECTION, DISCONNECT_ELEM)
        self.connected = False
        logger.info("Cámara desconectada: %s", self.device)

    # ------------------------------------------------------- streaming

    def _ensure_connected(self):
        if not self.connected:
            self.connect()

    def _re_enable_blobs(self):
        """Registra BLOBs con el par exacto (device, name).

        Algunos drivers ignoran enableBLOB con comodines (*, *) para el envío de
        frames, así que hay que registrarse por propiedad. Se hace aquí (después
        de conectar) y no al recibir defBLOBVector, porque registrar el par
        exacto antes de conectar la cámara puede impedir que el driver defina
        las propiedades de streaming.
        """
        with self.indi._lock:
            props = list(self.indi.devices.get(self.device, {}).items())
        names = {name for name, prop in props if prop.kind == "blob"}
        # nombres habituales de propiedades BLOB de CCD, por si el defBLOBVector
        # aún no ha llegado al conectarse
        names.update({"CCD1", "CCD2", "GUIDE_CCD1"})
        for name in sorted(names):
            try:
                self.indi.enable_blob(self.device, name, "Also")
            except Exception:
                logger.exception("No se pudo registrar BLOB '%s'", name)

    def _start_watchdog(self):
        if self._watchdog_thread and self._watchdog_thread.is_alive():
            return
        self._watchdog_stop.clear()
        self._watchdog_thread = threading.Thread(
            target=self._watchdog_loop, name="camera-watchdog", daemon=True)
        self._watchdog_thread.start()

    def _watchdog_loop(self):
        while not self._watchdog_stop.wait(_WATCHDOG_INTERVAL):
            if not self._stream_requested or not self.connected:
                continue
            now = time.time()
            if self.last_frame_time:
                stale = now - self.last_frame_time > STREAM_STALL_TIMEOUT
            else:
                # aún no llegó ningún frame: dar margen al arranque
                stale = now - self._stream_since > 8.0
            if stale:
                logger.warning(
                    "Stream sin frames; reiniciando (streaming=%s, último frame %.1fs)",
                    self.streaming, now - self.last_frame_time if self.last_frame_time else None)
                try:
                    self.restart_stream()
                except Exception:
                    logger.exception("No se pudo reiniciar el stream")

    def ensure_stream(self):
        """Garantiza que el stream está activo y entregando frames."""
        if not self.streaming:
            if not self.connected:
                self.connect()
            self.start_stream()
            return
        if not self.last_frame_time \
                or time.time() - self.last_frame_time > STREAM_STALL_TIMEOUT:
            self.restart_stream()

    def restart_stream(self):
        self.stop_stream()
        time.sleep(1.0)
        self._re_enable_blobs()
        self.start_stream()

    def _raise_fps_limit(self):
        prop = self.indi.get_property(self.device, FPS_LIMIT_PROP)
        if prop is not None and FPS_LIMIT_ELEM in prop.elements:
            self.indi.set_number(self.device, FPS_LIMIT_PROP, {FPS_LIMIT_ELEM: config.STREAM_FPS_LIMIT})

    def _streaming_exposure(self):
        prop = self.indi.get_property(self.device, STREAM_EXPOSURE_PROP)
        return prop.value(STREAM_EXPOSURE_ELEM) if prop else None

    def _fps_limit(self):
        prop = self.indi.get_property(self.device, FPS_LIMIT_PROP)
        return prop.value(FPS_LIMIT_ELEM) if prop else None

    def start_stream(self, timeout=10):
        self._ensure_connected()
        # intención: el usuario (o el watchdog) quiere el stream activo; se
        # afirma antes de las esperas para que un fallo intermedio no apague
        # la recuperación automática
        self._stream_requested = True
        self._raise_fps_limit()
        self._re_enable_blobs()
        st = self.indi.wait_property(self.device, STREAMING, timeout=timeout)
        if st is None:
            # el driver no definió las propiedades de streaming: un ciclo de
            # conexión suele arreglarlo (los simuladores redefinen al conectar)
            logger.warning("Sin %s tras conectar; reciclando conexión", STREAMING)
            self.disconnect()
            time.sleep(1.0)
            self.connect(timeout=timeout)
            self._re_enable_blobs()
            st = self.indi.wait_property(self.device, STREAMING, timeout=timeout)
        if st is None:
            raise CameraError("El dispositivo no soporta streaming (sin %s)" % STREAMING)
        # forzar el codificador MJPEG ANTES de arrancar el stream; si se arranca
        # con el default (RAW), los frames llegan como .stream (FITS), no JPEG
        enc = self.indi.wait_property(self.device, STREAM_ENCODER, timeout=timeout)
        if enc is None:
            raise CameraError("El dispositivo no soporta codificadores (sin %s)" % STREAM_ENCODER)
        if "MJPEG" in enc.elements and not enc.switch("MJPEG"):
            self.indi.set_switch(self.device, STREAM_ENCODER, "MJPEG")
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                enc = self.indi.get_property(self.device, STREAM_ENCODER)
                if enc is not None and enc.switch("MJPEG"):
                    break
                time.sleep(0.1)
            if enc is None or not enc.switch("MJPEG"):
                logger.warning("El driver no aplicó MJPEG en %s", STREAM_ENCODER)
        # exposición por frame del streaming
        exp = self._streaming_exposure()
        if exp is None or exp <= 0:
            self.indi.set_number(self.device, STREAM_EXPOSURE_PROP,
                                 {STREAM_EXPOSURE_ELEM: config.STREAM_EXPOSURE})
        if not st.switch(STREAM_ON_ELEM):
            self.indi.set_switch(self.device, STREAMING, STREAM_ON_ELEM)
            # mientras transmite, el driver mantiene STREAMING en Busy (nunca
            # llega a Ok); esperar solo el eco con STREAM_ON activo, no el estado
            deadline = time.monotonic() + min(timeout, 5.0)
            while time.monotonic() < deadline:
                st = self.indi.get_property(self.device, STREAMING)
                if st is not None and st.switch(STREAM_ON_ELEM):
                    break
                time.sleep(0.05)
        self.streaming = st is not None and st.switch(STREAM_ON_ELEM)
        if not self.streaming:
            self.last_error = "El streaming no arrancó"
            raise CameraError(self.last_error)
        logger.info("Streaming iniciado en %s", self.device)

    def stop_stream(self):
        st = self.indi.get_property(self.device, STREAMING)
        if st is not None and st.switch(STREAM_ON_ELEM):
            self.indi.set_switch(self.device, STREAMING, STREAM_OFF_ELEM)
        self.streaming = False
        self._stream_requested = False
        logger.info("Streaming detenido en %s", self.device)

    def wait_frame(self, timeout=10):
        """Espera el PRÓXIMO frame nuevo y lo retorna (None si expira).

        Si simplemente se devolviera el último frame inmediatamente, un
        consumidor (p. ej. el generador /stream/mjpeg) haría un bucle sin
        pausa a la máxima velocidad.
        """
        with self._frame_cond:
            self._frame_cond.wait(timeout)
            return self.latest_frame

    # ------------------------------------------------------- ajustes

    def set_exposure(self, value):
        logger.info("Cámara: exposición → %ss", value)
        prop = self.indi.get_property(self.device, CCD_EXPOSURE)
        if prop is None:
            raise CameraError("La cámara no expone CCD_EXPOSURE")
        elem = _elem_name(prop, CCD_EXPOSURE_ELEM)
        self.indi.set_number(self.device, CCD_EXPOSURE, {elem: value})

    def set_stream_exposure(self, value):
        logger.info("Cámara: exposición streaming → %ss", value)
        prop = self.indi.get_property(self.device, STREAM_EXPOSURE_PROP)
        if prop is None:
            raise CameraError("La cámara no expone STREAMING_EXPOSURE")
        elem = _elem_name(prop, STREAM_EXPOSURE_ELEM)
        self.indi.set_number(self.device, STREAM_EXPOSURE_PROP, {elem: value})

    def set_gain(self, value):
        logger.info("Cámara: gain → %s", value)
        self._set_number(CCD_GAIN, "CCD_GAIN_VALUE", value)

    def set_offset(self, value):
        logger.info("Cámara: offset → %s", value)
        self._set_number(CCD_OFFSET, "CCD_OFFSET_VALUE", value)

    def set_temperature(self, value):
        logger.info("Cámara: temperatura → %s", value)
        self._set_number(CCD_TEMPERATURE, CCD_TEMPERATURE_ELEM, value)

    def _set_number(self, prop_name, elem_name, value):
        prop = self.indi.get_property(self.device, prop_name)
        if prop is None:
            raise CameraError("La cámara no expone %s" % prop_name)
        elem = _elem_name(prop, elem_name)
        if elem is None:
            raise CameraError("La cámara no expone %s" % prop_name)
        self.indi.set_number(self.device, prop_name, {elem: value})

    def set_binning(self, value):
        prop = self.indi.get_property(self.device, CCD_BINNING)
        if prop is None or not prop.elements:
            raise CameraError("La cámara no expone CCD_BINNING")
        names = list(prop.elements)
        self.indi.set_number(self.device, CCD_BINNING, {n: value for n in names})

    def set_frame_type(self, name):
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

    def set_property(self, prop_name, values):
        """Passthrough genérico: cambia cualquier propiedad del dispositivo."""
        prop = self.indi.get_property(self.device, prop_name)
        if prop is None:
            raise CameraError("Propiedad desconocida: %s" % prop_name)
        if not isinstance(values, dict):
            raise CameraError("values debe ser un dict")
        if prop.kind == "number":
            self.indi.set_number(self.device, prop_name,
                                 {k: float(v) for k, v in values.items()})
        elif prop.kind == "switch":
            self.indi.set_switch(self.device, prop_name, values)
        elif prop.kind == "text":
            self.indi.set_text(self.device, prop_name, values)
        else:
            raise CameraError("Tipo de propiedad no soportado: %s" % prop.kind)

    def settings(self):
        """Estado de los ajustes principales para la interfaz."""
        out = {"resolution": None, "binning": None, "frame_type": None}
        frame = self.indi.get_property(self.device, CCD_FRAME)
        if frame is not None and "WIDTH" in frame.elements:
            out["resolution"] = {
                "width": frame.value("WIDTH"),
                "height": frame.value("HEIGHT"),
            }
        binning = self.indi.get_property(self.device, CCD_BINNING)
        if binning is not None and binning.elements:
            vals = [e.value for e in binning.elements.values()]
            out["binning"] = max(vals) if vals else None
        ftype = self.indi.get_property(self.device, CCD_FRAME_TYPE)
        if ftype is not None:
            out["frame_type"] = [n for n, e in ftype.elements.items() if e.value == "On"]
        for key, (prop_name, elem_name) in NUMERIC_SETTINGS.items():
            prop = self.indi.get_property(self.device, prop_name)
            if prop is not None:
                elem = _elem_name(prop, elem_name)
                if elem is not None:
                    out[key] = prop.value(elem)
        out["stream_exposure"] = self._streaming_exposure()
        return out

    # ------------------------------------------------------- snapshot

    def snapshot(self, exposure=None, filename=None):
        """Captura individual: detiene el stream, expone y guarda el FITS."""
        was_streaming = self.streaming
        if was_streaming:
            self.stop_stream()
        try:
            exp = exposure if exposure is not None else config.SNAPSHOT_EXPOSURE
            self.set_exposure(exp)
            blob = self._wait_snapshot_blob(timeout=exp + 15)
            if not filename:
                ts = time.strftime("%Y%m%d_%H%M%S")
                filename = "snapshot_%s.fits" % ts
            path = os.path.join(config.RECORDINGS_DIR, filename)
            with open(path, "wb") as fh:
                fh.write(blob)
            logger.info("Snapshot guardado: %s (%d bytes)", path, len(blob))
            return path
        finally:
            if was_streaming:
                self.start_stream()

    def _wait_snapshot_blob(self, timeout=15):
        """Espera el BLOB FITS de una exposición individual."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            prop = self.indi.get_property(self.device, CCD1)
            if prop is not None and prop.kind == "blob":
                elem = prop.get(CCD1)
                fmt = (elem.attrs or {}).get("format", "")
                if elem.value and ".fits" in fmt:
                    return elem.value
            time.sleep(0.05)
        raise CameraError("No se recibió la imagen tras la exposición")
