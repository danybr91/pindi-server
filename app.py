from flask import Flask, Response, jsonify, request
from werkzeug.exceptions import HTTPException

import camera
import config
import log
import servers
from telescope import NexStarController, TelescopeError

log.setup()
logger = log.get_logger("app")

# La app arranca MediaMTX si no está ya escuchando.
servers.start_mediamtx()

app = Flask(__name__)

cam = camera.CameraManager()
tel = NexStarController(mock=config.DEV_MODE)

_OPTIONS = camera.enumerate_camera_options()

logger.info(
    "Arrancando Pi-Telescope | DEV_MODE=%s | cámara=%s | serial=%s @ %s | ffmpeg=%s | rtsp=%s",
    config.DEV_MODE, config.CAMERA_DEVICE, config.SERIAL_PORT, config.SERIAL_BAUD,
    config.FFMPEG, config.MEDIAMTX_RTSP_URL,
)
logger.info("Opciones de cámara detectadas: %s", _OPTIONS)


def _json_ok(data=None):
    return jsonify({"ok": True, **({"data": data} if data is not None else {})})


def _json_err(msg, code=400):
    logger.warning("API %s %s -> %s: %s", request.method, request.path, code, msg)
    return jsonify({"ok": False, "error": msg}), code


@app.errorhandler(HTTPException)
def _handle_http_error(e):
    logger.warning("HTTP %s %s -> %s", request.method, request.path, e.code)
    return jsonify({"ok": False, "error": f"HTTP {e.code}: {e.description}"}), e.code


@app.errorhandler(Exception)
def _handle_exception(e):
    logger.error(
        "Excepción no controlada en %s %s: %s",
        request.method, request.path, e, exc_info=True,
    )
    return jsonify({"ok": False, "error": f"Error interno: {type(e).__name__}: {e}"}), 500


def _opts_from_request(payload, key, default):
    opt = payload.get(key) or {}
    return {
        "width": int(opt.get("width", default["width"])),
        "height": int(opt.get("height", default["height"])),
        "fps": int(opt.get("fps", default["fps"])),
    }


# ---------------------------------------------------------------- cámara

@app.route("/api/camera-options")
def api_camera_options():
    return _json_ok(_OPTIONS)


@app.route("/api/stream/start", methods=["POST"])
def api_stream_start():
    payload = request.get_json(silent=True) or {}
    opts = _opts_from_request(payload, "mjpg", config.DEFAULT_MJPEG)
    try:
        cam.start_stream(opts)
    except RuntimeError as exc:
        return _json_err(str(exc))
    return _json_ok(cam.get_status())


@app.route("/api/stream/stop", methods=["POST"])
def api_stream_stop():
    cam.stop_stream()
    return _json_ok(cam.get_status())


@app.route("/stream/mjpeg")
def stream_mjpeg():
    if not cam.is_streaming():
        return _json_err("El directo no está activo", 409)

    def gen():
        for frame in cam.iter_frames():
            yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + frame + b"\r\n"

    return Response(
        gen(),
        mimetype="multipart/x-mixed-replace; boundary=frame",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Access-Control-Allow-Origin": "*",
        },
    )


# ---------------------------------------------------------------- telescopio

@app.route("/api/telescope/status")
def api_telescope_status():
    return _json_ok(tel.status())


@app.route("/api/telescope/position")
def api_telescope_position():
    try:
        ra, dec = tel.get_position()
        return _json_ok({"ra": ra, "dec": dec, "slew": tel.get_slew_status()})
    except TelescopeError as exc:
        return _json_err(str(exc))


@app.route("/api/telescope/move", methods=["POST"])
def api_telescope_move():
    payload = request.get_json(silent=True) or {}
    try:
        tel.move(payload.get("dir", ""))
    except TelescopeError as exc:
        return _json_err(str(exc))
    return _json_ok()


@app.route("/api/telescope/stop", methods=["POST"])
def api_telescope_stop():
    try:
        tel.stop()
    except TelescopeError as exc:
        return _json_err(str(exc))
    return _json_ok()


@app.route("/api/telescope/rate", methods=["POST"])
def api_telescope_rate():
    payload = request.get_json(silent=True) or {}
    try:
        tel.set_rate(payload.get("rate", config.TELESCOPE_DEFAULT_RATE))
    except TelescopeError as exc:
        return _json_err(str(exc))
    return _json_ok()


# ------------------------------------------------------------------- estado

@app.route("/api/logs")
def api_logs():
    level = (request.args.get("level") or "").upper()
    tail = log.read_tail(500)
    if level:
        lines = [ln for ln in tail.splitlines() if f"| {level} |" in ln]
        tail = "\n".join(lines)
    return _json_ok({"log": tail, "file": log.LOG_FILE})


@app.route("/api/status")
def api_status():
    status = cam.get_status()
    status["telescope"] = tel.status()
    return _json_ok(status)


# ------------------------------------------------------------------- raíz

@app.route("/")
def index():
    return app.send_static_file("index.html")


if __name__ == "__main__":
    app.run(host=config.HOST, port=config.PORT, threaded=True)
