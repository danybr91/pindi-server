# Notas de drivers INDI

Pi-Telescope solo usa propiedades INDI estándar y no contiene código para
ningún driver concreto. Cuando un driver necesita ajustes propios, o tiene un
fallo conocido, se sortea con los **perfiles de vídeo y captura** y se anota
aquí.

## Perfiles de vídeo y captura

En la pestaña **INDI**, con la cámara activa seleccionada, cada propiedad
escribible tiene dos botones:

- **vídeo**: guarda sus valores actuales en el perfil de vídeo. Se aplican al
  arrancar el stream.
- **captura**: guarda sus valores actuales en el perfil de captura. Se aplican
  antes de cada instantánea.

Además, el botón ☀ de cada número escribible marca el **control de exposición
en vivo**: el deslizador de exposición (grupo Imagen) lo mueve en vez de
`STREAMING_EXPOSURE`, que los drivers solo leen al arrancar el vídeo (cambiarla
obliga a reiniciarlo). En ZWO es `CCD_CONTROLS` → `Exposure` (µs); el
deslizador usa las unidades y el rango que declara el driver.

Los perfiles se guardan por dispositivo en `data/settings.json`. Tras una
instantánea, la app restaura cualquier propiedad que el driver haya cambiado
al exponer. Si el driver se cae y indiserver lo relanza, la cámara se reconecta
sola.

## `indi_v4l2_ccd` 1.9.9 (webcams UVC)

Fallos conocidos:

- No da frames en YUYV y se cuelga al exponer en Motion-JPEG.
- Al cambiar de formato resetea la resolución.
- No informa del modo de exposición automática.
- Si se conecta cualquier otro cliente INDI mientras emite vídeo, el driver se
  cae. La app lo reconecta sola.
- El primer arranque del vídeo tras una exposición no da frames. El watchdog
  reinicia el stream a los pocos segundos.
- En Motion-JPEG ignora el recorte del stream (`CCD_STREAM_FRAME`): envía el
  JPEG de la cámara tal cual. Para ganar fps, elige una resolución menor en
  `V4L2_SIZE_DISCRETE`.

Exposición en vivo (probado en la Raspberry Pi con una webcam UVC):

- El control es `Image Adjustments` → `Exposure Time, Absolute` (unidades V4L2
  de 100 µs, rango 1–5000). Márcalo con ☀ y el deslizador de exposición la
  cambia sin cortar el vídeo (mayor hueco entre frames 0,18 s).
- Solo tiene efecto con `MENU002` (Auto Exposure) en **Manual Mode** (fíjala con
  📌 para tenerla en la pestaña Cámara). El perfil
  de vídeo de abajo la pone en *Aperture Priority Mode* en cada arranque del
  vídeo: para usar la exposición en vivo, cambia ese elemento del perfil a
  Manual Mode.
- Cambiar `STREAMING_EXPOSURE` reinicia el vídeo y con esta webcam el corte es
  de ~2 s (10 de 10 reinicios bien).
- Al cambiar cualquier control de `Image Adjustments`, el driver avisa
  «Setting INT control White Balance Temperature will fail» si el balance de
  blancos está en automático: es inofensivo.

Perfil que funciona con una webcam UVC a 1280x720:

| Propiedad | vídeo | captura |
|---|---|---|
| `V4L2_FORMAT` (Capture Format) | Motion-JPEG | YUYV 4:2:2 |
| `V4L2_SIZE_DISCRETE` | 1280x720 | 1280x720 |
| `MENU002` (Auto Exposure) | Aperture Priority Mode | — |
