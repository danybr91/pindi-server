"""Pi-Telescope: servidor web de control por INDI.

API REST + streaming MJPEG. Todo el control del hardware (cámara y montura)
se hace exclusivamente a través del servidor INDI.
"""

from flask import Flask, Response, jsonify, request, send_file
from werkzeug.exceptions import HTTPException

import os
import signal
import time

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


def _json_ok(data=None):
    return jsonify({"ok": True, **({"data": data} if data is not None else {})})


def _json_err(msg, code=400):
    logger.warning("API %s %s -> %s: %s", request.method, request.path, code, msg)
    return jsonify({"ok": False, "error": msg}), code


@app.errorhandler(404)
def _handle_404(e):
    return jsonify({"ok": False, "error": "Ruta no encontrada"}), 404


@app.errorhandler(HTTPException)
def _handle_http_exception(e):
    logger.warning("HTTP %s %s -> %s: %s", request.method, request.path, e.code, e.description)
    return jsonify({"ok": False, "error": "HTTP %s: %s" % (e.code, e.description)}), e.code


@app.errorhandler(Exception)
def _handle_exception(e):
    logger.error("Excepción no controlada en %s %s: %s",
                 request.method, request.path, e, exc_info=True)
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
    def gen():
        # cierra la conexión si el stream se apaga (o la cámara se desconecta)
        # durante más de ~3 s; así el navegador no se queda con el último frame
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


if __name__ == "__main__":
    # como PID 1 en el contenedor, las señales con disposición por defecto se
    # ignoran (man pid_namespaces): hay que capturar SIGTERM/SIGINT para que
    # podman/podman-compose puedan parar el contenedor sin recurrir a SIGKILL
    def _handle_shutdown(signum, frame):
        logger.info("Recibida señal %s; apagando servidor", signum)
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _handle_shutdown)
    signal.signal(signal.SIGINT, _handle_shutdown)
    app.run(host=config.HOST, port=config.PORT, threaded=True)
