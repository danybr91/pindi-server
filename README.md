# Pi-Telescope

Servidor web (Flask) para Raspberry Pi 3B+ que controla un **Celestron NexStar 6SE**
y una **webcam UVC** (V4L2). La app arranca sola **MediaMTX** si no está ya
escuchando, y el telescopio se maneja por **serial directo** (`/dev/ttyUSB0`) con el
protocolo NexStar oficial (sin INDI). El video en directo se sirve como **MJPEG** por
HTTP al navegador y, en paralelo, por **RTSP a MediaMTX** en `/live`. El telescopio se
maneja con una cruceta.

## Arquitectura

```
Webcam UVC ──► /dev/video0 ──► ffmpeg (MJPG) ──► servidor Flask ──► navegador (tablet)
                                    │                              (HLS /live con fallback MJPEG)
                                    └──► RTSP rtsp://127.0.0.1:8554/live ──► MediaMTX ──► VLC/otros
NexStar 6SE ── serial (/dev/ttyUSB0, protocolo NexStar) ──► Flask (pyserial) ◄── cruceta en la web
```

## Requisitos en la Pi

- Python 3.9+
- `pip` (en Debian/Bookworm: `sudo apt install python3-pip python3-flask python3-serial`, o un venv)
- `ffmpeg`
- `v4l2-ctl` (paquete `v4l-utils`)
- Adaptador USB-serial del NexStar (el puerto aparece como `/dev/ttyUSB0`) y
  `python3-serial` para hablar directamente con el protocolo NexStar (9600 baud).
- MediaMTX en `/opt/mediamtx` (opcional): si está activo, el directo se publica en
  `rtsp://pi:8554/live` y el navegador lo muestra por HLS; si no, todo funciona igual
  pero solo por MJPEG HTTP.
- Adaptador USB-serial del NexStar (el puerto aparece como `/dev/ttyUSB0`)

## Instalación y arranque

En la Pi:

```bash
# copiar el proyecto (desde el PC de desarrollo)
scp -r pi-server pi@<ip-de-la-pi>:/home/pi/

# instalar dependencias (en Raspbian Trixie están disponibles como paquetes de sistema)
sudo apt install -y python3-flask python3-serial
#   opcional con venv/pip:  python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

# editar config.py y poner:
#   DEV_MODE = False

# arrancar (el servidor debe ejecutarse como root para acceder al serial y a la cámara)
sudo python3 app.py
```

Al arrancar, la app lanza **MediaMTX** si no está ya escuchando (los logs quedan en
`logs/mediamtx.log`). El telescopio se comunica por serial directo con el protocolo
NexStar; si el puerto no se abre, aparece como NO disponible (el resto funciona igual).

Abrir en la tablet: `http://<ip-de-la-pi>:8080`

> **Nota**: el servidor se ejecuta como root para poder abrir `/dev/ttyUSB0` y `/dev/video0`
> sin permisos especiales. Alternativa más segura: añadir tu usuario a los grupos `dialout`
> y `video` (`sudo usermod -aG dialout,video $USER`) y ejecutar sin sudo.

### Configuración (`config.py`)

| Variable | Por defecto | Notas |
|---|---|---|
| `HOST` / `PORT` | `0.0.0.0` / `8080` | |
| `CAMERA_DEVICE` | `/dev/video0` | |
| `DEFAULT_MJPEG` | `1280x720 @ 30` | MJPG del directo |
| `MEDIAMTX_HOST` | `127.0.0.1` | IP de MediaMTX |
| `MEDIAMTX_RTSP_PORT` | `8554` | puerto RTSP |
| `MEDIAMTX_HTTP_PORT` | `8888` | puerto HTTP (HLS del navegador) |
| `MEDIAMTX_RTSP_URL` | `rtsp://127.0.0.1:8554/live` | publica ffmpeg |
| `MEDIAMTX_HLS_URL` | `http://127.0.0.1:8888/live/index.m3u8` | lee el navegador |
| `MEDIAMTX_CMD` | `mediamtx` | comando completo de MediaMTX (p. ej. `/opt/mediamtx/mediamtx`) |
| `SERIAL_PORT` | `/dev/ttyUSB0` | puerto serial del telescopio (protocolo NexStar, 9600 baud) |
| `SERIAL_BAUD` | `9600` | velocidad del serial del NexStar |
| `SERIAL_TIMEOUT` | `0.5` | timeout de lectura por byte (pyserial) |
| `SERIAL_RESPONSE_TIMEOUT` | `3.5` | timeout total de respuesta de un comando (el manual NexStar avisa de esperar hasta 3,5 s) |
| `TRACKING_MODE` | `1` | modo de tracking que se restaura al detener: 0=off, 1=Alt/Az, 2=EQ N, 3=EQ S |
| `DEV_MODE` | automático | `True` si la cámara no existe |

Se pueden sobrescribir por entorno: `PISERVER_FFMPEG`, `PISERVER_DEV_MODE`,
`PISERVER_V4L2_CTL`, `PISERVER_MEDIAMTX_HOST`, `PISERVER_MEDIAMTX_RTSP_PORT`,
`PISERVER_MEDIAMTX_HTTP_PORT`, `PISERVER_MEDIAMTX_CMD`, `PISERVER_SERIAL_PORT`,
`PISERVER_SERIAL_BAUD`, `PISERVER_SERIAL_TIMEOUT`,
`PISERVER_SERIAL_RESPONSE_TIMEOUT`, `PISERVER_TRACKING_MODE`.

### Servicio systemd (opcional)

```ini
# /etc/systemd/system/pi-telescope.service
[Unit]
Description=Pi-Telescope web server
After=network.target

[Service]
User=root
WorkingDirectory=/home/pi/pi-server
ExecStart=/usr/bin/python3 /home/pi/pi-server/app.py
Restart=always

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now pi-telescope
```

## Uso

### Cámara en directo
- **Iniciar directo**: arranca ffmpeg leyendo `/dev/video0` en MJPG. El navegador ocupa
  toda la pantalla con el feed: intenta reproducirlo desde MediaMTX vía **HLS**
  (`http://pi:8888/live/index.m3u8`) y, si HLS no está disponible, usa el directo
  **MJPEG** (`/stream/mjpeg`) del propio servidor. Las opciones (resolución/fps) salen de
  `v4l2-ctl --device=/dev/video0 --list-formats-ext`.
- **RTSP `/live` automático**: al iniciar el directo se comprueba si MediaMTX está
  escuchando (puerto 8554) y, si es así, ffmpeg publica también en
  `rtsp://pi:8554/live` (los consumidores RTSP se añaden sin reiniciar la captura).
   Si MediaMTX está caído, el directo solo sale por HTTP/MJPEG y se registra una
   advertencia en el log. Ya no hay interruptor de RTSP: siempre se intenta publicar.
- El directo se puede parar y reanudar libremente (botón ▶/■ de la barra superior); al
  detenerlo, ffmpeg se cierra con SIGINT (y SIGKILL de respaldo) y se espera a que el
  dispositivo V4L2 se libere antes de reabrir `/dev/video0`.

### Interfaz
- El feed ocupa toda la pantalla (se ajusta y centra con `object-fit: contain`).
- Overlays en las esquinas: arriba-izquierda estado del directo (resolución/fps y RTSP
  `/live` si está activo), abajo-izquierda fecha y hora (en vertical) y mensajes de
  estado, abajo-derecha RA/Dec + estado de slew en vertical, velocidad y
  la cruceta compacta.
- Los estados se muestran con un círculo de color: 🟢 activo/OK, 🟡 aviso, 🔴 apagado/error,
  ⚪ inactivo. El badge del telescopio avisa con 🟡 si el serial responde con errores
  (p. ej. "Sin respuesta"), no solo cuando no hay conexión.
- Botón **⛶** en la barra superior muestra/oculta los overlays (se recuerda entre sesiones).
- Barra superior: estado (directo, telescopio), botón **▶/■ directo** y botones para abrir
  los paneles de **Controles** y **Log**.

### Telescopio (serial directo, protocolo NexStar)
- La app abre el puerto serial del montaje (`/dev/ttyUSB0`, 9600 baud) con pyserial y
  habla el protocolo NexStar oficial: posición RA/Dec con `E#`, movimiento con los
  comandos de slew a tasa fija (`P\x02\x10/11\x24/\x25…`) y tracking `T/t`.
- Cruceta táctil: mantén pulsada una dirección para enviar el slew (norte/sur → eje
  Alt/DEC, este/oeste → eje Azm/RA) a la velocidad seleccionada; al soltar se detiene
  el movimiento. Botón ■ para detener todo (tasa 0 en ambos ejes).
- Velocidad 0–9 (tasa fija del mando NexStar; 0 = detener).
- Al mover se desactiva el tracking (como recomienda el manual) y al detener se
  restaura el modo previo (`TRACKING_MODE` si no se pudo consultar).
- Panel con RA/Dec (`E#`) y estado de slew, refrescado automáticamente.
- Comandos usados (manual Celestron "NexStar Communication Protocol", 9600 baud 8N1):

| Función | Comando | Respuesta |
|---|---|---|
| Posición RA/Dec | `E#` | `HHHH,HHHH#` (hex, fracción de revolución) |
| Get/Set tracking | `t#` / `T`+chr(mode)+`#` | `chr(mode)#` / `#` |
| Slew Azm/RA + / − | `P\x02\x10$\x{rate}\x00\x00\x00#` / `P\x02\x10%…` | `#` |
| Slew Alt/DEC + / − | `P\x02\x11$\x{rate}\x00\x00\x00#` / `P\x02\x11%…` | `#` |
| Parar eje (tasa 0) | `P\x02\x10$\x00\x00\x00\x00#` (igual con Alt) | `#` |

  `rate` = 1-9 (0 para parar); el `$`/`%` (chr 36/37) marca el sentido. Un comando `P`
  responde con un byte extra antes del `#` si el motor no existe (se trata como error).

## API (resumen)

| Método y ruta | Descripción |
|---|---|
| `GET /` | Interfaz web |
| `GET /api/camera-options` | Formatos soportados por la cámara |
| `POST /api/stream/start` | Inicia el directo `{mjpg:{width,height,fps}}` (publica en `/live` si MediaMTX está activo) |
| `POST /api/stream/stop` | Detiene el directo |
| `GET /stream/mjpeg` | Stream MJPEG multipart (fallback del navegador) |
| `GET /api/telescope/status` | Estado del telescopio |
| `GET /api/telescope/position` | RA, Dec y estado de slew |
| `POST /api/telescope/move` | `{dir: n\|s\|e\|w}` |
| `POST /api/telescope/stop` | `:Q#` |
| `POST /api/telescope/rate` | `{rate: 0..9}` |
| `GET /api/status` | Estado global |
| `GET /api/logs` | Últimas 500 líneas del log (`?level=ERROR` para filtrar) |

## Registro de errores

- Todo se escribe en `logs/pi-telescope.log` con rotación automática (2 MB, 3 históricos)
  y en la consola. Formato: `fecha | NIVEL | módulo | mensaje`.
- Se registran: arranque y configuración, comandos ffmpeg exactos del directo,
  transiciones de estado, fallos de ffmpeg con su stderr, cierre inesperado del proceso
  de cámara, lanzamiento de SIGKILL, errores seriales del telescopio, errores HTTP y
  excepciones no controladas (con traza completa).
- Consultable desde la web (sección "Log de errores", filtro "solo errores", refresco
  cada 5 s) o mediante `GET /api/logs`.

## Desarrollo local (sin hardware)

En un PC sin cámara, `DEV_MODE` se activa automáticamente: la cámara se simula con
`ffmpeg -f lavfi -i testsrc` y el telescopio con un mock. Para probar con un ffmpeg
concreto:

```bash
PISERVER_FFMPEG=/ruta/a/ffmpeg python3 app.py
```

## Notas técnicas

- `-nostdin` rompe el manejo de señales de ffmpeg (ignora SIGINT); por eso los procesos
  se lanzan con `stdin=/dev/null` y se detienen con SIGINT (cierre limpio) y SIGKILL de
  respaldo.
- El RTSP transporta MJPEG (RFC 2435); MediaMTX lo acepta y además sirve HLS en su
  puerto HTTP (8888), que es lo que reproduce el navegador (con `hls.js`). Si HLS no
  está disponible en la config de MediaMTX, el navegador cae a MJPEG HTTP directo
  (menor latencia). El pipe MJPEG se drena siempre, aunque el navegador use HLS, para
  que ffmpeg no se bloquee.
