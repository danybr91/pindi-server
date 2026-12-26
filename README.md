# Pi-Telescope

> [!NOTE]
> **Trabajo en progreso:** esta aplicación aún puede tener funciones que no están probadas o son experimentales.

> [!NOTE]
> **Desarrollo asistido por IA:** en el desarrollo de esta aplicación se han utilizado herramientas de inteligencia artificial como apoyo. Peso estimado de cada autor por área:

| Área | Desarrollador | Claude Opus 5.5 | Big Pickle |
|------|-----:|-----:|-----:|
| Requisitos e ideas de producto | 65 % | 25 % | 10 % |
| Diagnóstico de problemas | 20 % | 45 % | 35 % |
| Decisiones de diseño | 40 % | 35 % | 25 % |
| Código escrito | 0 % | 47 % | 53 % |
| Pruebas y detección de fallos | 45 % | 35 % | 20 % |
| Control del proceso (plan, commits, alcance) | 60 % | 25 % | 15 % |

Interfaz web para manejar una **cámara astronómica** y una **montura de
telescopio** desde el navegador del ordenador, la tablet o el móvil. Todo el
control pasa por un servidor [INDI](https://indilib.org), el estándar libre de
control de instrumentos astronómicos: la app funciona con cualquier cámara o
montura que tenga driver INDI.

![Pestaña Cámara: vídeo en vivo con exposímetro, ayuda de enfoque (lupa y gráfica) e histograma](docs/img/camara.png)

| Telescopio y goto | Propiedades INDI | Móvil |
|---|---|---|
| ![Pestaña Telescopio](docs/img/telescopio.png) | ![Pestaña INDI](docs/img/indi.png) | ![Vista en el móvil](docs/img/movil.png) |

## Qué hace

- **Vídeo en vivo** de la cámara, con zoom, retícula, histograma con aviso de
  saturación y recorte del sensor (⬚).
- **Ayuda de enfoque** (◎): lupa con los píxeles reales del sensor en el punto
  que elijas, y la nitidez de ese punto con su evolución en una gráfica.
- **Exposímetro** para Sol, Luna y planetas: el nivel de las zonas más
  brillantes, en rojo si se queman, junto a un deslizador de exposición que
  cambia la de la cámara (la que se graba).
- **Apilado en vivo** para cielo profundo: promedia los últimos frames y saca
  nebulosas y galaxias que en un frame suelto no se ven, incluso con una
  cámara modesta. Junto con el auto-estirado, es solo en pantalla: no cambia
  lo que se graba.
- **Instantáneas FITS** con cuenta atrás, y **grabación de vídeo** en AVI
  (reproducible en VLC y aceptado por AutoStakkert!, PIPP o RegiStax).
- **Montura**: cruceta con paro de seguridad, velocidad, seguimiento y **goto**
  por coordenadas o por nombre ("Júpiter", "M42", "Vega"…). El catálogo y las
  posiciones del sistema solar van incluidos: **no necesita internet**.
- **Pestaña INDI**: todas las propiedades de cualquier driver, para ajustar lo
  que la interfaz no muestra.
- **Divulgación**: una página para el público (`/ver`) con el vídeo a pantalla
  completa y la ficha del objeto que se está mirando, sin ningún control.
- Ajustes recordados, modo nocturno (rojo) y token de acceso opcional.

## Instalación

Hay dos formas de instalarla. Las dos traen los **simuladores** de cámara y
montura de INDI, así que se puede probar sin ningún equipo conectado.

| | Docker | Sin Docker |
|---|---|---|
| Sistemas | Linux, Windows, macOS | Debian, Ubuntu, Raspberry Pi OS |
| Lo más fácil para | probar la app | usarla con el equipo real |

Primero descarga el código: con git
(`git clone https://github.com/danybr91/pindi-server.git`) o como ZIP desde
la página del repositorio, y descomprímelo.

### Opción A: con Docker

1. Instala [Docker Desktop](https://docs.docker.com/get-docker/) (Windows,
   macOS) o Docker Engine (Linux).
2. Abre una terminal en la carpeta del proyecto y ejecuta:

   ```bash
   docker compose up -d --build
   ```

   La primera vez tarda unos minutos: descarga Debian e instala INDI.
3. Abre <http://localhost:8080> en el navegador.

Para pararla: `docker compose down`. Para actualizarla después de descargar una
versión nueva: `docker compose up -d --build`. Las grabaciones, los logs y los
ajustes se guardan en las carpetas `recordings/`, `logs/` y `data/` del
proyecto.

Con **podman** los comandos son los mismos cambiando `docker compose` por
`podman-compose`.

**Con tu equipo real**: en `docker-compose.yml`, cambia en el servicio
`indiserver` los simuladores por los drivers de tu cámara y tu montura, y dale
acceso a sus dispositivos USB:

```yaml
  indiserver:
    command: ["python3", "docker/entrypoint.py", "indiserver", "-p", "7624", "indi_mi_camara", "indi_mi_montura"]
    devices:
      - /dev/bus/usb:/dev/bus/usb
```

La imagen incluye los drivers del paquete `indi-bin` de Debian; si el tuyo no
está, usa la opción B.

### Opción B: sin Docker

1. Instala INDI y las dependencias de Python (Python 3.9 o superior):

   ```bash
   sudo apt update
   sudo apt install -y indi-bin python3-flask python3-waitress
   ```

   Opcional: `sudo apt install -y xplanet` para que el simulador de cámara
   dibuje los planetas.
2. Arranca el servidor INDI con los drivers de tu equipo. Para probar, con los
   simuladores:

   ```bash
   indiserver -p 7624 indi_simulator_ccd indi_simulator_telescope &
   ```

   Los drivers instalados son los programas `indi_*` (`ls /usr/bin/indi_*`).
   Si tu cámara o montura no tiene driver en `indi-bin`, busca el suyo en
   [indilib.org](https://indilib.org/devices.html).
3. En otra terminal, desde la carpeta del proyecto:

   ```bash
   python3 src/app.py
   ```

4. Abre `http://<ip-del-equipo>:8080` desde cualquier navegador de la misma red
   (`hostname -I` muestra la IP), o <http://localhost:8080> en el mismo equipo.

La app no arranca `indiserver`: se conecta a uno que ya esté funcionando y se
reconecta sola si se reinicia.

## Primeros pasos

1. **Cámara**: elige la cámara y pulsa *Conectar*. El vídeo arranca solo.
2. **Telescopio**: conecta la montura. Elige un objeto (botones del sistema
   solar o buscador) y pulsa *Ir*.
3. **Enfoca** con ◎: haz clic en un detalle (el borde del Sol, una mancha, el
   limbo de un planeta, una estrella), míralo en la lupa a tamaño real y mueve
   el enfocador despacio hasta el máximo de la gráfica; cuando empiece a bajar,
   vuelve atrás. La imagen reducida engaña: parece nítida aunque no lo esté.
4. **Ajusta la exposición** con el deslizador del grupo Imagen (pestaña
   Cámara) mirando el exposímetro: alto, pero sin llegar al rojo (quemado).
5. **Graba** (con duración fija si quieres) o haz una **instantánea**. Los
   archivos se descargan desde la misma pestaña, uno a uno o en un ZIP.

Para planetas: exposición corta (congela la turbulencia) y varias tandas cortas
en lugar de una larga (Júpiter 60–90 s, Marte y Saturno 2–3 min). Después,
apila los mejores frames en el ordenador con
[AutoStakkert!](https://www.autostakkert.com/).

Si un driver necesita ajustes propios para el vídeo o las capturas, se guardan
en perfiles desde la pestaña INDI: ver [docs/drivers.md](docs/drivers.md). Los
ajustes del driver que uses a menudo se fijan con 📌 en la pestaña INDI y
aparecen en la pestaña Cámara («Controles del driver»).

**Exposición sin cortes.** La exposición de vídeo estándar de INDI solo la leen
los drivers al arrancar el vídeo, así que cambiarla lo corta (0,6-2 s según la
cámara; Ekos hace lo mismo) y el deslizador solo la aplica al soltarlo. Si tu
driver tiene un control de exposición que se aplica al momento (en ZWO,
`CCD_CONTROLS` → `Exposure`), márcalo con ☀ en la pestaña INDI: el deslizador
lo moverá en vivo, sin cortar el vídeo.

## Divulgación

![Página para el público: vídeo y ficha del objeto](docs/img/ver.png)

El enlace **👁 Público** de la cabecera abre `http://<ip>:8080/ver`: el vídeo a
pantalla completa, sin controles, con la ficha del objeto del último goto
(tamaño aparente, fase, distancia y cuánto tarda su luz en llegar). Sirve para
un proyector o para que el público lo siga en su móvil; la cabecera cuenta
cuántas personas lo están viendo. El botón ✦ de esa página apila el vídeo para
enseñar objetos débiles.

Para que el público solo pueda mirar, define un token de operador
(`PISERVER_API_TOKEN`) y abre la vista pública con `PISERVER_PUBLIC_VIEW=1`:
sin el token nadie puede mover la montura ni cambiar la cámara.

## Configuración

Se configura con variables de entorno (en Docker, en la sección `environment`
de `docker-compose.yml`). Las más útiles:

| Variable | Por defecto | Para qué |
|---|---|---|
| `INDI_HOST` / `INDI_PORT` | `127.0.0.1` / `7624` | dónde está el servidor INDI |
| `PISERVER_PORT` | `8080` | puerto de la web |
| `PISERVER_API_TOKEN` | vacío | si se define, la web y la API piden este token; vacío, quedan abiertas a la red local |
| `PISERVER_PUBLIC_VIEW` | `0` | con `1` y un token, la página `/ver` se puede ver sin token (solo mirar) |
| `PISERVER_CAMERA_DEVICE` | `CCD Simulator` | cámara al arrancar (la elegida en la web se recuerda) |
| `PISERVER_TELESCOPE_DEVICE` | `Telescope Simulator` | montura al arrancar (ídem) |
| `PISERVER_RECORDINGS_DIR` | `recordings` | carpeta de grabaciones e instantáneas |
| `PISERVER_TELESCOPE_MOTION_TIMEOUT` | `1.0` | segundos sin señal de la cruceta tras los que la montura se para |

El resto está documentado en [src/config.py](src/config.py).

## API

La web usa una API REST que también se puede usar desde scripts. Su
documentación interactiva está en `http://<ip>:8080/api/docs/`.

## Datos del cielo

El catálogo y las efemérides van en `src/skydata/`:

- Objetos de cielo profundo de [OpenNGC](https://github.com/mattiaverga/OpenNGC)
  y estrellas con nombre de [HYG](https://github.com/astronexus/HYG-Database),
  ambas bajo licencia [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
- Posiciones del Sol, la Luna y los planetas de 2025 a 2050, de
  [JPL Horizons](https://ssd.jpl.nasa.gov/horizons/).

Se regeneran (con internet) con `python3 tools/build_sky_data.py`.

## Desarrollo

```
src/            código: app.py (web y API), indi.py (cliente INDI), camera.py,
                telescope.py, recording.py, sky.py, static/ (interfaz, sin build)
tests/          pruebas (scripts ejecutables, sin framework)
tools/          generación de los datos del cielo
docker/         arranque de los contenedores
docs/           notas de drivers y capturas
```

Pruebas, dentro del contenedor de la app (una por archivo de `tests/`):

```bash
docker compose exec app python3 tests/test_camera.py
```

[AGENTS.md](AGENTS.md) describe la arquitectura y las convenciones del código.
