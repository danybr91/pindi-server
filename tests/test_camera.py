"""Tests del controlador de cámara sobre un cliente INDI simulado.

Uso: python3 tests/test_camera.py  (desde la raíz del proyecto)
"""

import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["PISERVER_DATA_DIR"] = tempfile.mkdtemp()
os.environ["PISERVER_RECORDINGS_DIR"] = tempfile.mkdtemp()

from indi import Element, Property  # noqa: E402

DEV = "CCD Simulator"
JPG = b"\xff\xd8frame\xff\xd9"
FITS = b"SIMPLE  =                    T" + b" " * 50


def _prop(name, kind, elements, state="Idle", rule=""):
    p = Property(DEV, name, kind, {"state": state, "rule": rule, "perm": "rw"})
    for ename, evalue in elements.items():
        p.elements[ename] = Element(ename, evalue)
    return p


class FakeINDI:
    """Cliente INDI mínimo: al exponer entrega un FITS por CCD1 (si ``deliver``)."""

    def __init__(self):
        self.messages = {}
        self.sent = []
        self.listeners = []
        self.deliver = True
        self.props = {
            "CONNECTION": _prop("CONNECTION", "switch", {"CONNECT": "Off", "DISCONNECT": "On"},
                                rule="OneOfMany"),
            "CCD_EXPOSURE": _prop("CCD_EXPOSURE", "number", {"CCD_EXPOSURE_VALUE": 0.0}),
            "CCD_ABORT_EXPOSURE": _prop("CCD_ABORT_EXPOSURE", "switch", {"ABORT": "Off"}),
            "CCD_GAIN": _prop("CCD_GAIN", "number", {"GAIN": 0.0}),
            "CCD1": _prop("CCD1", "blob", {"CCD1": b""}),
        }
        self.props["CCD_GAIN"].elements["GAIN"].attrs.update({"min": "0", "max": "100", "step": "1"})

    def add_property_listener(self, cb):
        self.listeners.append(cb)

    def get_property(self, device, name):
        return self.props.get(name) if device == DEV else None

    def properties(self, device):
        return dict(self.props) if device == DEV else {}

    def list_devices(self):
        return [DEV]

    def wait_property(self, device, name, state=None, timeout=None, check=None):
        prop = self.get_property(device, name)
        if prop is not None and (state is None or prop.state == state) \
                and (check is None or check(prop)):
            return prop
        return None if (state or check) else prop

    def enable_blob(self, device, name, mode="Also"):
        self.sent.append(("blob", device, name, mode))

    def blob(self, data, fmt):
        prop = self.props["CCD1"]
        prop.elements["CCD1"].value = data
        prop.elements["CCD1"].attrs["format"] = fmt
        for cb in self.listeners:
            cb(DEV, prop)

    def _set(self, kind, name, values):
        self.sent.append((kind, DEV, name, dict(values)))
        prop = self.props.get(name)
        if prop is None:
            return
        prop.state = "Ok"
        if prop.rule == "OneOfMany":
            for e in prop.elements.values():
                e.value = "Off"
        for k, v in values.items():
            if k in prop.elements:
                prop.elements[k].value = v
        for cb in self.listeners:
            cb(DEV, prop)

    def set_switch(self, device, name, values):
        self._set("switch", name, {values: "On"} if isinstance(values, str) else values)

    def set_number(self, device, name, values):
        self._set("number", name, values)
        if name == "CCD_EXPOSURE" and self.deliver:
            exp = list(values.values())[0]
            import threading
            threading.Timer(exp, self.blob, args=(FITS, ".fits")).start()


def _wait(pred, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return False


def main():
    from camera import CameraController, CameraError

    indi = FakeINDI()
    cam = CameraController(indi, device=DEV)

    # --- conectar: envía CONNECT, registra BLOBs (sin streaming en el fake) ----
    cam.connect(timeout=0.1)
    assert cam.connected
    assert ("switch", DEV, "CONNECTION", {"CONNECT": "On"}) in indi.sent
    assert ("blob", DEV, "CCD1", "Also") in indi.sent
    print("OK: conexión y BLOBs")

    # --- frames de video y capturas FITS se separan por formato ----------------
    got = []
    cam.frame_listeners.append(got.append)
    indi.blob(JPG, ".stream_jpg")
    indi.blob(FITS, ".fits")
    assert cam.latest_frame == JPG and got == [JPG], (cam.latest_frame, got)
    print("OK: los FITS no se mezclan con el video")

    # --- la exposición de captura no se envía a INDI hasta capturar ------------
    n = len(indi.sent)
    cam.set_exposure(0.3)
    assert len(indi.sent) == n and cam.status()["exposure"] == 0.3
    print("OK: set_exposure no dispara exposiciones")

    # --- captura en segundo plano ---------------------------------------------
    info = cam.start_snapshot()
    assert info["state"] == "exposing" and info["exposure"] == 0.3, info
    try:
        cam.start_snapshot()
        assert False, "debería rechazar una segunda captura"
    except CameraError:
        pass
    assert _wait(lambda: cam.capture_status()["state"] == "done"), cam.capture_status()
    path = os.path.join(os.environ["PISERVER_RECORDINGS_DIR"], cam.capture_status()["file"])
    assert open(path, "rb").read() == FITS
    print("OK: captura en segundo plano (%s)" % cam.capture_status()["file"])

    # --- cancelar una captura ----------------------------------------------------
    indi.deliver = False
    cam.start_snapshot(exposure=30)
    time.sleep(0.1)
    cam.abort_snapshot()
    assert _wait(lambda: cam.capture_status()["state"] == "error")
    assert "cancelada" in cam.capture_status()["error"]
    assert ("switch", DEV, "CCD_ABORT_EXPOSURE", {"ABORT": "On"}) in indi.sent
    print("OK: cancelar captura")

    # --- operaciones exclusivas: con el lock tomado, otra operación espera -----
    import camera
    camera._OP_TIMEOUT = 0.2
    cam._op_lock.acquire()
    import threading
    err = []
    t = threading.Thread(target=lambda: err.append(_try(cam.disconnect)))
    t.start(); t.join()
    cam._op_lock.release()
    assert err and "ocupada" in err[0], err
    print("OK: operaciones serializadas")

    # --- ajustes persistentes por dispositivo -----------------------------------
    cam.set_gain(42)
    cam2 = CameraController(FakeINDI(), device=DEV)
    assert cam2.snapshot_exposure == 0.3
    cam2.connect(timeout=0.1)
    assert ("number", DEV, "CCD_GAIN", {"GAIN": 42.0}) in cam2.indi.sent, cam2.indi.sent
    print("OK: ajustes persistentes (exposición y gain re-aplicado)")

    # --- settings(): usa el primer elemento si el preferido no existe ----------
    assert cam2.settings()["properties"]["gain"]["value"] == 42.0
    print("OK: settings con nombres de elemento no estándar")

    # --- webcams V4L2: formato JPEG conservando la resolución ------------------
    v4l = FakeINDI()
    v4l.props["V4L2_FORMAT"] = _prop("V4L2_FORMAT", "switch",
                                     {"YUYV 4:2:2": "On", "Motion-JPEG": "Off"}, rule="OneOfMany")
    v4l.props["V4L2_SIZE_DISCRETE"] = _prop("V4L2_SIZE_DISCRETE", "switch",
                                            {"320x240": "Off", "1280x720": "On"}, rule="OneOfMany")
    orig = v4l._set

    def driver(kind, name, values):  # como indi_v4l2_ccd: al cambiar formato vuelve a 320x240
        orig(kind, name, values)
        if name == "V4L2_FORMAT":
            orig("switch", "V4L2_SIZE_DISCRETE", {"320x240": "On"})
    v4l._set = driver
    cam3 = CameraController(v4l, device=DEV)
    cam3._select_v4l2_format("JPEG", 0.5)
    assert v4l.props["V4L2_FORMAT"].switch("Motion-JPEG")
    assert v4l.props["V4L2_SIZE_DISCRETE"].switch("1280x720"), v4l.sent
    n = len(v4l.sent)
    cam3._select_v4l2_format("JPEG", 0.5)
    assert len(v4l.sent) == n, "no debe reenviar si ya está en JPEG"
    cam3._select_v4l2_format("YUYV", 0.5)
    assert v4l.props["V4L2_FORMAT"].switch("YUYV 4:2:2")
    assert v4l.props["V4L2_SIZE_DISCRETE"].switch("1280x720")
    cam3._select_v4l2_format("", 0.5)
    assert v4l.props["V4L2_FORMAT"].switch("YUYV 4:2:2"), "vacío = no tocar"
    print("OK: webcams V4L2: JPEG/YUYV con la resolución conservada")

    # --- la instantánea restaura la exposición automática de la webcam -------
    v4l.props["MENU002"] = _prop("MENU002", "switch", {"MENU002_OPT000": "Off", "MENU002_OPT001": "On"},
                                 rule="OneOfMany")
    v4l.props["MENU002"].label = "Auto Exposure"
    v4l.props["Image Adjustments"] = _prop("Image Adjustments", "number", {"CTRL01": 300.0, "CTRL02": 32.0})
    v4l.props["Image Adjustments"].elements["CTRL01"].label = "Exposure Time, Absolute"
    driver_prev = v4l._set

    def driver_exp(kind, name, values):  # el driver pasa a manual al exponer y entrega el FITS
        driver_prev(kind, name, values)
        if name == "CCD_EXPOSURE":
            driver_prev("switch", "MENU002", {"MENU002_OPT000": "On"})
            driver_prev("number", "Image Adjustments", {"CTRL01": 5000.0})
            v4l.blob(FITS, ".fits")
    v4l._set = driver_exp
    v4l.deliver = False
    cam3.snapshot(exposure=0.1)
    assert v4l.props["MENU002"].switch("MENU002_OPT001"), "debe volver a exposición automática"
    for e in v4l.props["MENU002"].elements.values():  # modo inicial desconocido (ninguno On)
        e.value = "Off"
    v4l.props["MENU002"].elements["MENU002_OPT000"].label = "Manual Mode"
    v4l.props["MENU002"].elements["MENU002_OPT001"].label = "Aperture Priority Mode"
    cam3.snapshot(exposure=0.1)
    assert v4l.props["MENU002"].switch("MENU002_OPT001"), "sin modo inicial: la opción no manual"
    assert v4l.props["Image Adjustments"].value("CTRL01") == 300.0
    assert v4l.props["Image Adjustments"].value("CTRL02") == 32.0
    print("OK: la instantánea restaura la exposición de la webcam")

    # --- el driver se cae (se desconecta solo): el watchdog reconecta ---------
    camera._WATCHDOG_INTERVAL = 0.1
    cam._watchdog_stop.set(); cam._watchdog_thread.join(1)
    cam._start_watchdog()
    n = len(indi.sent)
    indi._set("switch", "CONNECTION", {"DISCONNECT": "On"})  # como si el driver se reiniciara
    assert not cam.connected and not cam.streaming
    assert _wait(lambda: cam.connected, 3), "no se reconectó"
    assert ("switch", DEV, "CONNECTION", {"CONNECT": "On"}) in indi.sent[n:]
    print("OK: reconexión automática tras caída del driver")

    # --- desconectar a propósito no reconecta -----------------------------------
    cam.disconnect()
    assert ("switch", DEV, "CONNECTION", {"DISCONNECT": "On"}) in indi.sent
    time.sleep(0.5)
    assert not cam.connected, "no debe reconectar tras disconnect()"
    print("OK: todos los tests de la cámara")


def _try(fn):
    try:
        fn()
        return None
    except Exception as exc:
        return str(exc)


if __name__ == "__main__":
    main()
