"""Tests de la grabación AVI/MJPEG (estructura RIFF, parcheo de tamaños, idx1).

Uso: python3 tests/test_avi_writer.py  (desde la raíz del proyecto)
"""

import os
import struct
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from recording import AVIRecorder, RecordingManager, jpeg_size  # noqa: E402


def _fake_jpeg(width=200, height=100):
    # JPEG mínimo con marcador SOF0: suficiente para jpeg_size()
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x02\x00\x00\x01\x00\x01\x00\x00"
    sof0 = (b"\xff\xc0" + struct.pack(">H", 17) + b"\x08"
            + struct.pack(">HH", height, width) + b"\x03"
            + bytes([0x01, 0x11, 0x00, 0x02, 0x11, 0x00, 0x03, 0x11, 0x00]))
    return b"\xff\xd8" + app0 + sof0 + b"\xff\xd9"


def test_jpeg_size():
    data = _fake_jpeg(320, 240)
    w, h = jpeg_size(data)
    assert (w, h) == (320, 240), (w, h)
    assert jpeg_size(b"\xff\xd8\xff\xd9") == (None, None)


def test_avi_structure():
    frame = _fake_jpeg(200, 100)
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "video.avi")
        rec = AVIRecorder(path, 200, 100, fps=30)
        for i in range(3):
            rec.write_frame(frame, t=100.0 + i * 0.04)
        rec.close()
        assert abs(rec.fps - 25) < 1e-9, rec.fps

        data = open(path, "rb").read()
        assert data[:4] == b"RIFF"
        assert data[8:12] == b"AVI "
        riff_size = struct.unpack("<I", data[4:8])[0]
        assert riff_size == len(data) - 8, (riff_size, len(data) - 8)

        # avih: tamaño parcheado con el número de frames y suggested buffer
        movi_pos = data.find(b"movi")
        assert movi_pos != -1
        assert b"idx1" in data
        assert b"00dc" in data

        # el índice idx1 tiene 3 entradas de 16 bytes
        idx_pos = data.find(b"idx1")
        idx_len = struct.unpack("<I", data[idx_pos + 4:idx_pos + 8])[0]
        assert idx_len == 3 * 16, idx_len

        # comprobar parcheo de dwTotalFrames en avih (offset +16 en los datos)
        avih_pos = data.find(b"avih")
        total_frames = struct.unpack("<I", data[avih_pos + 8 + 16:avih_pos + 8 + 20])[0]
        assert total_frames == 3, total_frames

        # dwMicroSecPerFrame = 1000000/fps (fps medidos: 3 frames en 0.08s)
        us = struct.unpack("<I", data[avih_pos + 8:avih_pos + 12])[0]
        assert us == 40000, us

        # strh: dwScale/dwRate = 25 fps
        strh_pos = data.find(b"strh")
        scale, rate = struct.unpack("<2I", data[strh_pos + 8 + 20:strh_pos + 8 + 28])
        assert (scale, rate) == (1000, 25000), (scale, rate)


class _FakeCamera:
    def __init__(self, frame):
        self.latest_frame = frame
        self.frame_listeners = []
        self.streaming = True
        self.last_frame_time = None

    def ensure_stream(self):
        return None

    def wait_frame(self, timeout=10):
        return self.latest_frame


def test_recording_manager():
    frame = _fake_jpeg(200, 100)
    cam = _FakeCamera(frame)
    mgr = RecordingManager(cam)
    info = mgr.start()
    assert info["width"] == 200 and info["height"] == 100
    assert mgr.recording
    for _ in range(5):
        mgr._on_frame(frame)
    out = mgr.stop()
    assert out["frames"] == 5
    assert out["path"].endswith(".avi")
    assert os.path.isfile(out["path"])
    assert mgr.list_recordings()
    assert mgr.status()["recording"] is False
    os.remove(out["path"])

    # duración fija: se para sola; el objeto da nombre al archivo
    import time
    info = mgr.start(duration=0.3, label="Júpiter / M 42")
    assert os.path.basename(info["path"]).startswith("Jupiter_M_42_"), info["path"]
    assert mgr.status()["limit"] == 0.3
    time.sleep(0.6)
    assert not mgr.recording, "la grabación con duración debe pararse sola"
    os.remove(info["path"])


if __name__ == "__main__":
    test_jpeg_size()
    test_avi_structure()
    test_recording_manager()
    print("OK: todos los tests de grabación AVI")
