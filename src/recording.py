"""Grabación de video en AVI/MJPEG sin dependencias externas.

Este módulo graba el streaming de video de la cámara CCD en archivos
AVI (Audio Video Interleave) usando el contenedor RIFF (Resource
Interchange File Format). No necesita ffmpeg ni ninguna dependencia
externa.

**Formato AVI/RIFF:**

AVI es un formato de contenedor que organiza los datos en "chunks"
(bloques). La estructura es::

    RIFF 'AVI '
    ├─ LIST 'hdrl'    (cabecera: información del video)
    │  ├─ avih        (atributos generales: FPS, dimensiones)
    │  └─ LIST 'strl' (información del stream de video)
    │     ├─ strh     (cabecera del stream: codec, escala, rate)
    │     └─ strf     (formato del bitmap: bits por píxel, compresión)
    ├─ LIST 'movi'    (datos de video: chunks '00dc' con frames JPEG)
    └─ 'idx1'         (índice: offset de cada frame para seeking)

**Flujo de grabación:**

1. ``AVIRecorder.__init__()``: crea el archivo y escribe la cabecera
   con campos vacíos (se parchean al cerrar).
2. ``write_frame(jpeg)``: escribe cada frame JPEG como chunk '00dc'.
3. ``close()``: escribe el índice ``idx1`` y parchea los tamaños
   en la cabecera, y también los FPS con la cadencia real medida entre
   el primer y el último frame (el stream INDI no tiene FPS fijos: los
   marca la exposición por frame).

**Compresión MJPEG:**

Los frames ya vienen comprimidos como JPEG por el driver INDI. El
formato AVI los almacena tal cual (compresión "MJPG" en la cabecera).
Cada chunk contiene un JPEG completo (keyframe).

**Sin audio:**

El formato AVI soporta audio, pero este módulo solo graba video.
El stream ``strh`` tiene ``dwSampleSize = 0`` (sin audio).

Examples
--------
Grabación directa con AVIRecorder::

    from recording import AVIRecorder, jpeg_size

    # Obtener dimensiones del primer frame
    width, height = jpeg_size(first_frame)

    # Crear grabador
    recorder = AVIRecorder("output.avi", width, height, fps=30)

    # Grabar frames
    for frame in camera_frames:
        recorder.write_frame(frame)

    # Cerrar (escribe índice y parchea cabecera)
    recorder.close()
"""

import os
import re
import struct
import threading
import time
import unicodedata

import config
from log import get_logger

logger = get_logger("recording")

LISTED_EXTS = ("." + config.RECORD_EXT, ".fits", ".fz", ".xisf")
"""tuple: Extensiones que se listan y se pueden borrar desde la web
(videos AVI e instantáneas FITS/XISF)."""


def jpeg_size(data):
    """Extrae las dimensiones (ancho, alto) de un JPEG leyendo el marcador SOF.

    Los archivos JPEG contienen marcadores que definen la estructura.
    El marcador SOF (Start Of Frame) contiene las dimensiones de la
    imagen. Este método escanea el JPEG buscando marcadores SOF
    válidos y extrae ancho/alto.

    Parameters
    ----------
    data : bytes
        Datos JPEG completos.

    Returns
    -------
    tuple[int, int] or tuple[None, None]
        ``(ancho, alto)`` si se encontró el marcador SOF, o
        ``(None, None)`` si el JPEG está incompleto o no contiene
        un marcador SOF válido.

    Notes
    -----
    Los marcadores SOF válidos son: 0xC0-0xC3, 0xC5-0xC7, 0xC9-0xCB,
    0xCD-0xCF. Estos cubren los modos de compresión JPEG estándar.

    Examples
    --------
    >>> # JPEG válido de 1920x1080:
    >>> data = open("frame.jpg", "rb").read()
    >>> width, height = jpeg_size(data)
    >>> print(f"{width}x{height}")
    1920x1080

    >>> # Datos no válidos:
    >>> jpeg_size(b"no soy un jpeg")
    (None, None)
    """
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
    """Escribe frames MJPEG en un archivo AVI (contenedor RIFF).

    Crea un archivo AVI válido con cabecera ``hdrl``, lista ``movi``
    con chunks ``00dc`` (video JPEG) e índice ``idx1``. Reproducible
    en VLC, navegadores y la mayoría de reproductores.

    Parameters
    ----------
    path : str
        Ruta del archivo de salida (se crea o sobreescribe).
    width : int
        Ancho de la imagen en píxeles.
    height : int
        Alto de la imagen en píxeles.
    fps : float, optional
        Frames por segundo iniciales. Por defecto 30. Al cerrar se
        sustituyen por los FPS medidos si hay al menos 2 frames.

    Attributes
    ----------
    path : str
        Ruta del archivo.
    width : int
        Ancho de la imagen.
    height : int
        Alto de la imagen.
    fps : float
        Frames por segundo (los medidos tras ``close()``).
    frames : int
        Número de frames escritos hasta el momento.

    Notes
    -----
    La cabecera se escribe al ``__init__()`` con campos vacíos (total
    frames = 0, tamaños = 0). Estos valores se parchean en ``close()``
    cuando se conoce el número real de frames y la cadencia real.

    La tasa se guarda como ``dwRate / dwScale`` con ``dwScale = 1000``
    para admitir FPS fraccionarios (ej: 9.87 fps).

    Examples
    --------
    >>> recorder = AVIRecorder("output.avi", 1920, 1080, fps=30)
    >>> recorder.write_frame(jpeg_bytes)
    >>> recorder.write_frame(jpeg_bytes)
    >>> recorder.close()
    >>> print(f"Grabado: {recorder.frames} frames")
    Grabado: 2 frames
    """

    _AVIHEADER = "<14I"
    _STREAMHEADER = "<4s4sIHHIIIIIIIIiiii"
    _BITMAPINFO = "<IiiHH4sIiiii"

    def __init__(self, path, width, height, fps=30):
        self.path = path
        self.width = width
        self.height = height
        self.fps = max(1.0, float(fps))
        self.frames = 0
        self._max_frame = 0
        self._first_t = None
        self._last_t = None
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
        """Escribe la cabecera AVI/RIFF con campos vacíos.

        Crea la estructura completa ``RIFF > hdrl + movi`` con valores
        placeholders que se parchean en ``close()``.
        """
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
                           0,                      # dwMicroSecPerFrame (parchear)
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
                           0, 0,                   # dwScale, dwRate (parchear)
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
        self._write_rate()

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

    def _write_rate(self):
        """Escribe ``self.fps`` en avih (µs/frame) y strh (dwScale/dwRate)."""
        fh = self._fh
        pos = fh.tell()
        # La tasa va en dos sitios: avih (microsegundos por frame) y strh
        # (dwRate/dwScale). Con dwScale=1000 caben fps fraccionarios (9,87).
        fh.seek(self._avih_data_pos)
        fh.write(struct.pack("<I", int(round(1000000 / self.fps))))
        fh.seek(self._strh_data_pos + 20)
        fh.write(struct.pack("<2I", 1000, int(round(self.fps * 1000))))
        fh.seek(pos)

    def measured_fps(self):
        """FPS reales entre el primer y el último frame, o None si no hay datos.

        Returns
        -------
        float or None
            ``(frames - 1) / (t_último - t_primero)``.
        """
        # Los fps del stream INDI no son fijos (dependen de la exposición por
        # frame, de la luz y de la CPU): se miden en lugar de suponer 30. Con
        # fps fijos el AVI de la versión anterior se reproducía 3 veces más
        # rápido de lo real.
        if self.frames < 2 or self._last_t <= self._first_t:
            return None
        return (self.frames - 1) / (self._last_t - self._first_t)

    # ------------------------------------------------------------ frames

    def write_frame(self, jpeg, t=None):
        """Escribe un frame JPEG en la lista ``movi``.

        Cada frame se escribe como un chunk ``00dc`` (stream 0, datos
        de video comprimidos). Si el tamaño es impar, se agrega un
        byte de relleno (padding) para alineación.

        Parameters
        ----------
        jpeg : bytes
            Frame JPEG comprimido.
        t : float, optional
            Instante de llegada del frame (``time.time()`` por defecto).
            Se usa para calcular los FPS reales.

        Notes
        -----
        Los offsets en el índice ``_idx`` son relativos al inicio de
        la lista ``movi`` (no al inicio del archivo).

        Examples
        --------
        >>> recorder.write_frame(jpeg_bytes)
        >>> recorder.frames
        1
        """
        # El JPEG del driver se escribe tal cual (MJPEG = JPEGs seguidos): no
        # hay decodificación ni recompresión, así que grabar casi no cuesta
        # CPU en la Pi. Solo se apunta el offset para el índice idx1.
        fh = self._fh
        offset = fh.tell() - self._movi_data_start
        size = len(jpeg)
        fh.write(b"00dc")
        fh.write(struct.pack("<I", size))
        fh.write(jpeg)
        if size % 2:
            # RIFF exige que cada chunk ocupe un número par de bytes.
            fh.write(b"\x00")
        self._idx.append((offset, size))
        self.frames += 1
        self._max_frame = max(self._max_frame, size)
        t = time.time() if t is None else t
        if self._first_t is None:
            self._first_t = t
        self._last_t = t

    # ------------------------------------------------------------ cierre

    def close(self):
        """Cierra el archivo AVI y escribe el índice ``idx1``.

        Parchea los tamaños en la cabecera que quedaron en 0 al crear
        el archivo:

        - ``RIFF``: tamaño total del archivo.
        - ``movi``: tamaño de la lista de frames.
        - ``avih``: dwMicroSecPerFrame, dwTotalFrames y dwSuggestedBufferSize.
        - ``strh``: dwRate, dwLength y dwSuggestedBufferSize.

        Después de ``close()``, el archivo AVI es válido y reproducible.

        Examples
        --------
        >>> recorder = AVIRecorder("out.avi", 640, 480)
        >>> recorder.write_frame(frame)
        >>> recorder.close()
        >>> # out.avi es un AVI válido y reproducible
        """
        fh = self._fh
        self.fps = self.measured_fps() or self.fps
        self._write_rate()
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
        logger.info("Grabación cerrada: %s (%d frames, %.2f fps, %s bytes)",
                    self.path, self.frames, self.fps, file_size + 8)


def _safe_label(label):
    """"Júpiter" → "Jupiter", "M 42" → "M_42": solo ASCII, cifras, "_" y "-"."""
    text = unicodedata.normalize("NFKD", label or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9_-]+", "_", text).strip("_")[:40]


class RecordingManager:
    """Gestiona grabaciones de video: arrancar, parar, listar, borrar.

    Se conecta al ``CameraController`` como listener de frames y
    los escribe en archivos AVI cuando hay una grabación activa.

    Parameters
    ----------
    camera : CameraController
        Controlador de cámara del que se recibirán los frames.

    Attributes
    ----------
    recording : bool
        True si hay una grabación en curso.
    recorder : AVIRecorder or None
        Instancia del grabador actual, o None si no está grabando.

    Examples
    --------
    >>> rec = RecordingManager(cam)
    >>> info = rec.start()
    >>> print(f"Grabando: {info['path']}")
    Grabando: recordings/video_20250115_103045.avi
    >>> # ... esperar ...
    >>> info = rec.stop()
    >>> print(f"Duración: {info['duration']}s")
    Duración: 30.0s
    """

    def __init__(self, camera):
        self.camera = camera
        self.recorder = None
        self._lock = threading.Lock()
        self._record_started = 0.0
        self._limit = None
        self._timer = None
        camera.frame_listeners.append(self._on_frame)
        self._ensure_dir()

    @staticmethod
    def _ensure_dir():
        """Crea el directorio de grabaciones si no existe."""
        try:
            os.makedirs(config.RECORDINGS_DIR, exist_ok=True)
        except OSError:
            pass

    def _on_frame(self, jpeg):
        """Callback del listener de frames: escribe el frame si está grabando.

        Parameters
        ----------
        jpeg : bytes
            Frame JPEG recibido del streaming de la cámara.
        """
        # Se ejecuta en el hilo de red INDI con cada frame: solo escribe a
        # disco. Por eso start() no hace nada lento con este lock tomado
        # (antes reiniciaba el stream dentro del lock y bloqueaba este hilo).
        with self._lock:
            rec = self.recorder
            if rec is not None:
                rec.write_frame(jpeg)

    @property
    def recording(self):
        """bool: True si hay una grabación en curso."""
        return self.recorder is not None

    def start(self, filename=None, duration=None, label=None):
        """Inicia una grabación de video.

        Garantiza que el streaming está activo (lo arranca o lo reinicia
        si está parado o sin frames), obtiene las dimensiones del último
        frame y crea un ``AVIRecorder``.

        Parameters
        ----------
        filename : str, optional
            Nombre del archivo de salida. Si es None, genera uno con
            timestamp: ``video_YYYYMMDD_HHMMSS.avi``.
        duration : float, optional
            Segundos tras los que la grabación se para sola. En planetaria se
            graba un tiempo fijo (p. ej. 60-90 s en Júpiter, que rota rápido y
            emborrona los detalles si se graba más).
        label : str, optional
            Objeto grabado (p. ej. "Júpiter"): sustituye a "video" en el
            nombre, ``Jupiter_YYYYMMDD_HHMMSS.avi``.

        Returns
        -------
        dict
            Información de la grabación:

            - ``path``: str, ruta completa del archivo.
            - ``fps``: float, FPS iniciales (se corrigen al parar).
            - ``width``: int, ancho de la imagen.
            - ``height``: int, alto de la imagen.

        Raises
        ------
        RuntimeError
            Si ya hay una grabación en curso, no hay imagen disponible,
            o no se pudo leer el tamaño del frame JPEG.

        Examples
        --------
        >>> info = rec.start()
        >>> print(f"Grabando {info['width']}x{info['height']} a {info['fps']} FPS")
        Grabando 1920x1080 a 30 FPS

        >>> # Con nombre personalizado:
        >>> info = rec.start(filename="m42_lights.avi")
        """
        if self.recorder is not None:
            raise RuntimeError("Ya hay una grabación en curso")
        # Fuera del lock: ensure_stream() puede tardar segundos esperando al
        # driver, y ese driver necesita que el hilo de red siga libre.
        try:
            self.camera.ensure_stream()
        except Exception:
            logger.exception("No se pudo garantizar el stream antes de grabar")
        frame = self.camera.latest_frame or self.camera.wait_frame(timeout=5)
        if not frame:
            raise RuntimeError("No hay imagen disponible para grabar")
        width, height = jpeg_size(frame)
        if not width:
            raise RuntimeError("No se pudo leer el tamaño del frame JPEG")
        # Valor provisional para la cabecera; close() lo sustituye por el medido.
        fps = config.STREAM_FPS_LIMIT
        with self._lock:
            if self.recorder is not None:
                raise RuntimeError("Ya hay una grabación en curso")
            if not filename:
                ts = time.strftime("%Y%m%d_%H%M%S")
                filename = "%s_%s.%s" % (_safe_label(label) or "video", ts, config.RECORD_EXT)
            self._ensure_dir()
            path = os.path.join(config.RECORDINGS_DIR, filename)
            self.recorder = AVIRecorder(path, width, height, fps=fps)
            self._record_started = time.time()
            self._limit = float(duration) if duration else None
            if self._limit:
                # Temporizador y no conteo de frames: se para aunque el
                # driver deje de enviar imágenes.
                self._timer = threading.Timer(self._limit, self.stop)
                self._timer.daemon = True
                self._timer.start()
            logger.info("Grabación iniciada: %s%s", path,
                        " (%g s)" % self._limit if self._limit else "")
            return {"path": path, "fps": fps, "width": width, "height": height}

    def stop(self):
        """Detiene la grabación actual y cierra el archivo AVI.

        Returns
        -------
        dict or None
            Información de la grabación terminada:

            - ``path``: str, ruta del archivo.
            - ``frames``: int, total de frames grabados.
            - ``duration``: float, duración en segundos.

            Devuelve None si no había grabación en curso.

        Examples
        --------
        >>> info = rec.stop()
        >>> if info:
        ...     print(f"Grabado: {info['frames']} frames en {info['duration']}s")
        Grabado: 900 frames en 30.0s
        """
        with self._lock:
            rec, self.recorder = self.recorder, None
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            if rec is None:
                return None
            rec.close()
            duration = round(time.time() - self._record_started, 1)
            logger.info("Grabación terminada: %s (%.1fs)", rec.path, duration)
            return {"path": rec.path, "frames": rec.frames, "duration": duration}

    def status(self):
        """Devuelve el estado de la grabación para la interfaz.

        Returns
        -------
        dict
            Si no está grabando: ``{"recording": False}``.

            Si está grabando:

            - ``recording``: True
            - ``path``: str, nombre del archivo.
            - ``frames``: int, frames grabados hasta ahora.
            - ``duration``: float, segundos desde el inicio.
            - ``fps``: float o None, FPS medidos hasta ahora.
            - ``width``: int, ancho de la imagen.
            - ``height``: int, alto de la imagen.

        Examples
        --------
        >>> rec.status()
        {'recording': False}

        >>> # Durante una grabación:
        >>> rec.status()
        {'recording': True, 'path': 'video_20250115_103045.avi', ...}
        """
        rec = self.recorder
        if rec is None:
            return {"recording": False}
        fps = rec.measured_fps()
        return {
            "recording": True,
            "path": os.path.basename(rec.path),
            "frames": rec.frames,
            "duration": round(time.time() - self._record_started, 1),
            "limit": self._limit,
            "fps": round(fps, 2) if fps else None,
            "width": rec.width,
            "height": rec.height,
        }

    def list_recordings(self):
        """Lista las grabaciones AVI e instantáneas del directorio.

        Returns
        -------
        list[dict]
            Lista ordenada por nombre con:

            - ``name``: str, nombre del archivo.
            - ``size``: int, tamaño en bytes.
            - ``mtime``: float, timestamp de última modificación.

        Examples
        --------
        >>> rec.list_recordings()
        [{'name': 'video_20250115_103045.avi', 'size': 1234567, 'mtime': 1705312245.0}]
        """
        self._ensure_dir()
        out = []
        for name in sorted(os.listdir(config.RECORDINGS_DIR)):
            path = os.path.join(config.RECORDINGS_DIR, name)
            if os.path.isfile(path) and name.lower().endswith(LISTED_EXTS):
                out.append({
                    "name": name,
                    "size": os.path.getsize(path),
                    "mtime": os.path.getmtime(path),
                })
        return out

    def delete(self, name):
        """Borra un archivo de grabación.

        Parameters
        ----------
        name : str
            Nombre del archivo a borrar (sin directorio).

        Raises
        ------
        ValueError
            Si el nombre contiene ``/`` o ``\\`` (intento de path traversal).
        FileNotFoundError
            Si el archivo no existe o no es una grabación válida.

        Examples
        --------
        >>> rec.delete("video_20250115_103045.avi")
        True
        """
        if "/" in name or "\\" in name:
            raise ValueError("Nombre de archivo inválido")
        path = os.path.join(config.RECORDINGS_DIR, name)
        if not os.path.isfile(path) or not name.lower().endswith(LISTED_EXTS):
            raise FileNotFoundError(name)
        os.remove(path)
        logger.info("Grabación borrada: %s", name)
        return True
