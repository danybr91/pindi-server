# AGENTS.md — Contexto para IA que trabaja en Pi-Telescope

## Qué es

Servidor web Flask que controla una cámara CCD y un telescopio **exclusivamente**
a través de un servidor INDI (TCP 7624, protocolo XML v1.7). No hay conexiones
directas al hardware (sin serial, V4L2, ffmpeg ni MediaMTX). El video en vivo
llega como BLOB MJPEG de la propiedad `CCD1` por la misma conexión INDI.

## Arquitectura

```
Navegador ──► Flask (app.py) ──► INDIClient (indi.py) ──► indiserver:7624
                  │                      │                      ├─ indi_simulator_ccd
                  │                      │                      └─ indi_simulator_telescope
                  ▼
          camera.py / telescope.py / recording.py
```

- **indiserver es externo**: la app se conecta a él, nunca lo lanza.
- En Docker (`docker-compose.yml`): dos contenedores separados (`indiserver` y `app`).
- En nativo: indiserver se arranca aparte (`indi-bin` de Debian).

## Archivos clave

| Archivo | Responsabilidad |
|---|---|
| `app.py` | Flask app: API REST + streaming MJPEG. Punto de entrada (`python3 app.py`). |
| `indi.py` | Cliente INDI puro Python: TCP + parser XML expat incremental. Almacén de dispositivos/propiedades. Reconexión automática. |
| `config.py` | Configuración vía variables de entorno (prefijo `PISERVER_`). |
| `camera.py` | `CameraController`: conexión, streaming (BLOB CCD1), ajustes, snapshot FITS, watchdog de stream. |
| `telescope.py` | `TelescopeController`: conexión, movimiento, slew rate, goto RA/DEC, tracking. |
| `recording.py` | `AVIRecorder` (RIFF puro, sin ffmpeg) + `RecordingManager`. |
| `log.py` | Logging: consola + archivo rotatorio + buffer en memoria (para panel web). |
| `entrypoint.py` | PID 1 wrapper para servicios Docker (reenvía SIGTERM/SIGINT). |
| `gsc` | Script shell/awk: shim sintético del catálogo de estrellas `gsc` para simuladores INDI. |
| `static/index.html` | Interfaz web (español, vanilla JS, sin build). ~720 líneas. |
| `static/docs.html` | Swagger UI para documentación de la API. |

## Cómo ejecutar

```bash
# Docker (recomendado para desarrollo)
docker compose up --build
# Abrir http://localhost:8080

# Nativo
sudo apt install -y indi-bin python3-flask
python3 app.py
```

## Cómo testear

```bash
# Tests unitarios (no necesitan indiserver)
python3 tests/test_indi_parser.py
python3 tests/test_telescope.py
python3 tests/test_avi_writer.py
python3 tests/test_smoke_app.py

# Test de integración (necesita indiserver corriendo)
python3 tests/test_integration.py
```

No hay framework de tests (pytest/unittest). Tests escritos como scripts
ejecutables con asserts. Cada test imprime `OK: ...` al pasar.

## Convenciones de código

- **Python puro**: sin dependencias externas más allá de Flask. Todo el control
  hardware es INDI puro (TCP + XML).
- **Sin comentarios** en el código a menos que el usuario los pida.
- **Logging** con `log.get_logger(name)` (basado en `logging` estándar).
- **Config** siempre se lee de `config.py` (nunca hardcodear valores en otros módulos).
- **Hilos**: `INDIClient` corre en un daemon thread con reconexión automática.
  `CameraController` y `TelescopeController` registran listeners en el cliente INDI.
- **Eventos INDI**: el flujo es `def*Vector` → `_handle_vector()` → actualiza
  almacén `self.devices` → notifica listeners. Los BLOBs (video) llegan como
  base64 decodificado a `bytes`.

## Patrones importantes

### INDIClient (indi.py)
- `self.devices`: `dict[device_name, dict[prop_name, Property]]`
- `Property.elements`: `dict[elem_name, Element]`
- `Element.value`: `float` (number), `str` "On"/"Off" (switch), `str` (text), `bytes` (blob)
- Listeners: `add_property_listener(cb(device, prop))` y `add_message_listener(cb(device, text))`
- Envío: `set_switch()`, `set_number()`, `set_text()`, `enable_blob()`
- BLOBs: llamar `enable_blob(device, name, "Also")` después de conectar para recibir video.

### CameraController (camera.py)
- Al conectar: auto-inicia streaming, fuerza encoder MJPEG, ajusta exposición.
- Watchdog: si el stream no entrega frames en 5s, lo reinicia automáticamente (máx 5 veces).
- `_re_enable_blobs()`: registra BLOBs por el par exacto (device, name), no con comodines.

### TelescopeController (telescope.py)
- Resolución flexible de nombres de elementos INDI (estándar, sufijos, etiquetas).
- Tasas de slew: normaliza a rango ordinal (GUIDE=1, CENTERING=2, FIND=3, MAX=4).

### Grabación (recording.py)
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

## Docker

- `Dockerfile`: Debian 13-slim + indi-bin + python3-flask + xplanet + gsc shim.
- `docker-compose.yml`:
  - `indiserver`: indiserver + simuladores, expone 7624.
  - `app`: Flask, se conecta a `indiserver:7624` por red interna.
- `entrypoint.py`: wrapper PID 1 que reenvía SIGTERM al grupo de procesos hijos.

## Cuidados

- **No crear subprocessos desde la app**: indiserver es un servicio externo.
- **BLOBs**: siempre llamar `enable_blob()` después de conectar un dispositivo
  CCD; sin esto el driver no envía frames de video.
- **Threading**: `INDIClient` usa `threading.RLock` + `Condition` para
  sincronizar acceso al almacén de propiedades.
- **RECORDINGS_DIR** y **LOG_DIR**: se crean automáticamente si no existen.
- **waitress**: se usa automáticamente si está instalado; si no, Flask dev server.
  En producción (Raspberry Pi) se recomienda instalar waitress.
