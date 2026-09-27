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
  conexión INDI (TCP 7624). El navegador pide frames uno tras otro con
  `GET /stream/frame?next=1` (el servidor responde en cuanto llega un frame
  nuevo, sin duplicados). También existe `/stream/mjpeg` (multipart) para
  clientes externos como VLC.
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
- `app`: la interfaz web (puerto 8080, servida con waitress), con los volúmenes
  `./recordings`, `./logs` y `./data` (ajustes guardados).

Con podman: `podman-compose down && podman-compose up --build -d`.

## Instalación y arranque (nativo)

```bash
sudo apt install -y indi-bin python3-flask python3-waitress
# opcional, para una imagen de prueba nítida en el simulador:
# sudo apt install -y xplanet
indiserver -p 7624 indi_simulator_ccd indi_simulator_telescope &
python3 src/app.py
```

La app **no lanza** `indiserver`: se conecta a uno que ya esté escuchando en
`INDI_HOST:INDI_PORT` (127.0.0.1:7624) y reconecta sola si se reinicia.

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
nohup python3 src/app.py > /dev/null 2>&1 &

# Verificar
pgrep -fa "python3 src/app.py"
curl -s http://localhost:8080/api/status | python3 -m json.tool
```

En la consola se ve `Arrancando waitress en 0.0.0.0:8080` cuando usa waitress,
o `usando servidor de desarrollo Flask` cuando cae al fallback.

La app detecta automáticamente la cámara (`V4L2 CCD`) y el telescopio
(`Celestron GPS`) por la interfaz que anuncia cada driver (`DRIVER_INFO`), sin
depender de su nombre. Al conectar la cámara se inicia
el stream automáticamente.

Abrir en la tablet/navegador: `http://<ip>:8080`

## Configuración (`src/config.py` y variables de entorno)

Todas se sobrescriben por entorno con prefijo `PISERVER_`; el host/puerto INDI
también aceptan `INDI_HOST` / `INDI_PORT` (usados en Docker).

| Variable | Por defecto | Notas |
|---|---|---|
| `HOST` / `PORT` | `0.0.0.0` / `8080` | servidor web |
| `INDI_HOST` / `INDI_PORT` | `127.0.0.1` / `7624` | servidor INDI |
| `PISERVER_WEB_THREADS` | `12` | hilos de waitress (cada navegador ocupa 2) |
| `PISERVER_API_TOKEN` | vacío | si se define, la API/video/descargas piden este token |
| `PISERVER_DATA_DIR` | `data` | ajustes guardados (`settings.json`) |
| `PISERVER_TELESCOPE_MOTION_TIMEOUT` | `1.0` | s sin latido tras los que se para un movimiento manual |
| `PISERVER_CAMERA_DEVICE` | `CCD Simulator` | cámara por defecto (la elegida en la web se recuerda) |
| `PISERVER_TELESCOPE_DEVICE` | `Telescope Simulator` | montura por defecto (la elegida en la web se recuerda) |
| `PISERVER_STREAM_EXPOSURE` | `0.1` | exposición por frame del streaming (s) |
| `PISERVER_STREAM_FPS_LIMIT` | `30` | límite de fps del preview (`LIMITS_PREVIEW_FPS`) |
| `PISERVER_SNAPSHOT_EXPOSURE` | `1.0` | exposición de la instantánea por defecto (s) |
| `PISERVER_RECORDINGS_DIR` | `recordings` | carpeta de grabaciones e instantáneas |
| `PISERVER_TELESCOPE_RATE` | `FIND` | tasa de slew por defecto |

## Uso

El panel lateral tiene tres pestañas (**Cámara**, **Telescopio** e **INDI**), cada
una con sus grupos desplegables; la pestaña y los grupos abiertos se recuerdan
en el navegador. Un punto en la pestaña indica el estado de la cámara y del
telescopio (verde conectado, amarillo grabando/exponiendo o moviéndose).

La web recibe el estado por un único canal de eventos (`/api/events`, SSE): no
hace sondeos periódicos. Los ajustes elegidos (dispositivos, exposiciones, gain,
offset, binning, velocidad del telescopio) se guardan en `data/settings.json` y
se re-aplican al conectar.

### Cámara
- **Conectar**: envía `CONNECTION → CONNECT`, registra los BLOBs y
  auto-inicia el streaming (también si el driver ya estaba conectado).
- **Vista previa** (📷): activa/desactiva el stream. Al iniciar se fuerza el
  encoder **MJPEG** (`CCD_STREAM_ENCODER`), se ajusta `STREAMING_EXPOSURE` y el
  límite de fps, y se arranca `CCD_VIDEO_STREAM → STREAM_ON`. Los frames llegan
  como BLOB `CCD1` (`.stream_jpg`).
- **Ajustes**: exposición de captura y de stream (campo numérico con valores
  rápidos de 1 ms a 300 s), gain, offset, binning, tipo de frame, temperatura.
- **Exposición de captura**: en INDI escribir `CCD_EXPOSURE` *inicia* una
  exposición, así que el ajuste se guarda en la app y solo se envía al capturar.

### Perfiles de vídeo y captura
La app solo usa propiedades INDI estándar. Si un driver necesita las suyas
propias para el vídeo o para las instantáneas, en la pestaña **INDI**
de la cámara cada propiedad tiene los botones «vídeo» y «captura»: guardan sus
valores actuales en el perfil de ese modo (por dispositivo, en `data/`) y se
aplican al arrancar el vídeo o antes de cada instantánea.

Además, tras una instantánea se restaura cualquier propiedad que el driver haya
cambiado al exponer, y si el driver se cae la cámara se reconecta sola.

Ejemplo: `indi_v4l2_ccd` 1.9.9 no da frames en YUYV y se cuelga al exponer en
Motion-JPEG, resetea la resolución al cambiar de formato y no informa del modo
de exposición automática. Perfil que funciona con una webcam UVC a 1280x720:

| Propiedad | vídeo | captura |
|---|---|---|
| `V4L2_FORMAT` (Capture Format) | Motion-JPEG | YUYV 4:2:2 |
| `V4L2_SIZE_DISCRETE` | 1280x720 | 1280x720 |
| `MENU002` (Auto Exposure) | Aperture Priority Mode | — |

Con ese driver, además: cualquier cliente INDI nuevo que se conecte mientras
emite vídeo lo tira (la app lo reconecta), y el primer arranque del vídeo tras
una exposición no da frames (el watchdog lo reinicia a los pocos segundos).

### Vídeo
- Superpuesto: fps reales, resolución, antigüedad del frame, temperatura del
  sensor y último mensaje del driver.
- **Histograma** (luminancia, escala log) con las marcas de negro/blanco y el
  **porcentaje de píxeles saturados** (en rojo si hay alguno: se pierde detalle).
- **Enfoque** (◎): nitidez del centro de la imagen y el mejor valor visto;
  la barra se pone verde cerca del máximo. Se enfoca buscando el máximo.
- **Recorte** (⬚): arrastrar un rectángulo sobre la imagen recorta el stream
  (`CCD_STREAM_FRAME`); ✕⬚ vuelve al sensor completo. Solo si el driver lo
  respeta: `indi_v4l2_ccd` en Motion-JPEG lo ignora (envía el JPEG de la
  cámara tal cual); ahí se gana fps eligiendo una resolución menor en
  `V4L2_SIZE_DISCRETE` (pestaña INDI o perfil de vídeo).
- **Niveles** negro/blanco + gamma, brillo, contraste y saturación. **Auto-estirar**
  ajusta negro/blanco al histograma (una vez o en continuo). Todo es solo del
  navegador: no afecta a lo grabado.
- **Zoom** (rueda o botones, arrastrar para desplazar), **retícula** y
  **pantalla completa**.
- **Modo nocturno** (☾): toda la interfaz en rojo para no perder la adaptación
  a la oscuridad.

### Grabación y capturas
- **Grabar**: AVI/MJPEG (reproducible en VLC) con los FPS reales medidos.
  Duración opcional (30 s-5 min): se para sola. **Objeto**: da nombre al
  archivo (`Jupiter_20260927_213000.avi`); lo rellena el goto al elegir un objeto.
- **Instantánea**: se ejecuta en segundo plano con cuenta atrás (la que da el
  driver en `CCD_EXPOSURE`) y se puede **cancelar** (`CCD_ABORT_EXPOSURE`). Pausa
  el stream, guarda el FITS en `recordings/` y lo reanuda.
- La lista permite seleccionar archivos (o todos) y descargarlos en un ZIP o
  borrarlos.

### Guía rápida: grabar planetas y la Luna
1. **Apuntar**: pestaña Telescopio → botón del planeta → Ir. Centra con la
   cruceta en CENTERING o GUIDE y la retícula (⌖). Para la Luna, `TRACK_LUNAR`
   en `TELESCOPE_TRACK_MODE` (pestaña INDI) si la montura lo tiene.
2. **Enfocar**: activa ◎ y mueve el enfoque despacio buscando el máximo;
   cuando lo pases, vuelve atrás hasta que la barra quede verde.
3. **Exposición**: la más corta que deje ver el planeta (congela la
   turbulencia), subiendo el gain si hace falta. El histograma debe indicar
   **sin saturar**: los píxeles quemados no se recuperan al procesar.
4. **Grabar**: duración según el objeto, porque rotan y emborronan los
   detalles si se graba más: Júpiter 60-90 s, Marte y Saturno 2-3 min, la
   Luna lo que se quiera. Mejor varias tandas cortas que una larga.
5. **Procesar** (en el ordenador): descarga los AVI y apila los mejores frames
   con [AutoStakkert!](https://www.autostakkert.com/) (o
   [PIPP](https://sites.google.com/site/astropipp/) para recortar/centrar
   antes); luego wavelets en [RegiStax](https://www.astronomie.be/registax/)
   o similar. Todos aceptan el AVI de la app.

### Telescopio
- Cruceta (mantener pulsado): `TELESCOPE_MOTION_NS` / `TELESCOPE_MOTION_WE`.
  **Paro de seguridad**: mientras está pulsado, la web repite la orden cada
  300 ms; si el servidor deja de recibirla 1 s (red caída, pestaña cerrada,
  dedo que se escapa del botón) para la montura él solo.
- Velocidad: `TELESCOPE_SLEW_RATE` (GUIDE/CENTERING/FIND/MAX), sincronizada
  con la montura.
- **Goto**: `EQUATORIAL_EOD_COORD`. Acepta `05:35:17` / `-05:23:28` o
  decimales, o un objeto elegido con:
  - **Sistema solar**: un botón por cuerpo con su altitud actual (atenuado si
    está bajo el horizonte). El Sol pide confirmación: sin filtro solar
    destruye la cámara.
  - **Buscador**: Messier, NGC/IC, estrellas con nombre y planetas, en español
    o inglés ("Júpiter", "m 42", "orion", "Vega").

  Todo funciona **sin internet** (ver [Datos del cielo](#datos-del-cielo)). Para
  la Luna conviene elegir `TRACK_LUNAR` en `TELESCOPE_TRACK_MODE` (pestaña INDI),
  si la montura lo tiene.
- Posición RA/Dec y Alt/Az (de `HORIZONTAL_COORD` o calculada con
  `GEOGRAPHIC_COORD`); aviso mientras hay un goto en curso.
- **Tracking**: `TELESCOPE_TRACK_STATE`.
- **Parar** (■ rojo, en el centro de la cruceta): para el movimiento manual y
  cualquier goto (`TELESCOPE_ABORT_MOTION`).

### INDI
Pestaña genérica para cualquier driver: propiedades agrupadas como en el driver
(cada grupo es desplegable y su punto muestra el peor estado de sus
propiedades; con un filtro se abren todos), un control por elemento, estado en color (Idle/Ok/Busy/Alert), solo lectura
desactivada y filtro por nombre. En la cámara activa, los botones «vídeo» y
«captura» de cada propiedad la añaden o quitan de los perfiles.

### Datos del cielo
Van incluidos en `src/skydata/` y la app no necesita internet:

- `catalog.json`: OpenNGC (todos los Messier, objetos con nombre común y los de
  magnitud ≤ 11) y estrellas con nombre propio de HYG (magnitud < 5). Ambas
  bases son [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/):
  [OpenNGC](https://github.com/mattiaverga/OpenNGC),
  [HYG](https://github.com/astronexus/HYG-Database).
- `ephemeris.json.gz`: Sol, Luna y planetas de
  [JPL Horizons](https://ssd.jpl.nasa.gov/horizons/), 2025-2050, interpolados
  (< 1" de error). La app precesa a la fecha y corrige la paralaje de la Luna
  (hasta 1°) con la ubicación de la montura (`GEOGRAPHIC_COORD`).

Para regenerarlos (con internet): `python3 tools/build_sky_data.py`.

### Acceso
Por defecto la API es abierta (red local de confianza). Con
`PISERVER_API_TOKEN=...` la web pide el token una vez y lo guarda en una cookie;
los scripts pueden usar la cabecera `X-Api-Token`.

## API (resumen)

| Método y ruta | Descripción |
|---|---|
| `GET /` | Interfaz web |
| `GET /api/status` | Estado global (INDI, cámara, telescopio, grabación, dispositivos) |
| `GET /api/events` | Canal SSE: eventos `status`, `log`, `recordings` |
| `POST /api/login` | `{token}` → cookie de acceso (si hay `PISERVER_API_TOKEN`) |
| `GET /api/devices` | Dispositivos y propiedades INDI |
| `GET/POST /api/device/<dev>/<prop>` | Leer / enviar una propiedad `{values:{...}}` |
| `GET /api/camera/status` | Estado y ajustes de la cámara |
| `POST /api/camera/connect` / `disconnect` | Conectar / desconectar la cámara |
| `POST /api/camera/stream/start` / `stop` | Arrancar / parar el streaming |
| `POST /api/camera/settings` | Cambiar ajustes `{gain, offset, exposure, ...}` |
| `POST /api/camera/property` | Ajuste genérico `{name, value}` (rutea al setter INDI correcto) |
| `POST /api/camera/snapshot` | Lanza una captura FITS en segundo plano `{exposure}` |
| `GET /api/camera/capture` | Estado de la captura (cuenta atrás, fichero, error) |
| `POST /api/camera/snapshot/abort` | Cancela la captura |
| `GET /stream/mjpeg` | Stream MJPEG multipart (alternativo) |
| `GET /stream/frame` | Último frame como JPEG; con `?next=1` espera al siguiente (usado por el navegador) |
| `GET /api/telescope/status` | Estado del telescopio |
| `GET /api/telescope/position` | RA/Dec y estado |
| `POST /api/telescope/move` | `{dir: north\|south\|east\|west}`; repetir cada <1 s o se para |
| `POST /api/telescope/abort` | Parar la montura (movimiento y goto) |
| `POST /api/telescope/stop` | Soltar la cruceta (solo el movimiento manual) |
| `POST /api/telescope/rate` | `{rate: GUIDE\|CENTERING\|FIND\|MAX}` |
| `POST /api/telescope/goto` | `{ra: horas, dec: grados}` |
| `POST /api/telescope/tracking` | `{on: true/false}` |
| `POST /api/record/start` / `stop` | Iniciar / detener grabación |
| `GET /api/recordings` | Lista de grabaciones (AVI) e instantáneas (FITS) |
| `DELETE /api/recordings/<name>` | Borrar grabación |
| `GET /recordings/<name>` | Descargar grabación |
| `GET /api/logs` | Últimas 500 líneas del log (`?level=ERROR`) |

## Registro de errores

Todo se escribe en `logs/pi-telescope.log` (rotación 2 MB, 3 históricos) y en
consola. Consultable por la web (panel Log, incluye errores de JavaScript del
navegador) o `GET /api/logs`.

## Estructura

```
src/                  código de la aplicación
  app.py              API REST, eventos SSE y video (punto de entrada)
  config.py           configuración (INDI, cámara, montura, grabación)
  persist.py          ajustes del usuario guardados en data/settings.json
  indi.py             cliente INDI en Python puro (TCP + XML expat)
  camera.py           control de la cámara CCD por INDI (stream por BLOB)
  telescope.py        control de la montura por INDI
  recording.py        grabación AVI/MJPEG sin dependencias
  sky.py              catálogo y posiciones del sistema solar (sin conexión)
  skydata/            catálogo y efeméride incluidos
  log.py              logging (consola, fichero y buffer para la web)
  static/index.html   interfaz web (español, sin build): marcado de las pestañas
  static/css/         estilos
  static/js/          módulos ES: main (pestañas y eventos), camera, telescope,
                      indi, video (vídeo, zoom, filtros, histograma), log, util
docker/               entrypoint.py (PID 1 del contenedor) y gsc (catálogo sintético)
tests/                pruebas unitarias e integración
tools/                build_sky_data.py: regenera src/skydata (necesita internet)
data/ recordings/ logs/   datos de ejecución (en la raíz, fuera de git)
```
