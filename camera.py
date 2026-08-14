import re
import shutil
import signal
import socket
import subprocess
import threading
import time

import config
from log import get_logger

logger = get_logger("camera")


def _run_cmd(args):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=10)
        return (p.stdout or "") + (p.stderr or "")
    except Exception:
        return ""


def _mediamtx_up(timeout=0.5):
    """Comprueba si MediaMTX está aceptando conexiones RTSP."""
    host = config.MEDIAMTX_HOST
    port = config.MEDIAMTX_RTSP_PORT
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError as exc:
        logger.info("MediaMTX no accesible en %s:%s (%s)", host, port, exc)
        return False


def enumerate_camera_options():
    """Devuelve {'mjpeg': [{width,height,fps}, ...]}.

    Lee v4l2-ctl --list-formats-ext; si falla usa los valores por defecto.
    """
    if config.DEV_MODE:
        return {
            "mjpeg": [dict(config.DEFAULT_MJPEG)],
        }

    out = _run_cmd([config.V4L2_CTL, "--device", config.CAMERA_DEVICE, "--list-formats-ext"])
    if not out.strip():
        logger.warning(
            "No se pudieron enumerar formatos con %s --device %s; se usan los valores "
            "por defecto", config.V4L2_CTL, config.CAMERA_DEVICE
        )
        return {
            "mjpeg": [dict(config.DEFAULT_MJPEG)],
        }

    results = {}
    current_fmt = None
    current_res = None

    fmt_re = re.compile(r"(?:Pixel Format|\[\d+\])\s*:?\s*'?([A-Z0-9]+)'?")
    res_re = re.compile(r"(?:Width/Height|Size)\s*:?\s*(?:Discrete)?\s*(\d+)[x/](\d+)")
    fps_paren_re = re.compile(r"\(([0-9.]+)\s*fps\)")
    interval_re = re.compile(
        r"(?:Interval|Frame Interval)\s*:?\s*[^\d]*([0-9.]+)(?:\s*/\s*([0-9.]+))?"
    )
    fps_re = re.compile(r"(?:Frames per second|fps)\s*:?\s*([0-9.]+)")

    def _add(current_fmt, width, height, fps):
        for item in results[current_fmt]:
            if (item["width"], item["height"]) == (width, height) and item["fps"] == fps:
                return
        results[current_fmt].append(
            {"width": width, "height": height, "fps": fps}
        )

    for raw in out.splitlines():
        line = raw.strip()
        m = fmt_re.search(line)
        if m:
            current_fmt = m.group(1)
            current_res = None
            results.setdefault(current_fmt, [])
            continue
        if current_fmt is None:
            continue
        m = res_re.search(line)
        if m:
            current_res = (int(m.group(1)), int(m.group(2)))
            continue
        if current_res is None:
            continue
        m = fps_paren_re.search(line)
        if m:
            _add(current_fmt, current_res[0], current_res[1], round(float(m.group(1)), 3))
            continue
        m = interval_re.search(line)
        if m:
            if m.group(2):
                fps = float(m.group(1)) / float(m.group(2))
            else:
                secs = float(m.group(1))
                fps = round(1.0 / secs, 3) if secs > 0 else 0
            if fps > 0:
                _add(current_fmt, current_res[0], current_res[1], fps)
            continue
        m = fps_re.search(line)
        if m:
            _add(current_fmt, current_res[0], current_res[1], round(float(m.group(1)), 3))

    mapping = {"MJPG": "mjpeg"}
    out_opts = {}
    for fourcc, items in results.items():
        key = mapping.get(fourcc.upper(), fourcc.lower())
        out_opts[key] = items

    out_opts.setdefault("mjpeg", [dict(config.DEFAULT_MJPEG)])
    return out_opts


def _split_jpegs(data):
    frames = []
    while True:
        soi = data.find(b"\xff\xd8")
        if soi == -1:
            break
        eoi = data.find(b"\xff\xd9", soi + 2)
        if eoi == -1:
            break
        frames.append(data[soi : eoi + 2])
        data = data[eoi + 2 :]
    return frames, data


class CameraManager:
    STATE_IDLE = "idle"
    STATE_STREAMING = "streaming"

    def __init__(self):
        self._lock = threading.Lock()
        self._frame_cond = threading.Condition()
        self._state = self.STATE_IDLE
        self._stream_opts = None
        self._rtsp = False
        self._proc = None
        self._reader = None
        self._latest_frame = None
        self._seq = 0
        self._last_error = None
        self._stopping = False

    # ------------------------------------------------------------------ info

    def get_status(self):
        with self._lock:
            return {
                "state": self._state,
                "stream": self._stream_opts,
                "rtsp": self._rtsp,
                "last_error": self._last_error,
            }

    def is_streaming(self):
        with self._lock:
            return (
                self._state == self.STATE_STREAMING
                and self._proc is not None
                and self._proc.poll() is None
            )

    # --------------------------------------------------------------- stream

    def _check_ffmpeg(self):
        if shutil.which(config.FFMPEG) is None:
            raise RuntimeError(
                f"No se encontró ffmpeg ('{config.FFMPEG}'). Instálalo o define PISERVER_FFMPEG."
            )

    def start_stream(self, opts):
        self._check_ffmpeg()
        with self._lock:
            if self._state == self.STATE_STREAMING and self._stream_opts == opts:
                return
            self._stop_locked()
            self._last_error = None
            self._stream_opts = dict(opts)
            # El directo siempre se publica en MediaMTX /live si está disponible.
            self._rtsp = _mediamtx_up()
            if self._rtsp:
                logger.info("Publicando RTSP en %s", config.MEDIAMTX_RTSP_URL)
            else:
                logger.warning(
                    "MediaMTX no responde en %s:%s; el directo solo saldrá por HTTP/MJPEG",
                    config.MEDIAMTX_HOST, config.MEDIAMTX_RTSP_PORT,
                )
            self._proc = self._spawn_stream_locked()
            self._reader = threading.Thread(target=self._read_loop, daemon=True)
            self._reader.start()
            self._state = self.STATE_STREAMING
            logger.info(
                "Directo iniciado: %(width)sx%(height)s @ %(fps)s fps, rtsp=%(rtsp)s",
                {**opts, "rtsp": self._rtsp},
            )

    def stop_stream(self):
        with self._lock:
            if self._state == self.STATE_STREAMING:
                self._stop_locked()
                self._state = self.STATE_IDLE
                with self._frame_cond:
                    self._seq += 1
                    self._frame_cond.notify_all()
                logger.info("Directo detenido")

    def iter_frames(self):
        """Generador para servir MJPEG a un cliente HTTP."""
        with self._frame_cond:
            last = self._seq
        while True:
            with self._frame_cond:
                while self._seq == last:
                    self._frame_cond.wait(timeout=2.0)
                    # Leer _state directamente: adquirir _lock mientras se
                    # retiene _frame_cond invertiría el orden de bloqueo con
                    # stop_stream() (que toma _lock y luego _frame_cond) y
                    # colgaría el cierre del directo si hay clientes MJPEG.
                    if self._state != self.STATE_STREAMING:
                        return
                last = self._seq
                frame = self._latest_frame
            if frame is None:
                return
            yield frame

    # ---------------------------------------------------------------- helpers

    def _stop_locked(self):
        proc, reader = self._proc, self._reader
        self._proc = None
        self._reader = None
        self._latest_frame = None
        self._stream_opts = None
        self._rtsp = False
        self._stopping = True
        if proc is not None:
            # Cerrar las tuberías desbloquea al hilo lector de stdout.read().
            for stream in (getattr(proc, "stdout", None), getattr(proc, "stderr", None)):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
        self._terminate(proc)
        if reader is not None:
            reader.join(timeout=2)
        self._stopping = False
        # Pequeña espera para que el dispositivo V4L2 se libere antes de reabrir
        # el /dev/video0 en un nuevo arranque (evita "Device or resource busy").
        if proc is not None:
            time.sleep(0.4)
        with self._frame_cond:
            self._seq += 1
            self._frame_cond.notify_all()

    def _terminate(self, proc=None, grace=True):
        proc = proc if proc is not None else self._proc
        if proc is None:
            return
        if proc.poll() is not None:
            return
        # SIGINT: ffmpeg finaliza limpio (escribe el contenedor y cierra RTSP).
        # Si no responde (p. ej. está atascado), SIGKILL como último recurso.
        try:
            proc.send_signal(signal.SIGINT)
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            logger.warning("ffmpeg no respondió a SIGINT, se fuerza SIGKILL (pid %s)", proc.pid)
            proc.kill()
            proc.wait(timeout=5)

    def _read_loop(self):
        proc = self._proc
        buf = b""
        try:
            while proc is not None and proc.poll() is None:
                try:
                    # read1() en lugar de read(n): read(n) sobre un pipe
                    # bloquea hasta reunir exactamente n bytes (o EOF), con lo
                    # que un ffmpeg lento llenaría el buffer a ráfagas de ~n
                    # bytes y el cierre del directo (stream.close()) se
                    # quedaría esperando a este hilo.
                    data = proc.stdout.read1(16384)
                except (ValueError, OSError):
                    # `_stop_locked` cierra la tubería para desbloquear esta lectura.
                    break
                if not data:
                    break
                buf += data
                frames, buf = _split_jpegs(buf)
                for frame in frames:
                    with self._frame_cond:
                        self._latest_frame = frame
                        self._seq += 1
                        self._frame_cond.notify_all()
        finally:
            if not self._stopping and proc is not None:
                err = b""
                try:
                    if proc.stderr is not None:
                        err = proc.stderr.read1(16384)
                except (ValueError, OSError):
                    err = b""
                err = err.decode("ascii", errors="replace")
                logger.error(
                    "ffmpeg del directo terminó inesperadamente (código %s):\n%s",
                    proc.returncode, err.strip() or "(sin mensaje de stderr)",
                )
                with self._lock:
                    if self._proc is proc:
                        self._last_error = (
                            f"ffmpeg terminó (código {proc.returncode})"
                            if not err.strip()
                            else f"ffmpeg terminó: {err.strip()[:300]}"
                        )
                        self._proc = None
                        self._latest_frame = None
                        self._state = self.STATE_IDLE
                        with self._frame_cond:
                            self._seq += 1
                            self._frame_cond.notify_all()
            self._terminate(proc)

    def _spawn_stream_locked(self):
        opts = self._stream_opts
        if config.DEV_MODE:
            args = [
                config.FFMPEG, "-loglevel", "error",
                "-f", "lavfi",
                "-i", "testsrc=size={width}x{height}:rate={fps}".format(**opts),
                "-c:v", "mjpeg", "-q:v", "5",
                "-f", "mjpeg", "pipe:1",
            ]
            if self._rtsp:
                args += ["-c:v", "mjpeg", "-q:v", "5",
                         "-rtsp_transport", "tcp", "-f", "rtsp",
                         config.MEDIAMTX_RTSP_URL]
        else:
            args = [
                config.FFMPEG, "-loglevel", "error",
                "-f", "v4l2",
                "-input_format", "mjpeg",
                "-video_size", "{width}x{height}".format(**opts),
                "-framerate", str(opts["fps"]),
                "-i", config.CAMERA_DEVICE,
                "-c:v", "copy",
                "-f", "mjpeg", "pipe:1",
            ]
            if self._rtsp:
                args += ["-c:v", "copy", "-rtsp_transport", "tcp",
                         "-f", "rtsp", config.MEDIAMTX_RTSP_URL]
        logger.info("ffmpeg directo: %s", " ".join(args))
        return subprocess.Popen(args, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def shutdown(self):
        with self._lock:
            self._stop_locked()
