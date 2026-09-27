"""Control del telescopio (montura) a través de INDI.

Una montura de telescopio es la base mecánica que mueve el telescopio
para apuntar a diferentes partes del cielo. Este módulo controla la
montura exclusivamente a través del protocolo INDI.

**Coordenadas celestes:**

- **RA (Right Ascension / Ascensión Recta)**: posición horizontal en el
  cielo, medida en horas (0h a 24h). Equivalente a la longitud en la
  Tierra. Se usa para apuntar este-oeste.
- **DEC (Declination / Declinación)**: posición vertical en el cielo,
  medida en grados (-90° a +90°). Equivalente a la latitud en la
  Tierra. Se usa para apuntar norte-sur.

**Propiedades INDI de montura (estándar):**

- ``CONNECTION``: conectar/desconectar la montura.
- ``TELESCOPE_MOTION_NS``: movimiento norte/sur.
- ``TELESCOPE_MOTION_WE``: movimiento este/oeste.
- ``TELESCOPE_SLEW_RATE``: velocidad de movimiento (GUIDE, CENTERING, FIND, MAX).
- ``TELESCOPE_ABORT_MOTION``: abortar movimiento en curso.
- ``EQUATORIAL_EOD_COORD``: coordenadas RA/DEC actuales.
- ``TELESCOPE_TRACK_STATE``: activar/desactivar tracking.

**Slew rate (velocidad de movimiento):**

INDI define varias tasas de slew:

- **GUIDE**: muy lenta, para guiado (seguimiento preciso de estrellas).
- **CENTERING**: media, para centrar objetos.
- **FIND**: rápida, para buscar objetos.
- **MAX**: máxima velocidad, para moverse distancias grandes.

Los drivers nombran estas tasas de formas distintas (``SLEW_FIND``,
``3x``, ``3``, etc.). Este módulo las normaliza internamente.

**Tracking (seguimiento):**

Cuando el tracking está activo, la montura compensa la rotación de la
Tierra para mantener el telescopio apuntando al mismo punto del cielo.
Sin tracking, el objeto "drifta" fuera del campo de visión.

**Paro de seguridad (dead-man):**

``move()`` debe repetirse mientras se quiera mover (la web lo hace cada
~300 ms mientras el botón está pulsado). Si pasan
``config.TELESCOPE_MOTION_TIMEOUT`` segundos sin repetirlo, un hilo para
la montura. Así una red caída o un ``pointerup`` perdido no dejan el
telescopio moviéndose contra el trípode.

Examples
--------
Uso básico del controlador::

    from indi import INDIClient
    from telescope import TelescopeController

    client = INDIClient().start()
    tel = TelescopeController(client, device="Telescope Simulator")

    # Conectar
    tel.connect()

    # Mover al norte
    tel.move("north")

    # Parar
    tel.stop()

    # Goto a coordenadas (RA=6h, DEC=+20°)
    tel.goto(6.0, 20.0)

    # Consultar posición
    pos = tel.position()
    print(f"RA: {pos['ra']}, DEC: {pos['dec']}")

    tel.disconnect()
    client.stop()
"""

import math
import re
import threading
import time

import config
import persist
from log import get_logger

logger = get_logger("telescope")

CONNECTION = "CONNECTION"
"""str: Nombre de la propiedad INDI de conexión de la montura."""

CONNECT_ELEM = "CONNECT"
"""str: Elemento para conectar la montura (switch)."""

DISCONNECT_ELEM = "DISCONNECT"
"""str: Elemento para desconectar la montura (switch)."""

MOTION_NS = "TELESCOPE_MOTION_NS"
"""str: Propiedad de movimiento norte/sur."""

MOTION_WE = "TELESCOPE_MOTION_WE"
"""str: Propiedad de movimiento este/oeste."""

SLEW_RATE = "TELESCOPE_SLEW_RATE"
"""str: Propiedad de velocidad de movimiento (slew rate)."""

ABORT = "TELESCOPE_ABORT_MOTION"
"""str: Propiedad para abortar movimiento en curso."""

EQUATORIAL = "EQUATORIAL_EOD_COORD"
"""str: Propiedad de coordenadas RA/DEC (Epoch of Date).

"Epoch of Date" significa que las coordenadas están en la época actual
(no en J2000). La mayoría de drivers usan esta convención.
"""

RA_ELEM = "RA"
"""str: Elemento de Ascensión Recta (en horas, float)."""

DEC_ELEM = "DEC"
"""str: Elemento de Declinación (en grados, float)."""

TRACKING = "TELESCOPE_TRACK_STATE"
"""str: Propiedad de estado de tracking (seguimiento)."""

TRACK_ON_ELEM = "TRACK_ON"
"""str: Elemento para activar tracking."""

TRACK_OFF_ELEM = "TRACK_OFF"
"""str: Elemento para desactivar tracking."""

HORIZONTAL = "HORIZONTAL_COORD"
"""str: Propiedad de coordenadas horizontales (ALT/AZ, en grados)."""

GEOGRAPHIC = "GEOGRAPHIC_COORD"
"""str: Propiedad de ubicación del observatorio (LAT, LONG en grados, LONG hacia el este)."""

_RATE_RANK = {"GUIDE": 1, "CENTERING": 2, "FIND": 3, "MAX": 4}
"""dict: Mapeo de tasas amigables a rango ordinal (1..4).

Se usa para normalizar las distintas formas en que los drivers
nombran las tasas de slew.
"""


def _rate_rank(elem):
    """Devuelve el rango ordinal (1..4) de un elemento de slew rate.

    Normaliza los distintos nombres de los drivers a un rango unificado:

    - GUIDE (1): muy lenta, para guiado.
    - CENTERING (2): media, para centrar.
    - FIND (3): rápida, para buscar.
    - MAX (4): máxima velocidad.

    Parameters
    ----------
    elem : str
        Nombre del elemento de ``TELESCOPE_SLEW_RATE``.

    Returns
    -------
    int or None
        Rango ordinal (1-4), o None si no se reconoce.

    Examples
    --------
    >>> _rate_rank("SLEW_FIND")
    3
    >>> _rate_rank("3x")
    3
    >>> _rate_rank("MAX")
    4
    >>> _rate_rank("UNKNOWN")
    """
    for base, rank in _RATE_RANK.items():
        if elem == base or elem.endswith("_" + base):
            return rank
    m = re.match(r"^([1-9])x?$", elem)
    if m:
        return int(m.group(1))
    return None


_NUMERIC_RATE_POS = {"GUIDE": 0.15, "CENTERING": 0.5, "FIND": 0.75, "MAX": 1.0}
"""dict: Posición relativa (0..1) de cada tasa amigable en una escala
numérica ("1x".."9x" en Celestron): GUIDE=2x, CENTERING=5x, FIND=7x, MAX=9x."""


def _numeric_rates(choices):
    """Elementos numéricos ("1x", "2", ...) ordenados, o [] si no lo son."""
    nums = [(int(re.match(r"^(\d+)x?$", n).group(1)), n)
            for n in choices if re.match(r"^\d+x?$", n)]
    return [n for _, n in sorted(nums)] if len(nums) == len(choices) else []


def _numeric_rate_for(name, choices):
    """Elemento numérico para una tasa amigable (ej: FIND → "7x" de 9)."""
    nums = _numeric_rates(choices)
    pos = _NUMERIC_RATE_POS.get(name)
    if not nums or pos is None:
        return None
    return nums[max(0, math.ceil(pos * len(nums)) - 1)]


def _numeric_friendly(elem, choices):
    """Tasa amigable más cercana a un elemento numérico (ej: "8x" → FIND)."""
    nums = _numeric_rates(choices)
    if elem not in nums:
        return None
    i = nums.index(elem)
    return min(_NUMERIC_RATE_POS,
               key=lambda k: abs(nums.index(_numeric_rate_for(k, choices)) - i))


def _friendly_rate(elem):
    """Nombre amigable (GUIDE/CENTERING/FIND/MAX) a partir de un elemento.

    Parameters
    ----------
    elem : str
        Nombre del elemento de slew rate del driver.

    Returns
    -------
    str or None
        Nombre amigable, o None si no se reconoce.

    Examples
    --------
    >>> _friendly_rate("SLEW_FIND")
    'FIND'
    >>> _friendly_rate("3x")
    'FIND'
    >>> _friendly_rate("MAX")
    'MAX'
    """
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
"""dict: Mapeo de direcciones a propiedades INDI.

Cada dirección (north, south, east, west) apunta a la propiedad
``TELESCOPE_MOTION_NS`` o ``TELESCOPE_MOTION_WE`` correspondiente.
"""

_MOTION_STD = {"north": "MOTION_NORTH", "south": "MOTION_SOUTH",
               "east": "MOTION_EAST", "west": "MOTION_WEST"}
"""dict: Nombres estándar INDI para los elementos de movimiento."""

_MOTION_ELEMS = (MOTION_NS, MOTION_WE)
"""tuple: Propiedades de movimiento (para iterar al parar todos)."""

_TEL_KEYWORDS = ("telescope", "mount", "celestron", "eqmod", "skywatcher",
                 "losmandy", "ioptron", "gemini")
"""tuple: Fragmentos de nombre de drivers de montura conocidos."""


def has_telescope_props(prop_names):
    """True si un conjunto de propiedades INDI corresponde a una montura."""
    return EQUATORIAL in prop_names or MOTION_NS in prop_names


def looks_like_telescope(name):
    """True si el nombre del dispositivo parece el de una montura."""
    lower = name.lower()
    return any(k in lower for k in _TEL_KEYWORDS)


def _motion_elem(prop, direction):
    """Resuelve el elemento de movimiento para una dirección.

    Los drivers nombran los interruptores de movimiento de formas
    distintas: ``MOTION_EAST``, ``EAST``, ``East``, etc. Este helper
    busca por nombre estándar, sufijo/igualdad mayúsculas, o etiqueta.

    Parameters
    ----------
    prop : Property
        Propiedad de movimiento (``TELESCOPE_MOTION_NS`` o ``MOTION_WE``).
    direction : str
        Dirección: "north", "south", "east" o "west".

    Returns
    -------
    str or None
        Nombre del elemento encontrado, o None.

    Examples
    --------
    >>> from indi import Property, Element
    >>> prop = Property("dev", "MOTION_NS", "switch")
    >>> prop.elements["MOTION_NORTH"] = Element("MOTION_NORTH", "Off")
    >>> _motion_elem(prop, "north")
    'MOTION_NORTH'
    """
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
    """Convierte horas (float) a formato ``HH:MM:SS``.

    Parameters
    ----------
    hours : float
        Ascensión Recta en horas (0.0 a 24.0).

    Returns
    -------
    str
        Coordenada RA formateada.

    Examples
    --------
    >>> _fmt_ra(6.5)
    '06:30:00'
    >>> _fmt_ra(12.75)
    '12:45:00'
    >>> _fmt_ra(0.0)
    '00:00:00'
    """
    hours = max(0.0, min(hours, 24.0))
    h = int(hours)
    m = int((hours - h) * 60)
    s = (hours - h - m / 60.0) * 3600
    s = int(round(s)) % 60
    return "%02d:%02d:%02d" % (h, m, s)


def _fmt_dec(deg):
    """Convierte grados (float) a formato ``+DD:MM:SS`` / ``-DD:MM:SS``.

    Parameters
    ----------
    deg : float
        Declinación en grados (-90.0 a +90.0).

    Returns
    -------
    str
        Coordenada DEC formateada con signo.

    Examples
    --------
    >>> _fmt_dec(45.5)
    '+45:30:00'
    >>> _fmt_dec(-23.25)
    '-23:15:00'
    >>> _fmt_dec(0.0)
    '+00:00:00'
    """
    sign = "+" if deg >= 0 else "-"
    deg = abs(deg)
    d = int(deg)
    m = int((deg - d) * 60)
    s = (deg - d - m / 60.0) * 3600
    s = int(round(s)) % 60
    return "%s%02d:%02d:%02d" % (sign, d, m, s)


def _alt_az(ra_hours, dec_deg, lat_deg, lon_deg, t=None):
    """Altitud y azimut (grados, azimut desde el norte hacia el este).

    Usa el tiempo sidéreo medio de Greenwich; la precisión (~0.1°) es de
    sobra para orientarse en la interfaz.

    Examples
    --------
    >>> alt, az = _alt_az(0.0, 90.0, 40.0, 0.0)  # la polar
    >>> round(alt, 6), round(az) % 360
    (40.0, 0)
    """
    t = time.time() if t is None else t
    jd = t / 86400.0 + 2440587.5
    gmst = 280.46061837 + 360.98564736629 * (jd - 2451545.0)
    ha = math.radians((gmst + lon_deg - ra_hours * 15.0) % 360.0)
    dec, lat = math.radians(dec_deg), math.radians(lat_deg)
    alt = math.asin(math.sin(dec) * math.sin(lat) + math.cos(dec) * math.cos(lat) * math.cos(ha))
    az = math.atan2(-math.cos(dec) * math.sin(ha),
                    math.sin(dec) * math.cos(lat) - math.cos(dec) * math.sin(lat) * math.cos(ha))
    return math.degrees(alt), math.degrees(az) % 360.0


class TelescopeError(Exception):
    """Error específico del telescopio/montura.

    Se lanza cuando:
    - El telescopio no está disponible en INDI.
    - No se pudo conectar/desconectar.
    - Se intenta un movimiento inválido.
    - El telescopio no soporta una propiedad solicitada.

    Examples
    --------
    >>> raise TelescopeError("Dirección inválida: diagonal")
    Traceback (most recent call last):
        ...
    telescope.TelescopeError: Dirección inválida: diagonal
    """


class TelescopeController:
    """Controlador de telescopio/montura a través de INDI.

    Gestiona la conexión, movimiento manual, slew rate, goto a
    coordenadas RA/DEC y tracking.

    Parameters
    ----------
    indi : INDIClient
        Cliente INDI conectado.
    device : str, optional
        Nombre del dispositivo de montura en INDI. Por defecto
        ``config.TELESCOPE_DEVICE``.

    Attributes
    ----------
    device : str
        Nombre del dispositivo actual.
    connected : bool
        True si la montura está conectada.
    last_error : str
        Último error de la montura.

    Examples
    --------
    >>> tel = TelescopeController(indi, device="EQMod Mount")
    >>> tel.connect()
    >>> tel.goto(6.0, 20.0)  # RA=6h, DEC=+20°
    >>> tel.disconnect()
    """

    def __init__(self, indi, device=None):
        self.indi = indi
        self.device = device or persist.get("telescope_device") or config.TELESCOPE_DEVICE
        self.connected = False
        self.last_error = ""
        self._motion = {}
        self._motion_deadline = 0.0
        self._motion_lock = threading.Lock()
        self._motion_thread = None
        indi.add_property_listener(self._on_property)

    def detect_device(self):
        """Busca automáticamente un dispositivo de montura en INDI.

        Primero busca por propiedades estándar (EQUATORIAL_EOD_COORD,
        TELESCOPE_MOTION_NS), luego por nombre conocido de drivers.

        Returns
        -------
        str or None
            Nombre del dispositivo encontrado, o None si no hay monturas.

        Examples
        --------
        >>> name = tel.detect_device()
        >>> if name:
        ...     print(f"Montura encontrada: {name}")
        Montura encontrada: Telescope Simulator
        """
        devices = self.indi.list_devices()
        logger.debug("Telescopio detectando entre: %s", devices)
        for name in devices:
            if has_telescope_props(self.indi.properties(name)):
                logger.info("Telescopio auto-detectado (propiedades): %s", name)
                return name
        for name in devices:
            if looks_like_telescope(name):
                logger.info("Telescopio auto-detectado (nombre): %s", name)
                return name
        return None

    def set_device(self, device):
        """Cambia el dispositivo de montura activo.

        Si la montura anterior estaba conectada, la desconecta primero.

        Parameters
        ----------
        device : str
            Nombre del nuevo dispositivo de montura en INDI.

        Examples
        --------
        >>> tel.set_device("EQMod Mount")
        >>> tel.device
        'EQMod Mount'
        """
        if self.connected:
            self.disconnect()
        self.device = device
        persist.update(telescope_device=device)
        self.connected = False
        logger.info("Telescopio cambiado a: %s", device)

    # --------------------------------------------------------- estado

    def _on_property(self, device, prop):
        """Callback del listener de propiedades INDI.

        Actualiza ``self.connected`` cuando cambia la propiedad
        ``CONNECTION``.
        """
        if device == self.device and prop.name == CONNECTION:
            self.connected = prop.switch(CONNECT_ELEM)

    # -------------------------------------------------------- conexión

    def connect(self, timeout=None):
        """Conecta la montura al servidor INDI.

        Envía el comando ``CONNECT`` (si hace falta) y espera a que el
        driver confirme la conexión con estado "Ok".

        Parameters
        ----------
        timeout : float, optional
            Timeout de conexión en segundos. Si es None, usa el
            timeout por defecto de INDI.

        Raises
        ------
        TelescopeError
            Si la montura no está disponible o no se pudo conectar.

        Examples
        --------
        >>> tel.connect()
        >>> tel.connected
        True
        """
        logger.info("Conectando telescopio: %s", self.device)
        prop = self.indi.wait_property(self.device, CONNECTION, timeout=timeout)
        if prop is None:
            raise TelescopeError("El telescopio '%s' no está disponible en INDI" % self.device)
        if not prop.switch(CONNECT_ELEM):
            self.indi.set_switch(self.device, CONNECTION, CONNECT_ELEM)
        prop = self.indi.wait_property(self.device, CONNECTION, state="Ok", timeout=timeout,
                                       check=lambda p: p.switch(CONNECT_ELEM))
        if prop is None:
            self.last_error = "No se pudo conectar el telescopio"
            raise TelescopeError(self.last_error)
        self.connected = True
        self.last_error = ""
        logger.info("Telescopio conectado: %s", self.device)
        rate = persist.get("telescope_rate")
        if rate:
            try:
                self.set_rate(rate)
            except TelescopeError as exc:
                logger.warning("No se pudo re-aplicar la velocidad %s: %s", rate, exc)

    def disconnect(self):
        """Desconecta la montura del servidor INDI.

        Examples
        --------
        >>> tel.disconnect()
        >>> tel.connected
        False
        """
        self.connected = False
        prop = self.indi.get_property(self.device, CONNECTION)
        if prop is not None and prop.switch(CONNECT_ELEM):
            self.indi.set_switch(self.device, CONNECTION, DISCONNECT_ELEM)
        logger.info("Telescopio desconectado: %s", self.device)

    # ---------------------------------------------------------- control

    def _require(self, prop_name):
        """Verifica que la montura expone una propiedad, o lanza error.

        Justo después de conectar, el driver aún está definiendo sus
        propiedades; si la montura está conectada se espera hasta 3 s.

        Parameters
        ----------
        prop_name : str
            Nombre de la propiedad requerida.

        Returns
        -------
        Property
            La propiedad solicitada.

        Raises
        ------
        TelescopeError
            Si la propiedad no existe en la montura.
        """
        prop = self.indi.wait_property(self.device, prop_name,
                                       timeout=3.0 if self.connected else 0)
        if prop is None:
            raise TelescopeError("El telescopio no expone %s" % prop_name)
        return prop

    def move(self, direction):
        """Mueve la montura en una dirección cardinal (con paro de seguridad).

        Hay que repetir la llamada mientras se quiera seguir moviendo: si
        pasan ``config.TELESCOPE_MOTION_TIMEOUT`` segundos sin repetirla,
        la montura se para sola. Repetir la misma dirección solo renueva
        el plazo (no reenvía el comando al driver).

        Parameters
        ----------
        direction : str
            Dirección del movimiento: "north", "south", "east" o "west".

        Raises
        ------
        TelescopeError
            Si la dirección es inválida o la montura no expone el
            movimiento solicitado.

        Examples
        --------
        >>> tel.move("north")  # mover hacia el norte
        >>> tel.stop()  # parar cuando se quiera

        >>> tel.move("east")
        >>> tel.stop()
        """
        direction = str(direction).lower()
        prop_name = DIRECTIONS.get(direction)
        if prop_name is None:
            raise TelescopeError("Dirección inválida: %s" % direction)
        prop = self._require(prop_name)
        elem = _motion_elem(prop, direction)
        if elem is None:
            raise TelescopeError("El telescopio no expone el movimiento %s" % direction)
        with self._motion_lock:
            # Cada llamada es un "latido": renueva el plazo de parada.
            self._motion_deadline = time.monotonic() + config.TELESCOPE_MOTION_TIMEOUT
            # Latido de la misma dirección: no se reenvía nada al driver
            # (la web repite cada 300 ms; sin esto serían ~3 comandos/s).
            if self._motion.get(prop_name) == elem:
                return
            self._motion[prop_name] = elem
        logger.info("Telescopio: movimiento → %s", direction)
        self.indi.set_switch(self.device, prop_name, elem)
        self._start_motion_watchdog()

    def _start_motion_watchdog(self):
        """Arranca (una vez) el hilo que para movimientos sin latido."""
        if self._motion_thread and self._motion_thread.is_alive():
            return
        self._motion_thread = threading.Thread(
            target=self._motion_watchdog, name="telescope-deadman", daemon=True)
        self._motion_thread.start()

    def _motion_watchdog(self):
        # Hilo de seguridad: si la web deja de mandar latidos (red caída,
        # pestaña cerrada, pointerup perdido) para la montura. Revisa 10 veces
        # por segundo: coste despreciable y parada en ~1,1 s como mucho.
        while True:
            time.sleep(0.1)
            with self._motion_lock:
                expired = self._motion and time.monotonic() > self._motion_deadline
            if expired:
                logger.warning("Movimiento sin latido del cliente; parando la montura")
                try:
                    self.stop()
                except Exception:
                    logger.exception("No se pudo parar la montura")

    def moving(self):
        """Direcciones manuales activas (ej: ``["north"]``)."""
        with self._motion_lock:
            active = set(self._motion.values())
        out = []
        for direction, prop_name in DIRECTIONS.items():
            prop = self.indi.get_property(self.device, prop_name)
            if prop is not None and _motion_elem(prop, direction) in active:
                out.append(direction)
        return out

    def stop(self):
        """Detiene todos los movimientos de la montura.

        Apaga todos los interruptores de movimiento en ``MOTION_NS``
        y ``MOTION_WE``. No aborta slew (usa ``abort()`` para eso).

        Examples
        --------
        >>> tel.move("north")
        >>> tel.stop()  # el telescopio para de moverse
        """
        logger.info("Telescopio: parar movimiento")
        with self._motion_lock:
            self._motion.clear()
        for prop_name in _MOTION_ELEMS:
            prop = self.indi.get_property(self.device, prop_name)
            if prop is not None:
                self.indi.set_switch(
                    self.device, prop_name, {n: "Off" for n in prop.elements})

    def abort(self):
        """Aborta un slew (movimiento de búsqueda) en curso.

        Equivale al botón de "Abort" en el panel de control. Detiene
        cualquier movimiento automático (goto, slew).

        Raises
        ------
        TelescopeError
            Si la montura no expone ``TELESCOPE_ABORT_MOTION``.

        Examples
        --------
        >>> tel.goto(12.0, 45.0)  # empezar goto
        >>> tel.abort()  # cancelar a mitad
        """
        logger.info("Telescopio: abortar slew")
        self._require(ABORT)
        self.indi.set_switch(self.device, ABORT, "ABORT")

    def set_rate(self, name):
        """Establece la tasa de slew (velocidad de movimiento).

        Parameters
        ----------
        name : str
            Nombre de la tasa: "GUIDE", "CENTERING", "FIND" o "MAX".
            Se acepta en mayúsculas o minúsculas.

        Returns
        -------
        str
            Nombre amigable de la tasa realmente aplicada (puede diferir
            de la solicitada si el driver no la soporta).

        Raises
        ------
        TelescopeError
            Si la montura no expone ``TELESCOPE_SLEW_RATE``.

        Examples
        --------
        >>> tel.set_rate("FIND")
        'FIND'

        >>> # Si el driver no tiene FIND, usa la primera disponible:
        >>> tel.set_rate("MAX")
        'MAX'
        """
        name = str(name).upper()
        logger.info("Telescopio: tasa slew → %s", name)
        prop = self._require(SLEW_RATE)
        choices = [n for n in prop.elements if not n.endswith("_VALUE")]
        # Monturas con escala numérica (Celestron: 1x..9x): se reparten las
        # cuatro tasas amigables a lo largo de la escala. Antes "5x" se
        # tomaba como rango 5 y FIND acababa en 3x (muy lenta) y MAX en 4x.
        match = _numeric_rate_for(name, choices)
        if match is not None:
            self.indi.set_switch(self.device, SLEW_RATE, match)
            persist.update(telescope_rate=name)
            return name
        match = next((n for n in choices if _rate_rank(n) == _RATE_RANK.get(name)), None)
        if match is None:
            for pref in config.TELESCOPE_PREFERRED_RATES:
                match = next((n for n in choices
                              if _rate_rank(n) == _RATE_RANK.get(pref)), None)
                if match is not None:
                    break
        if match is None:
            raise TelescopeError("El telescopio no expone tasas de slew")
        self.indi.set_switch(self.device, SLEW_RATE, match)
        friendly = _friendly_rate(match) or match
        persist.update(telescope_rate=friendly)
        return friendly

    def current_rate(self):
        """Devuelve la tasa de slew actual.

        Returns
        -------
        list[str] or None
            Lista con la tasa activa (ej: ``["FIND"]``), o None si
            la propiedad no está disponible.

        Examples
        --------
        >>> tel.current_rate()
        ['FIND']
        """
        prop = self.indi.get_property(self.device, SLEW_RATE)
        if prop is None:
            return None
        choices = [n for n in prop.elements if not n.endswith("_VALUE")]
        return [_numeric_friendly(n, choices) or _friendly_rate(n) or n
                for n, e in prop.elements.items() if e.value == "On"]

    def goto(self, ra_hours, dec_degrees):
        """Mueve la montura a unas coordenadas RA/DEC específicas.

        Parameters
        ----------
        ra_hours : float
            Ascensión Recta en horas (0.0 a 24.0). Ej: 6.5 para 6h30m.
        dec_degrees : float
            Declinación en grados (-90.0 a +90.0). Ej: 20.5 para +20°30'.

        Raises
        ------
        TelescopeError
            Si la montura no expone ``EQUATORIAL_EOD_COORD`` o no tiene
            elementos RA/DEC.

        Notes
        -----
        El goto es un movimiento automático. La montura calcula la
        trayectoria y se mueve sola. Para cancelar, usar ``abort()``.

        Examples
        --------
        >>> # Apuntar a la estrella Vega (RA=18h36m, DEC=+38°47'):
        >>> tel.goto(18.6, 38.78)

        >>> # Apuntar a la Nebulosa de Orión (RA=5h35m, DEC=-5°23'):
        >>> tel.goto(5.58, -5.39)
        """
        prop = self._require(EQUATORIAL)
        if RA_ELEM not in prop.elements or DEC_ELEM not in prop.elements:
            raise TelescopeError("El telescopio no expone RA/DEC")
        self.indi.set_number(self.device, EQUATORIAL,
                             {RA_ELEM: float(ra_hours), DEC_ELEM: float(dec_degrees)})
        logger.info("Goto RA=%s DEC=%s", ra_hours, dec_degrees)

    def tracking(self, on):
        """Activa o desactiva el tracking (seguimiento de estrellas).

        Cuando el tracking está activo, la montura compensa la rotación
        de la Tierra para mantener el telescopio apuntando al mismo
        punto del cielo.

        Parameters
        ----------
        on : bool
            True para activar tracking, False para desactivar.

        Raises
        ------
        TelescopeError
            Si la montura no expone ``TELESCOPE_TRACK_STATE``.

        Examples
        --------
        >>> tel.tracking(True)   # activar seguimiento
        >>> tel.tracking(False)  # desactivar seguimiento
        """
        logger.info("Telescopio: tracking → %s", "ON" if on else "OFF")
        self._require(TRACKING)
        self.indi.set_switch(self.device, TRACKING, TRACK_ON_ELEM if on else TRACK_OFF_ELEM)

    def tracking_state(self):
        """Devuelve el estado actual del tracking.

        Returns
        -------
        str or None
            "On" si el tracking está activo, "Off" si está desactivado,
            o None si la propiedad no está disponible.

        Examples
        --------
        >>> tel.tracking_state()
        'On'
        """
        prop = self.indi.get_property(self.device, TRACKING)
        if prop is None:
            return None
        return "On" if prop.switch(TRACK_ON_ELEM) else "Off"

    def position(self):
        """Devuelve la posición actual de la montura en coordenadas celestes.

        Returns
        -------
        dict or None
            Diccionario con:

            - ``ra_hours``: float, RA en horas.
            - ``dec_degrees``: float, DEC en grados.
            - ``ra``: str, RA formateada ``HH:MM:SS``.
            - ``dec``: str, DEC formateada ``+DD:MM:SS``.
            - ``state``: str, estado de la propiedad (Ok, Busy, etc.).
            - ``slewing``: bool, True durante un goto (estado Busy).
            - ``alt`` / ``az``: float o None, grados. De ``HORIZONTAL_COORD``
              si el driver la da; si no, calculados con ``GEOGRAPHIC_COORD``.

            Devuelve None si la montura no expone ``EQUATORIAL_EOD_COORD``.

        Examples
        --------
        >>> pos = tel.position()
        >>> print(f"RA: {pos['ra']}, DEC: {pos['dec']}")
        RA: 06:30:00, DEC: +20:00:00
        """
        prop = self.indi.get_property(self.device, EQUATORIAL)
        if prop is None:
            return None
        ra = prop.value(RA_ELEM)
        dec = prop.value(DEC_ELEM)
        if ra is None or dec is None:
            return None
        alt = az = None
        hor = self.indi.get_property(self.device, HORIZONTAL)
        geo = self.indi.get_property(self.device, GEOGRAPHIC)
        if hor is not None and hor.value("ALT") is not None:
            alt, az = hor.value("ALT"), hor.value("AZ")
        # LAT=LONG=0 es la ubicación por defecto de INDI (sin configurar): con
        # ella el alt/az calculado sería falso, mejor no mostrar nada.
        elif geo is not None and geo.value("LAT") is not None and geo.value("LONG") is not None \
                and (geo.value("LAT"), geo.value("LONG")) != (0.0, 0.0):
            alt, az = _alt_az(ra, dec, geo.value("LAT"), geo.value("LONG"))
        return {
            "ra_hours": ra,
            "dec_degrees": dec,
            "ra": _fmt_ra(ra),
            "dec": _fmt_dec(dec),
            "state": prop.state,
            "slewing": prop.state == "Busy",
            "alt": round(alt, 2) if alt is not None else None,
            "az": round(az, 2) if az is not None else None,
        }

    def status(self):
        """Devuelve el estado completo de la montura para la interfaz.

        Returns
        -------
        dict
            Diccionario con:

            - ``device``: nombre del dispositivo.
            - ``connected``: bool, si está conectada.
            - ``position``: dict o None, coordenadas actuales.
            - ``rate``: list o None, tasa de slew actual.
            - ``tracking``: str o None, estado de tracking.
            - ``moving``: list, direcciones manuales activas.
            - ``message``: str, último mensaje del driver.
            - ``last_error``: str, último error.

        Examples
        --------
        >>> info = tel.status()
        >>> print(info['position']['ra'])
        06:30:00
        """
        pos = self.position()
        return {
            "device": self.device,
            "connected": self.connected,
            "position": pos,
            "rate": self.current_rate(),
            "tracking": self.tracking_state(),
            "moving": self.moving(),
            "message": self.indi.messages.get(self.device, ""),
            "last_error": self.last_error,
        }
