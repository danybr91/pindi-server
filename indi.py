"""Cliente INDI en Python puro (sin dependencias externas).

Se conecta por TCP al indiserver y habla el protocolo XML (versión 1.7).
El flujo de red se parsea de forma incremental con expat: los mensajes INDI
(una raíz XML por mensaje) llegan concatenados en el mismo socket.

Mantiene un almacén de dispositivos y propiedades (def*Vector / set*Vector)
y permite enviar comandos new*Vector. Los BLOBs (base64) se decodifican a
bytes; el streaming de video de la cámara llega como BLOB de la propiedad
CCD1 con formato ".stream_jpg".
"""

import base64
import socket
import threading
import time
import xml.parsers.expat as expat
from xml.sax.saxutils import escape, quoteattr

import config
from log import get_logger

logger = get_logger("indi")

STATE_IDLE = "Idle"
STATE_OK = "Ok"
STATE_BUSY = "Busy"
STATE_ALERT = "Alert"

_VECTOR_KINDS = {
    "defNumberVector": "number", "setNumberVector": "number", "newNumberVector": "number",
    "defSwitchVector": "switch", "setSwitchVector": "switch", "newSwitchVector": "switch",
    "defTextVector": "text", "setTextVector": "text", "newTextVector": "text",
    "defBLOBVector": "blob", "setBLOBVector": "blob", "newBLOBVector": "blob",
}


class INDIError(Exception):
    """Error de conexión o de protocolo con el servidor INDI."""


class Element:
    """Un elemento (oneNumber/oneSwitch/oneText/oneBLOB) de una propiedad."""

    __slots__ = ("name", "label", "value", "attrs")

    def __init__(self, name, value, attrs=None):
        attrs = attrs or {}
        self.name = name
        self.label = attrs.get("label", name)
        self.value = value
        self.attrs = dict(attrs)


class Property:
    """Una propiedad de un dispositivo INDI (vector de elementos)."""

    def __init__(self, device, name, kind, attrs=None):
        attrs = attrs or {}
        self.device = device
        self.name = name
        self.kind = kind  # "number" | "switch" | "text" | "blob"
        self.label = attrs.get("label", name)
        self.group = attrs.get("group", "")
        self.state = attrs.get("state", STATE_IDLE)
        self.perm = attrs.get("perm", "r")
        self.rule = attrs.get("rule", "")
        self.timeout = attrs.get("timeout", "0")
        self.timestamp = attrs.get("timestamp", "")
        self.message = attrs.get("message", "")
        self.elements = {}  # nombre -> Element (orden de llegada)

    def get(self, name):
        return self.elements.get(name)

    def value(self, name):
        elem = self.elements.get(name)
        return elem.value if elem is not None else None

    def switch(self, name):
        return self.value(name) == "On"

    def is_ok(self):
        return self.state == STATE_OK


class _MessageParser:
    """Convierte el flujo TCP (XML concatenados) en mensajes (dict).

    En lugar de mantener un parser expat incremental entre trozos (cuyo
    offset interno no es fiable cuando un documento queda partido entre
    varios recv()), se detecta el límite de cada documento raíz con un
    escaneo del buffer y cada documento se parsea con un parser expat
    nuevo y final=True.
    """

    def __init__(self, on_message):
        self._on_message = on_message
        self._buf = b""

    # --------------------------------------------------------- escaneo

    def _skip_tag(self, buf, i):
        """Salta un tag de apertura/cierre que empieza en `i` (tras '<[//]').
        Devuelve la posición tras '>' o -1 si el tag está incompleto."""
        n = len(buf)
        quote = None
        while i < n:
            c = buf[i]
            if quote is not None:
                if c == quote:
                    quote = None
            elif c in (0x22, 0x27):  # " o '
                quote = c
            elif c == 0x3E:  # >
                return i + 1
            i += 1
        return -1

    def _scan_end(self):
        """Posición (exclusiva) del fin del primer documento raíz en _buf,
        o -1 si el documento aún está incompleto."""
        buf = self._buf
        n = len(buf)
        i = 0
        depth = 0
        while i < n:
            if buf[i] != 0x3C:  # no es '<'
                i += 1
                continue
            if buf[i:i + 4] == b"<!--":
                j = buf.find(b"-->", i + 4)
                if j < 0:
                    return -1
                i = j + 3
                continue
            if buf[i:i + 9] == b"<![CDATA[":
                j = buf.find(b"]]>", i + 9)
                if j < 0:
                    return -1
                i = j + 3
                continue
            if buf[i:i + 2] == b"<?":  # instrucción de proceso
                j = buf.find(b"?>", i + 2)
                if j < 0:
                    return -1
                i = j + 2
                continue
            if buf[i:i + 2] == b"<!":  # doctype
                j = buf.find(b">", i + 2)
                if j < 0:
                    return -1
                i = j + 1
                continue
            closing = i + 1 < n and buf[i + 1] == 0x2F
            end = self._skip_tag(buf, i + (2 if closing else 1))
            if end < 0:
                return -1
            if closing:
                depth -= 1
                if depth == 0:
                    return end  # el documento raíz terminó
            elif end >= 2 and buf[end - 2] == 0x2F:  # autocierre "<x/>"
                if depth == 0:
                    return end
            else:
                depth += 1
            i = end
        return -1

    # --------------------------------------------------------- emisión

    def _parse_doc(self, doc):
        """Parsea un documento XML completo y emite el mensaje raíz."""
        root = {}
        stack = []
        p = expat.ParserCreate()

        def start(name, attrs):
            node = {"name": name, "attrs": dict(attrs), "children": [], "text": ""}
            if stack:
                stack[-1]["children"].append(node)
            else:
                root.clear()
                root.update(node)
            stack.append(node)

        def end(name):
            if stack:
                stack.pop()

        def char(data):
            if stack:
                stack[-1]["text"] += data

        p.StartElementHandler = start
        p.EndElementHandler = end
        p.CharacterDataHandler = char
        try:
            p.Parse(doc, True)
        except expat.ExpatError as exc:
            logger.warning("Mensaje INDI malformado ignorado: %s", exc)
            return
        if root:
            try:
                self._on_message(root)
            except Exception:
                logger.exception("Error al procesar mensaje INDI")

    def feed(self, data):
        if not data:
            return
        self._buf += data
        while True:
            end = self._scan_end()
            if end < 0:
                return  # documento incompleto: esperar más datos
            doc = self._buf[:end]
            self._buf = self._buf[end:]
            self._parse_doc(doc)


class INDIClient:
    """Cliente INDI conectado en segundo plano con reconexión automática."""

    def __init__(self, host=None, port=None, connect_timeout=None, reconnect_delay=None):
        self.host = host or config.INDI_HOST
        self.port = port or config.INDI_PORT
        self.connect_timeout = connect_timeout or config.INDI_CONNECT_TIMEOUT
        self.reconnect_delay = (reconnect_delay if reconnect_delay is not None
                                else config.INDI_RECONNECT_DELAY)

        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self.devices = {}    # device -> {propname: Property}
        self.messages = {}   # device -> último mensaje de texto del driver

        self.connected = False
        self.last_error = ""
        self._property_listeners = []  # callables(device, prop)
        self._message_listeners = []   # callables(device, text)

        self._sock = None
        self._parser = None
        self._stop = threading.Event()
        self._thread = None
        self._last_activity = 0.0

    # ----------------------------------------------------------- arranque

    def start(self):
        if self._thread and self._thread.is_alive():
            return self
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="indi-client", daemon=True)
        self._thread.start()
        return self

    def add_property_listener(self, callback):
        self._property_listeners.append(callback)

    def add_message_listener(self, callback):
        self._message_listeners.append(callback)

    def stop(self):
        self._stop.set()
        with self._lock:
            sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        if self._thread:
            self._thread.join(timeout=2)
        self.connected = False

    # ------------------------------------------------------------- bucle

    def _run(self):
        while not self._stop.is_set():
            try:
                self._connect()
            except (OSError, INDIError) as exc:
                self.connected = False
                self.last_error = str(exc)
                logger.warning("No se pudo conectar a INDI en %s:%s: %s",
                               self.host, self.port, exc)
                self._sleep_reconnect()
                continue
            self._read_loop()
            self._disconnect()

    def _connect(self):
        sock = socket.create_connection((self.host, self.port),
                                        timeout=self.connect_timeout)
        sock.settimeout(10.0)
        self._sock = sock
        self.connected = True
        self.last_error = ""
        self._last_activity = time.time()
        logger.info("Conectado al servidor INDI en %s:%s", self.host, self.port)
        self._parser = _MessageParser(self._handle_message)
        self._send_raw(b'<getProperties version="1.7"/>')

    def _read_loop(self):
        while not self._stop.is_set():
            try:
                data = self._sock.recv(65536)
            except socket.timeout:
                if time.time() - self._last_activity > 60:
                    logger.warning("INDI sin actividad durante 60s; reconectando")
                    break
                continue
            except OSError:
                break
            if not data:
                break
            self._parser.feed(data)
            if time.time() - self._last_activity > 60:
                # llegan datos pero el parser no emite mensajes: atascado
                logger.warning("INDI sin mensajes procesados durante 60s; reconectando")
                break

    def _disconnect(self):
        with self._lock:
            self.connected = False
            sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        logger.info("Desconectado del servidor INDI")
        self._sleep_reconnect()

    def _sleep_reconnect(self):
        if not self._stop.is_set():
            self._stop.wait(self.reconnect_delay)

    # --------------------------------------------------------- recepción

    def _handle_message(self, msg):
        self._last_activity = time.time()
        root = msg["name"]
        attrs = msg["attrs"]
        if root == "message":
            self._handle_driver_message(attrs)
            return
        if root == "delProperty":
            self._handle_del(attrs)
            return
        kind = _VECTOR_KINDS.get(root)
        if kind is not None:
            self._handle_vector(kind, msg)
            return
        # Loguear mensajes INDI no reconocidos
        logger.debug("INDI msg desconocido: <%s> %s", root, " ".join(
            '%s="%s"' % (k, v) for k, v in attrs.items()))

    def _handle_vector(self, kind, msg):
        attrs = msg["attrs"]
        device = attrs.get("device", "")
        name = attrs.get("name", "")
        if not device or not name:
            return
        with self._cond:
            dev = self.devices.setdefault(device, {})
            prop = dev.get(name)
            if prop is None:
                prop = Property(device, name, kind, attrs)
                dev[name] = prop
                logger.info("[%s] Nueva propiedad: %s/%s (%s)", device, name, kind, prop.group or "sin grupo")
            prop.kind = kind
            prop.label = attrs.get("label", prop.label)
            prop.group = attrs.get("group", prop.group)
            prop.perm = attrs.get("perm", prop.perm)
            prop.rule = attrs.get("rule", prop.rule)
            prop.timeout = attrs.get("timeout", prop.timeout)
            prop.message = attrs.get("message", prop.message)
            if attrs.get("timestamp"):
                prop.timestamp = attrs["timestamp"]
            old_state = prop.state
            if attrs.get("state"):
                prop.state = attrs["state"]
            if prop.state != old_state:
                logger.info("[%s] %s → estado: %s", device, name, prop.state)
            for child in msg["children"]:
                cname = child["attrs"].get("name", "")
                if not cname:
                    continue
                value = self._coerce(kind, child)
                elem = prop.elements.get(cname)
                if elem is None:
                    elem = prop.elements[cname] = Element(cname, value, child["attrs"])
                    logger.debug("[%s] %s.%s = %r", device, name, cname, value)
                else:
                    old_value = elem.value
                    elem.value = value
                    elem.attrs.update(child["attrs"])
                    if value != old_value:
                        logger.debug("[%s] %s.%s: %r → %r", device, name, cname, old_value, value)
            self._cond.notify_all()
        for listener in self._property_listeners:
            try:
                listener(device, prop)
            except Exception:
                logger.exception("Error en listener de propiedades")

    @staticmethod
    def _coerce(kind, child):
        text = child["text"].strip()
        if kind == "number":
            try:
                return float(text)
            except ValueError:
                return 0.0
        if kind == "switch":
            return text or "Off"
        if kind == "text":
            return text
        if kind == "blob":
            if not text:
                return b""
            try:
                return base64.b64decode(text)
            except Exception:
                logger.exception("BLOB base64 inválido en '%s'",
                                 child["attrs"].get("name", "?"))
                return b""
        return text

    def _handle_del(self, attrs):
        device = attrs.get("device", "")
        name = attrs.get("name", "*")
        with self._cond:
            dev = self.devices.get(device)
            if dev is None:
                return
            if name in (None, "", "*"):
                self.devices.pop(device, None)
            else:
                dev.pop(name, None)
            self._cond.notify_all()

    def _handle_driver_message(self, attrs):
        device = attrs.get("device", "")
        text = attrs.get("message", "")
        with self._lock:
            self.messages[device] = text
        logger.debug("INDI[%s]: %s", device or "*", text)
        for listener in self._message_listeners:
            try:
                listener(device, text)
            except Exception:
                logger.exception("Error en listener de mensajes")

    # --------------------------------------------------------- consultas

    def get_property(self, device, name):
        with self._lock:
            dev = self.devices.get(device)
            return dev.get(name) if dev else None

    def list_devices(self):
        with self._lock:
            return sorted(self.devices)

    def wait_property(self, device, name, state=None, timeout=None):
        """Espera hasta que la propiedad exista (y opcionalmente tenga un estado).

        Devuelve la propiedad si coincide con el estado pedido, o None si
        expira el timeout sin llegar al estado deseado.
        """
        deadline = time.monotonic() + (timeout if timeout is not None
                                       else config.INDI_CONNECT_TIMEOUT)
        with self._cond:
            while True:
                prop = self.get_property(device, name)
                if prop is not None and (state is None or prop.state == state):
                    return prop
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None if state else prop
                self._cond.wait(remaining)

    # ------------------------------------------------------------ envío

    def _send_raw(self, data):
        with self._lock:
            sock = self._sock
        if sock is None:
            raise INDIError("No conectado al servidor INDI")
        try:
            sock.sendall(data)
        except OSError as exc:
            self.connected = False
            raise INDIError("Error al enviar al servidor INDI: %s" % exc) from exc

    def get_properties(self):
        self._send_raw(b'<getProperties version="1.7"/>')

    def enable_blob(self, device="*", name="*", mode="Also"):
        logger.info("INDI → enableBLOB: device=%s name=%s mode=%s", device, name, mode)
        self._send_raw(
            ('<enableBLOB device=%s name=%s>%s</enableBLOB>'
             % (quoteattr(device), quoteattr(name), escape(mode))).encode())

    def set_switch(self, device, name, values):
        """values: dict {nombre: On/Off} o un nombre (str) que se pone a On."""
        if isinstance(values, str):
            values = {values: "On"}
        items = "".join(
            '<oneSwitch name=%s>%s</oneSwitch>' % (
                quoteattr(n), "On" if v in (True, "On", 1) else "Off")
            for n, v in values.items())
        logger.info("INDI → set_switch: %s/%s → %s", device, name,
                     " ".join('%s=%s' % (k, v) for k, v in values.items()))
        self._send_raw(
            ('<newSwitchVector device=%s name=%s>%s</newSwitchVector>'
             % (quoteattr(device), quoteattr(name), items)).encode())

    def set_number(self, device, name, values):
        items = "".join(
            '<oneNumber name=%s>%r</oneNumber>' % (quoteattr(n), float(v))
            for n, v in values.items())
        logger.info("INDI → set_number: %s/%s → %s", device, name,
                     " ".join('%s=%s' % (k, v) for k, v in values.items()))
        self._send_raw(
            ('<newNumberVector device=%s name=%s>%s</newNumberVector>'
             % (quoteattr(device), quoteattr(name), items)).encode())

    def set_text(self, device, name, values):
        items = "".join(
            '<oneText name=%s>%s</oneText>' % (quoteattr(n), escape(str(v)))
            for n, v in values.items())
        logger.info("INDI → set_text: %s/%s → %s", device, name,
                     " ".join('%s=%s' % (k, v) for k, v in values.items()))
        self._send_raw(
            ('<newTextVector device=%s name=%s>%s</newTextVector>'
             % (quoteattr(device), quoteattr(name), items)).encode())

    def set_blob(self, device, name, values):
        items = "".join(
            '<oneBLOB name=%s size="%d">%s</oneBLOB>' % (
                quoteattr(n), len(v), base64.b64encode(v).decode())
            for n, v in values.items())
        self._send_raw(
            ('<newBLOBVector device=%s name=%s>%s</newBLOBVector>'
             % (quoteattr(device), quoteattr(name), items)).encode())
