"""Cliente INDI en Python puro (sin dependencias externas).

INDI (Instrument Neutral Distributed Interface) es un protocolo estándar
en astronomía para controlar instrumentos: cámaras CCD, monturas, focuser,
filtros, etc. La comunicación se hace por TCP (puerto 7624 por defecto)
usando XML.

**Conceptos clave del protocolo:**

- **indiserver**: Proceso servidor que se comunica directamente con el
  hardware (drivers). Este módulo se conecta a indiserver como cliente.
- **Dispositivo** (device): Un instrumento físico (ej: "ZWO ASI294").
- **Propiedad** (property/vector): Un parámetro del dispositivo
  (ej: "CCD_EXPOSURE" para la exposición de la cámara).
- **Elemento**: Un valor individual dentro de una propiedad. Las
  propiedades pueden tener múltiples elementos (ej: una propiedad
  "CCD_FRAME" puede tener "WIDTH" y "HEIGHT").
- **BLOB** (Binary Large Object): Datos binarios que viajan por INDI,
  como imágenes JPEG de video o archivos FITS de capturas.

**Flujo de datos:**

1. Al conectar, el cliente envía ``<getProperties version="1.7"/>`` para
   solicitar el estado actual de todos los dispositivos.
2. El servidor responde con mensajes ``def*Vector`` (definir propiedad)
   que describen las propiedades disponibles.
3. Cuando cambia un valor, el servidor envía ``set*Vector`` (actualizar).
4. Para enviar comandos, el cliente envía ``new*Vector`` (establecer).
5. Los BLOBs (imágenes) se decodifican de base64 a bytes.

**Almacén de datos:**

El cliente mantiene un diccionario ``devices`` con la estructura::

    {
        "ZWO ASI294": {
            "CCD_EXPOSURE": Property(kind="number", elements={"CCD_EXPOSURE_VALUE": Element(0.1)}),
            "CCD1": Property(kind="blob", elements={"CCD1": Element(bytes)}),
        }
    }

**Hilos:**

``INDIClient`` corre en un daemon thread con reconexión automática.
Se usa ``threading.RLock`` + ``Condition`` para sincronizar el acceso
al almacén de propiedades entre el hilo de red y el hilo principal.

Examples
--------
Uso básico del cliente::

    from indi import INDIClient

    client = INDIClient(host="127.0.0.1", port=7624)
    client.start()

    # Esperar a que haya dispositivos
    client.wait_property("CCD Simulator", "CONNECTION", timeout=5.0)

    # Consultar una propiedad
    prop = client.get_property("CCD Simulator", "CCD_EXPOSURE")
    print(prop.value("CCD_EXPOSURE_VALUE"))  # 0.1

    # Enviar un comando
    client.set_number("CCD Simulator", "CCD_EXPOSURE", {"CCD_EXPOSURE_VALUE": 2.0})

    client.stop()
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
"""str: Estado de una propiedad: inactiva, sin cambios recientes."""

STATE_OK = "Ok"
"""str: Estado de una propiedad: operación completada correctamente."""

STATE_BUSY = "Busy"
"""str: Estado de una propiedad: procesando (ej: exposición en curso)."""

STATE_ALERT = "Alert"
"""str: Estado de una propiedad: error o condición de advertencia."""

_VECTOR_KINDS = {
    "defNumberVector": "number", "setNumberVector": "number", "newNumberVector": "number",
    "defSwitchVector": "switch", "setSwitchVector": "switch", "newSwitchVector": "switch",
    "defTextVector": "text", "setTextVector": "text", "newTextVector": "text",
    "defBLOBVector": "blob", "setBLOBVector": "blob", "newBLOBVector": "blob",
}
"""dict: Mapa de nombres de tags INDI a tipos de propiedad.

INDI usa prefijos para indicar la acción:
- ``def*Vector``: definir una propiedad (el servidor la anuncia).
- ``set*Vector``: actualizar una propiedad (el servidor notifica cambios).
- ``new*Vector``: enviar un comando (el cliente establece valores).

Los sufijos indican el tipo: Number, Switch, Text, BLOB.
"""


class INDIError(Exception):
    """Error de conexión o de protocolo con el servidor INDI.

    Se lanza cuando:
    - No se puede conectar al servidor INDI.
    - Se pierde la conexión durante la comunicación.
    - Se detecta un error de protocolo.

    Examples
    --------
    >>> raise INDIError("No conectado al servidor INDI")
    Traceback (most recent call last):
        ...
    indi.INDIError: No conectado al servidor INDI
    """


class Element:
    """Un elemento (valor individual) de una propiedad INDI.

    Cada propiedad puede contener múltiples elementos. Por ejemplo,
    la propiedad ``CCD_FRAME`` tiene elementos ``WIDTH`` y ``HEIGHT``.

    Los elementos se almacenan en ``Property.elements`` como un
    diccionario nombre -> Element.

    Parameters
    ----------
    name : str
        Nombre del elemento (ej: "WIDTH", "CCD_EXPOSURE_VALUE").
    value : any
        Valor actual. El tipo depende del tipo de propiedad:
        - number: float (ej: 0.1, 1920.0)
        - switch: str "On" o "Off"
        - text: str (ej: "MJPEG")
        - blob: bytes (datos binarios, ej: imagen JPEG)
    attrs : dict, optional
        Atributos XML del elemento. Puede contener ``label`` (nombre
        legible), ``min``, ``max``, ``step`` (rango para numéricos).

    Attributes
    ----------
    name : str
        Nombre del elemento.
    label : str
        Nombre legible para la interfaz. Si no se proporciona, usa ``name``.
    value : any
        Valor actual del elemento.
    attrs : dict
        Atributos XML originales (min, max, step, format, etc.).

    Examples
    --------
    >>> elem = Element("WIDTH", 1920.0, {"min": "320", "max": "3840", "label": "Ancho"})
    >>> elem.name
    'WIDTH'
    >>> elem.value
    1920.0
    >>> elem.attrs["min"]
    '320'
    """

    __slots__ = ("name", "label", "value", "attrs")

    def __init__(self, name, value, attrs=None):
        attrs = attrs or {}
        self.name = name
        self.label = attrs.get("label", name)
        self.value = value
        self.attrs = dict(attrs)


class Property:
    """Una propiedad (vector) de un dispositivo INDI.

    En INDI, una propiedad es un grupo de elementos relacionados.
    Por ejemplo, ``CCD_EXPOSURE`` es una propiedad numérica con un
    elemento ``CCD_EXPOSURE_VALUE`` que contiene el tiempo de exposición.

    Las propiedades tienen un ``kind`` (tipo) que determina el tipo
    de sus elementos:

    - ``number``: valores numéricos (float). Ej: exposición, gain.
    - ``switch``: interruptores On/Off. Ej: conectar/desconectar.
    - ``text``: cadenas de texto. Ej: nombre de archivo.
    - ``blob``: datos binarios. Ej: imágenes JPEG, archivos FITS.

    Parameters
    ----------
    device : str
        Nombre del dispositivo al que pertenece.
    name : str
        Nombre de la propiedad (ej: "CCD_EXPOSURE").
    kind : str
        Tipo de propiedad: "number", "switch", "text" o "blob".
    attrs : dict, optional
        Atributos XML de la propiedad. Puede contener ``label``,
        ``group``, ``state``, ``perm``, ``rule``, ``timeout``,
        ``timestamp``, ``message``.

    Attributes
    ----------
    device : str
        Nombre del dispositivo.
    name : str
        Nombre de la propiedad.
    kind : str
        Tipo de propiedad.
    label : str
        Nombre legible para la interfaz.
    group : str
        Grupo al que pertenece (para organizar en la UI).
    state : str
        Estado actual: "Idle", "Ok", "Busy" o "Alert".
    perm : str
        Permisos: "r" (solo lectura), "rw" (lectura/escritura).
    rule : str
        Regla para switches: "OneOfMany", "AtMostOne", "AnyOfMany".
    timeout : str
        Timeout en milisegundos (0 = sin timeout).
    timestamp : str
        Última marca de tiempo del servidor.
    message : str
        Mensaje del driver (ej: errores, info).
    elements : dict
        Diccionario nombre -> Element con los valores actuales.

    Examples
    --------
    >>> prop = Property("CCD Simulator", "CCD_EXPOSURE", "number",
    ...                 {"label": "Exposición", "state": "Ok", "perm": "rw"})
    >>> prop.state
    'Ok'
    >>> prop.is_ok()
    True
    >>> prop.get("CCD_EXPOSURE_VALUE")  # None si no existe aún
    """

    def __init__(self, device, name, kind, attrs=None):
        attrs = attrs or {}
        self.device = device
        self.name = name
        self.kind = kind
        self.label = attrs.get("label", name)
        self.group = attrs.get("group", "")
        self.state = attrs.get("state", STATE_IDLE)
        self.perm = attrs.get("perm", "r")
        self.rule = attrs.get("rule", "")
        self.timeout = attrs.get("timeout", "0")
        self.timestamp = attrs.get("timestamp", "")
        self.message = attrs.get("message", "")
        self.elements = {}

    def get(self, name):
        """Devuelve un elemento por nombre, o None si no existe.

        Parameters
        ----------
        name : str
            Nombre del elemento a buscar.

        Returns
        -------
        Element or None
            El elemento solicitado, o None si no existe.

        Examples
        --------
        >>> prop = Property("dev", "PROP", "number")
        >>> prop.elements["WIDTH"] = Element("WIDTH", 1920.0)
        >>> prop.get("WIDTH").value
        1920.0
        >>> prop.get("HEIGHT")  # None
        """
        return self.elements.get(name)

    def value(self, name):
        """Devuelve el valor de un elemento, o None si no existe.

        Es un atajo para ``prop.get(name).value``.

        Parameters
        ----------
        name : str
            Nombre del elemento.

        Returns
        -------
        any or None
            El valor del elemento, o None si no existe.

        Examples
        --------
        >>> prop = Property("dev", "PROP", "number")
        >>> prop.elements["GAIN"] = Element("GAIN", 100.0)
        >>> prop.value("GAIN")
        100.0
        >>> prop.value("OFFSET")  # None
        """
        elem = self.elements.get(name)
        return elem.value if elem is not None else None

    def switch(self, name):
        """Devuelve True si un elemento switch está en "On".

        Útil para consultar el estado de interruptores como
        ``CONNECTION`` > ``CONNECT`` o ``CCD_VIDEO_STREAM`` > ``STREAM_ON``.

        Parameters
        ----------
        name : str
            Nombre del elemento switch.

        Returns
        -------
        bool
            True si el valor es "On", False en cualquier otro caso
            (incluyendo "Off" o si el elemento no existe).

        Examples
        --------
        >>> prop = Property("dev", "CONNECTION", "switch")
        >>> prop.elements["CONNECT"] = Element("CONNECT", "On")
        >>> prop.switch("CONNECT")
        True
        >>> prop.elements["DISCONNECT"] = Element("DISCONNECT", "Off")
        >>> prop.switch("DISCONNECT")
        False
        """
        return self.value(name) == "On"

    def is_ok(self):
        """Devuelve True si la propiedad está en estado "Ok".

        El estado "Ok" indica que la última operación se completó
        correctamente. "Busy" significa que está procesando, "Alert"
        indica error, e "Idle" es inactivo.

        Returns
        -------
        bool
            True si el estado es "Ok".

        Examples
        --------
        >>> prop = Property("dev", "PROP", "number", {"state": "Ok"})
        >>> prop.is_ok()
        True
        >>> prop.state = "Busy"
        >>> prop.is_ok()
        False
        """
        return self.state == STATE_OK


class _MessageParser:
    """Parser incremental de mensajes INDI (XML concatenados en TCP).

    El servidor INDI envía múltiples documentos XML concatenados en el
    mismo socket TCP. Cada documento es una raíz XML completa (ej:
    ``<defNumberVector>...</defNumberVector>``).

    El problema es que los documentos pueden llegar partidos entre
    varios ``recv()``. Este parser resuelve esto escaneando el buffer
    para encontrar los límites de cada documento raíz, y parseando
    cada documento completo con un parser expat nuevo y ``final=True``.

    **Algoritmo:**

    1. Acumula datos en ``_buf``.
    2. Escanea ``_buf`` buscando el cierre de la raíz XML (depth=0).
       El escaneo salta directamente de ``<`` en ``<`` y se reanuda donde
       se quedó en el ``feed()`` anterior, así un BLOB de varios MB
       (base64, sin ``<``) se recorre una sola vez y a velocidad de C.
    3. Extrae el documento completo y lo parsea con expat.
    4. Emite el mensaje procesado a ``_on_message``.
    5. Repite hasta que no haya documentos completos en el buffer.

    Parameters
    ----------
    on_message : callable
        Callback que recibe cada mensaje parseado como un dict con:
        - ``name``: nombre del tag raíz (ej: "defNumberVector").
        - ``attrs``: dict de atributos XML.
        - ``children``: lista de tags hijos parseados.

    Notes
    -----
    Se ignora el contenido de comentarios XML (``<!-- -->``), CDATA
    (``<![CDATA[...]]>``), instrucciones de proceso (``<?...?>``) y
    doctypes (``<!DOCTYPE>``).

    Examples
    --------
    >>> def on_msg(msg):
    ...     print(msg["name"], msg["attrs"])
    >>> parser = _MessageParser(on_msg)
    >>> parser.feed(b'<defNumberVector device="CCD" name="EXPOSURE">')
    >>> parser.feed(b'<oneNumber name="VALUE">0.5</oneNumber>')
    >>> parser.feed(b'</defNumberVector>')
    defNumberVector {'device': 'CCD', 'name': 'EXPOSURE'}
    """

    def __init__(self, on_message):
        self._on_message = on_message
        # bytearray y no bytes: "+=" sobre bytes crea un objeto nuevo y copia
        # todo el buffer en cada recv(); bytearray crece en su sitio.
        self._buf = bytearray()
        # Estado del escaneo para reanudarlo en el siguiente feed() en vez
        # de volver a recorrer desde el principio (ver _scan_end).
        self._pos = 0      # hasta dónde se ha escaneado ya
        self._depth = 0    # profundidad de etiquetas abiertas en _pos
        self._start = 0    # inicio de la etiqueta raíz del documento actual

    def _skip_tag(self, buf, i):
        """Salta un tag XML que empieza en ``i`` (tras '<' o '</').

        Parameters
        ----------
        buf : bytes
            Buffer completo.
        i : int
            Posición inicial (después de '<' o '</').

        Returns
        -------
        int
            Posición después del '>', o -1 si el tag está incompleto.
        """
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
        """Posición del fin del primer documento raíz en ``_buf``.

        Returns
        -------
        int
            Posición (exclusiva) del fin del documento raíz, o -1 si
            el documento aún está incompleto. En ese caso se guarda la
            posición y la profundidad para reanudar en el próximo ``feed()``.
            El inicio de la etiqueta raíz queda en ``self._start`` (así se
            descartan comentarios o declaraciones entre documentos).
        """
        # OPTIMIZACIÓN: un FITS de 2,6 MB llega como ~3,5 MB de base64 en
        # trozos de 64 KB. Recorrerlo byte a byte en Python, y desde el
        # principio en cada feed(), tiene coste cuadrático (minutos en la
        # Raspberry Pi, con el hilo INDI y el vídeo bloqueados). Por eso:
        #   1. se salta de '<' en '<' con bytearray.find(), que está en C; el
        #      base64 no contiene '<', así que un BLOB entero se salta de golpe;
        #   2. se reanuda donde se quedó el feed() anterior (_pos/_depth), de
        #      modo que cada byte se examina una sola vez.
        # Así ese FITS se procesa en 0,22 s en la Pi (0,01 s en un PC).
        buf = self._buf
        n = len(buf)
        i = self._pos
        depth = self._depth
        while True:
            i = buf.find(b"<", i)
            if i < 0:
                # Nada más que escanear: todo lo que queda es texto (p. ej. un
                # BLOB a medias). La próxima vez se sigue desde el final.
                self._pos, self._depth = n, depth
                return -1
            # Comentarios, CDATA, instrucciones de proceso y declaraciones no
            # cuentan como etiquetas; se saltan enteros. -2 = incompleto.
            end = -1
            for opener, closer in ((b"<!--", b"-->"), (b"<![CDATA[", b"]]>"),
                                   (b"<?", b"?>"), (b"<!", b">")):
                if buf.startswith(opener, i):
                    j = buf.find(closer, i + len(opener))
                    end = j + len(closer) if j >= 0 else -2
                    break
            if end == -2:
                break
            if end >= 0:
                i = end
                continue
            closing = i + 1 < n and buf[i + 1] == 0x2F
            end = self._skip_tag(buf, i + (2 if closing else 1))
            if end < 0:
                # Etiqueta cortada entre dos recv(): se reanudará desde su '<'.
                break
            if depth == 0 and not closing:
                # Etiqueta raíz: el documento empieza aquí, no en _buf[0]. Así
                # un comentario o "<?xml?>" entre documentos no se pega al
                # siguiente (expat lo rechazaría).
                self._start = i
            if closing:
                depth -= 1
                if depth == 0:
                    return end
            elif buf[end - 2] == 0x2F:  # autocierre "<x/>"
                if depth == 0:
                    return end
            else:
                depth += 1
            i = end
        self._pos, self._depth = i, depth
        return -1

    def _parse_doc(self, doc):
        """Parsea un documento XML completo y emite el mensaje raíz.

        Parameters
        ----------
        doc : bytes
            Documento XML completo (sin partidos).
        """
        root = []
        stack = []
        p = expat.ParserCreate()
        # Sin buffer_text, expat entrega el texto de un BLOB en miles de
        # trozos pequeños (una llamada a char() por trozo).
        p.buffer_text = True

        def start(name, attrs):
            # El texto se acumula en una lista y se une al cerrar la etiqueta:
            # concatenar str con "+=" dentro de un dict copia el texto entero
            # en cada trozo (coste cuadrático con BLOBs de varios MB).
            node = {"name": name, "attrs": dict(attrs), "children": [], "text": []}
            if stack:
                stack[-1]["children"].append(node)
            else:
                root[:] = [node]
            stack.append(node)

        def end(name):
            if stack:
                node = stack.pop()
                node["text"] = "".join(node["text"])

        def char(data):
            if stack:
                stack[-1]["text"].append(data)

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
                self._on_message(root[0])
            except Exception:
                logger.exception("Error al procesar mensaje INDI")

    def feed(self, data):
        """Alimenta el parser con datos del socket.

        Acumula los datos en el buffer interno y procesa todos los
        documentos completos que se puedan extraer. Los datos
        incompletos se quedan en el buffer para el siguiente ``feed()``.

        Parameters
        ----------
        data : bytes
            Datos del socket TCP. Puede ser cualquier tamaño.

        Examples
        --------
        >>> parser = _MessageParser(callback)
        >>> parser.feed(b'<defNumberVector device="CCD" name="EXP">')
        #.buffer interno tiene datos incompletos, espera más
        >>> parser.feed(b'<oneNumber name="V">1.0</oneNumber></defNumberVector>')
        # Se parsea el documento completo y se emite
        """
        if not data:
            return
        self._buf += data
        while True:
            end = self._scan_end()
            if end < 0:
                return  # documento incompleto: esperar más datos
            doc = bytes(self._buf[self._start:end])
            # "del" recorta el bytearray en su sitio (sin crear otro buffer);
            # el escaneo del siguiente documento empieza de cero.
            del self._buf[:end]
            self._pos = self._depth = self._start = 0
            # Cada documento se parsea con un expat nuevo: un mensaje
            # malformado se descarta sin romper los siguientes.
            self._parse_doc(doc)


TELESCOPE_INTERFACE = 1
"""int: Bit de ``DRIVER_INFO.DRIVER_INTERFACE`` de las monturas."""

CCD_INTERFACE = 2
"""int: Bit de ``DRIVER_INFO.DRIVER_INTERFACE`` de las cámaras."""


def driver_interface(props):
    """Máscara de interfaces que anuncia un driver (0 si no la da).

    ``DRIVER_INFO`` es estándar y llega antes de conectar el dispositivo,
    cuando aún no existen propiedades como ``CCD1`` o las coordenadas: es
    la forma de saber qué es un dispositivo sin depender de su nombre.

    Parameters
    ----------
    props : dict[str, Property]
        Propiedades del dispositivo (``INDIClient.properties(device)``).
    """
    info = props.get("DRIVER_INFO")
    elem = info.get("DRIVER_INTERFACE") if info is not None else None
    try:
        return int(elem.value) if elem is not None else 0
    except (TypeError, ValueError):
        return 0


class INDIClient:
    """Cliente INDI conectado en segundo plano con reconexión automática.

    Gestiona la conexión TCP al servidor INDI, parsea los mensajes
    recibidos, mantiene un almacén actualizado de dispositivos y
    propiedades, y permite enviar comandos.

    Características principales:

    - **Reconexión automática**: si se pierde la conexión, intenta
      reconectar después de ``reconnect_delay`` segundos.
    - **Thread-safe**: el almacén de propiedades se accede con un
      ``RLock`` para seguridad de hilos.
    - **Listeners**: permite registrar callbacks que se ejecutan cuando
      cambia una propiedad o llega un mensaje del driver.
    - **BLOB handling**: los datos binarios (imágenes) se decodifican
      automáticamente de base64 a bytes.

    Parameters
    ----------
    host : str, optional
        Dirección del servidor INDI. Por defecto ``config.INDI_HOST``.
    port : int, optional
        Puerto TCP del servidor. Por defecto ``config.INDI_PORT``.
    connect_timeout : float, optional
        Timeout de conexión en segundos. Por defecto ``config.INDI_CONNECT_TIMEOUT``.
    reconnect_delay : float, optional
        Pausa entre reconexiones en segundos. Por defecto ``config.INDI_RECONNECT_DELAY``.

    Attributes
    ----------
    devices : dict
        Almacén de dispositivos y propiedades. Estructura::

            {device_name: {prop_name: Property}}
    messages : dict
        Último mensaje de texto de cada dispositivo.
    connected : bool
        True si hay conexión activa al servidor INDI.
    last_error : str
        Último error de conexión (cadena vacía si no hay error).

    Examples
    --------
    >>> client = INDIClient()
    >>> client.start()
    >>> # Esperar a que el servidor tenga dispositivos
    >>> client.wait_property("CCD Simulator", "CONNECTION", timeout=10.0)
    >>> prop = client.get_property("CCD Simulator", "CCD_EXPOSURE")
    >>> client.stop()
    """

    def __init__(self, host=None, port=None, connect_timeout=None, reconnect_delay=None):
        self.host = host or config.INDI_HOST
        self.port = port or config.INDI_PORT
        self.connect_timeout = connect_timeout or config.INDI_CONNECT_TIMEOUT
        self.reconnect_delay = (reconnect_delay if reconnect_delay is not None
                                else config.INDI_RECONNECT_DELAY)

        # Un único lock protege el almacén. Condition permite que otros hilos
        # esperen cambios (wait_property/wait_change) sin sondear con sleep:
        # el hilo de red les avisa con notify_all() al llegar cada mensaje.
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self.devices = {}
        self.messages = {}
        # Contador de cambios (sin contar BLOBs de video): el canal SSE de la
        # web espera a que cambie en vez de recalcular el estado en bucle.
        self.version = 0

        self.connected = False
        self.last_error = ""
        self._property_listeners = []
        self._message_listeners = []

        self._sock = None
        self._parser = None
        self._stop = threading.Event()
        self._thread = None
        # enableBLOB registrados, para re-enviarlos tras una reconexión.
        self._blob_modes = {}

    # ----------------------------------------------------------- arranque

    def start(self):
        """Inicia el cliente en un daemon thread.

        El thread ejecuta ``_run()`` que gestiona la conexión, el loop
        de lectura y la reconexión automática. El thread se marca como
        daemon para que no bloquee la salida de la aplicación.

        Returns
        -------
        INDIClient
            Self, para permitir encadenamiento: ``client = INDIClient().start()``

        Examples
        --------
        >>> client = INDIClient().start()
        >>> # El cliente está conectándose en segundo plano
        >>> client.stop()
        """
        if self._thread and self._thread.is_alive():
            return self
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="indi-client", daemon=True)
        self._thread.start()
        return self

    def add_property_listener(self, callback):
        """Registra un callback que se ejecuta cuando cambia una propiedad.

        Parameters
        ----------
        callback : callable
            Función con firma ``callback(device: str, prop: Property)``.
            Se llama después de cada ``set*Vector`` o ``def*Vector``.

        Examples
        --------
        >>> def on_change(device, prop):
        ...     print(f"Propiedad cambiada: {device}/{prop.name}")
        >>> client.add_property_listener(on_change)
        """
        self._property_listeners.append(callback)

    def add_message_listener(self, callback):
        """Registra un callback que se ejecuta cuando llega un mensaje del driver.

        Parameters
        ----------
        callback : callable
            Función con firma ``callback(device: str, text: str)``.

        Examples
        --------
        >>> def on_msg(device, text):
        ...     print(f"Driver[{device}]: {text}")
        >>> client.add_message_listener(on_msg)
        """
        self._message_listeners.append(callback)

    def stop(self):
        """Detiene el cliente y cierra la conexión.

        Señala al thread de background que se detenga, cierra el socket
        y espera a que el thread termine (máximo 2 segundos).

        Examples
        --------
        >>> client = INDIClient().start()
        >>> # ... usar el cliente ...
        >>> client.stop()
        """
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
        """Loop principal del cliente: conecta, lee y reconecta.

        Se ejecuta en el daemon thread. En cada iteración:
        1. Intenta conectar al servidor INDI.
        2. Si falla, espera ``reconnect_delay`` segundos y reintenta.
        3. Si conecta, entra en ``_read_loop()``.
        4. Cuando ``_read_loop()`` termina (desconexión o error),
           cierra la conexión y repite desde el paso 1.
        """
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
        """Establece la conexión TCP al servidor INDI.

        Crea un socket TCP con timeout y keepalive, envía
        ``<getProperties>`` para solicitar el estado actual de todos los
        dispositivos, y crea un nuevo parser de mensajes.

        indiserver guarda la configuración de BLOBs por conexión de
        cliente, así que tras una reconexión se re-envían los
        ``enableBLOB`` registrados previamente; si no, el video se cortaría.

        Raises
        ------
        OSError
            Si no se puede establecer la conexión TCP.
        INDIError
            Si ocurre un error durante el handshake inicial.
        """
        sock = socket.create_connection((self.host, self.port),
                                        timeout=self.connect_timeout)
        # Timeout corto solo para poder comprobar _stop; no es un límite de
        # inactividad (un indiserver sin dispositivos activos puede estar
        # callado mucho tiempo y eso es normal). Las caídas de red silenciosas
        # las detecta el keepalive de TCP.
        sock.settimeout(1.0)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        self._parser = _MessageParser(self._handle_message)
        with self._lock:
            self._sock = sock
            blobs = list(self._blob_modes.items())
        self.connected = True
        self.last_error = ""
        logger.info("Conectado al servidor INDI en %s:%s", self.host, self.port)
        self._send_raw(b'<getProperties version="1.7"/>')
        # indiserver guarda los enableBLOB por conexión: tras reconectar, sin
        # esto dejarían de llegar los frames de video.
        for (device, name), mode in blobs:
            self.enable_blob(device, name, mode)

    def _read_loop(self):
        """Loop de lectura del socket TCP.

        Recibe datos del servidor INDI y los alimenta al parser. Termina
        cuando el servidor cierra la conexión o hay un error de socket.

        Un servidor INDI sin dispositivos activos puede pasar mucho
        tiempo sin enviar nada, así que el silencio no se trata como
        caída: las caídas de red silenciosas las detecta el keepalive
        TCP. El timeout del socket solo sirve para comprobar ``_stop``.
        """
        while not self._stop.is_set():
            try:
                # 64 KB por lectura: un frame JPEG (~200 KB en base64) llega en
                # pocos recv() y el parser reanuda el escaneo entre ellos.
                data = self._sock.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data:
                break
            self._parser.feed(data)

    def _disconnect(self):
        """Cierra la conexión TCP y espera antes de reconectar."""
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
        """Espera el tiempo de reconexión (interrumpible por ``_stop``)."""
        if not self._stop.is_set():
            self._stop.wait(self.reconnect_delay)

    # --------------------------------------------------------- recepción

    def _handle_message(self, msg):
        """Procesa un mensaje INDI recibido del servidor.

        Despacha el mensaje según su tipo:

        - ``message``: mensaje de texto del driver (info/error).
        - ``delProperty``: eliminación de una propiedad.
        - ``def*Vector`` / ``set*Vector``: definición o actualización
          de una propiedad (todos los tipos: number, switch, text, blob).

        Parameters
        ----------
        msg : dict
            Mensaje parseado con ``name``, ``attrs`` y ``children``.
        """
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
        logger.debug("INDI msg desconocido: <%s> %s", root, " ".join(
            '%s="%s"' % (k, v) for k, v in attrs.items()))

    def _handle_vector(self, kind, msg):
        """Procesa un mensaje ``def*Vector`` o ``set*Vector``.

        Actualiza o crea la propiedad en el almacén ``devices`` y
        notifica a los listeners registrados.

        Parameters
        ----------
        kind : str
            Tipo de propiedad: "number", "switch", "text" o "blob".
        msg : dict
            Mensaje XML parseado.
        """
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
            # Los frames de video (BLOB) llegan ~10 veces por segundo y no
            # cambian el estado que muestra la web: no despiertan al SSE.
            if kind != "blob":
                self.version += 1
            self._cond.notify_all()
        # Los listeners se llaman fuera del lock: así un listener lento no
        # bloquea a los hilos HTTP que consultan el almacén. Corren en el
        # hilo de red, por eso no deben bloquear ni esperar propiedades.
        for listener in self._property_listeners:
            try:
                listener(device, prop)
            except Exception:
                logger.exception("Error en listener de propiedades")

    @staticmethod
    def _coerce(kind, child):
        """Convierte el texto XML de un elemento al tipo Python correspondiente.

        Parameters
        ----------
        kind : str
            Tipo de propiedad: "number", "switch", "text" o "blob".
        child : dict
            Tag hijo parseado con ``text`` y ``attrs``.

        Returns
        -------
        any
            - number: float (ej: 0.1). Si el texto no es válido, devuelve 0.0.
            - switch: str "On" o "Off". Si el texto está vacío, devuelve "Off".
            - text: str tal cual.
            - blob: bytes decodificados de base64. Si falla, devuelve b"".
        """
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
                # b64decode está en C y descarta los saltos de línea que
                # indiserver intercala en el base64.
                return base64.b64decode(text)
            except Exception:
                logger.exception("BLOB base64 inválido en '%s'",
                                 child["attrs"].get("name", "?"))
                return b""
        return text

    def _handle_del(self, attrs):
        """Elimina una propiedad o dispositivo del almacén.

        Parameters
        ----------
        attrs : dict
            Atributos del mensaje ``delProperty``. Si ``name`` es "*"
            o está vacío, se elimina todo el dispositivo.
        """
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
            self.version += 1
            self._cond.notify_all()

    def _handle_driver_message(self, attrs):
        """Procesa un mensaje de texto del driver INDI.

        Los drivers envían mensajes informativos (ej: "Exposición
        completada") o de error (ej: "Timeout esperando frame").

        Parameters
        ----------
        attrs : dict
            Atributos del mensaje ``<message>``.
        """
        device = attrs.get("device", "")
        text = attrs.get("message", "")
        with self._cond:
            self.messages[device] = text
            self.version += 1
            self._cond.notify_all()
        logger.debug("INDI[%s]: %s", device or "*", text)
        for listener in self._message_listeners:
            try:
                listener(device, text)
            except Exception:
                logger.exception("Error en listener de mensajes")

    # --------------------------------------------------------- consultas

    def get_property(self, device, name):
        """Devuelve una propiedad del almacén, o None si no existe.

        Parameters
        ----------
        device : str
            Nombre del dispositivo (ej: "ZWO ASI294").
        name : str
            Nombre de la propiedad (ej: "CCD_EXPOSURE").

        Returns
        -------
        Property or None
            La propiedad solicitada, o None si no existe.

        Examples
        --------
        >>> prop = client.get_property("CCD Simulator", "CCD_EXPOSURE")
        >>> if prop:
        ...     print(prop.value("CCD_EXPOSURE_VALUE"))
        """
        with self._lock:
            dev = self.devices.get(device)
            return dev.get(name) if dev else None

    def properties(self, device):
        """Copia de las propiedades de un dispositivo (segura entre hilos).

        El hilo de red modifica ``devices`` continuamente; iterar sobre
        el diccionario original desde otro hilo puede lanzar
        ``RuntimeError: dictionary changed size during iteration``.

        Parameters
        ----------
        device : str
            Nombre del dispositivo.

        Returns
        -------
        dict[str, Property]
            Copia superficial ``nombre -> Property`` (vacía si el
            dispositivo no existe).

        Examples
        --------
        >>> "CCD1" in client.properties("CCD Simulator")
        True
        """
        # Copia superficial (solo el dict, no las Property): barata y evita
        # "dictionary changed size during iteration" si el hilo de red
        # añade o borra propiedades mientras otro hilo recorre la lista.
        with self._lock:
            return dict(self.devices.get(device, {}))

    def wait_change(self, version, timeout):
        """Espera a que cambie algo (propiedad no-BLOB o mensaje) tras ``version``.

        Parameters
        ----------
        version : int
            Último ``self.version`` conocido por el llamante.
        timeout : float
            Espera máxima en segundos.

        Returns
        -------
        int
            El ``version`` actual (igual al recibido si expiró el timeout).
        """
        # wait_for duerme hasta el notify_all() del hilo de red: sin CPU en
        # espera y sin la latencia de un sondeo con sleep.
        with self._cond:
            self._cond.wait_for(lambda: self.version != version, timeout)
            return self.version

    def list_devices(self):
        """Lista todos los dispositivos conocidos.

        Returns
        -------
        list[str]
            Lista ordenada alfabéticamente con los nombres de los
            dispositivos que tienen al menos una propiedad definida.

        Examples
        --------
        >>> client.list_devices()
        ['CCD Simulator', 'Telescope Simulator']
        """
        with self._lock:
            return sorted(self.devices)

    def wait_devices(self, timeout=30.0, ready_timeout=15.0, quiet=1.0):
        """Espera a que indiserver anuncie dispositivos y sus drivers terminen de cargar.

        Al conectar, indiserver define las propiedades de cada driver poco a
        poco, un driver detrás de otro. Un dispositivo está listo cuando ha
        llegado su ``DRIVER_INFO`` (con la interfaz que implementa, necesaria
        para saber si es una cámara o una montura). Que todos los conocidos
        estén listos no basta: el siguiente driver puede no haberse anunciado
        aún. Por eso se espera además ``quiet`` segundos sin dispositivos nuevos.

        Parameters
        ----------
        timeout : float, optional
            Espera máxima (s) a que aparezca el primer dispositivo.
        ready_timeout : float, optional
            Espera máxima (s), después, a que todos tengan ``DRIVER_INFO``.
        quiet : float, optional
            Segundos sin dispositivos nuevos para dar la lista por completa.

        Returns
        -------
        list[str]
            Los dispositivos conocidos al terminar la espera (puede estar
            vacía si indiserver no tiene ninguno).
        """
        with self._cond:
            if not self._cond.wait_for(lambda: self.devices, timeout):
                return []
            deadline = time.monotonic() + ready_timeout
            while True:
                remaining = deadline - time.monotonic()
                ready = self._cond.wait_for(
                    lambda: all("DRIVER_INFO" in props for props in self.devices.values()),
                    max(0.0, remaining))
                known = set(self.devices)
                if not ready or remaining <= 0 or not self._cond.wait_for(
                        lambda: set(self.devices) != known, min(quiet, remaining)):
                    return sorted(self.devices)

    def wait_property(self, device, name, state=None, timeout=None, check=None):
        """Espera a que exista una propiedad (y opcionalmente cumpla una condición).

        Útil después de enviar un comando, para esperar a que el
        servidor responda. Por ejemplo, después de ``set_switch`` para
        ``CONNECTION``, se puede esperar a que el estado sea "Ok".

        Parameters
        ----------
        device : str
            Nombre del dispositivo.
        name : str
            Nombre de la propiedad.
        state : str, optional
            Estado deseado (ej: "Ok", "Busy"). Si es None, solo espera
            a que la propiedad exista sin importar el estado.
        timeout : float, optional
            Tiempo máximo de espera en segundos. Por defecto
            ``config.INDI_CONNECT_TIMEOUT``.
        check : callable, optional
            Condición adicional ``check(prop) -> bool`` (ej: que un
            switch concreto esté en "On").

        Returns
        -------
        Property or None
            La propiedad si cumple ``state`` y ``check``, o None si
            expira el timeout. Si no se pidió ni ``state`` ni ``check``,
            al expirar devuelve la propiedad si existe.

        Notes
        -----
        Usa ``threading.Condition`` para no consumir CPU en la espera.

        Examples
        --------
        >>> # Esperar a que la cámara esté conectada:
        >>> prop = client.wait_property("CCD Simulator", "CONNECTION",
        ...                             state="Ok", timeout=5.0)
        >>> if prop is None:
        ...     print("Timeout esperando conexión")
        """
        # monotonic() y no time(): no le afectan los ajustes del reloj (NTP
        # al arrancar la Pi, que no tiene reloj propio).
        deadline = time.monotonic() + (timeout if timeout is not None
                                       else config.INDI_CONNECT_TIMEOUT)
        with self._cond:
            while True:
                prop = self.get_property(device, name)
                if prop is not None and (state is None or prop.state == state) \
                        and (check is None or check(prop)):
                    return prop
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None if (state or check) else prop
                # Se despierta con cada mensaje INDI y vuelve a comprobar.
                self._cond.wait(remaining)

    # ------------------------------------------------------------ envío

    def _send_raw(self, data):
        """Envía datos crudos al socket TCP del servidor INDI.

        Parameters
        ----------
        data : bytes
            Datos a enviar (típicamente XML codificado en bytes).

        Raises
        ------
        INDIError
            Si no hay conexión o si falla el envío.

        Notes
        -----
        ``sendall()`` garantiza que todos los bytes se envían. Si el
        socket se cierra durante el envío, se lanza OSError que se
        convierte en INDIError.
        """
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
        """Solicita al servidor que reenvíe todas las propiedades definidas.

        Equivale a enviar ``<getProperties version="1.7"/>``. Útil
        después de una reconexión para refrescar el almacén.

        Examples
        --------
        >>> client.get_properties()
        """
        self._send_raw(b'<getProperties version="1.7"/>')

    def enable_blob(self, device="*", name="*", mode="Also"):
        """Habilita el envío de BLOBs para un dispositivo/propiedad.

        Por defecto, el servidor INDI no envía datos binarios (BLOBs)
        como imágenes JPEG o FITS. Hay que habilitarlos explícitamente
        con ``enableBLOB`` para que el driver los transmita.

        Parameters
        ----------
        device : str, optional
            Nombre del dispositivo. Por defecto "*" (todos).
        name : str, optional
            Nombre de la propiedad BLOB. Por defecto "*" (todas).
        mode : str, optional
            Modo de habilitación. "Also" envía BLOBs además de los
            valores normales. "Only" envía solo BLOBs. "Disabled"
            desactiva el envío de BLOBs.

        Notes
        -----
        Algunos drivers ignoran ``enableBLOB(*, *)`` y requieren
        registrarse por el par exacto ``(device, name)``.

        El modo se recuerda y se re-envía automáticamente tras una
        reconexión con indiserver. Si ahora no hay conexión, se lanza
        ``INDIError`` pero el registro queda guardado igualmente.

        Examples
        --------
        >>> # Habilitar BLOBs de la cámara CCD:
        >>> client.enable_blob("CCD Simulator", "CCD1", "Also")
        """
        logger.info("INDI → enableBLOB: device=%s name=%s mode=%s", device, name, mode)
        with self._lock:
            self._blob_modes[(device, name)] = mode
        self._send_raw(
            ('<enableBLOB device=%s name=%s>%s</enableBLOB>'
             % (quoteattr(device), quoteattr(name), escape(mode))).encode())

    def set_switch(self, device, name, values):
        """Establece el valor de una propiedad switch (interruptores).

        Las propiedades switch tienen elementos que pueden estar en
        "On" o "Off". Se usan para controlar binarios: conectar/
        desconectar, encender/apagar streaming, etc.

        Parameters
        ----------
        device : str
            Nombre del dispositivo.
        name : str
            Nombre de la propiedad switch.
        values : dict or str
            Si es un dict, mapea nombre_elem -> On/Off (o True/False).
            Si es un string, se interpreta como un solo elemento que
            se pone a "On".

        Examples
        --------
        >>> # Conectar la cámara:
        >>> client.set_switch("CCD Simulator", "CONNECTION", "CONNECT")

        >>> # Encender el streaming:
        >>> client.set_switch("CCD Simulator", "CCD_VIDEO_STREAM", {"STREAM_ON": "On"})

        >>> # Usar booleanos:
        >>> client.set_switch("dev", "PROP", {"ELEM1": True, "ELEM2": False})
        """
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
        """Establece el valor de una propiedad numérica.

        Las propiedades numéricas contienen valores float. Se usan para
        parámetros como exposición, gain, offset, coordenadas, etc.

        Parameters
        ----------
        device : str
            Nombre del dispositivo.
        name : str
            Nombre de la propiedad numérica.
        values : dict
            Diccionario nombre_elem -> valor_numérico. Los valores se
            convierten a float automáticamente.

        Examples
        --------
        >>> # Establecer exposición a 2 segundos:
        >>> client.set_number("CCD Simulator", "CCD_EXPOSURE",
        ...                   {"CCD_EXPOSURE_VALUE": 2.0})

        >>> # Establecer gain y offset:
        >>> client.set_number("CCD Simulator", "CCD_GAIN",
        ...                   {"GAIN": 100.0, "OFFSET": 50.0})
        """
        items = "".join(
            '<oneNumber name=%s>%r</oneNumber>' % (quoteattr(n), float(v))
            for n, v in values.items())
        logger.info("INDI → set_number: %s/%s → %s", device, name,
                     " ".join('%s=%s' % (k, v) for k, v in values.items()))
        self._send_raw(
            ('<newNumberVector device=%s name=%s>%s</newNumberVector>'
             % (quoteattr(device), quoteattr(name), items)).encode())

    def set_text(self, device, name, values):
        """Establece el valor de una propiedad de texto.

        Parameters
        ----------
        device : str
            Nombre del dispositivo.
        name : str
            Nombre de la propiedad de texto.
        values : dict
            Diccionario nombre_elem -> texto. Los valores se convierten
            a string con ``str()`` y se escapan para XML.

        Examples
        --------
        >>> client.set_text("CCD Simulator", "CCD_NAME",
        ...                 {"DEVICE_NAME": "Mi Cámara"})
        """
        items = "".join(
            '<oneText name=%s>%s</oneText>' % (quoteattr(n), escape(str(v)))
            for n, v in values.items())
        logger.info("INDI → set_text: %s/%s → %s", device, name,
                     " ".join('%s=%s' % (k, v) for k, v in values.items()))
        self._send_raw(
            ('<newTextVector device=%s name=%s>%s</newTextVector>'
             % (quoteattr(device), quoteattr(name), items)).encode())
