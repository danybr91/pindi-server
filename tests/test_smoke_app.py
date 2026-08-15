"""Smoke test de la API y del generador MJPEG sin necesidad de INDI.

Uso: python3 tests/test_smoke_app.py  (desde la raíz del proyecto)
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["PISERVER_AUTO_START_INDISERVER"] = "0"


def main():
    import app
    app.app.config["TESTING"] = True
    client = app.app.test_client()

    # rutas registradas
    rules = sorted(r.rule for r in app.app.url_map.iter_rules())
    for want in ["/", "/stream/mjpeg", "/api/status", "/api/devices", "/api/recordings",
                 "/api/logs", "/api/camera/status", "/api/camera/settings",
                 "/api/camera/snapshot", "/api/camera/stream/start", "/api/camera/stream/stop",
                 "/api/telescope/status", "/api/telescope/position", "/api/telescope/goto",
                 "/api/record/start", "/recordings/<name>", "/api/device/<device>/<propname>"]:
        assert want in rules, (want, rules)
    print("OK: todas las rutas registradas")

    for url, code in {"/": 200, "/api/status": 200, "/api/devices": 200,
                      "/api/camera/status": 200, "/api/telescope/status": 200,
                      "/api/recordings": 200, "/api/logs": 200,
                      "/api/telescope/position": 400, "/api/camera/settings": 405}.items():
        r = client.get(url)
        assert r.status_code == code, (url, r.status_code)
        print("GET", url, "->", r.status_code)

    # generador MJPEG: con un frame inyectado y el stream activo debe emitir un
    # chunk multipart (el generador cierra cuando el stream está apagado)
    app.cam.latest_frame = b"\xff\xd8fake\xff\xd9"
    app.cam.streaming = True
    app.cam.connected = True
    resp = app.stream_mjpeg()
    gen = resp.response if not isinstance(resp.response, type(resp)) else iter(resp.response)
    chunk = next(iter(gen))
    assert chunk.startswith(b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"), chunk[:60]
    assert chunk.endswith(b"\r\n")
    print("OK: generador /stream/mjpeg emite chunk multipart")

    # ... y cierra cuando se apaga el stream
    app.cam.streaming = False
    resp = app.stream_mjpeg()
    gen = resp.response if not isinstance(resp.response, type(resp)) else iter(resp.response)
    try:
        next(iter(gen))
        assert False, "el generador no debería emitir con el stream apagado"
    except StopIteration:
        pass
    print("OK: generador /stream/mjpeg cierra con el stream apagado")

    # errores de API sin dispositivo
    r = client.post("/api/camera/connect")
    assert r.status_code == 400 and r.get_json()["ok"] is False
    print("POST /api/camera/connect -> 400")
    r = client.post("/api/telescope/goto", json={"ra": 3, "dec": 20})
    assert r.status_code == 400
    print("POST /api/telescope/goto -> 400")
    r = client.post("/api/device/CCD%20Simulator/CCD_EXPOSURE",
                    json={"values": {"CCD_EXPOSURE_VALUE": 1}})
    assert r.status_code == 404
    print("POST /api/device (sin dispositivo) -> 404")

    app.indi.stop()
    print("SMOKE OK")


if __name__ == "__main__":
    main()
