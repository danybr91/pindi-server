"""Tests del cliente INDI (parser XML expat + almacén de propiedades).

Uso: python3 tests/test_indi_parser.py  (desde la raíz del proyecto)
"""

import base64
import os
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from indi import INDIClient, Property, _MessageParser  # noqa: E402


def _feed_parser(chunks):
    received = []
    p = _MessageParser(lambda m: received.append(m))
    for chunk in chunks:
        p.feed(chunk)
    return received


def test_parser_concatenated_and_split():
    doc1 = (b'<defNumberVector device="CCD" name="CCD_EXPOSURE" state="Idle" perm="rw">'
            b'<defNumber name="VALUE" label="Dur" min="0" max="3600" step="0">1.000</defNumber>'
            b'</defNumberVector>')
    doc2 = (b'<defSwitchVector device="CCD" name="CONNECTION" state="Idle" perm="rw">'
            b'<defSwitch name="CONNECT">Off</defSwitch></defSwitchVector>')

    # dos docs en el mismo chunk TCP
    msgs = _feed_parser([doc1 + doc2])
    assert len(msgs) == 2, msgs

    # documento cortado a mitad de un tag de cierre
    msgs = _feed_parser([doc1[:30], doc1[30:]])
    assert len(msgs) == 1, msgs
    assert msgs[0]["name"] == "defNumberVector"

    # BLOB de streaming
    jpg = b"\xff\xd8fake\xff\xd9"
    blob = (b'<setBLOBVector device="CCD" name="CCD1" state="Ok">'
            b'<oneBLOB name="CCD1" format=".stream_jpg" size="%d">%s</oneBLOB>'
            b'</setBLOBVector>' % (len(jpg), base64.b64encode(jpg)))
    msgs = _feed_parser([blob])
    assert msgs[0]["children"][0]["attrs"]["format"] == ".stream_jpg"

    # byte a byte, con comentario y declaración intercalados: el escaneo se
    # reanuda entre feeds sin perder la profundidad ni los límites
    stream = doc1 + b"<!-- a<b -->" + b'<?xml version="1.0"?>' + doc2 + blob
    msgs = _feed_parser([stream[i:i + 1] for i in range(len(stream))])
    assert [m["name"] for m in msgs] == ["defNumberVector", "defSwitchVector", "setBLOBVector"], msgs
    assert base64.b64decode(msgs[2]["children"][0]["text"]) == jpg


def _build_store():
    c = INDIClient(host="127.0.0.1", port=1)
    defn = (b'<defNumberVector device="CCD" name="CCD_EXPOSURE" state="Idle" perm="rw">'
            b'<defNumber name="VALUE">1.000</defNumber></defNumberVector>')
    setn = (b'<setNumberVector device="CCD" name="CCD_EXPOSURE" state="Ok">'
            b'<oneNumber name="VALUE">2.500</oneNumber></setNumberVector>')
    sw = (b'<defSwitchVector device="CCD" name="CONNECTION" state="Ok" perm="rw" rule="OneOfMany">'
          b'<defSwitch name="CONNECT">On</defSwitch></defSwitchVector>')
    jpg = b"\xff\xd8x\xff\xd9"
    blob = (b'<setBLOBVector device="CCD" name="CCD1" state="Ok">'
            b'<oneBLOB name="CCD1" format=".stream_jpg" size="%d">%s</oneBLOB>'
            b'</setBLOBVector>' % (len(jpg), base64.b64encode(jpg)))
    for msg in _feed_parser([defn, setn, sw, blob]):
        c._handle_message(msg)
    return c


def test_store_updates_and_blobs():
    c = _build_store()
    assert c.list_devices() == ["CCD"]
    exp = c.get_property("CCD", "CCD_EXPOSURE")
    assert exp.kind == "number"
    assert exp.value("VALUE") == 2.5
    assert exp.state == "Ok"
    conn = c.get_property("CCD", "CONNECTION")
    assert conn.switch("CONNECT") is True
    blob = c.get_property("CCD", "CCD1")
    assert blob.value("CCD1") == b"\xff\xd8x\xff\xd9"


def test_wait_property_and_del():
    c = _build_store()
    # ya existe con el estado esperado
    p = c.wait_property("CCD", "CONNECTION", state="Ok", timeout=1)
    assert p is not None
    # no existe
    p = c.wait_property("CCD", "NO_EXISTE", timeout=0.2)
    assert p is None
    # delProperty por nombre
    c._handle_message({"name": "delProperty", "attrs": {"device": "CCD", "name": "CCD1"}})
    assert c.get_property("CCD", "CCD1") is None
    # delProperty del dispositivo entero
    c._handle_message({"name": "delProperty", "attrs": {"device": "CCD", "name": "*"}})
    assert c.list_devices() == []


def test_wait_devices():
    # sin dispositivos: expira y devuelve la lista vacía
    assert INDIClient(host="127.0.0.1", port=1).wait_devices(timeout=0.1) == []
    # driver sin DRIVER_INFO: espera ready_timeout y devuelve lo que hay
    c = _build_store()
    t0 = time.monotonic()
    assert c.wait_devices(timeout=1, ready_timeout=0.2) == ["CCD"]
    assert time.monotonic() - t0 >= 0.2
    # DRIVER_INFO llega desde otro hilo (el de red): despierta sin esperar al timeout
    info = (b'<defTextVector device="CCD" name="DRIVER_INFO" state="Idle" perm="ro">'
            b'<defText name="DRIVER_INTERFACE">2</defText></defTextVector>')
    threading.Timer(0.1, lambda: [c._handle_message(m) for m in _feed_parser([info])]).start()
    t0 = time.monotonic()
    assert c.wait_devices(timeout=1, ready_timeout=5, quiet=0.3) == ["CCD"]
    assert time.monotonic() - t0 < 2
    # un segundo driver que se anuncia después de que el primero esté listo
    # (indiserver los define uno detrás de otro): no debe quedarse fuera
    tel = (b'<defTextVector device="TEL" name="DRIVER_INFO" state="Idle" perm="ro">'
           b'<defText name="DRIVER_INTERFACE">5</defText></defTextVector>')
    threading.Timer(0.2, lambda: [c._handle_message(m) for m in _feed_parser([tel])]).start()
    assert c.wait_devices(timeout=1, ready_timeout=5, quiet=0.5) == ["CCD", "TEL"]


class _CaptureClient(INDIClient):
    def __init__(self):
        super().__init__(host="127.0.0.1", port=1)
        self.out = b""
        self._sock = object()  # simula conexión

    def _send_raw(self, data):
        self.out += data


def test_command_xml():
    c = _CaptureClient()
    c.set_switch("T", "CONNECTION", "CONNECT")
    c.set_switch("T", "SLEW_RATE", {"FIND": "On", "GUIDE": "Off"})
    c.set_number("T", "EQUATORIAL", {"RA": 3.5, "DEC": 20.25})
    c.set_text("T", "TEXT", {"A": "hola & <adiós>"})
    c.enable_blob("CCD", "CCD1", "Also")
    x = c.out.decode()
    assert "<newSwitchVector device=\"T\" name=\"CONNECTION\"><oneSwitch name=\"CONNECT\">On</oneSwitch></newSwitchVector>" in x
    assert '<oneNumber name="RA">3.5</oneNumber>' in x
    assert 'hola &amp; &lt;adiós&gt;' in x
    assert '<enableBLOB device="CCD" name="CCD1">Also</enableBLOB>' in x


if __name__ == "__main__":
    test_parser_concatenated_and_split()
    test_store_updates_and_blobs()
    test_wait_property_and_del()
    test_wait_devices()
    test_command_xml()
    print("OK: todos los tests del cliente INDI")
