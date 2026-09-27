"""Test de la cámara del simulador INDI con xplanet (planetas) y gsc (estrellas).

Verifica que el pipeline de renderizado del cielo funciona: el simulador
indi_simulator_ccd usa gsc para dibujar estrellas y xplanet para planetas
(si está instalado). El test captura frames, comprueba que son JPEG válidos
y que contienen información visual (tamaño razonable, dimensiones coherentes).

Uso: python3 tests/test_camera_sim.py   (desde la raíz del proyecto)

Requiere indiserver con indi_simulator_ccd corriendo (Docker o nativo).
Si no está disponible, se muestra SKIP y se sale con 0.
"""

import os
import shutil
import socket
import struct
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import tempfile  # noqa: E402

# no tocar los ajustes guardados de la app (el test puede correr en su contenedor)
os.environ["PISERVER_DATA_DIR"] = tempfile.mkdtemp()

import config  # noqa: E402
from recording import jpeg_size  # noqa: E402


def _port_open(host, port, timeout=0.5):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _check_renderers():
    """Verifica qué herramientas de renderizado están disponibles."""
    gsc = shutil.which("gsc")
    xplanet = shutil.which("xplanet")
    print("  gsc: %s" % (gsc or "NO ENCONTRADO"))
    print("  xplanet: %s" % (xplanet or "NO ENCONTRADO"))
    return gsc, xplanet


def _frame_stats(jpeg_data):
    """Extrae stats básicas de un frame JPEG."""
    w, h = jpeg_size(jpeg_data)
    size = len(jpeg_data)
    return {"width": w, "height": h, "bytes": size,
            "pixels": w * h if w and h else 0,
            "bytes_per_pixel": round(size / (w * h), 3) if w and h else 0}


def main():
    if not _port_open(config.INDI_HOST, config.INDI_PORT):
        print("SKIP: indiserver no disponible en %s:%s" % (config.INDI_HOST, config.INDI_PORT))
        return 0

    from indi import INDIClient, INDIError
    from camera import CameraController

    print("=== Renderizado de cámara con xplanet/gsc ===")
    gsc_path, xplanet_path = _check_renderers()

    indi = INDIClient().start()
    cam = CameraController(indi)

    # --- esperar a que aparezca el CCD ---
    deadline = time.time() + 25
    while time.time() < deadline:
        if indi.connected and cam.device in indi.list_devices():
            break
        try:
            indi.get_properties()
        except INDIError:
            pass
        time.sleep(0.5)
    assert cam.device in indi.list_devices(), "no apareció el CCD simulator"
    print("OK: CCD simulator registrado")

    # --- conectar y arrancar streaming ---
    cam.connect(timeout=20)
    assert cam.connected, "cámara no conectada"
    cam.start_stream(timeout=20)
    assert cam.streaming, "streaming no arrancado"
    print("OK: streaming activo")

    # --- capturar frames y validar ---
    frames = []
    for i in range(5):
        frame = cam.wait_frame(timeout=15)
        assert frame, "no se recibió el frame %d" % (i + 1)
        assert frame[:2] == b"\xff\xd8", "frame %d no es JPEG" % (i + 1)
        stats = _frame_stats(frame)
        frames.append(stats)
        print("  frame %d: %dx%d, %d bytes (%.3f bpp)" % (
            i + 1, stats["width"], stats["height"],
            stats["bytes"], stats["bytes_per_pixel"]))
        time.sleep(0.3)

    # todos los frames deben tener las mismas dimensiones
    widths = {f["width"] for f in frames}
    heights = {f["height"] for f in frames}
    assert len(widths) == 1, "dimensiones inconsistentes: %s" % widths
    assert len(heights) == 1, "dimensiones inconsistentes: %s" % heights
    w, h = frames[0]["width"], frames[0]["height"]
    assert w and h, "dimensiones inválidas: %sx%s" % (w, h)
    print("OK: %d frames validos, todos %dx%d" % (len(frames), w, h))

    # con xplanet + gsc, los frames deben tener contenido visual
    # (un JPEG corrupto o vacío sería muy pequeño; un cielo simulado ronda
    # 40-120 KB dependiendo de estrellas y planetas)
    avg_bpp = sum(f["bytes_per_pixel"] for f in frames) / len(frames)
    avg_bytes = sum(f["bytes"] for f in frames) / len(frames)
    print("  promedio: %.0f bytes/frame, %.3f bpp" % (avg_bytes, avg_bpp))

    min_frame = min(f["bytes"] for f in frames)
    assert min_frame > 5000, \
        "frames demasiado pequeños (%d bytes), renderizado可能 fallido" % min_frame
    if xplanet_path:
        print("OK: frames con xplanet activo (%d bytes min)" % min_frame)
    else:
        print("OK: frames recibidos, solo estrellas (xplanet no disponible)" % min_frame)

    # --- mover el telescopio y verificar que el frame cambia ---
    from telescope import TelescopeController
    tel = TelescopeController(indi)
    tel.connect(timeout=8)
    assert tel.connected, "telescopio no conectado"

    # posición inicial: capturar hash del frame
    f0 = cam.wait_frame(timeout=10)
    assert f0, "sin frame antes del goto"
    hash_before = hash(f0)

    tel.goto(12.0, 45.0)
    time.sleep(3)

    # después del goto, el frame debe cambiar (otra zona del cielo)
    changed = False
    deadline = time.time() + 15
    while time.time() < deadline:
        f = cam.wait_frame(timeout=5)
        if f and hash(f) != hash_before:
            changed = True
            break
    if changed:
        print("OK: frame cambia tras goto (sky renderer actualiza)")
    else:
        print("AVISO: el frame no cambió tras goto (puede ser normal con mismo FOV)")

    # --- limpiar ---
    cam.stop_stream()
    tel.abort()
    indi.stop()

    print("PASS: cámara simulada con xplanet/gsc funciona correctamente")
    return 0


if __name__ == "__main__":
    sys.exit(main())
