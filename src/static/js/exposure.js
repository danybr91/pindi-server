// Exposímetro y exposición manual (grupo «Imagen» de la pestaña Cámara).
// El exposímetro solo indica el nivel de las zonas más brillantes; la
// exposición se ajusta a mano con un deslizador, en el control en vivo del
// driver (☀ en la pestaña INDI) o, si no hay, en STREAMING_EXPOSURE.
import { $, api } from "./util.js";

// ======================================================= estado y constantes
// Nivel = percentil 99,9 del canal más alto (0-255 → %): ignora unos pocos
// píxeles calientes, pero sigue midiendo un planeta de pocos píxeles.
const PEAK_PERCENTILE = 0.999;
// Por encima de esto se considera quemado: el JPEG rara vez llega al 255 exacto.
const SATURATED_LEVEL = 98;
// Pasos del deslizador. Escala logarítmica si el rango la justifica (así se
// afina igual 1 ms que 1 s), lineal si no (un gain de 0 a 100).
const SLIDER_STEPS = 1000, LOG_MIN_RATIO = 20;
// Límites útiles del deslizador para STREAMING_EXPOSURE (s): el driver
// admite de 1 µs a 60 s, pero fuera de esto el deslizador sería inmanejable
// (el campo «Exp. stream» sigue aceptando cualquier valor).
const STREAM_RANGE = [1e-4, 10];
// Mientras se arrastra un control en vivo, como mucho un envío cada tanto
// (también durante el movimiento, no solo al pararse).
const LIVE_SEND_MS = 150;

let _cam = null, _recording = false, _ctl = null, _dragging = false;
let _pending = null, _sendTimer = null;

// =============================================================== API pública
// Estado del servidor: exposición actual y si se está grabando.
export function setState(cam, recording) {
  _cam = cam;
  _recording = !!(recording && recording.recording);
  _ctl = control();
  renderControl();
}

// Se llama con cada histograma nuevo (null sin vídeo).
export function update(hist) {
  if (!hist) { renderLevel(null); return; }
  renderLevel(percentile(hist.peak, hist.total, PEAK_PERCENTILE) * 100 / 255);
}

// ======================================================= funciones privadas
function percentile(bins, total, p) {
  let acc = 0; const target = total * p;
  for (let i = 0; i < 256; i++) { acc += bins[i]; if (acc >= target) return i; }
  return 255;
}

// Qué cambia la exposición: el control en vivo elegido en la pestaña INDI o,
// si no hay (o el driver no lo expone ahora), STREAMING_EXPOSURE.
function control() {
  const live = _cam && _cam.live_exposure;
  if (live && live.available) {
    // Sin rango útil declarado por el driver, uno amplio alrededor del valor.
    const [min, max] = live.max > live.min ? [live.min, live.max]
      : [Math.max(live.value, 1) / 100, Math.max(live.value, 1) * 100];
    return { name: "live_exposure", label: live.label, live: true, value: live.value, min, max };
  }
  const p = _cam && _cam.properties && _cam.properties.stream_exposure;
  if (!p) return null;
  return { name: "stream_exposure", label: "exposición de stream", live: false, value: p.value,
           min: Math.max(p.min, STREAM_RANGE[0]), max: Math.min(p.max, STREAM_RANGE[1]) };
}

function renderLevel(level) {
  $("expVal").textContent = level == null ? "–" : level.toFixed(0) + " %";
  $("expMark").hidden = level == null;
  $("expMark").style.left = Math.min(100, level || 0) + "%";
  $("expMark").classList.toggle("sat", level >= SATURATED_LEVEL);
  $("expState").textContent = level >= SATURATED_LEVEL ? "quemado: baja la exposición" : "";
}

// Deslizador ↔ valor.
function isLog() { return _ctl.min > 0 && _ctl.max / _ctl.min >= LOG_MIN_RATIO; }
function toSlider(v) {
  const { min, max } = _ctl, x = Math.min(max, Math.max(min, v));
  const f = isLog() ? Math.log(x / min) / Math.log(max / min) : (x - min) / (max - min);
  return Math.round(f * SLIDER_STEPS);
}
function fromSlider(pos) {
  const { min, max } = _ctl, f = pos / SLIDER_STEPS;
  return +(isLog() ? min * Math.pow(max / min, f) : min + (max - min) * f).toPrecision(3);
}
function fmt(v) {
  if (_ctl.live) return String(v);  // el control del driver tiene sus propias unidades
  return v >= 1 ? v + " s" : +(v * 1000).toPrecision(3) + " ms";
}

function renderControl() {
  const s = $("expSlider");
  s.disabled = !_ctl || (!_ctl.live && _recording);
  if (!_ctl) { $("expCtl").textContent = ""; $("expSliderVal").textContent = "–"; return; }
  $("expCtl").textContent = _ctl.live ? _ctl.label + " (en vivo)"
    : _recording ? "exposición de stream: no se cambia mientras se graba (cortaría el vídeo)"
    : "exposición de stream: se aplica al soltar y reinicia el vídeo. Para cambiarla sin cortes, " +
      "marca con ☀ el control de exposición del driver en la pestaña INDI";
  if (_dragging) return;  // no mover el deslizador bajo el dedo
  s.value = toSlider(_ctl.value);
  $("expSliderVal").textContent = fmt(_ctl.value);
}

function send(v) {
  if (!_ctl) return;
  api("POST", "/api/camera/property", { name: _ctl.name, value: v })
    .catch(e => { $("expCtl").textContent = e.message; });
}
// Envía enseguida y, mientras siga moviéndose, el último valor cada LIVE_SEND_MS.
function sendLive(v) {
  _pending = v;
  if (!_sendTimer) flushLive();
}
function flushLive() {
  if (_pending == null) { _sendTimer = null; return; }
  send(_pending); _pending = null;
  _sendTimer = setTimeout(flushLive, LIVE_SEND_MS);
}

// =================================================== inicialización (inline)
$("expSlider").addEventListener("pointerdown", () => { _dragging = true; });
// Un clic sin mover no dispara "change": se suelta igualmente (con margen
// para que llegue el estado con el valor nuevo y el deslizador no salte).
["pointerup", "pointercancel"].forEach(ev =>
  $("expSlider").addEventListener(ev, () => setTimeout(() => { _dragging = false; }, 1500)));
$("expSlider").addEventListener("input", () => {
  if (!_ctl) return;
  const v = fromSlider(+$("expSlider").value);
  $("expSliderVal").textContent = fmt(v);
  if (_ctl.live) sendLive(v);  // en vivo: se aplica mientras se mueve
});
// Al soltar (o con el teclado): la exposición de stream solo aquí, porque
// cada cambio reinicia el vídeo.
$("expSlider").addEventListener("change", () => {
  _dragging = false;
  if (_ctl) send(fromSlider(+$("expSlider").value));
});
