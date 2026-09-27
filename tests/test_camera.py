"""Tests del controlador de cámara sobre un cliente INDI simulado.

Uso: python3 tests/test_camera.py  (desde la raíz del proyecto)
"""

import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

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
        self.version = 0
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

    def wait_change(self, version, timeout):
        time.sleep(min(timeout, 0.02))
        self.version += 1
        return self.version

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

    def set_text(self, device, name, values):
        self._set("text", name, values)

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

    # --- perfiles: propiedades propias del driver por modo ----------------------
    import threading
    v4l = FakeINDI()
    v4l.props["FORMAT"] = _prop("FORMAT", "switch", {"RAW": "On", "JPG": "Off"}, rule="OneOfMany")
    v4l.props["SIZE"] = _prop("SIZE", "switch", {"S": "Off", "L": "On"}, rule="OneOfMany")
    orig = v4l._set

    def driver(kind, name, values):  # al cambiar de formato resetea el tamaño... un poco después
        orig(kind, name, values)
        if name == "FORMAT":
            threading.Timer(0.2, orig, args=("switch", "SIZE", {"S": "On"})).start()
    v4l._set = driver
    cam3 = CameraController(v4l, device=DEV)
    try:
        cam3.set_presets({"stream": {"FORMAT": "JPG"}})
        raise AssertionError("formato de perfil inválido aceptado")
    except CameraError:
        pass
    try:
        cam3.set_presets({"stream": {"CONNECTION": {"DISCONNECT": "On"}}})
        raise AssertionError("una propiedad que gestiona la app no puede ir en un perfil")
    except CameraError:
        pass
    cam3.set_presets({"stream": {"FORMAT": {"JPG": "On"}, "SIZE": {"L": "On"}},
                      "snapshot": {"FORMAT": {"RAW": "On"}, "SIZE": {"L": "On"}}})
    assert CameraController(v4l, device=DEV).presets()["stream"]["FORMAT"] == {"JPG": "On"}
    cam3.apply_preset("stream", 0.5)
    assert v4l.props["FORMAT"].switch("JPG")
    assert v4l.props["SIZE"].switch("L"), "debe re-aplicar lo que el driver deshizo después"
    n = len(v4l.sent)
    cam3.apply_preset("stream", 0.5)
    assert len(v4l.sent) == n, "no debe reenviar lo que ya está así"
    print("OK: perfiles por modo (con efectos secundarios tardíos del driver)")

    # --- la instantánea restaura lo que el driver cambió al exponer --------------
    v4l.props["AUTO"] = _prop("AUTO", "switch", {"MANUAL": "Off", "AUTO": "On"}, rule="OneOfMany")
    v4l.props["ADJ"] = _prop("ADJ", "number", {"EXPTIME": 300.0, "CONTRAST": 32.0})
    v4l.props["UNKNOWN"] = _prop("UNKNOWN", "switch", {"A": "Off", "B": "Off"}, rule="OneOfMany")
    driver_prev = v4l._set

    def driver_exp(kind, name, values):  # pasa a manual al exponer y entrega el FITS
        driver_prev(kind, name, values)
        if name == "CCD_EXPOSURE":
            assert v4l.props["FORMAT"].switch("RAW"), "la captura usa el perfil snapshot"
            driver_prev("switch", "AUTO", {"MANUAL": "On"})
            driver_prev("number", "ADJ", {"EXPTIME": 5000.0})
            driver_prev("switch", "UNKNOWN", {"A": "On"})
            v4l.blob(FITS, ".fits")
    v4l._set = driver_exp
    v4l.deliver = False
    cam3.snapshot(exposure=0.1)
    assert v4l.props["AUTO"].switch("AUTO"), "debe restaurar el modo automático"
    assert v4l.props["ADJ"].value("EXPTIME") == 300.0
    assert v4l.props["FORMAT"].switch("JPG") and v4l.props["SIZE"].switch("L")
    assert v4l.props["UNKNOWN"].switch("A"), "sin estado previo conocido no se toca"
    assert v4l.props["CCD_EXPOSURE"].value("CCD_EXPOSURE_VALUE") == 0.1, "CCD_EXPOSURE no se restaura"
    print("OK: la instantánea restaura las propiedades que cambió el driver")

    # --- recorte del stream (ROI) con CCD_STREAM_FRAME ---------------------------
    roi = FakeINDI()
    roi.props["CCD_STREAM_FRAME"] = _prop("CCD_STREAM_FRAME", "number",
                                          {"X": 0.0, "Y": 0.0, "WIDTH": 1280.0, "HEIGHT": 720.0})
    roi.props["CCD_INFO"] = _prop("CCD_INFO", "number", {"CCD_MAX_X": 1280.0, "CCD_MAX_Y": 720.0})
    cam4 = CameraController(roi, device=DEV)
    v = cam4.set_stream_roi(0.25, 0.5, 0.5, 0.25)
    assert v == {"X": 320, "Y": 360, "WIDTH": 640, "HEIGHT": 180}, v
    v = cam4.set_stream_roi(0.5, 0.0, 0.5, 1.0)  # relativo a lo que se ve ahora (el recorte)
    assert v == {"X": 640, "Y": 360, "WIDTH": 320, "HEIGHT": 180}, v
    v = cam4.set_stream_roi()
    assert v == {"X": 0, "Y": 0, "WIDTH": 1280.0, "HEIGHT": 720.0}, v
    try:
        CameraController(FakeINDI(), device=DEV).set_stream_roi(0.1, 0.1, 0.5, 0.5)
        raise AssertionError("sin CCD_STREAM_FRAME debe fallar")
    except CameraError:
        pass
    print("OK: recorte del stream (CCD_STREAM_FRAME)")

    # --- detección por la interfaz del driver, no por el nombre ------------------
    from camera import has_camera_props
    info = _prop("DRIVER_INFO", "text", {"DRIVER_INTERFACE": "2"})
    assert has_camera_props({"DRIVER_INFO": info, "CONNECTION": None})
    info.elements["DRIVER_INTERFACE"].value = "5"  # montura + ...
    assert not has_camera_props({"DRIVER_INFO": info})
    assert has_camera_props({"CCD_EXPOSURE": None}), "drivers sin DRIVER_INFO"
    print("OK: detección de cámaras por DRIVER_INTERFACE")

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
    # --- exposición de stream: con el vídeo en marcha se reinicia -------------
    # El gestor de stream de INDI solo lee STREAMING_EXPOSURE al arrancar.
    indi.props["STREAMING_EXPOSURE"] = _prop("STREAMING_EXPOSURE", "number", {"STREAMING_EXPOSURE_VALUE": 0.1})
    restarts = []
    cam.restart_stream = lambda: restarts.append(1)
    cam.streaming = False
    cam.set_stream_exposure(0.2)
    assert not restarts, "sin vídeo no hay nada que reiniciar"
    cam.streaming = True
    cam.set_stream_exposure(0.3)
    assert len(restarts) == 1 and cam.stream_exposure == 0.3
    cam.set_stream_exposure(0.3)
    assert len(restarts) == 1, "el mismo valor no reinicia"
    cam.streaming = False
    print("OK: exposición de stream (reinicia el vídeo en marcha)")

    # --- exposición en vivo: un control del driver elegido por el usuario ---
    ctl = _prop("CCD_CONTROLS", "number", {"Gain": 50.0, "Exposure": 1000.0})
    ctl.elements["Exposure"].attrs.update({"min": "32", "max": "2000000"})
    indi.props["CCD_CONTROLS"] = ctl
    assert cam.live_exposure() is None
    for bad in (("CCD_EXPOSURE", "CCD_EXPOSURE_VALUE"), ("STREAMING_EXPOSURE", "STREAMING_EXPOSURE_VALUE"),
                ("CCD_CONTROLS", "NoExiste"), ("NO_EXISTE", "x"), ("CONNECTION", "CONNECT")):
        assert _try(lambda: cam.set_live_exposure_control(*bad)), bad
    info = cam.set_live_exposure_control("CCD_CONTROLS", "Exposure")
    assert info["available"] and info["value"] == 1000.0 and info["max"] == 2000000.0, info
    assert cam.settings()["live_exposure"]["prop"] == "CCD_CONTROLS"
    n = len(indi.sent)
    cam.set_property_value("live_exposure", 10)  # por debajo del mínimo del driver
    assert indi.sent[n:] == [("number", DEV, "CCD_CONTROLS", {"Exposure": 32.0})], indi.sent[n:]
    assert ctl.value("Exposure") == 32.0
    ctl.elements["Exposure"].value = 1000.0  # como si el driver la repusiera al arrancar el vídeo
    n = len(indi.sent)
    cam._reapply_live_exposure()
    assert indi.sent[n:] == [("number", DEV, "CCD_CONTROLS", {"Exposure": 32.0})]
    assert cam.set_live_exposure_control() is None and cam.live_exposure() is None
    import persist
    persist._data = None  # releer del disco: quitarlo tiene que quedar guardado
    assert cam.live_exposure() is None, "la marca quitada sigue en settings.json"
    assert _try(lambda: cam.set_live_exposure(100)), "sin control elegido no hay exposición en vivo"
    print("OK: exposición en vivo (control del driver)")
    print("OK: todos los tests de la cámara")


def _try(fn):
    try:
        fn()
        return None
    except Exception as exc:
        return str(exc)


if __name__ == "__main__":
    main()
