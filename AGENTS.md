# AGENTS.md — Contexto para IA que trabaja en Pi-Telescope

## Qué es

Servidor web Flask que controla una cámara CCD y un telescopio **exclusivamente**
a través de un servidor INDI (TCP 7624, protocolo XML v1.7). No hay conexiones
directas al hardware. El video en vivo llega como BLOB MJPEG de la propiedad
`CCD1` por la misma conexión INDI.

## Arquitectura

```
Navegador ──► Flask (src/app.py) ──► INDIClient (src/indi.py) ──► indiserver:7624
                  │                      │                      ├─ indi_simulator_ccd
                  │                      │                      └─ indi_simulator_telescope
                  ▼
          camera.py / telescope.py / recording.py
```

- **indiserver es externo**: la app se conecta a él, nunca lo lanza.
- En Docker (`docker-compose.yml`): dos contenedores separados (`indiserver` y `app`).
- En nativo: indiserver se arranca aparte (`indi-bin` de Debian).

## Archivos clave

El código está en `src/` (se ejecuta con `python3 src/app.py` desde la raíz);
`data/`, `recordings/` y `logs/` van en la raíz del proyecto aunque se lance
desde otro directorio (`config.PROJECT_DIR`). Los tests añaden `src/` al path.

| Archivo | Responsabilidad |
|---|---|
| `src/app.py` | Flask app: API REST, canal SSE `/api/events`, video, token opcional. Punto de entrada (`python3 src/app.py`). |
| `src/indi.py` | Cliente INDI puro Python: TCP + parser XML expat incremental. Almacén de dispositivos/propiedades. Reconexión automática. |
| `src/config.py` | Configuración vía variables de entorno (prefijo `PISERVER_`). |
| `src/persist.py` | Ajustes del usuario en `DATA_DIR/settings.json` (escritura atómica). |
| `src/camera.py` | `CameraController`: conexión, streaming (BLOB CCD1), ajustes, snapshot FITS, watchdog de stream. |
| `src/telescope.py` | `TelescopeController`: conexión, movimiento, slew rate, goto RA/DEC, tracking. |
| `src/sky.py` | Sin conexión: búsqueda en el catálogo y posiciones de Sol/Luna/planetas (efeméride JPL tabulada e interpolada), precesión J2000→fecha, paralaje lunar, alt/az. |
| `src/skydata/` | Datos incluidos (`catalog.json`, `ephemeris.json.gz`), generados por `tools/build_sky_data.py`. No editar a mano. |
| `src/recording.py` | `AVIRecorder` (RIFF puro, sin dependencias) + `RecordingManager`. |
| `src/log.py` | Logging: consola + archivo rotatorio + buffer en memoria (para panel web). |
| `docker/entrypoint.py` | PID 1 wrapper para servicios Docker (reenvía SIGTERM/SIGINT). |
| `docker/gsc` | Script shell/awk: shim sintético del catálogo de estrellas `gsc` para simuladores INDI. |
| `src/static/index.html` | Interfaz web (español, sin build): solo marcado. Pestañas Cámara / Telescopio / INDI con grupos `<details>`. |
| `src/static/css/app.css` | Estilos (tokens de color en `:root`, modo nocturno con filtro CSS). |
| `src/static/js/*.js` | Módulos ES nativos. `main.js`: pestañas, grupos, SSE (`/api/events`) y reparto del estado; `frames.js`: long-polling de frames (operador y espectadores); `pinned.js`: «Controles del driver» de la pestaña Cámara (propiedades fijadas con 📌, construidas con `propBox()`/`updatePropBox()` de `indi.js`); `camera.js`, `telescope.js`, `indi.js`: cada pestaña, con un `update(status)`; `video.js`: `<img>` + long-polling de `/stream/frame?next=1`, zoom, auto-estirado, histograma; `stack.js`: apilado en vivo (media móvil exponencial, solo en pantalla); `focus.js`: ayuda de enfoque (lupa a resolución real, nitidez en el punto elegido, gráfica); `exposure.js`: grupo «Imagen»: exposímetro (solo indica el nivel) y deslizador de exposición manual (control en vivo ☀ mientras se mueve; `STREAMING_EXPOSURE` al soltar, nunca grabando); `log.js`; `util.js` (`api`, `act`, `store`). |
| `src/static/viewer.html` | Página de espectadores (`/ver`): vídeo y ficha del objeto, sin controles (`js/viewer.js`, `css/viewer.css`). |
| `static/docs.html` | Swagger UI para documentación de la API. |
| `docs/` | `drivers.md` (fallos de drivers concretos y perfiles que los sortean) y capturas del README (`img/`). |

## Cómo ejecutar

```bash
# Docker (recomendado para desarrollo)
docker compose up --build
# Abrir http://localhost:8080

# Nativo
sudo apt install -y indi-bin python3-flask
python3 src/app.py
```

## Cómo testear

```bash
# Se ejecutan dentro del contenedor de la app:
#   podman-compose down && podman-compose up --build -d
#   podman exec pindi-server_app_1 python3 tests/<test>.py

# Tests unitarios (no necesitan indiserver)
python3 tests/test_indi_parser.py
python3 tests/test_camera.py
python3 tests/test_telescope.py
python3 tests/test_avi_writer.py
python3 tests/test_smoke_app.py
python3 tests/test_sky.py

# Test de integración (necesita indiserver corriendo)
python3 tests/test_integration.py
python3 tests/test_camera_sim.py
```

No hay framework de tests (pytest/unittest). Tests escritos como scripts
ejecutables con asserts. Cada test imprime `OK: ...` al pasar.

## Convenciones de código

- **Python puro**: sin dependencias externas más allá de Flask. Todo el control
  hardware es INDI puro (TCP + XML).
- **Comentarios**: explican el *porqué* en los puntos no obvios (optimizaciones,
  fallos de drivers que se sortean, decisiones de hilos). Mantenerlos al día al
  cambiar ese código; no añadir comentarios que solo repitan lo que hace la línea.
- **Logging** con `log.get_logger(name)` (basado en `logging` estándar).
- **Config** siempre se lee de `config.py` (nunca hardcodear valores en otros módulos).
- **Hilos**: `INDIClient` corre en un daemon thread con reconexión automática.
  `CameraController` y `TelescopeController` registran listeners en el cliente INDI.
- **Eventos INDI**: el flujo es `def*Vector` → `_handle_vector()` → actualiza
  almacén `self.devices` → notifica listeners. Los BLOBs (video) llegan como
  base64 decodificado a `bytes`.

## Patrones importantes

### INDIClient (indi.py)
- Cliente propio, no `pyindi-client` (estudiado en la incidencia #16): la librería
  oficial funciona y rinde igual, pero no está en Debian (pip + 7 MB de librerías
  nativas), no hay wheels para ARM de 32 bits y obliga a adaptar toda la app a su
  API SWIG. Replantearlo solo si hace falta algo del protocolo que aquí no exista.
- `self.devices`: `dict[device_name, dict[prop_name, Property]]`
- `Property.elements`: `dict[elem_name, Element]`
- `Element.value`: `float` (number), `str` "On"/"Off" (switch), `str` (text), `bytes` (blob)
- Listeners: `add_property_listener(cb(device, prop))` y `add_message_listener(cb(device, text))`
- Envío: `set_switch()`, `set_number()`, `set_text()`, `enable_blob()`
- BLOBs: llamar `enable_blob(device, name, "Also")` después de conectar para recibir video.
  El cliente recuerda los registros y los re-envía tras reconectar con indiserver.
- `properties(device)`: copia segura de las propiedades; no iterar `devices[...]` desde otros hilos.
- `wait_property(..., state=, check=)`: espera con condición (ej: `check=lambda p: p.switch("CONNECT")`).
- `wait_devices()`: espera a que indiserver anuncie los dispositivos y llegue su `DRIVER_INFO`
  (al arrancar, `app._select_devices` elige cámara y montura con el resultado).
- No hay reconexión por inactividad: un indiserver sin actividad puede estar callado mucho tiempo.
- El parser escanea con `find("<")` y se reanuda entre `feed()`: los BLOB de varios MB se procesan en ms.

### CameraController (camera.py)
- Al conectar (también si el driver ya estaba conectado): registra BLOBs, auto-inicia
  streaming, fuerza encoder MJPEG, aplica `stream_exposure` (último valor elegido).
- `CCD_EXPOSURE` inicia una exposición en INDI: `set_exposure()` solo guarda
  `snapshot_exposure`; se envía al driver en `snapshot()`.
- `CCD1` transporta frames (`.stream_jpg`) y capturas (`.fits`): se separan por `format`.
  Solo los frames van a `latest_frame` y a los `frame_listeners`.
- Operaciones (`connect`, `disconnect`, `start/stop/restart_stream`, `snapshot`,
  `set_device`) llevan `@_exclusive`: un `RLock` con timeout ("Cámara ocupada").
  El watchdog solo actúa si el lock está libre.
- Capturas: `start_snapshot()` lanza un hilo; `capture_status()` da la cuenta
  atrás; `abort_snapshot()` cancela. `snapshot()` es la versión síncrona.
- Ajustes guardados por dispositivo (`persist`, clave `camera:<device>`):
  exposiciones, gain, offset, binning; se re-aplican al conectar.
- `STREAMING_EXPOSURE` solo la leen los drivers al arrancar el vídeo: `set_stream_exposure()`
  reinicia el stream (pausa de 0,5 s, como Ekos). Exposición sin cortes: el usuario marca con ☀
  en la pestaña INDI un control numérico del driver (`live_exposure`, persistido por dispositivo;
  `PUT /api/camera/live-exposure`); el deslizador de exposición lo usa en su lugar y
  `start_stream()` lo re-aplica al arrancar. Nada ajusta la exposición solo: un bucle
  automático sobre `STREAMING_EXPOSURE` reiniciaba el vídeo una y otra vez en la Pi.
- Propiedades fijadas (`pinned()`, `PUT /api/camera/pinned`): accesos directos en la pestaña
  Cámara a propiedades del driver que el usuario marca con 📌 (p. ej. el modo de exposición).
- Recorte del stream: `set_stream_roi(fx, fy, fw, fh)` en fracciones del frame visible →
  `CCD_STREAM_FRAME` en píxeles del sensor (`stream_frame()` en el estado).
- Watchdog: si el stream no entrega frames en 5s (5s + exposición para el primero
  tras arrancar), lo reinicia automáticamente (máx 5 veces).
- `_enable_blobs()`: registra BLOBs por el par exacto (device, name), no con comodines.
  Solo envía (no bloquea): se llama también desde el listener al pasar a conectado.
- Los listeners corren en el hilo de red INDI: nunca bloquear ni esperar propiedades en ellos.
- Reconexión automática: si `CONNECTION` pasa a Off sin que se llamara a `disconnect()`
  (driver caído y relanzado por indiserver), el watchdog reconecta cada 10 s.

### Agnóstico al driver
- La app solo usa propiedades INDI estándar: **nunca** condicionar el código al
  nombre de un driver, de un dispositivo o de una propiedad propia de un driver.
- Detección de cámara/montura: `DRIVER_INFO.DRIVER_INTERFACE` (bits `CCD_INTERFACE`
  / `TELESCOPE_INTERFACE`, llega antes de conectar); si falta, propiedades estándar.
- Perfiles (`CameraController.presets()`, `PUT /api/camera/presets`): el usuario
  guarda por dispositivo `{"stream"|"snapshot": {prop: {elem: valor}}}` desde el
  pestaña INDI. `apply_preset()` los aplica en orden, espera el eco y hace una segunda
  pasada si el driver deshace algo como efecto de otra propiedad.
- `snapshot()` apunta las propiedades `rw` antes de exponer (`_writable_state`) y
  restaura las que el driver cambió (`_restore_changed`), excepto `_RESTORE_SKIP`.
- Los fallos de drivers concretos se documentan en `docs/drivers.md` (con el perfil que
  los sortea), no se parchean en el código.

### TelescopeController (telescope.py)
- Paro de seguridad: `move()` hay que repetirlo (<`TELESCOPE_MOTION_TIMEOUT`); un hilo
  para la montura si no llega el latido. Repetir la misma dirección no reenvía a INDI.
- Alt/Az: `HORIZONTAL_COORD` si existe; si no, calculado con `GEOGRAPHIC_COORD`
  (`site()`; LAT=LONG=0 se trata como "sin ubicación").
- Resolución flexible de nombres de elementos INDI (estándar, sufijos, etiquetas).
- Tasas de slew: normaliza a rango ordinal (GUIDE=1, CENTERING=2, FIND=3, MAX=4).

### Grabación (recording.py)
- `RecordingManager.start(duration=, label=)`: con duración se para sola (Timer);
  `label` (objeto del goto) da nombre al archivo, pasado a ASCII (`_safe_label`).
- `/recordings.zip`: ZIP sin compresión generado por trozos mientras se envía.
- AVI/MJPEG puro (RIFF): cabecera hdrl, lista movi con chunks `00dc`, índice `idx1`.
- `jpeg_size()`: lee dimensiones del marcador SOF del JPEG.
- Frames llegan como JPEG ya comprimidos por el driver INDI.

## Configuración (config.py)

Todas las variables se sobrescriben por entorno con prefijo `PISERVER_`:

| Variable | Default | Descripción |
|---|---|---|
| `INDI_HOST` / `INDI_PORT` | `127.0.0.1` / `7624` | Servidor INDI |
| `PISERVER_CAMERA_DEVICE` | `CCD Simulator` | Dispositivo cámara |
| `PISERVER_TELESCOPE_DEVICE` | `Telescope Simulator` | Dispositivo telescopio |
| `PISERVER_STREAM_EXPOSURE` | `0.1` | Exposición por frame streaming (s) |
| `PISERVER_STREAM_FPS_LIMIT` | `30` | Límite FPS preview |
| `PISERVER_SNAPSHOT_EXPOSURE` | `1.0` | Exposición instantánea (s) |
| `PISERVER_RECORDINGS_DIR` | `recordings` | Carpeta de grabaciones |
| `PISERVER_TELESCOPE_RATE` | `FIND` | Tasa slew por defecto |
| `PISERVER_PORT` | `8080` | Puerto del servidor web |
| `PISERVER_WEB_THREADS` | `12` | Hilos de waitress (cada navegador ocupa 2) |
| `PISERVER_API_TOKEN` | vacío | Token de acceso (vacío = API abierta) |
| `PISERVER_PUBLIC_VIEW` | `0` | Con token: `/api/viewer` y `/stream/frame` abiertos sin él (página `/ver`) |
| `PISERVER_DATA_DIR` | `data` | Ajustes persistentes |
| `PISERVER_TELESCOPE_MOTION_TIMEOUT` | `1.0` | Paro de seguridad del movimiento manual (s) |

## Docker

- `Dockerfile`: Debian 13-slim + indi-bin + python3-flask + xplanet + gsc shim.
- `docker-compose.yml`:
  - `indiserver`: indiserver + simuladores, expone 7624.
  - `app`: Flask, se conecta a `indiserver:7624` por red interna.
- `docker/entrypoint.py`: wrapper PID 1 que reenvía SIGTERM al grupo de procesos hijos.

## Cuidados

- **No crear subprocessos desde la app**: indiserver es un servicio externo.
- **BLOBs**: siempre llamar `enable_blob()` después de conectar un dispositivo
  CCD; sin esto el driver no envía frames de video.
- **Threading**: `INDIClient` usa `threading.RLock` + `Condition` para
  sincronizar acceso al almacén de propiedades.
- **RECORDINGS_DIR** y **LOG_DIR**: se crean automáticamente si no existen.
- **waitress**: se usa automáticamente si está instalado; si no, Flask dev server.
  En producción (Raspberry Pi) se recomienda instalar waitress.
