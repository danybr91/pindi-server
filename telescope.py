"""Control del telescopio Celestron NexStar 6SE por serial directo.

Protocolo NexStar oficial (Celestron "NexStar Communication Protocol"):
9600 baud, 8 bits, sin paridad, 1 bit de parada. Todos los comandos terminan en
'#' y las posiciones son fracciones de revolución en hexadecimal. Las posiciones
se consultan con "E#" (RA/DEC) y el movimiento se hace con los comandos de slew
a tasa fija (velocidades 1-9 como en el mando; 0 para parar), tras desactivar el
tracking y restaurándolo al detener, tal y como recomienda el propio manual.

En DEV_MODE se usa un simulador (mock).
"""

import threading
import time

import serial

import config
from log import get_logger

logger = get_logger("telescope")


class TelescopeError(Exception):
    pass


# ---------------------------------------------------------------- formateo

def _fmt_ra(hours):
    hours = float(hours) % 24
    h = int(hours)
    m = int((hours - h) * 60)
    s = int(round(((hours - h) * 60 - m) * 60))
    if s == 60:
        s = 0
        m += 1
    if m == 60:
        m = 0
        h = (h + 1) % 24
    return f"{h:02d}:{m:02d}:{s:02d}"


def _fmt_dec(deg):
    deg = float(deg)
    sign = "+" if deg >= 0 else "-"
    a = abs(deg)
    d = int(a)
    m = int((a - d) * 60)
    s = int(round(((a - d) * 60 - m) * 60))
    if s == 60:
        s = 0
        m += 1
    if m == 60:
        m = 0
        d += 1
    return f"{sign}{d:02d}*{m:02d}:{s:02d}"


# ---------------------------------------------------------------- mock

class MockTelescope:
    """Simula el montaje para desarrollo sin hardware."""

    def __init__(self):
        self.rate = config.TELESCOPE_DEFAULT_RATE
        self.ra = 10.5
        self.dec = 20.0
        self.moving = None

    def set_rate(self, rate):
        self.rate = rate

    def move(self, direction):
        self.moving = direction

    def stop(self):
        self.moving = None

    def get_position(self):
        if self.moving == "n":
            self.dec += 0.001 * self.rate
        elif self.moving == "s":
            self.dec -= 0.001 * self.rate
        elif self.moving == "e":
            self.ra += 0.001 * self.rate
        elif self.moving == "w":
            self.ra -= 0.001 * self.rate
        return _fmt_ra(self.ra), _fmt_dec(self.dec)

    def get_slew_status(self):
        return 1 if self.moving else 0


# ------------------------------------------------- protocolo NexStar (serial)

# Comandos "Get Position" ("E" RA/DEC, "Z" AZM-ALT).
_CMD_GET_RA_DEC = b"E"
# Tracking: "T" + chr(mode) + "#"; modos 0=off, 1=Alt/Az, 2=EQ N, 3=EQ S.
_CMD_SET_TRACKING = b"T"
_CMD_GET_TRACKING = b"t"
_TRACKING_OFF = 0

# Slew a tasa fija: "P" + chr(2) + chr(axis) + chr(36/37) + chr(rate 1-9)
# + chr(0)*3 + "#". chr(36)='$' = sentido positivo, chr(37)='%' = negativo.
# La tasa 0 detiene el eje. chr(16)=Azm/RA, chr(17)=Alt/DEC.
_AXIS_AZM = 0x10
_AXIS_ALT = 0x11
_DIR_POS = 0x24
_DIR_NEG = 0x25

_TERM = ord("#")


class NexStarController:
    def __init__(self, port=config.SERIAL_PORT, baud=config.SERIAL_BAUD,
                 timeout=config.SERIAL_TIMEOUT, mock=None, serial_obj=None):
        self.port = port
        self.baud = baud
        self.timeout = timeout
        self.rate = config.TELESCOPE_DEFAULT_RATE
        self._mock = MockTelescope() if mock else None
        self._ser = serial_obj
        self._ready = serial_obj is not None
        self._last_error = None
        self._lock = threading.RLock()
        self._moving = False
        # Modo de tracking activo antes de mover, para restaurarlo al parar.
        self._tracking_mode = None
        if self._mock is None and self._ser is None:
            threading.Thread(target=self._background_open, daemon=True).start()

    # ------------------------------------------------------------- conexión

    def _background_open(self):
        try:
            with self._lock:
                self._open()
        except TelescopeError as exc:
            logger.warning("Telescopio no disponible: %s", exc)
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"Error al abrir el serial: {exc}"
            logger.error("Fallo al abrir el serial: %s", exc, exc_info=True)

    def _open(self):
        if self._ser is not None:
            return
        try:
            self._ser = serial.Serial(
                port=self.port,
                baudrate=self.baud,
                timeout=self.timeout,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
            )
            self._ready = True
            self._last_error = None
            logger.info("Telescopio conectado en %s @ %s baud", self.port, self.baud)
        except (serial.SerialException, OSError) as exc:
            self._ready = False
            self._last_error = f"No se pudo abrir {self.port}: {exc}"
            raise TelescopeError(self._last_error) from exc

    # ------------------------------------------------------- comandos/lectura

    def _read_response(self, timeout=None):
        """Lee hasta '#' y devuelve el cuerpo sin el terminador (None si agota).

        El manual advierte de esperar hasta 3,5 s (caso peor) en comandos que
        implican a otro dispositivo, como las consultas de posición.
        """
        deadline = time.time() + (timeout or config.SERIAL_RESPONSE_TIMEOUT)
        buf = bytearray()
        while time.time() < deadline:
            chunk = self._ser.read(1)
            if chunk:
                if chunk[0] == _TERM:
                    return bytes(buf)
                buf += chunk
            else:
                time.sleep(0.005)
        return None

    def _command(self, payload, timeout=None):
        """Envía un comando y espera su respuesta terminada en '#'."""
        with self._lock:
            if self._ser is None:
                self._open()
            try:
                self._ser.reset_input_buffer()
                self._ser.write(payload)
                resp = self._read_response(timeout)
            except (serial.SerialException, OSError) as exc:
                self._ready = False
                self._last_error = f"Error serial: {exc}"
                raise TelescopeError(self._last_error) from exc
        if resp is None:
            self._last_error = "Sin respuesta del telescopio"
            raise TelescopeError(self._last_error)
        return resp

    def _slew(self, axis, direction, rate):
        payload = bytes([ord("P"), 0x02, axis, direction, rate, 0, 0, 0]) + b"#"
        resp = self._command(payload)
        if resp:
            # Un 'P' sin el dispositivo responde con un byte extra antes del '#'
            # (el manual lo usa como señal de error).
            self._last_error = f"Error del motor: respuesta {resp!r}"
            raise TelescopeError(self._last_error)

    # ---------------------------------------------------------------- estado

    def available(self):
        return self._mock is not None or self._ready

    def status(self):
        base = {
            "available": self._mock is not None or self._ready,
            "rate": self.rate,
            "mock": self._mock is not None,
            "port": self.port,
            "baud": self.baud,
            "error": self._last_error,
        }
        return base

    # --------------------------------------------------------------- comandos

    def set_rate(self, rate):
        rate = int(rate)
        if not config.TELESCOPE_MIN_RATE <= rate <= config.TELESCOPE_MAX_RATE:
            raise TelescopeError(f"Velocidad fuera de rango: {rate}")
        self.rate = rate
        if self._mock is not None:
            self._mock.set_rate(rate)
        self._last_error = None

    def move(self, direction):
        direction = direction.lower()
        if direction == "n":
            axis, sdir = _AXIS_ALT, _DIR_POS
        elif direction == "s":
            axis, sdir = _AXIS_ALT, _DIR_NEG
        elif direction == "e":
            axis, sdir = _AXIS_AZM, _DIR_POS
            if config.TELESCOPE_REVERSE_EAST_WEST:
                sdir = _DIR_NEG
        elif direction == "w":
            axis, sdir = _AXIS_AZM, _DIR_NEG
            if config.TELESCOPE_REVERSE_EAST_WEST:
                sdir = _DIR_POS
        else:
            raise TelescopeError(f"Dirección desconocida: {direction}")
        if self._mock is not None:
            self._mock.move(direction)
            return
        rate = max(1, min(9, self.rate))
        with self._lock:
            self._begin_move()
            self._slew(axis, sdir, rate)
            self._moving = True
            self._last_error = None

    def _begin_move(self):
        # Los slew se hacen con el tracking desactivado (lo recomienda el manual);
        # se guarda el modo previo para restaurarlo al parar.
        if self._moving:
            return
        if self._tracking_mode is None:
            resp = self._command(_CMD_GET_TRACKING + b"#")
            try:
                self._tracking_mode = resp[0]
            except IndexError:
                self._tracking_mode = config.TRACKING_MODE
        self._command(_CMD_SET_TRACKING + bytes([_TRACKING_OFF]) + b"#")

    def stop(self):
        if self._mock is not None:
            self._mock.stop()
            return
        with self._lock:
            self._moving = False
            if not self._ready:
                return
            try:
                # Tasa 0 en ambos ejes: detiene cualquier slew en curso.
                self._slew(_AXIS_AZM, _DIR_POS, 0)
                self._slew(_AXIS_ALT, _DIR_POS, 0)
                if self._tracking_mode is not None:
                    self._command(
                        _CMD_SET_TRACKING + bytes([self._tracking_mode]) + b"#"
                    )
                self._last_error = None
            except TelescopeError as exc:
                self._last_error = str(exc)
                raise

    def get_position(self):
        if self._mock is not None:
            return self._mock.get_position()
        resp = self._command(_CMD_GET_RA_DEC + b"#")
        if b"," not in resp:
            self._last_error = f"Respuesta de posición inválida: {resp!r}"
            raise TelescopeError(self._last_error)
        try:
            ra_hex, dec_hex = resp.split(b",")
            ra = int(ra_hex, 16) / 65536.0 * 24.0
            dec = int(dec_hex, 16) / 65536.0 * 360.0
            if dec > 180.0:
                dec -= 360.0
        except ValueError:
            self._last_error = f"Respuesta de posición inválida: {resp!r}"
            raise TelescopeError(self._last_error)
        self._last_error = None
        return _fmt_ra(ra), _fmt_dec(dec)

    def get_slew_status(self):
        if self._mock is not None:
            return self._mock.get_slew_status()
        # El protocolo no permite consultar un slew manual, así que se informa
        # del estado conocido localmente (move/stop).
        return 1 if self._moving else 0
