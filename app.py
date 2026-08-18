"""Pi-Telescope: servidor web de control por INDI.

API REST + streaming MJPEG. Todo el control del hardware (cámara y montura)
se hace exclusivamente a través del servidor INDI.
"""

from flask import Flask, Response, jsonify, request, send_file
from werkzeug.exceptions import HTTPException

import os
import signal
import threading
import time
import logging

import camera
import config
import log
import servers
from indi import INDIClient
from recording import RecordingManager
from telescope import TelescopeController, TelescopeError

log.setup()
logger = log.get_logger("app")

app = Flask(__name__)

# El cliente INDI se conecta en segundo plano con reconexión automática.
indi = INDIClient()
indi.start()

cam = camera.CameraController(indi)
tel = TelescopeController(indi)
rec = RecordingManager(cam)

logger.info(
    "Arrancando Pi-Telescope | INDI=%s:%s | cámara='%s' | telescopio='%s' | "
    "drivers=%s | auto_indiserver=%s",
    config.INDI_HOST, config.INDI_PORT, config.CAMERA_DEVICE,
    config.TELESCOPE_DEVICE, ",".join(config.INDI_DRIVERS),
    config.AUTO_START_INDISERVER,
)

servers.start_indiserver()


def _auto_detect_devices():
    """Espera a que INDI tenga dispositivos y auto-detecta cámara/telescopio."""
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if indi.list_devices():
            break
        time.sleep(0.5)
    # Esperar a que cada dispositivo reciba DRIVER_INFO (señal de carga completa)
    deadline2 = time.monotonic() + 15
    while time.monotonic() < deadline2:
        devices = indi.list_devices()
        all_ready = all(
            "DRIVER_INFO" in indi.devices.get(d, {})
            for d in devices
        ) and len(devices) > 0
        if all_ready:
            break
        time.sleep(0.3)
    # Auto-detectar cámara si el dispositivo configurado no existe
    if cam.device not in indi.list_devices():
        detected = cam.detect_device()
        if detected:
            cam.set_device(detected)
        else:
            logger.warning("No se encontró ninguna cámara en INDI")
    else:
        logger.info("Cámara configurada encontrada: %s", cam.device)
    # Auto-detectar telescopio si el dispositivo configurado no existe
    if tel.device not in indi.list_devices():
        detected = tel.detect_device()
        if detected:
            tel.set_device(detected)
        else:
            logger.warning("No se encontró ningún telescopio en INDI")
    else:
        logger.info("Telescopio configurado encontrado: %s", tel.device)


threading.Thread(target=_auto_detect_devices, daemon=True, name="auto-detect").start()


def _json_ok(data=None):
    return jsonify({"ok": True, **({"data": data} if data is not None else {})})


def _json_err(msg, code=400):
    return jsonify({"ok": False, "error": msg}), code


@app.errorhandler(404)
def _handle_404(e):
    return jsonify({"ok": False, "error": "Ruta no encontrada"}), 404


@app.errorhandler(HTTPException)
def _handle_http_exception(e):
    return jsonify({"ok": False, "error": "HTTP %s: %s" % (e.code, e.description)}), e.code


@app.errorhandler(Exception)
def _handle_exception(e):
    logger.error("Excepción no controlada: %s", e, exc_info=True)
    return jsonify({"ok": False, "error": "Error interno: %s" % type(e).__name__}), 500


# ------------------------------------------------------------------- INDI

def _prop_to_dict(prop, with_blob=False):
    elements = {}
    for name, elem in prop.elements.items():
        value = elem.value
        if isinstance(value, bytes):
            elements[name] = {
                "type": "blob",
                "size": len(value),
                "format": elem.attrs.get("format", ""),
                "label": elem.label,
                **({"_data": value.decode("latin1")} if with_blob else {}),
            }
        else:
            elements[name] = {"type": prop.kind, "value": value, "label": elem.label}
    return {
        "name": prop.name,
        "label": prop.label,
        "group": prop.group,
        "state": prop.state,
        "perm": prop.perm,
        "kind": prop.kind,
        "elements": elements,
    }


@app.route("/api/devices")
def api_devices():
    devices = {}
    for device in indi.list_devices():
        devices[device] = [
            _prop_to_dict(prop)
            for prop in indi.devices[device].values()
        ]
    return _json_ok({
        "connected": indi.connected,
        "devices": devices,
        "host": "%s:%s" % (config.INDI_HOST, config.INDI_PORT),
    })


@app.route("/api/device/<device>/<propname>")
def api_device_prop(device, propname):
    prop = indi.get_property(device, propname)
    if prop is None:
        return _json_err("Propiedad no encontrada: %s/%s" % (device, propname), 404)
    return _json_ok(_prop_to_dict(prop))


@app.route("/api/device/<device>/<propname>", methods=["POST"])
def api_device_set(device, propname):
    prop = indi.get_property(device, propname)
    if prop is None:
        return _json_err("Propiedad no encontrada: %s/%s" % (device, propname), 404)
    payload = request.get_json(silent=True) or {}
    values = payload.get("values")
    if not isinstance(values, dict) or not values:
        return _json_err("Falta 'values' (dict nombre -> valor)")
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
    """Lista dispositivos clasificados por tipo (cámara, telescopio, otro)."""
    _CAM_KW = {"ccd", "camera", "zwo", "qhy", "altair", "asi", "v4l2"}
    _TEL_KW = {"telescope", "mount", "celestron", "eqmod", "skywatcher", "losmandy", "ioptron", "gemini"}
    cameras = []
    telescopes = []
    other = []
    for name in indi.list_devices():
        props = indi.devices.get(name, {})
        prop_names = set(props.keys())
        lower = name.lower()
        if ("CCD1" in prop_names or "CCD_EXPOSURE" in prop_names or
                any(k in lower for k in _CAM_KW)):
            cameras.append(name)
        elif ("EQUATORIAL_EOD_COORD" in prop_names or "TELESCOPE_MOTION_NS" in prop_names or
              any(k in lower for k in _TEL_KW)):
            telescopes.append(name)
        else:
            other.append(name)
    return _json_ok({
        "cameras": cameras,
        "telescopes": telescopes,
        "other": other,
        "active_camera": cam.device,
        "active_telescope": tel.device,
    })


@app.route("/api/camera/device", methods=["POST"])
def api_camera_set_device():
    payload = request.get_json(silent=True) or {}
    device = payload.get("device")
    if not device:
        return _json_err("Falta 'device'")
    if device not in indi.list_devices():
        return _json_err("Dispositivo no encontrado: %s" % device, 404)
    cam.set_device(device)
    return _json_ok({"device": cam.device})


@app.route("/api/telescope/device", methods=["POST"])
def api_telescope_set_device():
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
    return _json_ok({**cam.status(), **cam.settings()})


@app.route("/api/camera/connect", methods=["POST"])
def api_camera_connect():
    try:
        cam.connect()
    except camera.CameraError as exc:
        return _json_err(str(exc))
    return _json_ok(cam.status())


@app.route("/api/camera/disconnect", methods=["POST"])
def api_camera_disconnect():
    cam.disconnect()
    return _json_ok(cam.status())


@app.route("/api/camera/settings", methods=["POST"])
def api_camera_settings():
    payload = request.get_json(silent=True) or {}
    try:
        if "exposure" in payload:
            cam.set_exposure(payload["exposure"])
        if "stream_exposure" in payload:
            cam.set_stream_exposure(payload["stream_exposure"])
        if "gain" in payload:
            cam.set_gain(payload["gain"])
        if "offset" in payload:
            cam.set_offset(payload["offset"])
        if "temperature" in payload:
            cam.set_temperature(payload["temperature"])
        if "binning" in payload:
            cam.set_binning(payload["binning"])
        if "frame_type" in payload:
            cam.set_frame_type(payload["frame_type"])
        if isinstance(payload.get("resolution"), dict):
            cam.set_resolution(payload["resolution"]["width"],
                               payload["resolution"]["height"])
    except (camera.CameraError, KeyError, TypeError, ValueError) as exc:
        return _json_err("Ajuste inválido: %s" % exc)
    return _json_ok(cam.settings())


@app.route("/api/camera/property", methods=["POST"])
def api_camera_property():
    """Generic setter: {name, value} → routes to the right camera method."""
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


@app.route("/api/camera/stream/start", methods=["POST"])
def api_camera_stream_start():
    try:
        cam.start_stream()
    except camera.CameraError as exc:
        return _json_err(str(exc))
    return _json_ok(cam.status())


@app.route("/api/camera/stream/stop", methods=["POST"])
def api_camera_stream_stop():
    cam.stop_stream()
    return _json_ok(cam.status())


@app.route("/api/camera/snapshot", methods=["POST"])
def api_camera_snapshot():
    payload = request.get_json(silent=True) or {}
    try:
        path = cam.snapshot(exposure=payload.get("exposure"))
    except camera.CameraError as exc:
        return _json_err(str(exc))
    return _json_ok({"file": path.replace("\\", "/").split("/")[-1]})


@app.route("/stream/mjpeg")
def stream_mjpeg():
    """Stream MJPEG via multipart/x-mixed-replace.

    The browser consumes this with fetch() + ReadableStream (not <img>),
    which works in both Chrome and Firefox with minimal latency.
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
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Access-Control-Allow-Origin": "*",
        },
    )


@app.route("/stream/frame")
def stream_frame():
    """Returns the latest camera frame as a single JPEG.

    Used by the browser for low-latency frame polling (alternative to
    multipart streaming). Returns 204 when no frame is available.
    """
    frame = cam.latest_frame
    if not frame or not cam.streaming or not cam.connected:
        return Response(status=204)
    return Response(
        frame,
        mimetype="image/jpeg",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Access-Control-Allow-Origin": "*",
        },
    )


# --------------------------------------------------------------- telescopio

@app.route("/api/telescope/connect", methods=["POST"])
def api_telescope_connect():
    try:
        tel.connect()
    except TelescopeError as exc:
        return _json_err(str(exc))
    return _json_ok(tel.status())


@app.route("/api/telescope/disconnect", methods=["POST"])
def api_telescope_disconnect():
    tel.disconnect()
    return _json_ok(tel.status())


@app.route("/api/telescope/status")
def api_telescope_status():
    return _json_ok(tel.status())


@app.route("/api/telescope/position")
def api_telescope_position():
    pos = tel.position()
    if pos is None:
        return _json_err("El telescopio no expone posición")
    return _json_ok(pos)


@app.route("/api/telescope/move", methods=["POST"])
def api_telescope_move():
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
    tel.stop()
    return _json_ok()


@app.route("/api/telescope/abort", methods=["POST"])
def api_telescope_abort():
    try:
        tel.abort()
    except TelescopeError as exc:
        return _json_err(str(exc))
    return _json_ok()


@app.route("/api/telescope/rate", methods=["POST"])
def api_telescope_rate():
    payload = request.get_json(silent=True) or {}
    try:
        rate = tel.set_rate(payload.get("rate", config.TELESCOPE_DEFAULT_RATE))
    except TelescopeError as exc:
        return _json_err(str(exc))
    return _json_ok({"rate": rate})


@app.route("/api/telescope/goto", methods=["POST"])
def api_telescope_goto():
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
    return _json_ok()


@app.route("/api/telescope/tracking", methods=["POST"])
def api_telescope_tracking():
    payload = request.get_json(silent=True) or {}
    try:
        tel.tracking(bool(payload.get("on")))
    except TelescopeError as exc:
        return _json_err(str(exc))
    return _json_ok()


# ---------------------------------------------------------------- grabación

@app.route("/api/record/start", methods=["POST"])
def api_record_start():
    try:
        info = rec.start()
    except (RuntimeError, ValueError) as exc:
        return _json_err(str(exc))
    return _json_ok(info)


@app.route("/api/record/stop", methods=["POST"])
def api_record_stop():
    info = rec.stop()
    if info is None:
        return _json_err("No hay grabación en curso", 409)
    return _json_ok(info)


@app.route("/api/recordings")
def api_recordings():
    return _json_ok({"recording": rec.status(), "files": rec.list_recordings()})


@app.route("/api/recordings/<name>", methods=["DELETE"])
def api_recording_delete(name):
    try:
        rec.delete(name)
    except (ValueError, FileNotFoundError) as exc:
        return _json_err(str(exc), 404)
    return _json_ok()


@app.route("/recordings/<name>")
def download_recording(name):
    if "/" in name or "\\" in name:
        return _json_err("Nombre inválido", 400)
    path = os.path.join(config.RECORDINGS_DIR, name)
    return send_file(path, as_attachment=True)


# ------------------------------------------------------------------- logs

@app.route("/api/logs")
def api_logs():
    level = (request.args.get("level") or "").upper()
    tail = log.read_tail(500)
    if level:
        lines = [ln for ln in tail.splitlines() if "| %s |" % level in ln]
        tail = "\n".join(lines)
    return _json_ok({"log": tail, "file": log.LOG_FILE})


@app.route("/api/logs/clear", methods=["POST"])
def api_logs_clear():
    log.clear_buffer()
    return _json_ok({"cleared": True})


@app.route("/api/logs", methods=["POST"])
def api_logs_push():
    """Registra un evento del navegador en el buffer del servidor."""
    data = request.get_json(silent=True) or {}
    level = (data.get("level") or "INFO").upper()
    msg = data.get("msg") or ""
    if msg:
        log.get_logger("web").log(
            getattr(__import__("logging"), level, logging.INFO), msg
        )
    return _json_ok({"logged": True})


@app.route("/api/logs/raw")
def api_logs_raw():
    tail = log.read_tail(2000)
    return Response(tail, mimetype="text/plain; charset=utf-8",
                   headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------ estado

@app.route("/api/status")
def api_status():
    data = {
        "indi_connected": indi.connected,
        "camera": {**cam.status(), **cam.settings()},
        "telescope": tel.status(),
        "recording": rec.status(),
    }
    return _json_ok(data)


# -------------------------------------------------------------------- raíz

@app.route("/")
def index():
    return app.send_static_file("index.html")


@app.route("/api/docs/")
def api_docs():
    return app.send_static_file("docs.html")


if __name__ == "__main__":
    # como PID 1 en el contenedor, las señales con disposición por defecto se
    # ignoran (man pid_namespaces): hay que capturar SIGTERM/SIGINT para que
    # podman/podman-compose puedan parar el contenedor sin recurrir a SIGKILL
    def _handle_shutdown(signum, frame):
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
            threads=4,
        )
        logger.info("Arrancando waitress en %s:%s", config.HOST, config.PORT)
        server.run()
    except ImportError:
        logger.info("waitress no disponible; usando servidor de desarrollo Flask")
        app.run(host=config.HOST, port=config.PORT, threaded=True)
