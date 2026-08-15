"""Prueba de integración real con indiserver + simuladores (indi-bin).

Uso: python3 tests/test_integration.py   (desde la raíz del proyecto)

Requiere el paquete `indi-bin` (indiserver y los simuladores). Si no está
instalado o el servidor no responde, se muestra SKIP y se sale con 0.
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
import servers  # noqa: E402


def main():
    if not servers.start_indiserver():
        print("SKIP: indiserver no disponible (instala indi-bin o usa Docker)")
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
    cam.set_stream_exposure(config.STREAM_EXPOSURE)
    cam.set_gain(100)
    cam.set_offset(20)
    deadline = time.time() + 15
    s = None
    while time.time() < deadline:
        s = cam.settings()
        if s["gain"] == 100.0 and s["offset"] == 20.0:
            break
        # el driver puede ignorar el primer comando: reenviarlo si no aplica
        if s["gain"] != 100.0:
            cam.set_gain(100)
        if s["offset"] != 20.0:
            cam.set_offset(20)
        time.sleep(0.3)
    assert s is not None and s["gain"] == 100.0, s
    assert s["offset"] == 20.0, s
    print("OK: ajustes de captura")

    # --- grabación de unos segundos ----------------------------------------
    cam.ensure_stream()
    frame = cam.wait_frame(timeout=10)
    assert frame and frame[:2] == b"\xff\xd8", "no llegan frames JPEG del CCD1"
    info = rec.start()
    time.sleep(6)
    out = rec.stop()
    assert out["frames"] > 1, "pocos frames grabados: %r" % out
    assert os.path.isfile(out["path"])
    os.remove(out["path"])
    print("OK: grabación AVI (%d frames)" % out["frames"])

    # --- telescopio --------------------------------------------------------
    tel.connect(timeout=8)
    assert tel.connected, "telescopio no conectado"
    tel.set_rate("FIND")
    tel.goto(6.25, -30.5)
    pos = tel.position()
    assert pos is not None and pos["ra"], pos
    print("OK: telescopio movido a %s / %s" % (pos["ra"], pos["dec"]))
    tel.tracking(True)
    tel.abort()

    cam.stop_stream()
    indi.stop()
    print("PASS: integración completa con simuladores INDI")
    return 0


if __name__ == "__main__":
    sys.exit(main())
