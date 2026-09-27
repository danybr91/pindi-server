"""Smoke test de la API y del generador MJPEG sin necesidad de INDI.

Uso: python3 tests/test_smoke_app.py  (desde la raíz del proyecto)
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

# sin INDI: un puerto cerrado para que el test no dependa del entorno
# (dentro del contenedor INDI_HOST apunta a un indiserver real)
os.environ["INDI_HOST"] = "127.0.0.1"
os.environ["INDI_PORT"] = "1"
import tempfile  # noqa: E402
os.environ["PISERVER_DATA_DIR"] = tempfile.mkdtemp()
os.environ["PISERVER_RECORDINGS_DIR"] = tempfile.mkdtemp()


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
                 "/api/sky/search", "/api/sky/solar-system",
                 "/api/record/start", "/recordings/<name>", "/api/device/<device>/<propname>"]:
        assert want in rules, (want, rules)
    print("OK: todas las rutas registradas")

    for url, code in {"/": 200, "/api/status": 200, "/api/devices": 200,
                      "/api/camera/status": 200, "/api/telescope/status": 200,
                      "/api/recordings": 200, "/api/logs": 200,
                      "/api/sky/search?q=m42": 200, "/api/sky/solar-system": 200,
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

    # /stream/frame: 204 sin streaming, JPEG con streaming
    assert client.get("/stream/frame").status_code == 204
    app.cam.streaming = True
    r = client.get("/stream/frame")
    assert r.status_code == 200 and r.mimetype == "image/jpeg", r.status_code
    app.cam.streaming = False
    print("OK: /stream/frame")

    # ajustes: la exposición de captura se guarda sin enviar nada a INDI
    r = client.post("/api/camera/settings", json={"exposure": 2.5})
    assert r.status_code == 200 and app.cam.status()["exposure"] == 2.5, r.get_json()
    r = client.post("/api/camera/settings", json={"no_existe": 1})
    assert r.status_code == 400
    print("OK: /api/camera/settings")

    # log desde el navegador con nivel inválido no rompe
    r = client.post("/api/logs", json={"level": "BASIC_FORMAT", "msg": "x"})
    assert r.status_code == 200
    print("OK: POST /api/logs")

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

    # captura: estado inicial y error sin cámara
    r = client.get("/api/camera/capture")
    assert r.status_code == 200 and r.get_json()["data"]["state"] == "idle"
    assert client.post("/api/camera/snapshot", json={}).status_code == 400
    print("OK: captura (estado y error sin cámara)")

    # canal de eventos: el primer evento es el estado completo
    resp = client.get("/api/events", buffered=False)
    first = next(iter(resp.response))
    first = first.decode() if isinstance(first, bytes) else first
    assert first.startswith("event: status\ndata: {"), first[:60]
    assert '"telescope"' in first and '"devices"' in first
    resp.close()
    print("OK: /api/events")

    # descarga de varias grabaciones en un ZIP (sin selección: todas)
    import io
    import zipfile
    import config
    for name, data in (("a.avi", b"RIFF" + b"x" * 3000000), ("b.fits", b"SIMPLE")):
        with open(os.path.join(config.RECORDINGS_DIR, name), "wb") as fh:
            fh.write(data)
    zf = zipfile.ZipFile(io.BytesIO(client.get("/recordings.zip").get_data()))
    assert sorted(zf.namelist()) == ["a.avi", "b.fits"], zf.namelist()
    assert zf.read("a.avi")[:4] == b"RIFF" and len(zf.read("a.avi")) == 3000004
    zf = zipfile.ZipFile(io.BytesIO(client.get("/recordings.zip?name=b.fits").get_data()))
    assert zf.namelist() == ["b.fits"]
    assert client.get("/recordings.zip?name=../config.py").status_code == 404
    print("OK: /recordings.zip")

    # interfaz: cada página, su CSS y todos los módulos JS que importa responden
    import re

    def page_files(url):
        html = client.get(url).get_data(as_text=True)
        pending = re.findall(r'(?:src|href)="(/static/[^"]+)"', html)
        seen = set()
        while pending:
            ref = pending.pop()
            if ref in seen:
                continue
            seen.add(ref)
            r = client.get(ref)
            assert r.status_code == 200, ref
            if ref.endswith(".js"):
                base = ref.rsplit("/", 1)[0]
                pending += [base + "/" + m for m in re.findall(r'from "\./([^"]+)"', r.get_data(as_text=True))]
            r.close()
        return seen

    seen = page_files("/")
    assert {"/static/js/main.js", "/static/css/app.css", "/static/js/indi.js"} <= seen, seen
    print("OK: / y sus módulos (%d archivos)" % len(seen))
    seen = page_files("/ver")
    assert {"/static/js/viewer.js", "/static/js/frames.js", "/static/js/stack.js"} <= seen, seen
    print("OK: /ver y sus módulos (%d archivos)" % len(seen))

    # propiedades fijadas en la pestaña Cámara (📌): por dispositivo, sin repetidos
    r = client.put("/api/camera/pinned", json={"props": ["MENU002", "CCD_GAIN", "MENU002"]})
    assert r.status_code == 200 and r.get_json()["data"] == ["MENU002", "CCD_GAIN"], r.get_json()
    assert client.get("/api/camera/presets").get_json()["data"]["pinned"] == ["MENU002", "CCD_GAIN"]
    assert client.put("/api/camera/pinned", json={"props": "MENU002"}).status_code == 400
    assert client.put("/api/camera/pinned", json={"props": []}).get_json()["data"] == []
    print("OK: /api/camera/pinned")

    # espectadores: recuento por id de página y ficha del objeto del goto
    d = client.get("/api/viewer?id=a").get_json()["data"]
    assert d == {"streaming": False, "target": None}, d
    client.get("/api/viewer?id=b")
    assert client.get("/api/status").get_json()["data"]["viewers"] == 2
    app._target = {"name": "Júpiter"}
    t = client.get("/api/viewer").get_json()["data"]["target"]
    assert t["name"] == "Júpiter" and t["type"] == "Sistema solar" and t["distance_au"] > 3, t
    app._target = {"name": "Objeto sin catálogo"}
    assert client.get("/api/viewer").get_json()["data"]["target"] == {"name": "Objeto sin catálogo"}
    app._target = None
    print("OK: /api/viewer (espectadores y ficha)")

    # documentación Swagger: la página y todo lo que carga responden, y no usa
    # SwaggerUIStandalonePreset sin cargar su script (dejaba la página en blanco)
    import re
    r = client.get("/api/docs/")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    for ref in re.findall(r'(?:src|href|url:)\s*=?\s*"(/static/[^"]+)"', html):
        assert client.get(ref).status_code == 200, ref
    if "SwaggerUIStandalonePreset" in html:
        assert "swagger-ui-standalone-preset.js" in html
    print("OK: /api/docs/")

    # token de acceso
    import config
    config.API_TOKEN = "s3cret"
    try:
        assert client.get("/").status_code == 200
        assert client.get("/api/docs/").status_code == 200
        assert client.get("/static/openapi.json").status_code == 200
        assert client.get("/api/status").status_code == 401
        assert client.get("/stream/frame").status_code == 401
        assert client.get("/api/status", headers={"X-Api-Token": "s3cret"}).status_code == 200
        assert client.post("/api/login", json={"token": "mal"}).status_code == 401
        r = client.post("/api/login", json={"token": "s3cret"})
        assert r.status_code == 200 and "pitel_token=s3cret" in r.headers.get("Set-Cookie", "")
        assert client.get("/api/status").status_code == 200  # la cookie queda en el cliente
        # espectadores: la página siempre; sus datos, sin token solo con PUBLIC_VIEW
        anon = app.app.test_client()
        assert anon.get("/ver").status_code == 200
        assert anon.get("/api/viewer").status_code == 401
        config.PUBLIC_VIEW = True
        assert anon.get("/api/viewer").status_code == 200
        assert anon.get("/stream/frame").status_code == 204
        assert anon.get("/api/status").status_code == 401, "el control sigue cerrado"
        assert anon.post("/api/telescope/goto", json={"ra": 1, "dec": 1}).status_code == 401
    finally:
        config.API_TOKEN = ""
        config.PUBLIC_VIEW = False
    print("OK: token de acceso (y vista pública)")

    app.indi.stop()
    print("SMOKE OK")


if __name__ == "__main__":
    main()
