# Pi-Telescope

Servidor web (Flask) para controlar una **cámara CCD** y un **telescopio** usando
exclusivamente un **servidor INDI** como capa de abstracción del hardware.
No hay conexiones directas (serial/V4L2), ni ffmpeg, ni MediaMTX: todo el video
y el control pasan por INDI.

Con los **simuladores** incluidos en el paquete `indi-bin`
(`indi_simulator_ccd` + `indi_simulator_telescope`) se puede probar todo el
sistema sin hardware real, en Docker o de forma nativa.

## Arquitectura

```
                 ┌──────────────────────────────────────────────┐
  Navegador ───► │ Flask (app.py)  ──── cliente INDI (indi.py)  │──► indiserver:7624
 (MJPEG / API)   │  cámara · telescopio · grabación (AVI/MJPEG)  │     ├─ indi_simulator_ccd
                 └──────────────────────────────────────────────┘     └─ indi_simulator_telescope
```

- El **video en vivo** llega como BLOB MJPEG de la propiedad `CCD1` por la misma
  conexión INDI (TCP 7624). El navegador hace polling de frames individuales via
  `GET /stream/frame` (JPEG por request, sin conexión persistente). También
  existe `/stream/mjpeg` (multipart) como endpoint alternativo.
- El **control de la cámara** (exposición, gain, offset, binning, frame, tipo de
  frame, temperatura, streaming, instantánea FITS) son propiedades INDI estándar.
- El **control del telescopio** (movimiento, velocidad de slew, goto RA/Dec,
  tracking, abortar) usa las propiedades estándar de montura INDI.
- La **grabación** empaqueta los JPEG ya comprimidos por el driver en un AVI/MJPEG
  (RIFF) con código propio, sin ffmpeg.

## Requisitos

- Un servidor INDI: paquete `indi-bin` (indiserver + drivers) en la misma máquina
  o en un contenedor.
- Python 3.9+, `flask` (`python3-flask` en Debian), `waitress` (WSGI de
  producción, cae al servidor de desarrollo Flask si no está instalado).
- Opcional: `xplanet` para que el simulador de cámara dibuje los planetas.

## Instalación y arranque (Docker, recomendado)

```bash
docker compose up --build
# abrir http://localhost:8080
```

Crea dos servicios:
- `indiserver`: `indiserver -p 7624 indi_simulator_ccd indi_simulator_telescope`
  (la app lo usa por la red interna del compose).
- `app`: la interfaz web (puerto 8080), con los volúmenes `./recordings` y `./logs`.

## Instalación y arranque (nativo)

```bash
sudo apt install -y indi-bin python3-flask
# opcional, para una imagen de prueba nítida en el simulador:
# sudo apt install -y xplanet
python3 app.py
```

En ejecución nativa la app **lanza su propio `indiserver`** con `INDI_DRIVERS`
(config por defecto: los dos simuladores) si no hay ninguno escuchando en
`INDI_HOST:INDI_PORT` (127.0.0.1:7624). El log del indiserver queda en
`logs/indiserver.log`.

### Producción (Raspberry Pi)

La app usa **waitress** automáticamente si está instalado. Si no, cae al
servidor de desarrollo de Flask (funcional pero no recomendado para producción).

```bash
# Instalar waitress (si no hay internet, copiar el .whl y:
python3 -m pip install --break-system-packages --no-deps waitress-*.whl

# Si la cámara USB usa indi_v4l2_ccd, mediamtx NO puede estar activo
# (ambos pelean por /dev/video0).
sudo systemctl stop mediamtx.service
sudo systemctl disable mediamtx.service

# Arrancar en background
cd /opt/pi-server
nohup python3 app.py > /dev/null 2>&1 &

# Verificar
pgrep -fa "python3 app.py"
curl -s http://localhost:8080/api/status | python3 -m json.tool
```

En la consola se ve `Arrancando waitress en 0.0.0.0:8080` cuando usa waitress,
o `usando servidor de desarrollo Flask` cuando cae al fallback.

La app detecta automáticamente la cámara (`V4L2 CCD`) y el telescopio
(`Celestron GPS`) por sus propiedades INDI. Al conectar la cámara se inicia
el stream automáticamente.

Abrir en la tablet/navegador: `http://<ip>:8080`

## Configuración (`config.py` y variables de entorno)

Todas se sobrescriben por entorno con prefijo `PISERVER_`; el host/puerto INDI
también aceptan `INDI_HOST` / `INDI_PORT` (usados en Docker).

| Variable | Por defecto | Notas |
|---|---|---|
| `HOST` / `PORT` | `0.0.0.0` / `8080` | servidor web |
| `INDI_HOST` / `INDI_PORT` | `127.0.0.1` / `7624` | servidor INDI |
| `PISERVER_INDI_DRIVERS` | `indi_simulator_ccd,indi_simulator_telescope` | drivers separados por comas si la app lanza indiserver (p. ej. añadir `indi_simulator_dome`) |
| `PISERVER_AUTO_START_INDISERVER` | automático | `1` si `INDI_HOST` es local; forzar `0`/`1` |
| `PISERVER_CAMERA_DEVICE` | `CCD Simulator` | nombre del dispositivo de cámara |
| `PISERVER_TELESCOPE_DEVICE` | `Telescope Simulator` | nombre del dispositivo de montura |
| `PISERVER_STREAM_EXPOSURE` | `0.1` | exposición por frame del streaming (s) |
| `PISERVER_STREAM_FPS_LIMIT` | `30` | límite de fps del preview (`LIMITS_PREVIEW_FPS`) |
| `PISERVER_SNAPSHOT_EXPOSURE` | `1.0` | exposición de la instantánea (s) |
| `PISERVER_RECORDINGS_DIR` | `recordings` | carpeta de grabaciones e instantáneas |
| `PISERVER_TELESCOPE_RATE` | `FIND` | tasa de slew por defecto |

## Uso

### Cámara
- **Conectar** (▶): envía `CONNECTION → CONNECT` y auto-inicia el streaming.
  El botón cambia a ⏹ al desconectar.
- **Vista previa** (📷): activa/desactiva el stream. Se ilumina en verde
  cuando está activo. Al iniciar se fuerza el encoder **MJPEG**
  (`CCD_STREAM_ENCODER`), se ajusta `STREAMING_EXPOSURE` y el límite de fps,
  y se arranca `CCD_VIDEO_STREAM → STREAM_ON`. Los frames llegan como BLOB
  `CCD1` (`.stream_jpg`).
- **Ajustes**: exposición (stream y captura), brillo → `CCD_GAIN`, contraste →
  `CCD_OFFSET`, binning → `CCD_BINNING`, tipo de frame → `CCD_FRAME_TYPE`,
  resolución → `CCD_FRAME`, temperatura → `CCD_TEMPERATURE`. Cualquier otra
  propiedad del driver se puede manejar desde el panel "Propiedades INDI".
- **Instantánea**: detiene el stream, expone (`CCD_EXPOSURE`) y guarda el FITS
  recibido en `recordings/`.
- **Ajustes de vista** (brillo/contraste/gamma/saturación) son solo del navegador
  (canvas + filtros) y no afectan a la imagen grabada.

### Telescopio
- Cruceta táctil (mantener pulsado): `TELESCOPE_MOTION_NS` / `TELESCOPE_MOTION_WE`.
- Velocidad: `TELESCOPE_SLEW_RATE` (GUIDE/CENTERING/FIND/MAX).
- **Goto**: `EQUATORIAL_EOD_COORD` (RA en horas, DEC en grados).
- **Tracking**: `TELESCOPE_TRACK_STATE`. **Abortar**: `TELESCOPE_ABORT_MOTION`.
- La posición RA/Dec se consulta y se muestra formateada (HH:MM:SS / ±DD:MM:SS).

### Grabación
- Botón **Iniciar** (requiere imagen de cámara) graba los frames MJPEG a un
  AVI/MJPEG (reproducible en VLC). **Detener** cierra el contenedor y rellena el
  índice `idx1`. La lista permite descargar o borrar los archivos.

## API (resumen)

| Método y ruta | Descripción |
|---|---|
| `GET /` | Interfaz web |
| `GET /api/status` | Estado global (INDI, cámara, telescopio, grabación) |
| `GET /api/devices` | Dispositivos y propiedades INDI |
| `GET/POST /api/device/<dev>/<prop>` | Leer / enviar una propiedad `{values:{...}}` |
| `GET /api/camera/status` | Estado y ajustes de la cámara |
| `POST /api/camera/connect` / `disconnect` | Conectar / desconectar la cámara |
| `POST /api/camera/stream/start` / `stop` | Arrancar / parar el streaming |
| `POST /api/camera/settings` | Cambiar ajustes `{gain, offset, exposure, ...}` |
| `POST /api/camera/property` | Ajuste genérico `{name, value}` (rutea al setter INDI correcto) |
| `POST /api/camera/snapshot` | Captura FITS `{exposure}` |
| `GET /stream/mjpeg` | Stream MJPEG multipart (alternativo) |
| `GET /stream/frame` | Último frame como JPEG individual (usado por el navegador) |
| `GET /api/telescope/status` | Estado del telescopio |
| `GET /api/telescope/position` | RA/Dec y estado |
| `POST /api/telescope/move` | `{dir: north\|south\|east\|west}` |
| `POST /api/telescope/stop` / `abort` | Parar movimiento / abortar slew |
| `POST /api/telescope/rate` | `{rate: GUIDE\|CENTERING\|FIND\|MAX}` |
| `POST /api/telescope/goto` | `{ra: horas, dec: grados}` |
| `POST /api/telescope/tracking` | `{on: true/false}` |
| `POST /api/record/start` / `stop` | Iniciar / detener grabación |
| `GET /api/recordings` | Lista de grabaciones |
| `DELETE /api/recordings/<name>` | Borrar grabación |
| `GET /recordings/<name>` | Descargar grabación |
| `GET /api/logs` | Últimas 500 líneas del log (`?level=ERROR`) |

## Registro de errores

Todo se escribe en `logs/pi-telescope.log` (rotación 2 MB, 3 históricos) y en
consola. La app también registra el log del `indiserver` en
`logs/indiserver.log` cuando lo lanza ella. Consultable por la web (panel Log) o
`GET /api/logs`.

## Estructura

```
app.py            API REST + /stream/mjpeg
config.py         configuración (INDI, cámara, montura, grabación)
servers.py        lanzador de indiserver (solo si hace falta)
indi.py           cliente INDI en Python puro (TCP + XML expat)
camera.py         control de la cámara CCD por INDI (stream por BLOB)
telescope.py      control de la montura por INDI
recording.py      grabación AVI/MJPEG sin dependencias
static/index.html interfaz web (español, sin build)
tests/            pruebas unitarias e integración
```
