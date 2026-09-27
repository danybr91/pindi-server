"""Tests del controlador de telescopio sobre INDI (con cliente simulado).

Uso: python3 tests/test_telescope.py  (desde la raíz del proyecto)
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import tempfile  # noqa: E402

os.environ["PISERVER_DATA_DIR"] = tempfile.mkdtemp()

from indi import Element, Property  # noqa: E402


class FakeINDI:
    """Sustituto mínimo del cliente INDI: registra comandos y muta el almacén."""

    def __init__(self, props):
        self.props = props  # dict device -> {name: Property}
        self.sent = []      # (kind, device, name, values)
        self.listeners = []
        self.messages = {}

    def add_property_listener(self, cb):
        self.listeners.append(cb)

    def get_property(self, device, name):
        return self.props.get(device, {}).get(name)

    def properties(self, device):
        return dict(self.props.get(device, {}))

    def list_devices(self):
        return sorted(self.props)

    def wait_property(self, device, name, state=None, timeout=None, check=None):
        prop = self.get_property(device, name)
        if prop is not None and (state is None or prop.state == state) \
                and (check is None or check(prop)):
            return prop
        return None if (state or check) else prop

    def _notify(self, device, prop):
        for cb in self.listeners:
            cb(device, prop)

    def set_switch(self, device, name, values):
        if isinstance(values, str):
            values = {values: "On"}
        self.sent.append(("switch", device, name, dict(values)))
        prop = self.get_property(device, name)
        if prop is not None:
            prop.state = "Ok"
            if prop.rule in ("OneOfMany", "AtMostOne") and "On" in values.values():
                for elem in prop.elements.values():
                    elem.value = "Off"
            for k, v in values.items():
                if k in prop.elements:
                    prop.elements[k].value = v
            self._notify(device, prop)

    def set_number(self, device, name, values):
        self.sent.append(("number", device, name, dict(values)))
        prop = self.get_property(device, name)
        if prop is not None:
            prop.state = "Ok"
            for k, v in values.items():
                if k in prop.elements:
                    prop.elements[k].value = v
            self._notify(device, prop)


def _prop(device, name, kind, elements, state="Idle", rule="", perm="rw"):
    p = Property(device, name, kind, {"state": state, "rule": rule, "perm": perm})
    for ename, evalue in elements.items():
        p.elements[ename] = Element(ename, evalue)
    return p


def _mkindi():
    dev = "Telescope Simulator"
    props = {
        dev: {
            "CONNECTION": _prop(dev, "CONNECTION", "switch",
                                {"CONNECT": "Off", "DISCONNECT": "On"}, rule="OneOfMany"),
            "TELESCOPE_MOTION_NS": _prop(dev, "TELESCOPE_MOTION_NS", "switch",
                                         {"NORTH": "Off", "SOUTH": "Off"}, rule="AtMostOne"),
            "TELESCOPE_MOTION_WE": _prop(dev, "TELESCOPE_MOTION_WE", "switch",
                                         {"EAST": "Off", "WEST": "Off"}, rule="AtMostOne"),
            "TELESCOPE_SLEW_RATE": _prop(dev, "TELESCOPE_SLEW_RATE", "switch",
                                         {"GUIDE": "Off", "CENTERING": "Off",
                                          "FIND": "On", "MAX": "Off"}, rule="OneOfMany"),
            "TELESCOPE_ABORT_MOTION": _prop(dev, "TELESCOPE_ABORT_MOTION", "switch",
                                            {"ABORT": "Off"}),
            "EQUATORIAL_EOD_COORD": _prop(dev, "EQUATORIAL_EOD_COORD", "number",
                                          {"RA": 5.5, "DEC": 10.0}, state="Idle"),
            "TELESCOPE_TRACK_STATE": _prop(dev, "TELESCOPE_TRACK_STATE", "switch",
                                           {"TRACK_ON": "Off", "TRACK_OFF": "On"}),
        },
    }
    return FakeINDI(props), dev


def main():
    import time

    import config
    from sky import alt_az as _alt_az
    from telescope import TelescopeController, _fmt_dec, _fmt_ra

    indi, dev = _mkindi()
    tel = TelescopeController(indi, device=dev)

    # --- conexión -----------------------------------------------------
    tel.connect()
    assert tel.connected
    assert ("switch", dev, "CONNECTION", {"CONNECT": "On"}) in indi.sent

    # --- movimiento ----------------------------------------------------
    tel.move("north")
    assert ("switch", dev, "TELESCOPE_MOTION_NS", {"NORTH": "On"}) in indi.sent
    tel.move("west")
    assert ("switch", dev, "TELESCOPE_MOTION_WE", {"WEST": "On"}) in indi.sent

    # --- movimiento con nombres estándar INDI (MOTION_EAST...) ----------
    indi2, dev2 = _mkindi()
    std = {
        "TELESCOPE_MOTION_NS": {"MOTION_NORTH": "Off", "MOTION_SOUTH": "Off"},
        "TELESCOPE_MOTION_WE": {"MOTION_EAST": "Off", "MOTION_WEST": "Off"},
    }
    indi2.props[dev2]["TELESCOPE_MOTION_NS"].elements = {
        n: Element(n, v) for n, v in std["TELESCOPE_MOTION_NS"].items()}
    indi2.props[dev2]["TELESCOPE_MOTION_WE"].elements = {
        n: Element(n, v) for n, v in std["TELESCOPE_MOTION_WE"].items()}
    tel2 = TelescopeController(indi2, device=dev2)
    tel2.move("east")
    assert ("switch", dev2, "TELESCOPE_MOTION_WE", {"MOTION_EAST": "On"}) in indi2.sent
    tel2.move("north")
    assert ("switch", dev2, "TELESCOPE_MOTION_NS", {"MOTION_NORTH": "On"}) in indi2.sent
    tel2.stop()
    assert ("switch", dev2, "TELESCOPE_MOTION_NS",
            {"MOTION_NORTH": "Off", "MOTION_SOUTH": "Off"}) in indi2.sent
    assert ("switch", dev2, "TELESCOPE_MOTION_WE",
            {"MOTION_EAST": "Off", "MOTION_WEST": "Off"}) in indi2.sent

    # --- parar todo ----------------------------------------------------
    tel.stop()
    assert ("switch", dev, "TELESCOPE_MOTION_NS",
            {"NORTH": "Off", "SOUTH": "Off"}) in indi.sent
    assert ("switch", dev, "TELESCOPE_MOTION_WE",
            {"EAST": "Off", "WEST": "Off"}) in indi.sent

    # --- tasa de slew ---------------------------------------------------
    assert tel.set_rate("FIND") == "FIND"
    assert ("switch", dev, "TELESCOPE_SLEW_RATE", {"FIND": "On"}) in indi.sent
    # inválida -> cae a una preferida disponible
    rate = tel.set_rate("NOS_EXISTE")
    assert rate in ("GUIDE", "CENTERING", "FIND", "MAX")

    # --- goto ------------------------------------------------------------
    tel.goto(6.25, -30.5)
    assert ("number", dev, "EQUATORIAL_EOD_COORD",
            {"RA": 6.25, "DEC": -30.5}) in indi.sent

    # --- tracking y abort -----------------------------------------------
    tel.tracking(True)
    assert ("switch", dev, "TELESCOPE_TRACK_STATE", {"TRACK_ON": "On"}) in indi.sent
    tel.move("north")
    tel.abort()  # un solo botón de parada: movimiento manual y goto
    assert ("switch", dev, "TELESCOPE_ABORT_MOTION", {"ABORT": "On"}) in indi.sent
    assert not tel.moving(), "abort() también para el movimiento manual"

    # --- posición formateada ---------------------------------------------
    indi.props[dev]["EQUATORIAL_EOD_COORD"].elements["RA"].value = 4.935555
    indi.props[dev]["EQUATORIAL_EOD_COORD"].elements["DEC"].value = 26.447
    pos = tel.position()
    assert pos["ra"] == "04:56:08", pos
    assert pos["dec"].startswith("+26:26:"), pos

    # --- formateadores ----------------------------------------------------
    assert _fmt_ra(0) == "00:00:00"
    assert _fmt_ra(23.999) == "23:59:56"
    assert _fmt_dec(-0.5) == "-00:30:00"
    assert _fmt_dec(1.0) == "+01:00:00"

    # --- desconexión: debe enviar DISCONNECT al driver ----------------------
    tel.disconnect()
    assert not tel.connected
    assert ("switch", dev, "CONNECTION", {"DISCONNECT": "On"}) in indi.sent
    assert indi.props[dev]["CONNECTION"].switch("DISCONNECT")

    # --- auto-detección por propiedades ---------------------------------------
    assert tel.detect_device() == dev
    from telescope import has_telescope_props
    info = Property(dev, "DRIVER_INFO", "text", {"perm": "ro"})
    info.elements["DRIVER_INTERFACE"] = Element("DRIVER_INTERFACE", "5")  # montura + guiado
    assert has_telescope_props({"DRIVER_INFO": info}), "por DRIVER_INTERFACE, sin conectar"
    info.elements["DRIVER_INTERFACE"].value = "2"
    assert not has_telescope_props({"DRIVER_INFO": info}), "una cámara no es montura"

    # --- paro de seguridad: sin latido la montura se para sola ---------------
    config.TELESCOPE_MOTION_TIMEOUT = 0.3
    indi3, dev3 = _mkindi()
    tel3 = TelescopeController(indi3, device=dev3)
    tel3.move("north")
    tel3.move("north")  # latido: renueva el plazo sin reenviar el comando
    assert [s for s in indi3.sent if s[2] == "TELESCOPE_MOTION_NS"] == \
        [("switch", dev3, "TELESCOPE_MOTION_NS", {"NORTH": "On"})], indi3.sent
    assert tel3.moving() == ["north"]
    for _ in range(3):  # con latidos cada 0.2 s sigue moviéndose
        time.sleep(0.2)
        tel3.move("north")
    assert tel3.moving() == ["north"]
    time.sleep(0.6)
    assert tel3.moving() == []
    assert ("switch", dev3, "TELESCOPE_MOTION_NS", {"NORTH": "Off", "SOUTH": "Off"}) in indi3.sent

    # --- velocidad y dispositivo persistentes ----------------------------------
    tel3.set_rate("MAX")
    tel3.set_device(dev3)
    tel4 = TelescopeController(indi3)
    assert tel4.device == dev3
    tel4.connect()
    assert indi3.sent[-1] == ("switch", dev3, "TELESCOPE_SLEW_RATE", {"MAX": "On"}), indi3.sent[-1]

    # --- alt/az ----------------------------------------------------------------
    alt, az = _alt_az(0.0, 90.0, 40.0, 0.0)  # la polar: alt = latitud, az = norte
    assert abs(alt - 40.0) < 1e-6 and min(az, 360 - az) < 1e-6, (alt, az)
    # objeto en el meridiano (HA = 0): alt = 90 - |lat - dec|, al sur
    t = 1700000000.0
    jd = t / 86400.0 + 2440587.5
    lst_h = ((280.46061837 + 360.98564736629 * (jd - 2451545.0)) % 360.0) / 15.0
    alt, az = _alt_az(lst_h, 10.0, 40.0, 0.0, t=t)
    assert abs(alt - 60.0) < 1e-6 and abs(az - 180.0) < 1e-6, (alt, az)
    indi.props[dev]["GEOGRAPHIC_COORD"] = _prop(dev, "GEOGRAPHIC_COORD", "number",
                                                {"LAT": 40.0, "LONG": 0.0, "ELEV": 0.0})
    pos = tel.position()
    assert pos["alt"] is not None and pos["az"] is not None, pos

    # --- ubicación sin configurar (LAT=LONG=0): sin alt/az falsos -----------
    indi.props[dev]["GEOGRAPHIC_COORD"] = _prop(dev, "GEOGRAPHIC_COORD", "number",
                                                {"LAT": 0.0, "LONG": 0.0, "ELEV": 0.0})
    pos = tel.position()
    assert pos["alt"] is None and pos["az"] is None, pos

    # --- velocidades numéricas (Celestron: 1x..9x) ------------------------------
    indi5, dev5 = _mkindi()
    indi5.props[dev5]["TELESCOPE_SLEW_RATE"] = _prop(
        dev5, "TELESCOPE_SLEW_RATE", "switch",
        {"%dx" % i: ("On" if i == 5 else "Off") for i in range(1, 10)}, rule="OneOfMany")
    tel5 = TelescopeController(indi5, device=dev5)
    assert tel5.current_rate() == ["CENTERING"], tel5.current_rate()
    for name, elem in (("GUIDE", "2x"), ("CENTERING", "5x"), ("FIND", "7x"), ("MAX", "9x")):
        assert tel5.set_rate(name) == name
        assert indi5.sent[-1] == ("switch", dev5, "TELESCOPE_SLEW_RATE", {elem: "On"}), indi5.sent[-1]
        assert tel5.current_rate() == [name]
    print("OK: velocidades numéricas repartidas (2x/5x/7x/9x)")

    print("OK: todos los tests del telescopio (INDI)")


if __name__ == "__main__":
    main()
