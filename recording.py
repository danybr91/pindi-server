"""Grabación de video en AVI/MJPEG sin dependencias externas (sin ffmpeg).

Los frames llegan como JPEG ya comprimidos por el driver INDI; se empaquetan
en un contenedor AVI (RIFF) estándar: cabecera hdrl, lista movi con chunks
'00dc' (todos keyframe) e índice idx1. Reproducible en VLC y en navegadores.
"""

import os
import struct
import threading
import time

import config
from log import get_logger

logger = get_logger("recording")


def jpeg_size(data):
    """Devuelve (ancho, alto) de un JPEG leyendo el marcador SOF."""
    i = 2
    n = len(data)
    while i + 8 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker == 0xD9 or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if i + 4 > n:
            return None, None
        seglen = (data[i + 2] << 8) | data[i + 3]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                      0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if i + 9 > n:
                return None, None
            height = (data[i + 5] << 8) | data[i + 6]
            width = (data[i + 7] << 8) | data[i + 8]
            return width, height
        i += 2 + seglen
    return None, None


class AVIRecorder:
    """Escribe frames MJPEG en un archivo AVI (RIFF)."""

    _AVIHEADER = "<14I"
    _STREAMHEADER = "<4s4sIHHIIIIIIIIiiii"
    _BITMAPINFO = "<IiiHH4sIiiii"

    def __init__(self, path, width, height, fps=30):
        self.path = path
        self.width = width
        self.height = height
        self.fps = max(1, int(round(fps)))
        self.frames = 0
        self._max_frame = 0
        self._started = time.time()
        self._fh = open(path, "wb")
        self._riff_pos = 4
        self._avih_data_pos = None
        self._strh_data_pos = None
        self._movi_size_pos = None
        self._movi_data_start = None
        self._idx = []
        self._write_header()

    # ------------------------------------------------------------ cabecera

    def _write_header(self):
        fh = self._fh
        fh.write(b"RIFF")
        fh.write(struct.pack("<I", 0))  # tamaño RIFF (se parchea al cerrar)
        fh.write(b"AVI ")

        # ---- LIST hdrl (contiene avih y LIST strl)
        fh.write(b"LIST")
        hdrl_size_pos = fh.tell()
        fh.write(struct.pack("<I", 0))
        fh.write(b"hdrl")
        hdrl_start = fh.tell()

        avih = struct.pack(self._AVIHEADER,
                           1000000 // self.fps,   # dwMicroSecPerFrame
                           0,                      # dwMaxBytesPerSec
                           0,                      # dwPaddingGranularity
                           0x10,                   # dwFlags (AVIF_HASINDEX)
                           0,                      # dwTotalFrames (parchear)
                           0,                      # dwInitialFrames
                           1,                      # dwStreams
                           0,                      # dwSuggestedBufferSize (parchear)
                           self.width, self.height,
                           0, 0, 0, 0)             # dwReserved[4]
        fh.write(b"avih")
        fh.write(struct.pack("<I", 56))
        self._avih_data_pos = fh.tell()
        fh.write(avih)

        fh.write(b"LIST")
        strl_size_pos = fh.tell()
        fh.write(struct.pack("<I", 0))
        fh.write(b"strl")
        strl_start = fh.tell()

        strh = struct.pack(self._STREAMHEADER,
                           b"vids", b"MJPG",
                           0, 0, 0,                # dwFlags, wPriority, wLanguage
                           0,                      # dwInitialFrames
                           1, self.fps,            # dwScale, dwRate
                           0,                      # dwStart
                           0,                      # dwLength (parchear)
                           0,                      # dwSuggestedBufferSize (parchear)
                           0xFFFFFFFF,             # dwQuality (máxima)
                           0,                      # dwSampleSize
                           0, 0, self.width, self.height)  # rcFrame
        fh.write(b"strh")
        fh.write(struct.pack("<I", 56))
        self._strh_data_pos = fh.tell()
        fh.write(strh)

        strf = struct.pack(self._BITMAPINFO,
                           40, self.width, self.height,
                           1, 24,                   # biPlanes, biBitCount
                           b"MJPG", 0,               # biCompression, biSizeImage
                           0, 0, 0, 0)               # resolución, colores
        fh.write(b"strf")
        fh.write(struct.pack("<I", 40))
        fh.write(strf)

        strl_end = fh.tell()
        fh.seek(strl_size_pos)
        fh.write(struct.pack("<I", strl_end - strl_start))
        fh.seek(strl_end)

        hdrl_end = fh.tell()
        fh.seek(hdrl_size_pos)
        fh.write(struct.pack("<I", hdrl_end - hdrl_start))
        fh.seek(hdrl_end)

        # ---- LIST movi
        fh.write(b"LIST")
        self._movi_size_pos = fh.tell()
        fh.write(struct.pack("<I", 0))
        fh.write(b"movi")
        self._movi_data_start = fh.tell()

    # ------------------------------------------------------------ frames

    def write_frame(self, jpeg):
        fh = self._fh
        offset = fh.tell() - self._movi_data_start
        size = len(jpeg)
        fh.write(b"00dc")
        fh.write(struct.pack("<I", size))
        fh.write(jpeg)
        if size % 2:
            fh.write(b"\x00")
        self._idx.append((offset, size))
        self.frames += 1
        self._max_frame = max(self._max_frame, size)

    # ------------------------------------------------------------ cierre

    def close(self):
        """Escribe el índice idx1 y parchea los tamaños de la cabecera."""
        fh = self._fh
        movi_size = fh.tell() - (self._movi_size_pos + 4)
        idx_data = b"".join(
            struct.pack("<4sIII", b"00dc", 0x10, off, size)
            for off, size in self._idx)
        fh.write(b"idx1" + struct.pack("<I", len(idx_data)) + idx_data)

        file_size = fh.tell() - 8
        buf = max(self._max_frame + 128, 1024)

        fh.seek(self._riff_pos)
        fh.write(struct.pack("<I", file_size))
        fh.seek(self._movi_size_pos)
        fh.write(struct.pack("<I", movi_size))
        fh.seek(self._avih_data_pos + 16)
        fh.write(struct.pack("<I", self.frames))          # dwTotalFrames
        fh.seek(self._avih_data_pos + 28)
        fh.write(struct.pack("<I", buf))                  # dwSuggestedBufferSize
        fh.seek(self._strh_data_pos + 32)
        fh.write(struct.pack("<2I", self.frames, buf))    # dwLength, dwSuggestedBufferSize

        fh.close()
        logger.info("Grabación cerrada: %s (%d frames, %s bytes)",
                    self.path, self.frames, file_size + 8)


class RecordingManager:
    """Arranca/para grabaciones y las lista/borra."""

    def __init__(self, camera):
        self.camera = camera
        self.recorder = None
        self._lock = threading.Lock()
        self._frame_times = []
        camera.frame_listeners.append(self._on_frame)
        self._ensure_dir()

    @staticmethod
    def _ensure_dir():
        try:
            os.makedirs(config.RECORDINGS_DIR, exist_ok=True)
        except OSError:
            pass

    def _on_frame(self, jpeg):
        with self._lock:
            rec = self.recorder
            if rec is not None:
                rec.write_frame(jpeg)

    @property
    def recording(self):
        return self.recorder is not None

    def estimated_fps(self):
        now = time.time()
        self._frame_times = [t for t in self._frame_times if now - t < 2.0]
        n = len(self._frame_times)
        if n >= 2:
            return round((n - 1) / (self._frame_times[-1] - self._frame_times[0] or 1e-9), 1)
        return 0.0

    def start(self, filename=None):
        with self._lock:
            if self.recorder is not None:
                raise RuntimeError("Ya hay una grabación en curso")
            if self.camera.streaming and self.camera.last_frame_time \
                    and time.time() - self.camera.last_frame_time > 3.0:
                # stream atascado: reiniciarlo antes de grabar
                try:
                    self.camera.restart_stream()
                except Exception:
                    logger.exception("No se pudo reiniciar el stream antes de grabar")
            else:
                # garantizar stream activo (también recupera el caso de que se
                # haya apagado silenciosamente sin que nadie lo reinicie)
                try:
                    self.camera.ensure_stream()
                except Exception:
                    logger.exception("No se pudo garantizar el stream antes de grabar")
            frame = self.camera.latest_frame
            if not frame:
                raise RuntimeError("No hay imagen disponible para grabar")
            width, height = jpeg_size(frame)
            if not width:
                raise RuntimeError("No se pudo leer el tamaño del frame JPEG")
            fps = self.estimated_fps() or config.STREAM_FPS_LIMIT
            if not filename:
                ts = time.strftime("%Y%m%d_%H%M%S")
                filename = "video_%s.%s" % (ts, config.RECORD_EXT)
            self._ensure_dir()
            path = os.path.join(config.RECORDINGS_DIR, filename)
            self.recorder = AVIRecorder(path, width, height, fps=fps)
            self._frame_times = []
            self._record_started = time.time()
            logger.info("Grabación iniciada: %s", path)
            return {"path": path, "fps": fps, "width": width, "height": height}

    def stop(self):
        with self._lock:
            rec, self.recorder = self.recorder, None
            if rec is None:
                return None
            rec.close()
            duration = round(time.time() - self._record_started, 1)
            logger.info("Grabación terminada: %s (%.1fs)", rec.path, duration)
            return {"path": rec.path, "frames": rec.frames, "duration": duration}

    def status(self):
        if self.recorder is None:
            return {"recording": False}
        return {
            "recording": True,
            "path": os.path.basename(self.recorder.path),
            "frames": self.recorder.frames,
            "duration": round(time.time() - self._record_started, 1),
            "fps": self.recorder.fps,
            "width": self.recorder.width,
            "height": self.recorder.height,
        }

    def list_recordings(self):
        self._ensure_dir()
        out = []
        for name in sorted(os.listdir(config.RECORDINGS_DIR)):
            path = os.path.join(config.RECORDINGS_DIR, name)
            if os.path.isfile(path) and name.lower().endswith("." + config.RECORD_EXT):
                out.append({
                    "name": name,
                    "size": os.path.getsize(path),
                    "mtime": os.path.getmtime(path),
                })
        return out

    def delete(self, name):
        if "/" in name or "\\" in name:
            raise ValueError("Nombre de archivo inválido")
        path = os.path.join(config.RECORDINGS_DIR, name)
        if not os.path.isfile(path) or not name.lower().endswith("." + config.RECORD_EXT):
            raise FileNotFoundError(name)
        os.remove(path)
        return True
