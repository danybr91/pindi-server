"""Control del telescopio (montura) a través de INDI (sin serial directo).

Se manejan las propiedades estándar de la montura:
  CONNECTION, TELESCOPE_MOTION_NS / TELESCOPE_MOTION_WE, TELESCOPE_SLEW_RATE,
  TELESCOPE_ABORT_MOTION, EQUATORIAL_EOD_COORD (RA/DEC) y
  TELESCOPE_TRACK_STATE.
"""

import re
import time

import config
from log import get_logger

logger = get_logger("telescope")

CONNECTION = "CONNECTION"
CONNECT_ELEM = "CONNECT"
DISCONNECT_ELEM = "DISCONNECT"

MOTION_NS = "TELESCOPE_MOTION_NS"
MOTION_WE = "TELESCOPE_MOTION_WE"
SLEW_RATE = "TELESCOPE_SLEW_RATE"
ABORT = "TELESCOPE_ABORT_MOTION"
EQUATORIAL = "EQUATORIAL_EOD_COORD"
RA_ELEM = "RA"
DEC_ELEM = "DEC"
TRACKING = "TELESCOPE_TRACK_STATE"
TRACK_ON_ELEM = "TRACK_ON"
TRACK_OFF_ELEM = "TRACK_OFF"

# Rango ordinal de cada tasa amigable. Los drivers nombran los elementos de
# formas distintas: "SLEW_FIND", "3x", "3"... aquí se normalizan a un rango.
_RATE_RANK = {"GUIDE": 1, "CENTERING": 2, "FIND": 3, "MAX": 4}


def _rate_rank(elem):
    """Devuelve el rango (1..4) de un elemento de TELESCOPE_SLEW_RATE o None."""
    for base, rank in _RATE_RANK.items():
        if elem == base or elem.endswith("_" + base):
            return rank
    m = re.match(r"^([1-9])x?$", elem)
    if m:
        return int(m.group(1))
    return None


def _friendly_rate(elem):
    """Nombre amigable (GUIDE/CENTERING/FIND/MAX) a partir del elemento."""
    rank = _rate_rank(elem)
    if rank:
        return {v: k for k, v in _RATE_RANK.items()}.get(rank)
    return elem

DIRECTIONS = {
    "north": MOTION_NS,
    "south": MOTION_NS,
    "east": MOTION_WE,
    "west": MOTION_WE,
}

_MOTION_STD = {"north": "MOTION_NORTH", "south": "MOTION_SOUTH",
               "east": "MOTION_EAST", "west": "MOTION_WEST"}

_MOTION_ELEMS = (MOTION_NS, MOTION_WE)


def _motion_elem(prop, direction):
    """Resuelve el elemento de movimiento para `direction` en `prop`.

    Los drivers nombran los interruptores de forma distinta: el estándar INDI
    usa MOTION_EAST/MOTION_WEST/MOTION_NORTH/MOTION_SOUTH, pero algunos usan
    EAST/WEST/NORTH/SOUTH o etiquetas como "East". Se resuelve por nombre
    estándar, sufijo/igualdad mayúsculas o etiqueta."""
    std = _MOTION_STD[direction]
    if std in prop.elements:
        return std
    norm = direction.upper()
    for name, elem in prop.elements.items():
        if name.upper() == norm or name.upper().endswith("_" + norm):
            return name
        if (elem.label or "").strip().lower() == direction:
            return name
    return None


def _fmt_ra(hours):
    """Horas (float) -> 'HH:MM:SS'."""
    hours = max(0.0, min(hours, 24.0))
    h = int(hours)
    m = int((hours - h) * 60)
    s = (hours - h - m / 60.0) * 3600
    s = int(round(s)) % 60
    return "%02d:%02d:%02d" % (h, m, s)


def _fmt_dec(deg):
    """Grados (float) -> '+DD:MM:SS' / '-DD:MM:SS'."""
    sign = "+" if deg >= 0 else "-"
    deg = abs(deg)
    d = int(deg)
    m = int((deg - d) * 60)
    s = (deg - d - m / 60.0) * 3600
    s = int(round(s)) % 60
    return "%s%02d:%02d:%02d" % (sign, d, m, s)


class TelescopeError(Exception):
    pass


class TelescopeController:
    def __init__(self, indi, device=None):
        self.indi = indi
        self.device = device or config.TELESCOPE_DEVICE
        self.connected = False
        self.last_error = ""
        indi.add_property_listener(self._on_property)

    def detect_device(self):
        """Busca un dispositivo montura entre los disponibles en INDI."""
        devices = self.indi.list_devices()
        logger.debug("Telescopio detectando entre: %s", devices)
        for name in devices:
            props = self.indi.devices.get(name, {})
            prop_names = set(props.keys())
            if "EQUATORIAL_EOD_COORD" in prop_names or "TELESCOPE_MOTION_NS" in prop_names:
                logger.info("Telescopio auto-detectado (propiedades): %s", name)
                return name
        # Detectar por nombre conocido de driver de montura
        _TEL_KEYWORDS = {"telescope", "mount", "celestron", "eqmod", "skywatcher", "losmandy", "ioptron", "gemini"}
        for name in devices:
            lower = name.lower()
            if any(k in lower for k in _TEL_KEYWORDS):
                logger.info("Telescopio auto-detectado (nombre): %s", name)
                return name
        return None

    def set_device(self, device):
        """Cambia el dispositivo activo."""
        was_connected = self.connected
        if was_connected:
            self.disconnect()
        self.device = device
        self.connected = False
        logger.info("Telescopio cambiado a: %s", device)

    # --------------------------------------------------------- estado

    def _on_property(self, device, prop):
        if device == self.device and prop.name == CONNECTION:
            self.connected = prop.switch(CONNECT_ELEM)

    # -------------------------------------------------------- conexión

    def connect(self, timeout=None):
        logger.info("Conectando telescopio: %s", self.device)
        prop = self.indi.wait_property(self.device, CONNECTION, timeout=timeout)
        if prop is None:
            raise TelescopeError("El telescopio '%s' no está disponible en INDI" % self.device)
        if not prop.switch(CONNECT_ELEM):
            self.indi.set_switch(self.device, CONNECTION, CONNECT_ELEM)
        prop = self.indi.wait_property(self.device, CONNECTION, state="Ok", timeout=timeout)
        if prop is None:
            self.last_error = "No se pudo conectar el telescopio"
            raise TelescopeError(self.last_error)
        self.connected = True
        logger.info("Telescopio conectado: %s", self.device)

    def disconnect(self):
        prop = self.indi.get_property(self.device, CONNECTION)
        if prop is None:
            return
        if prop.switch(DISCONNECT_ELEM):
            self.indi.set_switch(self.device, CONNECTION, DISCONNECT_ELEM)
        self.connected = False
        logger.info("Telescopio desconectado: %s", self.device)

    # ---------------------------------------------------------- control

    def _require(self, prop_name):
        prop = self.indi.get_property(self.device, prop_name)
        if prop is None:
            raise TelescopeError("El telescopio no expone %s" % prop_name)
        return prop

    def move(self, direction):
        direction = str(direction).lower()
        logger.info("Telescopio: movimiento → %s", direction)
        prop_name = DIRECTIONS.get(direction)
        if prop_name is None:
            raise TelescopeError("Dirección inválida: %s" % direction)
        prop = self._require(prop_name)
        elem = _motion_elem(prop, direction)
        if elem is None:
            raise TelescopeError("El telescopio no expone el movimiento %s" % direction)
        self.indi.set_switch(self.device, prop_name, elem)

    def stop(self):
        logger.info("Telescopio: parar movimiento")
        for prop_name in _MOTION_ELEMS:
            prop = self.indi.get_property(self.device, prop_name)
            if prop is not None:
                self.indi.set_switch(
                    self.device, prop_name, {n: "Off" for n in prop.elements})

    def abort(self):
        logger.info("Telescopio: abortar slew")
        self._require(ABORT)
        self.indi.set_switch(self.device, ABORT, "ABORT")

    def set_rate(self, name):
        name = str(name).upper()
        logger.info("Telescopio: tasa slew → %s", name)
        prop = self._require(SLEW_RATE)
        choices = [n for n in prop.elements if not n.endswith("_VALUE")]
        # coincidencia por nombre (SLEW_FIND, FIND, 3x, 3)
        match = next((n for n in choices if _rate_rank(n) == _RATE_RANK.get(name)), None)
        if match is None:
            # primer preferido disponible
            for pref in config.TELESCOPE_PREFERRED_RATES:
                match = next((n for n in choices
                              if _rate_rank(n) == _RATE_RANK.get(pref)), None)
                if match is not None:
                    break
        if match is None:
            raise TelescopeError("El telescopio no expone tasas de slew")
        self.indi.set_switch(self.device, SLEW_RATE, match)
        return _friendly_rate(match) or match

    def current_rate(self):
        prop = self.indi.get_property(self.device, SLEW_RATE)
        if prop is None:
            return None
        return [_friendly_rate(n) for n, e in prop.elements.items() if e.value == "On"]

    def goto(self, ra_hours, dec_degrees):
        prop = self._require(EQUATORIAL)
        if RA_ELEM not in prop.elements or DEC_ELEM not in prop.elements:
            raise TelescopeError("El telescopio no expone RA/DEC")
        self.indi.set_number(self.device, EQUATORIAL,
                             {RA_ELEM: float(ra_hours), DEC_ELEM: float(dec_degrees)})
        logger.info("Goto RA=%s DEC=%s", ra_hours, dec_degrees)

    def tracking(self, on):
        logger.info("Telescopio: tracking → %s", "ON" if on else "OFF")
        prop = self._require(TRACKING)
        self.indi.set_switch(self.device, TRACKING, TRACK_ON_ELEM if on else TRACK_OFF_ELEM)

    def tracking_state(self):
        prop = self.indi.get_property(self.device, TRACKING)
        if prop is None:
            return None
        return "On" if prop.switch(TRACK_ON_ELEM) else "Off"

    def position(self):
        prop = self.indi.get_property(self.device, EQUATORIAL)
        if prop is None:
            return None
        ra = prop.value(RA_ELEM)
        dec = prop.value(DEC_ELEM)
        if ra is None or dec is None:
            return None
        return {
            "ra_hours": ra,
            "dec_degrees": dec,
            "ra": _fmt_ra(ra),
            "dec": _fmt_dec(dec),
            "state": prop.state,
        }

    def status(self):
        pos = self.position()
        return {
            "device": self.device,
            "connected": self.connected,
            "position": pos,
            "rate": self.current_rate(),
            "tracking": self.tracking_state(),
            "last_error": self.last_error,
        }

    def set_property(self, prop_name, values):
        prop = self.indi.get_property(self.device, prop_name)
        if prop is None:
            raise TelescopeError("Propiedad desconocida: %s" % prop_name)
        if not isinstance(values, dict):
            raise TelescopeError("values debe ser un dict")
        if prop.kind == "number":
            self.indi.set_number(self.device, prop_name,
                                 {k: float(v) for k, v in values.items()})
        elif prop.kind == "switch":
            self.indi.set_switch(self.device, prop_name, values)
        elif prop.kind == "text":
            self.indi.set_text(self.device, prop_name, values)
        else:
            raise TelescopeError("Tipo de propiedad no soportado: %s" % prop.kind)
