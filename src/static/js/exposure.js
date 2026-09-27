// Exposímetro: nivel de las zonas más brillantes frente a una franja objetivo
// y, si se activa, ajuste automático de la exposición de stream. Pensado para
// Sol, Luna y planetas: exposición constante sin quemar detalle.
import { $, api, store } from "./util.js";

// ======================================================= estado y constantes
// Nivel = percentil 99,9 del canal más alto (0-255 → %): ignora unos pocos
// píxeles calientes, pero sigue midiendo un planeta de pocos píxeles.
const PEAK_PERCENTILE = 0.999;
// Por encima de esto se considera quemado: el JPEG rara vez llega al 255 exacto.
const SATURATED_LEVEL = 98;
// Tras cambiar la exposición el servidor reinicia el vídeo (~1 s) y aún
// llegan frames con la anterior: no se vuelve a corregir hasta pasado este
// tiempo más dos frames con la nueva exposición.
const SETTLE_MS = 2500;
// Corrección máxima por paso (× o ÷): converge en pocos pasos sin oscilar.
const MAX_STEP = 2;
// Cambios menores que esto no se envían (evita retocar por ruido).
const MIN_CHANGE = 0.03;
// Si tras tantas correcciones seguidas el nivel no se mueve, la imagen no
// depende de la exposición (autoexposición de la cámara, o un driver que no
// la aplica): se desactiva en vez de llevarla al extremo.
const MAX_BLIND_STEPS = 3;

let _band = store.get("expBand", [70, 85]);
// El modo automático no se recuerda: olvidado activo, cambiaría la exposición
// sin que nadie lo note.
let _auto = false, _lastChange = 0;
// Nivel y exposición de la última corrección, para ver si la imagen responde.
let _probe = null, _blind = 0, _note = "";
let _cam = null, _recording = false;

// =============================================================== API pública
// Estado del servidor: exposición actual y si se está grabando.
export function setState(cam, recording) {
  _cam = cam;
  _recording = !!(recording && recording.recording);
}

// Se llama con cada histograma nuevo (null sin vídeo).
export function update(hist) {
  if (!hist) { render(null, ""); return; }
  const level = percentile(hist.peak, hist.total, PEAK_PERCENTILE) * 100 / 255;
  render(level, _auto ? adjust(level) : describe(level) + _note);
}

export function setAuto(on) {
  _auto = on;
  _probe = null; _blind = 0;
  if (on) _note = "";
  $("expAuto").checked = on;
}

// ======================================================= funciones privadas
function percentile(bins, total, p) {
  let acc = 0; const target = total * p;
  for (let i = 0; i < 256; i++) { acc += bins[i]; if (acc >= target) return i; }
  return 255;
}

function describe(level) {
  const [lo, hi] = _band;
  if (level >= SATURATED_LEVEL) return "quemado: baja la exposición";
  if (level > hi) return "alto";
  if (level < lo) return "bajo";
  return "en rango";
}

// Corrige la exposición de stream hacia el centro de la franja. Nunca durante
// una grabación: un cambio a mitad de un AVI estropea el apilado.
function adjust(level) {
  const state = describe(level);
  const prop = _cam && _cam.properties && _cam.properties.stream_exposure;
  if (!prop || !_cam.streaming) return state;
  if (_recording) return state + " · auto en pausa (grabando)";
  const [lo, hi] = _band;
  if (level >= lo && level <= hi && level < SATURATED_LEVEL) return state;
  if (performance.now() - _lastChange < SETTLE_MS + 2000 * prop.value) return state + " · ajustando…";
  // La respuesta no es lineal (gamma del JPEG), pero la proporción apunta en
  // la dirección correcta y se repite hasta entrar en la franja. Quemado no
  // dice cuánto sobra: se divide a la mitad.
  let factor = level >= SATURATED_LEVEL ? 1 / MAX_STEP : ((lo + hi) / 2) / Math.max(level, 1);
  factor = Math.min(MAX_STEP, Math.max(1 / MAX_STEP, factor));
  const cur = +prop.value;
  // La corrección anterior ya está aplicada (el driver tiene la exposición
  // pedida): si el nivel apenas se ha movido, la imagen no responde.
  if (_probe && Math.abs(cur - _probe.exp) / _probe.exp < MIN_CHANGE) {
    _blind = Math.abs(level - _probe.level) < 1 ? _blind + 1 : 0;
    if (_blind >= MAX_BLIND_STEPS) {
      setAuto(false);
      _note = " · auto desactivado: la imagen no cambia con la exposición (¿autoexposición de la cámara?)";
      return state + _note;
    }
  }
  const next = +Math.min(prop.max, Math.max(prop.min, cur * factor)).toPrecision(3);
  if (Math.abs(next - cur) / cur < MIN_CHANGE) {
    if (level < lo && cur >= prop.max) return "exposición al máximo: sube el gain";
    if (level > hi && cur <= prop.min) return "exposición al mínimo: baja el gain";
    return state;
  }
  _lastChange = performance.now();
  _probe = { level, exp: next };
  api("POST", "/api/camera/property", { name: "stream_exposure", value: next }).catch(() => {});
  return state + " · " + fmtExp(cur) + " → " + fmtExp(next);
}

function fmtExp(s) { return s >= 1 ? s + " s" : +(s * 1000).toPrecision(3) + " ms"; }

function render(level, text) {
  const [lo, hi] = _band;
  $("expVal").textContent = level == null ? "–" : level.toFixed(0) + " %";
  $("expState").textContent = text;
  const inBand = level != null && level >= lo && level <= hi;
  $("expMark").style.left = (level == null ? 0 : Math.min(100, level)) + "%";
  $("expMark").style.background = level == null ? "transparent" : level >= SATURATED_LEVEL ? "var(--bad)"
    : inBand ? "var(--ok)" : "var(--warn)";
  $("expBandBar").style.left = lo + "%";
  $("expBandBar").style.width = (hi - lo) + "%";
}

function setBand(lo, hi) {
  lo = Math.max(1, Math.min(93, lo)); hi = Math.max(lo + 2, Math.min(95, hi));
  _band = [lo, hi]; store.set("expBand", _band);
  $("expLo").value = lo; $("expHi").value = hi;
  render(null, "");
}

// =================================================== inicialización (inline)
$("expAuto").onchange = () => setAuto($("expAuto").checked);
$("expLo").onchange = () => setBand(+$("expLo").value, _band[1]);
$("expHi").onchange = () => setBand(_band[0], +$("expHi").value);
setBand(_band[0], _band[1]);
