// Exposímetro: nivel de las zonas más brillantes frente a una franja objetivo
// y ajuste de la exposición de stream: automático (vuelve a la franja) o
// puntual (arrastrando el marcador al nivel deseado). Pensado para Sol, Luna
// y planetas: exposición constante sin quemar detalle.
import { $, api, store } from "./util.js";

// ======================================================= estado y constantes
// Nivel = percentil 99,9 del canal más alto (0-255 → %): ignora unos pocos
// píxeles calientes, pero sigue midiendo un planeta de pocos píxeles.
const PEAK_PERCENTILE = 0.999;
// Por encima de esto se considera quemado: el JPEG rara vez llega al 255 exacto.
const SATURATED_LEVEL = 98;
// Tras cambiar la exposición de stream el servidor reinicia el vídeo (~0,6 s)
// y aún llegan frames con la anterior: no se vuelve a corregir hasta pasado
// este tiempo más dos frames con la nueva exposición. Un control en vivo se
// aplica al momento: basta con esperar los frames que ya venían en camino.
const SETTLE_MS = 2500, LIVE_SETTLE_MS = 1200;
// Corrección máxima por paso (× o ÷): converge en pocos pasos sin oscilar.
const MAX_STEP = 2;
// Cambios menores que esto no se envían (evita retocar por ruido).
const MIN_CHANGE = 0.03;
// Si tras tantas correcciones seguidas el nivel no se mueve, la imagen no
// depende de la exposición (autoexposición de la cámara, o un driver que no
// la aplica): se abandona en vez de llevarla al extremo.
const MAX_BLIND_STEPS = 3;
// Respuesta del nivel a la exposición: nivel ∝ exposición^k. Con JPEG (gamma
// ~2,2) k ≈ 0,5: ×4 de exposición da ×2 de nivel. Se empieza con 0,5 y se
// estima con cada corrección observada, acotada, para apuntar al centro de la
// franja en vez de quedarse corto en su borde (donde el ruido de la medida
// provocaría correcciones continuas).
const K_DEFAULT = 0.5, K_MIN = 0.3, K_MAX = 1.2;
// Ajuste puntual (marcador arrastrado): se da por bueno a ± este margen.
const GOAL_TOLERANCE = 3;
// Límites de la franja (%): por encima de 95 ya se roza el quemado.
const BAND_MIN = 1, BAND_MAX = 95, BAND_MIN_WIDTH = 2;

let _band = store.get("expBand", [70, 85]);
// El modo automático no se recuerda: olvidado activo, cambiaría la exposición
// sin que nadie lo note.
let _auto = false, _lastChange = 0;
// Nivel buscado por un ajuste puntual (null si no hay ninguno en curso).
let _goal = null;
// Nivel y exposición de la última corrección, para ver si la imagen responde.
let _probe = null, _blind = 0, _note = "", _noteUntil = Infinity;
let _k = K_DEFAULT;
// Cotas de la búsqueda: la mayor exposición que ha dado "bajo" y la menor que
// ha dado "alto" o quemado. Si una corrección se sale de ellas (p. ej. subir
// desde "bajo" hasta quemar otra vez), se prueba en su punto medio: así
// converge sea cual sea la respuesta de la cámara, sin oscilar.
let _floor = 0, _ceil = Infinity;
// Los avisos de un ajuste puntual caducan: pasado un rato ya no describen
// lo que se ve. El de ajuste abandonado queda hasta el siguiente intento.
const NOTE_MS = 6000;
let _cam = null, _recording = false, _ctlKey = "";
// Última medida (para repintar mientras se arrastra) y arrastre en curso.
let _level = null, _text = "", _drag = null;

// =============================================================== API pública
// Estado del servidor: exposición actual y si se está grabando.
export function setState(cam, recording) {
  _cam = cam;
  _recording = !!(recording && recording.recording);
  const ctl = control();
  const key = ctl ? ctl.name + ":" + ctl.label : "";
  if (key !== _ctlKey) {  // otro control: lo aprendido era del anterior
    _ctlKey = key; resetProbe(); _k = K_DEFAULT;
  }
  $("expCtl").textContent = !ctl ? "–" : ctl.live ? ctl.label + " (en vivo)"
    : "exposición de stream (reinicia el vídeo)";
}

// Se llama con cada histograma nuevo (null sin vídeo).
export function update(hist) {
  if (!hist) { render(null, ""); return; }
  const level = percentile(hist.peak, hist.total, PEAK_PERCENTILE) * 100 / 255;
  let text;
  if (_goal != null) text = seek(level);
  else {
    if (performance.now() > _noteUntil) _note = "";
    text = _auto ? adjust(level, _band) : describe(level) + _note;
  }
  render(level, text);
}

export function setAuto(on) {
  _auto = on;
  resetProbe();
  if (on) { _note = ""; _goal = null; }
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

// Qué cambia la exposición: el control en vivo elegido en la pestaña INDI o,
// si no hay (o el driver no lo expone ahora), STREAMING_EXPOSURE.
function control() {
  const live = _cam && _cam.live_exposure;
  if (live && live.available) {
    const frame = (_cam.properties && _cam.properties.stream_exposure || {}).value || 0.1;
    // A 0, multiplicar no lo movería nunca: se parte del mínimo (o de 1).
    const value = live.value > 0 ? live.value : live.min > 0 ? live.min : 1;
    return { name: "live_exposure", label: live.label, live: true, value, min: live.min, max: live.max,
             settleMs: LIVE_SETTLE_MS + 2000 * frame };
  }
  const p = _cam && _cam.properties && _cam.properties.stream_exposure;
  return p ? { name: "stream_exposure", label: "STREAMING_EXPOSURE", live: false, value: p.value, min: p.min, max: p.max,
               settleMs: SETTLE_MS + 2000 * p.value } : null;
}

function resetProbe() { _probe = null; _blind = 0; _floor = 0; _ceil = Infinity; }
function setNote(text, ms = Infinity) { _note = text; _noteUntil = performance.now() + ms; }

// Ajuste puntual: corrige hasta llegar al nivel pedido y termina.
function seek(level) {
  if (Math.abs(level - _goal) <= GOAL_TOLERANCE) {
    setNote(" · ajustado a " + _goal + " %", NOTE_MS);
    _goal = null;
    resetProbe();
    return describe(level) + _note;
  }
  return adjust(level, [_goal - GOAL_TOLERANCE, _goal + GOAL_TOLERANCE]);
}

// Corrige la exposición de stream hacia el centro de [lo, hi]. Nunca durante
// una grabación: un cambio a mitad de un AVI estropea el apilado.
function adjust(level, [lo, hi]) {
  const state = describe(level);
  const prop = control();
  if (!prop || !_cam.streaming) return state;
  if (_recording) return state + " · ajuste en pausa (grabando)";
  const cur = +prop.value, inBand = level >= lo && level <= hi && level < SATURATED_LEVEL;
  const settled = performance.now() - _lastChange >= prop.settleMs;
  // La corrección anterior ya está aplicada (el driver tiene la exposición
  // pedida) y asentada: si el nivel apenas se ha movido, la imagen no
  // responde; si se ha movido, su respuesta afina k.
  if (settled && _probe && Math.abs(cur - _probe.exp) / _probe.exp < MIN_CHANGE) {
    // Quemado antes y después no dice nada: el recorte a 255 oculta la
    // respuesta (bajar a la mitad puede seguir quemado). Ni cuenta ni reinicia.
    const clipped = Math.min(level, _probe.level) >= SATURATED_LEVEL;
    if (!clipped) _blind = Math.abs(level - _probe.level) < 1 ? _blind + 1 : 0;
    const unsaturated = Math.max(level, _probe.level) < SATURATED_LEVEL && Math.min(level, _probe.level) > 2;
    if (!clipped && !_blind && unsaturated) {
      const k = Math.log(level / _probe.level) / Math.log(cur / _probe.from);
      if (isFinite(k)) _k = Math.min(K_MAX, Math.max(K_MIN, k));
    }
    if (_blind >= MAX_BLIND_STEPS) {
      setAuto(false);
      _goal = null;
      setNote(" · ajuste abandonado: la imagen no cambia con la exposición (¿autoexposición de la cámara?)");
      return state + _note;
    }
    if (inBand) resetProbe();  // corrección cerrada: no se compara con medidas futuras
  }
  if (inBand) return state;
  if (!settled) return state + " · ajustando…";
  if (level > hi || level >= SATURATED_LEVEL) _ceil = Math.min(_ceil, cur);
  else _floor = Math.max(_floor, cur);
  // Quemado no dice cuánto sobra: se divide a la mitad.
  let factor = level >= SATURATED_LEVEL ? 1 / MAX_STEP
    : Math.pow(((lo + hi) / 2) / Math.max(level, 1), 1 / _k);
  factor = Math.min(MAX_STEP, Math.max(1 / MAX_STEP, factor));
  let next = cur * factor;
  if ((next >= _ceil || next <= _floor) && _floor > 0 && isFinite(_ceil)) next = Math.sqrt(_floor * _ceil);
  if (prop.max > prop.min) next = Math.min(prop.max, Math.max(prop.min, next));
  next = +next.toPrecision(3);
  if (Math.abs(next - cur) / cur < MIN_CHANGE) {
    if (level < lo && cur >= prop.max) return "exposición al máximo: sube el gain";
    if (level > hi && cur <= prop.min) return "exposición al mínimo: baja el gain";
    return state;
  }
  _lastChange = performance.now();
  _probe = { level, from: cur, exp: next };
  api("POST", "/api/camera/property", { name: prop.name, value: next }).catch(() => {});
  const fmt = prop.live ? v => String(+v.toPrecision(4)) : fmtExp;  // el control en vivo tiene sus unidades
  return state + " · " + fmt(cur) + " → " + fmt(next);
}

function fmtExp(s) { return s >= 1 ? s + " s" : +(s * 1000).toPrecision(3) + " ms"; }

function render(level, text) {
  _level = level; _text = text;
  const [lo, hi] = _band;
  $("expVal").textContent = level == null ? "–" : level.toFixed(0) + " %";
  $("expState").textContent = text;
  const inBand = level != null && level >= lo && level <= hi;
  $("expMark").hidden = level == null;
  $("expMark").style.left = Math.min(100, level || 0) + "%";
  $("expMark").style.setProperty("--c", level >= SATURATED_LEVEL ? "var(--bad)" : inBand ? "var(--ok)" : "var(--warn)");
  $("expBandBar").style.left = lo + "%";
  $("expBandBar").style.width = (hi - lo) + "%";
  $("expBandTxt").textContent = lo + "–" + hi + " %";
  const goal = _drag && _drag.kind === "mark" ? _drag.goal : _goal;
  $("expGoal").hidden = goal == null;
  if (goal != null) $("expGoal").style.left = goal + "%";
}

function setBand(lo, hi) {
  lo = Math.round(Math.max(BAND_MIN, Math.min(BAND_MAX - BAND_MIN_WIDTH, lo)));
  hi = Math.round(Math.max(lo + BAND_MIN_WIDTH, Math.min(BAND_MAX, hi)));
  if (lo !== _band[0] || hi !== _band[1]) resetProbe();  // las cotas eran de la franja anterior
  _band = [lo, hi]; store.set("expBand", _band);
  render(_level, _text);
}

// Marcador soltado en ``goal``: con el automático activo, la franja se centra
// ahí (si no, la devolvería a la anterior); si no, ajuste puntual.
function setGoal(goal) {
  if (_recording) { setNote(" · no se cambia la exposición mientras se graba", NOTE_MS); return; }
  if (_auto) {
    const w = _band[1] - _band[0], lo = Math.max(BAND_MIN, Math.min(BAND_MAX - w, goal - w / 2));
    setBand(lo, lo + w);
    return;
  }
  _goal = goal; _note = "";
  resetProbe();
  _lastChange = 0;  // corregir ya, sin esperar
}

// ---- arrastre en la barra ----
function trackPct(e) {
  const r = $("expTrack").getBoundingClientRect();
  return Math.min(100, Math.max(0, (e.clientX - r.left) / r.width * 100));
}

function dragStart(e) {
  const t = e.target;
  const kind = t.id === "expLoH" ? "lo" : t.id === "expHiH" ? "hi" : t.id === "expMark" ? "mark"
    : t.closest("#expBandBar") ? "band" : null;
  if (!kind) return;
  e.preventDefault();
  try { $("expTrack").setPointerCapture(e.pointerId); } catch (err) {}  // seguir fuera de la barra
  _drag = { kind, start: trackPct(e), band: [..._band], goal: null };
  dragMove(e);
}

function dragMove(e) {
  if (!_drag) return;
  const p = trackPct(e), [lo, hi] = _drag.band;
  if (_drag.kind === "lo") setBand(p, hi);
  else if (_drag.kind === "hi") setBand(lo, p);
  else if (_drag.kind === "band") {
    const w = hi - lo, nlo = Math.max(BAND_MIN, Math.min(BAND_MAX - w, lo + p - _drag.start));
    setBand(nlo, nlo + w);
  } else {
    _drag.goal = Math.round(Math.max(5, Math.min(BAND_MAX, p)));
    render(_level, "soltar para ajustar la exposición a " + _drag.goal + " %");
  }
}

function dragEnd() {
  if (!_drag) return;
  const { kind, goal } = _drag;
  _drag = null;
  if (kind === "mark" && goal != null) setGoal(goal);
  render(_level, _text);
}

// Flechas sobre un tirador enfocado: ±1 %.
function handleKey(e, edge) {
  const d = e.key === "ArrowLeft" || e.key === "ArrowDown" ? -1 : e.key === "ArrowRight" || e.key === "ArrowUp" ? 1 : 0;
  if (!d) return;
  e.preventDefault();
  if (edge === "lo") setBand(_band[0] + d, _band[1]); else setBand(_band[0], _band[1] + d);
}

// =================================================== inicialización (inline)
$("expAuto").onchange = () => setAuto($("expAuto").checked);
$("expTrack").addEventListener("pointerdown", dragStart);
$("expTrack").addEventListener("pointermove", dragMove);
$("expTrack").addEventListener("pointerup", dragEnd);
$("expTrack").addEventListener("pointercancel", dragEnd);
$("expLoH").addEventListener("keydown", e => handleKey(e, "lo"));
$("expHiH").addEventListener("keydown", e => handleKey(e, "hi"));
render(null, "");
