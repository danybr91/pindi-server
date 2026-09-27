"""Pi-Telescope: servidor web de control de instrumentos astronómicos.

Este es el punto de entrada de la aplicación. Flask sirve la interfaz
web y la API REST que controla la cámara CCD y el telescopio a través
de un servidor INDI.

**Arquitectura:**

```
Navegador (JavaScript) → Flask (app.py) → INDIClient (indi.py) → indiserver
                              ↓                                        ↓
                    camera.py / telescope.py / recording.py    Drivers de hardware
```

**API REST:**

Todos los endpoints devuelven JSON con la estructura:

- Éxito: ``{"ok": true, "data": {...}}``
- Error: ``{"ok": false, "error": "mensaje"}``

**Streaming de video:**

- ``/stream/frame``: último frame como JPEG individual. Con ``?next=1``
  espera al siguiente frame nuevo (long-polling); es lo que usa la web.
- ``/stream/mjpeg``: streaming MJPEG continuo (multipart/x-mixed-replace),
  útil para VLC u otros clientes externos.

**Eventos:**

``/api/events`` es un canal Server-Sent Events: el servidor empuja el
estado completo (``status``), las líneas de log nuevas (``log``) y la lista
de grabaciones (``recordings``) cuando cambian. La web lo usa en lugar de
consultar varios endpoints periódicamente.

**Acceso:**

Si ``PISERVER_API_TOKEN`` está definido, todo excepto la página principal
exige el token (cabecera ``X-Api-Token``, ``?token=`` o la cookie que pone
``POST /api/login``).

**Ejecución:**

En producción se usa Waitress (WSGI server). En desarrollo, el servidor
de Flask. Para señales SIGTERM en Docker, el PID 1 debe capturarlas
(explicado en ``entrypoint.py``).
"""

from flask import Flask, Response, jsonify, request, send_file
from werkzeug.exceptions import HTTPException

import hmac
import json
import logging
import os
import signal
import threading
import time
import zipfile

import camera
import config
import log
import sky
from indi import INDIClient
from recording import RecordingManager
from telescope import TelescopeController, TelescopeError, has_telescope_props

log.setup()
logger = log.get_logger("app")

app = Flask(__name__)

indi = INDIClient()
indi.start()

cam = camera.CameraController(indi)
tel = TelescopeController(indi)
rec = RecordingManager(cam)

logger.info(
    "Arrancando Pi-Telescope | INDI=%s:%s | cámara='%s' | telescopio='%s'",
    config.INDI_HOST, config.INDI_PORT, config.CAMERA_DEVICE,
    config.TELESCOPE_DEVICE,
)

def _select_devices():
    """Elige la cámara y la montura cuando INDI ha cargado los drivers.

    Corre en un hilo daemon al arrancar. La espera la hace el cliente INDI
    (``wait_devices``); aquí solo se decide qué dispositivos usar: el
    configurado si existe y, si no, el primero cuya interfaz (``DRIVER_INFO``)
    o propiedades estándar lo identifiquen, nunca por su nombre.
    """
    devices = indi.wait_devices()
    if cam.device not in devices:
        detected = cam.detect_device()
        if detected:
            cam.set_device(detected)
        else:
            logger.warning("No se encontró ninguna cámara en INDI")
    else:
        logger.info("Cámara configurada encontrada: %s", cam.device)
    # Si la app se reinicia con la cámara ya conectada en INDI, se retoma
    # como al conectarla: BLOBs, perfil y video, y reconexión automática.
    if cam.connected:
        try:
            cam.connect()
        except camera.CameraError as exc:
            logger.warning("No se pudo retomar la cámara conectada: %s", exc)
    if tel.device not in devices:
        detected = tel.detect_device()
        if detected:
            tel.set_device(detected)
        else:
            logger.warning("No se encontró ningún telescopio en INDI")
    else:
        logger.info("Telescopio configurado encontrado: %s", tel.device)

threading.Thread(target=_select_devices, daemon=True, name="select-devices").start()

# Páginas sin datos (la interfaz pide el token al cargar lo demás).
_PUBLIC_PATHS = {"/", "/ver", "/api/login", "/api/docs/", "/favicon.ico"}
# Datos de la página de espectadores (solo lectura): abiertos sin token si
# PISERVER_PUBLIC_VIEW lo permite.
_VIEWER_PATHS = {"/api/viewer", "/stream/frame"}


def _token_ok(token):
    # compare_digest tarda lo mismo acierte o falle: no deja adivinar el
    # token carácter a carácter midiendo tiempos de respuesta.
    return bool(token) and hmac.compare_digest(str(token), config.API_TOKEN)


@app.before_request
def _check_token():
    """Exige ``PISERVER_API_TOKEN`` (si está configurado).

    Quedan libres la página principal, la documentación y ``/static/``
    (interfaz y Swagger, sin datos): la API, el video y las descargas no.
    """
    if not config.API_TOKEN or request.path in _PUBLIC_PATHS \
            or request.path.startswith("/static/") \
            or (config.PUBLIC_VIEW and request.path in _VIEWER_PATHS):
        return None
    token = (request.headers.get("X-Api-Token") or request.args.get("token")
             or request.cookies.get("pitel_token"))
    if not _token_ok(token):
        return jsonify({"ok": False, "error": "Token requerido", "auth": True}), 401
    return None


@app.route("/api/login", methods=["POST"])
def api_login():
    """Valida el token y lo guarda en una cookie HttpOnly para el navegador.

    Body JSON
    ---------
    token : str
        Valor de ``PISERVER_API_TOKEN``.
    """
    token = (request.get_json(silent=True) or {}).get("token")
    if config.API_TOKEN and not _token_ok(token):
        return _json_err("Token incorrecto", 401)
    resp = _json_ok({"auth": bool(config.API_TOKEN)})
    if config.API_TOKEN:
        resp.set_cookie("pitel_token", token, httponly=True, samesite="Strict",
                        max_age=365 * 86400)
    return resp


def _json_ok(data=None):
    """Envuelve datos en una respuesta JSON de éxito.

    Parameters
    ----------
    data : any, optional
        Datos a incluir. Si es None, solo devuelve ``{"ok": true}``.

    Returns
    -------
    Response
        Respuesta Flask JSON con status 200.

    Examples
    --------
    >>> _json_ok({"device": "CCD Simulator"})
    # {"ok": true, "data": {"device": "CCD Simulator"}}
    """
    return jsonify({"ok": True, **({"data": data} if data is not None else {})})


def _json_err(msg, code=400):
    """Envuelve un error en una respuesta JSON.

    Parameters
    ----------
    msg : str
        Mensaje de error descriptivo.
    code : int, optional
        Código HTTP. Por defecto 400 (Bad Request).

    Returns
    -------
    Response
        Respuesta Flask JSON con el código de error indicado.

    Examples
    --------
    >>> _json_err("Falta 'device'")
    # {"ok": false, "error": "Falta 'device'"}  (status 400)
    """
    return jsonify({"ok": False, "error": msg}), code


@app.errorhandler(404)
def _handle_404(e):
    """Handler global para rutas no encontradas (404)."""
    return jsonify({"ok": False, "error": "Ruta no encontrada"}), 404


@app.errorhandler(HTTPException)
def _handle_http_exception(e):
    """Handler para excepciones HTTP de Werkzeug (400, 405, 500, etc.)."""
    return jsonify({"ok": False, "error": "HTTP %s: %s" % (e.code, e.description)}), e.code


@app.errorhandler(Exception)
def _handle_exception(e):
    """Handler para excepciones no controladas (500).

    Registra el traceback completo en el log para depuración.
    """
    logger.error("Excepción no controlada: %s", e, exc_info=True)
    return jsonify({"ok": False, "error": "Error interno: %s" % type(e).__name__}), 500


# ------------------------------------------------------------------- INDI

def _prop_to_dict(prop):
    """Serializa una propiedad INDI a un diccionario JSON-friendly.

    Los BLOBs se describen (tamaño y formato) pero no se incluyen.

    Parameters
    ----------
    prop : Property
        Propiedad INDI a serializar.

    Returns
    -------
    dict
        Diccionario con ``name``, ``label``, ``group``, ``state``,
        ``perm``, ``kind`` y ``elements``.

    Examples
    --------
    >>> _prop_to_dict(prop)
    {'name': 'CCD_EXPOSURE', 'kind': 'number', 'elements': {...}, ...}
    """
    elements = {}
    for name, elem in prop.elements.items():
        value = elem.value
        if isinstance(value, bytes):
            elements[name] = {
                "type": "blob",
                "size": len(value),
                "format": elem.attrs.get("format", ""),
                "label": elem.label,
            }
        else:
            info = {"type": prop.kind, "value": value, "label": elem.label}
            for key in ("min", "max", "step", "format"):
                if key in elem.attrs:
                    info[key] = elem.attrs[key]
            elements[name] = info
    return {
        "name": prop.name,
        "label": prop.label,
        "group": prop.group,
        "state": prop.state,
        "perm": prop.perm,
        "rule": prop.rule,
        "kind": prop.kind,
        "message": prop.message,
        "elements": elements,
    }


@app.route("/api/devices")
def api_devices():
    """Lista todos los dispositivos INDI y sus propiedades.

    Returns
    -------
    JSON
        ``{"ok": true, "data": {"connected": bool, "devices": {device: [prop, ...]}, "host": str}}``

    Examples
    --------
    GET /api/devices → {"ok": true, "data": {"connected": true, "devices": {"CCD Simulator": [...]}}}
    """
    devices = {
        device: [_prop_to_dict(prop) for prop in indi.properties(device).values()]
        for device in indi.list_devices()
    }
    return _json_ok({
        "connected": indi.connected,
        "devices": devices,
        "host": "%s:%s" % (config.INDI_HOST, config.INDI_PORT),
    })


@app.route("/api/device/<device>/<propname>")
def api_device_prop(device, propname):
    """Obtiene una propiedad específica de un dispositivo.

    Parameters
    ----------
    device : str
        Nombre del dispositivo (en la URL).
    propname : str
        Nombre de la propiedad (en la URL).

    Returns
    -------
    JSON
        La propiedad serializada, o error 404 si no existe.
    """
    prop = indi.get_property(device, propname)
    if prop is None:
        return _json_err("Propiedad no encontrada: %s/%s" % (device, propname), 404)
    return _json_ok(_prop_to_dict(prop))


@app.route("/api/device/<device>/<propname>", methods=["POST"])
def api_device_set(device, propname):
    """Establece el valor de una propiedad de un dispositivo.

    Parameters
    ----------
    device : str
        Nombre del dispositivo.
    propname : str
        Nombre de la propiedad.

    Body JSON
    ---------
    values : dict
        Diccionario nombre_elem -> valor. El tipo debe coincidir con
        el tipo de la propiedad (number, switch, text). Las propiedades
        de solo lectura (``perm="ro"``) se rechazan.

    Returns
    -------
    JSON
        La propiedad actualizada, o error si falla.

    Examples
    --------
    POST /api/device/CCD Simulator/CCD_EXPOSURE
    Body: {"values": {"CCD_EXPOSURE_VALUE": 2.0}}
    """
    prop = indi.get_property(device, propname)
    if prop is None:
        return _json_err("Propiedad no encontrada: %s/%s" % (device, propname), 404)
    payload = request.get_json(silent=True) or {}
    values = payload.get("values")
    if not isinstance(values, dict) or not values:
        return _json_err("Falta 'values' (dict nombre -> valor)")
    if prop.perm == "ro":
        return _json_err("La propiedad %s es de solo lectura" % propname)
    try:
        if prop.kind == "number":
            indi.set_number(device, propname, {k: float(v) for k, v in values.items()})
        elif prop.kind == "switch":
            indi.set_switch(device, propname, values)
        elif prop.kind == "text":
            indi.set_text(device, propname, values)
        else:
            return _json_err("No se pueden enviar BLOBs por la API", 400)
    except Exception as exc:
        return _json_err("Error al enviar: %s" % exc)
    return _json_ok(_prop_to_dict(prop))


@app.route("/api/devices/available")
def api_devices_available():
    """Lista dispositivos clasificados por tipo (cámara, telescopio, otro).

    Analiza las propiedades de cada dispositivo para determinar su tipo:
    - Cámaras: ``DRIVER_INTERFACE`` con el bit CCD, o CCD1 / CCD_EXPOSURE.
    - Telescopios: ``DRIVER_INTERFACE`` con el bit de montura, o
      EQUATORIAL_EOD_COORD / TELESCOPE_MOTION_NS.
    - Otros: no encajan en ninguna categoría.

    Returns
    -------
    JSON
        ``{"cameras": [...], "telescopes": [...], "other": [...],
          "active_camera": str, "active_telescope": str}``
    """
    return _json_ok(_available_devices())


def _available_devices():
    cameras = []
    telescopes = []
    other = []
    for name in indi.list_devices():
        props = indi.properties(name)
        if camera.has_camera_props(props):
            cameras.append(name)
        elif has_telescope_props(props):
            telescopes.append(name)
        else:
            other.append(name)
    return {
        "cameras": cameras,
        "telescopes": telescopes,
        "other": other,
        "active_camera": cam.device,
        "active_telescope": tel.device,
    }


@app.route("/api/camera/device", methods=["POST"])
def api_camera_set_device():
    """Cambia el dispositivo de cámara activo.

    Body JSON
    ---------
    device : str
        Nombre del dispositivo de cámara en INDI.

    Returns
    -------
    JSON
        ``{"device": str}`` con el dispositivo activo.
    """
    payload = request.get_json(silent=True) or {}
    device = payload.get("device")
    if not device:
        return _json_err("Falta 'device'")
    if device not in indi.list_devices():
        return _json_err("Dispositivo no encontrado: %s" % device, 404)
    try:
        cam.set_device(device)
    except camera.CameraError as exc:
        return _json_err(str(exc), 409)
    return _json_ok({"device": cam.device})


@app.route("/api/telescope/device", methods=["POST"])
def api_telescope_set_device():
    """Cambia el dispositivo de telescopio activo.

    Body JSON
    ---------
    device : str
        Nombre del dispositivo de montura en INDI.

    Returns
    -------
    JSON
        ``{"device": str}`` con el dispositivo activo.
    """
    payload = request.get_json(silent=True) or {}
    device = payload.get("device")
    if not device:
        return _json_err("Falta 'device'")
    if device not in indi.list_devices():
        return _json_err("Dispositivo no encontrado: %s" % device, 404)
    tel.set_device(device)
    return _json_ok({"device": tel.device})


# ------------------------------------------------------------------ cámara

@app.route("/api/camera/status")
def api_camera_status():
    """Devuelve el estado completo de la cámara.

    Incluye conexión, streaming, exposición, FPS, tamaño del último
    frame, edad del frame y errores.

    Returns
    -------
    JSON
        ``{"ok": true, "data": {"connected": bool, "streaming": bool, ...}}``
    """
    return _json_ok({**cam.status(), **cam.settings()})


@app.route("/api/camera/connect", methods=["POST"])
def api_camera_connect():
    """Conecta la cámara y arranca el streaming automáticamente.

    Returns
    -------
    JSON
        Estado de la cámara tras la conexión.
    """
    try:
        cam.connect()
    except camera.CameraError as exc:
        return _json_err(str(exc))
    return _json_ok(cam.status())


@app.route("/api/camera/disconnect", methods=["POST"])
def api_camera_disconnect():
    """Desconecta la cámara y detiene el streaming.

    Returns
    -------
    JSON
        Estado de la cámara tras la desconexión.
    """
    try:
        cam.disconnect()
    except camera.CameraError as exc:
        return _json_err(str(exc), 409)
    return _json_ok(cam.status())


@app.route("/api/camera/settings", methods=["POST"])
def api_camera_settings():
    """Establece varios ajustes de la cámara a la vez (exposición, gain, etc.).

    Body JSON (todos los campos son opcionales)
    -------------------------------------------
    exposure : float
        Exposición para capturas (segundos). Se aplica al hacer la captura.
    stream_exposure : float
        Exposición por frame del streaming (segundos).
    gain : float
        Ganancia del sensor.
    offset : float
        Offset del sensor.
    temperature : float
        Temperatura objetivo (solo cámaras refrigeradas).
    binning : int
        Factor de binning (1, 2, 3, 4).
    frame_type : str
        Tipo de frame: LIGHT, DARK, FLAT, BIAS.
    resolution : dict
        ``{"width": int, "height": int}`` en píxeles.

    Returns
    -------
    JSON
        Ajustes actualizados de la cámara.
    """
    payload = request.get_json(silent=True) or {}
    try:
        for name, value in payload.items():
            cam.set_property_value(name, value)
    except (camera.CameraError, KeyError, TypeError, ValueError) as exc:
        return _json_err("Ajuste inválido: %s" % exc)
    return _json_ok(cam.settings())


@app.route("/api/camera/property", methods=["POST"])
def api_camera_property():
    """Setter genérico para cualquier propiedad de la cámara.

    Body JSON
    ---------
    name : str
        Nombre del ajuste (exposure, gain, offset, etc.).
    value : any
        Valor del ajuste.

    Returns
    -------
    JSON
        Ajustes actualizados de la cámara.
    """
    payload = request.get_json(silent=True) or {}
    name = payload.get("name")
    value = payload.get("value")
    if not name:
        return _json_err("Falta 'name'")
    try:
        cam.set_property_value(name, value)
    except (camera.CameraError, KeyError, TypeError, ValueError) as exc:
        return _json_err("Propiedad %s inválida: %s" % (name, exc))
    return _json_ok(cam.settings())


@app.route("/api/camera/roi", methods=["POST"])
def api_camera_roi():
    """Recorta el stream (ROI) con ``CCD_STREAM_FRAME``.

    Body JSON
    ---------
    x, y, width, height : float
        Rectángulo en fracciones (0-1) del frame que se ve ahora. Sin campos,
        vuelve al sensor completo.

    Returns
    -------
    JSON
        Los valores enviados al driver (píxeles del sensor).
    """
    p = request.get_json(silent=True) or {}
    try:
        values = cam.set_stream_roi(float(p.get("x", 0)), float(p.get("y", 0)),
                                    float(p.get("width", 1)), float(p.get("height", 1)))
    except (camera.CameraError, TypeError, ValueError) as exc:
        return _json_err(str(exc))
    return _json_ok(values)


@app.route("/api/camera/presets")
def api_camera_presets():
    """Perfiles de propiedades INDI de la cámara activa (ver ``apply_preset``).

    Returns
    -------
    JSON
        ``{"stream": {prop: {elem: valor}}, "snapshot": {...},
        "app_managed": [...]}``; las de ``app_managed`` no pueden ir en un perfil.
    """
    return _json_ok(_camera_profile(cam.presets()))


@app.route("/api/camera/presets", methods=["PUT"])
def api_camera_presets_set():
    """Guarda los perfiles de la cámara activa.

    Body JSON
    ---------
    stream : dict
        Propiedades que se aplican al arrancar el video.
    snapshot : dict
        Propiedades que se aplican antes de una instantánea.

    Returns
    -------
    JSON
        Los perfiles guardados. Se aplican la próxima vez que arranque el
        video o se haga una instantánea.
    """
    try:
        payload = request.get_json(silent=True)
        if isinstance(payload, dict):
            payload.pop("app_managed", None)
        presets = cam.set_presets(payload)
    except camera.CameraError as exc:
        return _json_err(str(exc))
    return _json_ok(_camera_profile(presets))


def _camera_profile(presets):
    """Perfiles más lo que la pestaña INDI necesita para marcar cada propiedad."""
    return dict(presets, app_managed=sorted(camera.APP_MANAGED),
                live_exposure=cam.live_exposure(), pinned=cam.pinned())


@app.route("/api/camera/pinned", methods=["PUT"])
def api_camera_pinned():
    """Guarda las propiedades del driver fijadas en la pestaña Cámara.

    Body JSON
    ---------
    props : list[str]
        Nombres de propiedad, en el orden en que se muestran.

    Returns
    -------
    JSON
        La lista guardada.
    """
    try:
        return _json_ok(cam.set_pinned((request.get_json(silent=True) or {}).get("props")))
    except camera.CameraError as exc:
        return _json_err(str(exc))


@app.route("/api/camera/live-exposure", methods=["PUT"])
def api_camera_live_exposure():
    """Elige el control del driver que cambia la exposición en vivo.

    Body JSON
    ---------
    prop, elem : str
        Propiedad y elemento numéricos del driver (p. ej. ``CCD_CONTROLS`` /
        ``Exposure``). Sin ellos, se deja de usar y el exposímetro vuelve a
        ``STREAMING_EXPOSURE`` (que reinicia el vídeo).

    Returns
    -------
    JSON
        El control elegido (``null`` si ninguno). Su valor se cambia con
        ``POST /api/camera/property`` ``{"name": "live_exposure", "value": ...}``.
    """
    payload = request.get_json(silent=True) or {}
    try:
        return _json_ok(cam.set_live_exposure_control(payload.get("prop"), payload.get("elem")))
    except camera.CameraError as exc:
        return _json_err(str(exc))


@app.route("/api/camera/stream/start", methods=["POST"])
def api_camera_stream_start():
    """Inicia el streaming de video de la cámara.

    Returns
    -------
    JSON
        Estado de la cámara tras iniciar el stream.
    """
    try:
        cam.start_stream()
    except camera.CameraError as exc:
        return _json_err(str(exc))
    return _json_ok(cam.status())


@app.route("/api/camera/stream/stop", methods=["POST"])
def api_camera_stream_stop():
    """Detiene el streaming de video.

    Returns
    -------
    JSON
        Estado de la cámara tras detener el stream.
    """
    try:
        cam.stop_stream()
    except camera.CameraError as exc:
        return _json_err(str(exc), 409)
    return _json_ok(cam.status())


@app.route("/api/camera/snapshot", methods=["POST"])
def api_camera_snapshot():
    """Lanza una captura individual (FITS) en segundo plano.

    Body JSON (opcional)
    --------------------
    exposure : float
        Tiempo de exposición en segundos (por defecto, el ajuste guardado).

    Returns
    -------
    JSON
        Estado de la captura (``state="exposing"``, ``exposure``,
        ``remaining``). El progreso y el fichero final se consultan en
        ``GET /api/camera/capture`` (o llegan por ``/api/events``).

    Notes
    -----
    El FITS (Flexible Image Transport System) es el formato estándar
    en astronomía. Contiene la imagen y metadatos del telescopio.
    """
    payload = request.get_json(silent=True) or {}
    try:
        info = cam.start_snapshot(exposure=payload.get("exposure"))
    except (camera.CameraError, TypeError, ValueError) as exc:
        return _json_err(str(exc))
    return _json_ok(info)


@app.route("/api/camera/capture")
def api_camera_capture():
    """Estado de la captura en curso o de la última terminada.

    Returns
    -------
    JSON
        ``{"state": "idle"|"exposing"|"done"|"error", "remaining", "file", "error"}``
    """
    return _json_ok(cam.capture_status())


@app.route("/api/camera/snapshot/abort", methods=["POST"])
def api_camera_snapshot_abort():
    """Cancela la captura en curso."""
    cam.abort_snapshot()
    return _json_ok(cam.capture_status())


@app.route("/stream/mjpeg")
def stream_mjpeg():
    """Stream MJPEG continuo via multipart/x-mixed-replace.

    Pensado para clientes externos (VLC, ``<img src>``...). Ocupa un
    hilo del servidor mientras está abierto; la web usa
    ``/stream/frame?next=1`` en su lugar.

    Cada frame se separa con el boundary ``--frame`` y Content-Type
    ``image/jpeg``. El stream se cierra automáticamente después de
    3 segundos sin actividad (si la cámara no está streaming).

    Returns
    -------
    Response
        Respuesta HTTP con mimetype
        ``multipart/x-mixed-replace; boundary=frame``.
    """
    def gen():
        idle = 0.0
        while True:
            if not (cam.streaming and cam.connected):
                idle += 0.5
                if idle >= 3.0:
                    return
                time.sleep(0.5)
                continue
            idle = 0.0
            frame = cam.wait_frame(timeout=3)
            if frame is None:
                continue
            yield (b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
                   + frame + b"\r\n")

    return Response(
        gen(),
        mimetype="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


@app.route("/stream/frame")
def stream_frame():
    """Devuelve un frame de la cámara como un JPEG individual.

    Parameters (query string)
    -------------------------
    next : str, optional
        Si está presente, espera (hasta 2 s) al siguiente frame nuevo en
        lugar de devolver el último. Así el cliente puede pedir frames en
        bucle sin recibir duplicados ni saturar el servidor.

    Returns
    -------
    Response
        JPEG con Content-Type ``image/jpeg``, o 204 si no hay streaming.
    """
    # OPTIMIZACIÓN: con ?next=1 la petición espera (sin CPU, en una
    # Condition) al siguiente frame nuevo: una petición por frame real, sin
    # duplicados, y el frame sale hacia el navegador en cuanto el driver lo
    # entrega. Pedir frames a un ritmo fijo devolvería el mismo JPEG una y
    # otra vez cuando la cámara va más lenta que el navegador.
    if not cam.streaming or not cam.connected:
        return Response(status=204)
    frame = cam.wait_frame(timeout=2) if "next" in request.args else cam.latest_frame
    if not frame:
        return Response(status=204)
    return Response(
        frame,
        mimetype="image/jpeg",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


# --------------------------------------------------------------- telescopio

@app.route("/api/telescope/connect", methods=["POST"])
def api_telescope_connect():
    """Conecta la montura del telescopio.

    Returns
    -------
    JSON
        Estado de la montura tras la conexión.
    """
    try:
        tel.connect()
    except TelescopeError as exc:
        return _json_err(str(exc))
    return _json_ok(tel.status())


@app.route("/api/telescope/disconnect", methods=["POST"])
def api_telescope_disconnect():
    """Desconecta la montura del telescopio.

    Returns
    -------
    JSON
        Estado de la montura tras la desconexión.
    """
    tel.disconnect()
    return _json_ok(tel.status())


@app.route("/api/telescope/status")
def api_telescope_status():
    """Devuelve el estado completo de la montura.

    Incluye conexión, posición, tasa de slew y tracking.

    Returns
    -------
    JSON
        ``{"ok": true, "data": {"connected": bool, "position": {...}, ...}}``
    """
    return _json_ok(tel.status())


@app.route("/api/telescope/position")
def api_telescope_position():
    """Devuelve las coordenadas actuales del telescopio (RA/DEC).

    Returns
    -------
    JSON
        ``{"ra_hours": float, "dec_degrees": float, "ra": str, "dec": str, "state": str}``

        o error si la montura no expone posición.
    """
    pos = tel.position()
    if pos is None:
        return _json_err("El telescopio no expone posición")
    return _json_ok(pos)


@app.route("/api/telescope/move", methods=["POST"])
def api_telescope_move():
    """Mueve la montura en una dirección cardinal (con paro de seguridad).

    Hay que repetir la petición mientras se quiera seguir moviendo (la web
    lo hace cada ~300 ms): si pasan ``PISERVER_TELESCOPE_MOTION_TIMEOUT``
    segundos (1 s por defecto) sin repetirla, la montura se para sola.

    Body JSON
    ---------
    dir : str
        Dirección: "north", "south", "east" o "west".

    Returns
    -------
    JSON
        ``{"ok": true}`` o error si la dirección es inválida.
    """
    payload = request.get_json(silent=True) or {}
    direction = payload.get("dir")
    if direction:
        try:
            tel.move(direction)
        except TelescopeError as exc:
            return _json_err(str(exc))
    return _json_ok()


@app.route("/api/telescope/stop", methods=["POST"])
def api_telescope_stop():
    """Detiene todos los movimientos de la montura.

    Returns
    -------
    JSON
        ``{"ok": true}``
    """
    tel.stop()
    return _json_ok()


@app.route("/api/telescope/abort", methods=["POST"])
def api_telescope_abort():
    """Para la montura: movimiento manual y goto en curso (botón de parada).

    Returns
    -------
    JSON
        ``{"ok": true}`` o error si la montura no está conectada.
    """
    try:
        tel.abort()
    except TelescopeError as exc:
        return _json_err(str(exc))
    return _json_ok()


@app.route("/api/telescope/rate", methods=["POST"])
def api_telescope_rate():
    """Establece la tasa de slew (velocidad de movimiento).

    Body JSON
    ---------
    rate : str
        Nombre de la tasa: "GUIDE", "CENTERING", "FIND" o "MAX".

    Returns
    -------
    JSON
        ``{"rate": str}`` con la tasa realmente aplicada.
    """
    payload = request.get_json(silent=True) or {}
    try:
        rate = tel.set_rate(payload.get("rate", config.TELESCOPE_DEFAULT_RATE))
    except TelescopeError as exc:
        return _json_err(str(exc))
    return _json_ok({"rate": rate})


@app.route("/api/telescope/goto", methods=["POST"])
def api_telescope_goto():
    """Mueve el telescopio a unas coordenadas RA/DEC específicas.

    Body JSON
    ---------
    ra : float
        Ascensión Recta en horas (0.0 a 24.0).
    dec : float
        Declinación en grados (-90.0 a +90.0).

    Returns
    -------
    JSON
        ``{"ok": true}`` o error si las coordenadas son inválidas.

    Examples
    --------
    POST /api/telescope/goto
    Body: {"ra": 18.6, "dec": 38.78, "name": "Vega"}
    # Apunta a la estrella Vega

    ``name`` (opcional) es el objeto elegido en el catálogo: la página de
    espectadores muestra su ficha. Sin él, el objetivo queda sin nombre.
    """
    global _target
    payload = request.get_json(silent=True) or {}
    try:
        ra = float(payload["ra"])
        dec = float(payload["dec"])
    except (KeyError, TypeError, ValueError):
        return _json_err("Faltan 'ra' (horas) y 'dec' (grados)")
    try:
        tel.goto(ra, dec)
    except TelescopeError as exc:
        return _json_err(str(exc))
    name = str(payload.get("name") or "").strip()
    _target = {"name": name[:80]} if name else None
    return _json_ok()


@app.route("/api/telescope/tracking", methods=["POST"])
def api_telescope_tracking():
    """Activa o desactiva el tracking (seguimiento de estrellas).

    Body JSON
    ---------
    on : bool
        True para activar, False para desactivar.

    Returns
    -------
    JSON
        ``{"ok": true}`` o error si la montura no soporta tracking.
    """
    payload = request.get_json(silent=True) or {}
    try:
        tel.tracking(bool(payload.get("on")))
    except TelescopeError as exc:
        return _json_err(str(exc))
    return _json_ok()


# -------------------------------------------------------------------- cielo
# Todo sin conexión: catálogo y efeméride incluidos en src/skydata/.

@app.route("/api/sky/search")
def api_sky_search():
    """Busca objetos por nombre: planetas, Luna, Sol y catálogo (Messier, NGC,
    IC, estrellas con nombre).

    Parameters (query string)
    -------------------------
    q : str
        Texto a buscar ("M42", "ngc 7000", "orion", "jup"...).

    Returns
    -------
    JSON
        ``{"results": [obj, ...], "site": bool}``. Cada objeto trae ``ra``/``dec``
        de la fecha (listos para el goto), ``type``, ``mag``/``size`` o
        ``diameter``/``illuminated``, y ``alt``/``az`` si la montura sabe dónde
        está (``site``).
    """
    site = tel.site()
    try:
        results = sky.search(request.args.get("q", ""), site=site)
    except sky.SkyError as exc:
        return _json_err(str(exc))
    return _json_ok({"results": results, "site": site is not None})


@app.route("/api/sky/solar-system")
def api_sky_solar_system():
    """Posición actual del Sol, la Luna y los planetas (mismo formato que la búsqueda)."""
    site = tel.site()
    try:
        return _json_ok({"results": sky.solar_system(site=site), "site": site is not None})
    except sky.SkyError as exc:
        return _json_err(str(exc))


# ---------------------------------------------------------------- grabación

@app.route("/api/record/start", methods=["POST"])
def api_record_start():
    """Inicia una grabación de video AVI.

    Body JSON (opcional)
    --------------------
    duration : float
        Segundos tras los que se para sola (sin él, hasta pulsar parar).
    label : str
        Objeto grabado, para el nombre del archivo (``Jupiter_...avi``).

    Returns
    -------
    JSON
        ``{"path": str, "fps": int, "width": int, "height": int}``
    """
    payload = request.get_json(silent=True) or {}
    try:
        info = rec.start(duration=payload.get("duration"), label=payload.get("label"))
    except (RuntimeError, ValueError) as exc:
        return _json_err(str(exc))
    return _json_ok(info)


@app.route("/api/record/stop", methods=["POST"])
def api_record_stop():
    """Detiene la grabación actual.

    Returns
    -------
    JSON
        ``{"path": str, "frames": int, "duration": float}``

        o error 409 si no hay grabación en curso.
    """
    info = rec.stop()
    if info is None:
        return _json_err("No hay grabación en curso", 409)
    return _json_ok(info)


@app.route("/api/recordings")
def api_recordings():
    """Lista todas las grabaciones disponibles.

    Returns
    -------
    JSON
        ``{"recording": dict, "files": [{"name", "size", "mtime"}, ...]}``
    """
    return _json_ok({"recording": rec.status(), "files": rec.list_recordings()})


@app.route("/api/recordings/<name>", methods=["DELETE"])
def api_recording_delete(name):
    """Borra un archivo de grabación.

    Parameters
    ----------
    name : str
        Nombre del archivo a borrar (en la URL).

    Returns
    -------
    JSON
        ``{"ok": true}`` o error 404 si no existe.
    """
    try:
        rec.delete(name)
    except (ValueError, FileNotFoundError) as exc:
        return _json_err(str(exc), 404)
    return _json_ok()


@app.route("/recordings/<name>")
def download_recording(name):
    """Descarga un archivo de grabación.

    Parameters
    ----------
    name : str
        Nombre del archivo a descargar (en la URL).

    Returns
    -------
    Response
        El archivo como adjunto (Content-Disposition: attachment).

    Notes
    -----
    Se valida que el nombre no contenga ``/`` o ``\\`` para prevenir
    path traversal.
    """
    if "/" in name or "\\" in name:
        return _json_err("Nombre inválido", 400)
    path = os.path.join(config.RECORDINGS_DIR, name)
    return send_file(path, as_attachment=True)


class _ZipChunks:
    """Destino de ``zipfile`` que acumula lo escrito para ir enviándolo."""

    def __init__(self):
        self.parts = []

    def write(self, data):
        self.parts.append(bytes(data))
        return len(data)

    def flush(self):
        pass

    def take(self):
        data, self.parts = b"".join(self.parts), []
        return data


@app.route("/recordings.zip")
def download_recordings_zip():
    """Descarga varias grabaciones en un ZIP.

    Parameters (query string)
    -------------------------
    name : str, repetible
        Archivos a incluir. Sin ninguno, van todos.

    Returns
    -------
    Response
        ZIP sin compresión, generado mientras se envía.

    Notes
    -----
    Los AVI ya van en JPEG: comprimir apenas ahorraría y gastaría la CPU de la
    Pi. El ZIP se escribe por trozos de 1 MB mientras se envía, así que un
    vídeo de varios cientos de MB no se carga entero en memoria.
    """
    available = {f["name"] for f in rec.list_recordings()}
    wanted = request.args.getlist("name") or sorted(available)
    # Solo nombres de la lista: sin rutas, no hay path traversal posible.
    names = [n for n in wanted if n in available]
    if not names:
        return _json_err("No hay archivos que descargar", 404)

    def gen():
        out = _ZipChunks()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
            for name in names:
                path = os.path.join(config.RECORDINGS_DIR, name)
                info = zipfile.ZipInfo.from_file(path, arcname=name)
                with open(path, "rb") as src, zf.open(info, "w", force_zip64=True) as dst:
                    while True:
                        chunk = src.read(1 << 20)
                        if not chunk:
                            break
                        dst.write(chunk)
                        yield out.take()
        yield out.take()

    stamp = time.strftime("%Y%m%d_%H%M%S")
    return Response(gen(), mimetype="application/zip", headers={
        "Content-Disposition": 'attachment; filename="capturas_%s.zip"' % stamp})


# ------------------------------------------------------------------- logs

@app.route("/api/logs")
def api_logs():
    """Devuelve las últimas líneas de log del buffer en memoria.

    Parameters (query string)
    -------------------------
    level : str, optional
        Filtrar por nivel de log (INFO, WARNING, ERROR, etc.).

    Returns
    -------
    JSON
        ``{"log": str, "file": str}`` con las líneas y la ruta del
        fichero de log.
    """
    level = (request.args.get("level") or "").upper()
    tail = log.read_tail(500)
    if level:
        lines = [ln for ln in tail.splitlines() if "| %s |" % level in ln]
        tail = "\n".join(lines)
    return _json_ok({"log": tail, "file": log.LOG_FILE})


@app.route("/api/logs/clear", methods=["POST"])
def api_logs_clear():
    """Vacía el buffer de logs en memoria.

    Returns
    -------
    JSON
        ``{"cleared": true}``
    """
    log.clear_buffer()
    return _json_ok({"cleared": True})


@app.route("/api/logs", methods=["POST"])
def api_logs_push():
    """Registra un evento del navegador en el buffer del servidor.

    Body JSON
    ---------
    level : str, optional
        Nivel de log: INFO, WARNING, ERROR. Por defecto INFO.
    msg : str
        Mensaje a registrar.

    Returns
    -------
    JSON
        ``{"logged": true}``
    """
    data = request.get_json(silent=True) or {}
    level = logging.getLevelName(str(data.get("level") or "INFO").upper())
    msg = data.get("msg") or ""
    if msg:
        log.get_logger("web").log(level if isinstance(level, int) else logging.INFO, msg)
    return _json_ok({"logged": True})


@app.route("/api/logs/raw")
def api_logs_raw():
    """Devuelve los logs crudos en texto plano (para depuración).

    Returns
    -------
    Response
        Texto plano con Content-Type ``text/plain; charset=utf-8``.
    """
    tail = log.read_tail(2000)
    return Response(tail, mimetype="text/plain; charset=utf-8",
                   headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------ estado

def _status():
    return {
        "indi_connected": indi.connected,
        "camera": {**cam.status(), **cam.settings()},
        "telescope": tel.status(),
        "recording": rec.status(),
        "devices": _available_devices(),
        "viewers": _viewer_count(),
        "target": _target,
    }


# ------------------------------------------------------------- espectadores
# Objeto del último goto con nombre ({"name": ...}) y páginas de espectador
# abiertas (id → último aviso). Cada página se identifica con un id propio:
# detrás de Docker o de un proxy todas las IP pueden parecer la misma.
_target = None
_viewers = {}
_viewers_lock = threading.Lock()


def _viewer_count():
    limit = time.monotonic() - config.VIEWER_TIMEOUT
    with _viewers_lock:
        for vid in [v for v, seen in _viewers.items() if seen < limit]:
            del _viewers[vid]
        return len(_viewers)


def _target_card():
    """Ficha del objeto actual, calculada ahora (altura, fase...)."""
    if not _target:
        return None
    try:
        found = sky.search(_target["name"], limit=1, site=tel.site())
    except sky.SkyError:
        found = []
    if found and sky.fold(found[0]["name"]) == sky.fold(_target["name"]):
        return found[0]
    return {"name": _target["name"]}


@app.route("/ver")
def viewer_page():
    """Página de espectadores: vídeo y ficha del objeto, sin controles."""
    return app.send_static_file("viewer.html")


@app.route("/api/viewer")
def api_viewer():
    """Estado para la página de espectadores (ligero; la página pregunta cada 5 s).

    Parameters (query string)
    -------------------------
    id : str
        Identificador de la página (para contar espectadores).

    Returns
    -------
    JSON
        ``{"streaming": bool, "target": obj|null}``. ``target`` tiene el
        formato de ``/api/sky/search`` (o solo ``name`` si no está en el
        catálogo).
    """
    vid = request.args.get("id", "")[:64]
    if vid:
        with _viewers_lock:
            _viewers[vid] = time.monotonic()
    return _json_ok({"streaming": bool(cam.connected and cam.streaming), "target": _target_card()})


@app.route("/api/events")
def api_events():
    """Canal Server-Sent Events con el estado, el log y las grabaciones.

    Eventos:

    - ``status``: mismo contenido que ``/api/status``. Se envía al
      conectar, en cuanto cambia una propiedad INDI y al menos cada segundo.
    - ``log``: ``{"lines": [...]}`` con las líneas nuevas del log.
    - ``recordings``: ``{"files": [...]}`` cuando cambia la lista.

    Ocupa un hilo del servidor mientras el navegador lo mantiene abierto.
    """
    # OPTIMIZACIÓN: una sola conexión abierta por navegador, en vez de
    # sondeos periódicos (decenas de peticiones por minuto y cambios que
    # llegan tarde). Por ella el servidor empuja:
    #   - el estado, solo si ha cambiado (se compara el JSON serializado);
    #   - las líneas de log nuevas (número de secuencia, sin reenviar nada);
    #   - la lista de grabaciones, mirando el disco como mucho cada 3 s.
    # Entre vuelta y vuelta el hilo duerme en indi.wait_change() hasta que
    # llega un cambio INDI (o 1 s, para refrescar contadores como la
    # duración de la grabación): no consume CPU mientras no pasa nada.
    def gen():
        version = -1
        log_seq = 0
        last_status = last_files = None
        next_files = 0.0
        keepalive = time.monotonic()
        while True:
            # sort_keys: el mismo estado produce siempre el mismo texto, así
            # que comparar cadenas detecta "sin cambios" y no se envía nada.
            data = json.dumps(_status(), sort_keys=True)
            if data != last_status:
                last_status = data
                yield "event: status\ndata: %s\n\n" % data
            log_seq, lines = log.lines_since(log_seq)
            if lines:
                yield "event: log\ndata: %s\n\n" % json.dumps({"lines": lines})
            now = time.monotonic()
            if now >= next_files:
                next_files = now + 3.0
                files = json.dumps(rec.list_recordings())
                if files != last_files:
                    last_files = files
                    yield "event: recordings\ndata: {\"files\": %s}\n\n" % files
            # Comentario SSE cada 15 s: evita que proxies o waitress cierren la
            # conexión por inactividad cuando no cambia nada.
            if now - keepalive > 15:
                keepalive = now
                yield ": keepalive\n\n"
            new_version = indi.wait_change(version, timeout=1.0)
            if new_version != version:
                version = new_version
                # Agrupa ráfagas: el telescopio moviéndose actualiza varias
                # propiedades seguidas; como mucho ~5 envíos por segundo.
                time.sleep(0.2)

    # X-Accel-Buffering: que un proxy delante (nginx) no retenga los eventos.
    return Response(gen(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@app.route("/api/status")
def api_status():
    """Devuelve el estado completo del sistema (cámara + telescopio + grabación).

    Returns
    -------
    JSON
        ``{"indi_connected": bool, "camera": {...}, "telescope": {...}, "recording": {...}}``
    """
    return _json_ok(_status())


# -------------------------------------------------------------------- raíz

@app.route("/")
def index():
    """Sirve la interfaz web principal (index.html)."""
    return app.send_static_file("index.html")


@app.route("/api/docs/")
def api_docs():
    """Sirve la documentación Swagger UI de la API."""
    return app.send_static_file("docs.html")


if __name__ == "__main__":
    def _handle_shutdown(signum, frame):
        """Handler de SIGTERM/SIGINT para apagado limpio.

        En Docker, PID 1 ignora señales por defecto. Este handler
        convierte la señal en SystemExit para que Flask se detenga
        limpiamente.
        """
        logger.info("Recibida señal %s; apagando servidor", signum)
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _handle_shutdown)
    signal.signal(signal.SIGINT, _handle_shutdown)

    try:
        from waitress import create_server
        server = create_server(
            app,
            host=config.HOST,
            port=config.PORT,
            # Cada navegador ocupa 2 hilos de forma continua (canal SSE +
            # petición de frame en espera), más las peticiones sueltas.
            threads=config.WEB_THREADS,
        )
        logger.info("Arrancando waitress en %s:%s", config.HOST, config.PORT)
        server.run()
    except ImportError:
        logger.info("waitress no disponible; usando servidor de desarrollo Flask")
        app.run(host=config.HOST, port=config.PORT, threaded=True)
