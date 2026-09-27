"""Prueba de integración real con indiserver + simuladores (indi-bin).

Uso: python3 tests/test_integration.py   (desde la raíz del proyecto)

Requiere el paquete `indi-bin` (indiserver y los simuladores). Si no está
instalado o el servidor no responde, se muestra SKIP y se sale con 0.
"""

import os
import socket
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import tempfile  # noqa: E402

# no tocar los ajustes guardados de la app (el test puede correr en su contenedor)
os.environ["PISERVER_DATA_DIR"] = tempfile.mkdtemp()

import config  # noqa: E402


def _port_open(host, port, timeout=0.5):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def main():
    if not _port_open(config.INDI_HOST, config.INDI_PORT):
        print("SKIP: indiserver no disponible en %s:%s" % (config.INDI_HOST, config.INDI_PORT))
        return 0

    from indi import INDIClient
    from camera import CameraController
    from recording import RecordingManager
    from telescope import TelescopeController

    indi = INDIClient().start()
    cam = CameraController(indi)
    tel = TelescopeController(indi)
    rec = RecordingManager(cam)

    from indi import INDIError

    # --- esperar a que el cliente esté conectado y aparezcan los dispositivos ---
    deadline = time.time() + 25
    while time.time() < deadline:
        if indi.connected and cam.device in indi.list_devices() \
                and tel.device in indi.list_devices():
            break
        try:
            indi.get_properties()  # re-solicitar para que los drivers respondan
        except INDIError:
            pass
        time.sleep(0.5)
    assert cam.device in indi.list_devices(), "no apareció el CCD"
    assert tel.device in indi.list_devices(), "no apareció el telescopio"
    print("OK: dispositivos registrados")

    # --- cámara: conectar y arrancar el streaming -------------------------
    cam.connect(timeout=20)
    assert cam.connected, "cámara no conectada"
    cam.start_stream(timeout=20)
    assert cam.streaming, "streaming no arrancado"

    frame = cam.wait_frame(timeout=20)
    assert frame and frame[:2] == b"\xff\xd8", "no llegan frames JPEG del CCD1"
    print("OK: frame recibido (%d bytes, %s)" % (len(frame), cam.last_frame_format))

    # --- ajustes ----------------------------------------------------------
    new_exp = 0.5
    cam.stop_stream()
    time.sleep(1)
    cam.set_exposure(new_exp)
    cam.set_stream_exposure(config.STREAM_EXPOSURE)
    deadline = time.time() + 15
    s = None
    while time.time() < deadline:
        s = cam.settings()
        props = s.get("properties", {})
        exp_info = props.get("exposure")
        exp_val = exp_info.get("value") if isinstance(exp_info, dict) else None
        if exp_val == new_exp:
            break
        cam.set_exposure(new_exp)
        time.sleep(0.3)
    props = s.get("properties", {}) if s else {}
    exp_val = props.get("exposure", {}).get("value") if isinstance(props.get("exposure"), dict) else None
    assert exp_val == new_exp, "exposure esperado %s, got %r" % (new_exp, exp_val)
    print("OK: ajustes de captura")

    # --- grabación de unos segundos ----------------------------------------
    cam.set_exposure(config.STREAM_EXPOSURE)
    cam.start_stream(timeout=20)
    assert cam.streaming, "streaming no arrancó tras ajustes"
    frame = cam.wait_frame(timeout=15)
    assert frame and frame[:2] == b"\xff\xd8", "no llegan frames JPEG del CCD1"
    info = rec.start()
    time.sleep(6)
    out = rec.stop()
    assert out["frames"] > 1, "pocos frames grabados: %r" % out
    assert os.path.isfile(out["path"])
    os.remove(out["path"])
    print("OK: grabación AVI (%d frames)" % out["frames"])

    # --- captura FITS en segundo plano ----------------------------------------
    cam.start_snapshot(exposure=0.5)
    deadline = time.time() + 30
    while time.time() < deadline and cam.capture_status()["state"] == "exposing":
        time.sleep(0.2)
    cap = cam.capture_status()
    assert cap["state"] == "done", cap
    path = os.path.join(config.RECORDINGS_DIR, cap["file"])
    assert open(path, "rb").read(6) == b"SIMPLE", "la captura no es un FITS"
    os.remove(path)
    assert cam.streaming, "el stream no se reanudó tras la captura"
    print("OK: captura FITS (%s)" % cap["file"])

    # --- telescopio --------------------------------------------------------
    tel.connect(timeout=8)
    assert tel.connected, "telescopio no conectado"
    tel.set_rate("FIND")
    tel.goto(6.25, -30.5)
    # el goto es asíncrono: esperar a que la montura llegue al destino
    deadline = time.time() + 90
    pos = tel.position()
    while time.time() < deadline:
        pos = tel.position()
        if pos and not pos["slewing"] and abs(pos["ra_hours"] - 6.25) < 0.05 \
                and abs(pos["dec_degrees"] + 30.5) < 0.5:
            break
        time.sleep(0.5)
    assert pos and abs(pos["ra_hours"] - 6.25) < 0.05 and abs(pos["dec_degrees"] + 30.5) < 0.5, pos
    print("OK: telescopio en %s / %s (alt %s°)" % (pos["ra"], pos["dec"], pos["alt"]))
    tel.tracking(True)
    tel.abort()

    cam.stop_stream()
    indi.stop()
    print("PASS: integración completa con simuladores INDI")
    return 0


if __name__ == "__main__":
    sys.exit(main())
