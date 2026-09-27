// Apilado en vivo: promedia los frames del vídeo para sacar objetos débiles
// (nebulosas, galaxias) que en un frame suelto se pierden en el ruido, y
// estira el resultado para verlo. Es solo visual: no cambia lo que se graba.
import { $, store } from "./util.js";

// ======================================================= estado y constantes
// Lado mayor máximo (px) del apilado: más no se aprecia en pantalla y cuesta CPU.
const MAX_SIDE = 1600;
// Profundidad: cuántos frames pesan en la media. Es una media móvil
// exponencial: no guarda frames, y una deriva lenta de la montura o el giro
// de campo se olvidan solos en vez de emborronar para siempre.
const DEPTHS = [10, 30, 100];
// Estirado: el fondo del cielo (percentil 25) a negro, lo más brillante
// (99,9) a blanco, y gamma < 1 para levantar lo débil sin quemar las estrellas.
const BLACK_P = 0.25, WHITE_P = 0.999, GAMMA = 0.5;
// Tabla de la curva de estirado (0..1 → 0..255): evita un pow() por píxel.
const LUT_SIZE = 4096;
const LUT = new Uint8ClampedArray(LUT_SIZE);
for (let i = 0; i < LUT_SIZE; i++) LUT[i] = 255 * Math.pow(i / (LUT_SIZE - 1), GAMMA);

const out = $("stackView"), octx = out.getContext("2d");
const tcv = document.createElement("canvas"), tctx = tcv.getContext("2d", { willReadFrequently: true });
let _on = false, _acc = null, _n = 0, _w = 0, _h = 0, _img = null;
let _depthIdx = Math.min(DEPTHS.length - 1, Math.max(0, store.get("stackDepth", 1)));

// =============================================================== API pública
export function isOn() { return _on; }

export function setOn(on) {
  _on = on;
  $("stage").classList.toggle("stacking", on); $("tStack").classList.toggle("active", on);
  if ($("stackRow")) $("stackRow").hidden = !on;  // solo en la pestaña Cámara
  reset();
}

// Con cada frame nuevo del vídeo.
export function onFrame(view) {
  if (!_on || !view.naturalWidth) return;
  const k = Math.min(1, MAX_SIDE / Math.max(view.naturalWidth, view.naturalHeight));
  const w = Math.round(view.naturalWidth * k), h = Math.round(view.naturalHeight * k);
  if (w !== _w || h !== _h) { _w = w; _h = h; reset(); }
  tcv.width = w; tcv.height = h;
  tctx.drawImage(view, 0, 0, w, h);
  accumulate(tctx.getImageData(0, 0, w, h).data);
  render();
}

// Montura en movimiento: lo acumulado ya no corresponde a lo que se ve.
export function setMoving(moving) {
  if (_on && moving && _n) reset();
}

// ======================================================= funciones privadas
function reset() {
  _acc = null; _n = 0;
  $("stackCount").textContent = "0";
}

function accumulate(d) {
  const px = _w * _h;
  if (!_acc) { _acc = new Float32Array(px * 3); _img = octx.createImageData(_w, _h); }
  _n++;
  // Hasta llenar la profundidad es una media normal (converge rápido); luego,
  // cada frame nuevo pesa 1/profundidad.
  const a = 1 / Math.min(_n, DEPTHS[_depthIdx]);
  for (let p = 0, i = 0; p < px; p++, i += 4) {
    const j = p * 3;
    _acc[j] += (d[i] - _acc[j]) * a;
    _acc[j + 1] += (d[i + 1] - _acc[j + 1]) * a;
    _acc[j + 2] += (d[i + 2] - _acc[j + 2]) * a;
  }
  $("stackCount").textContent = _n;
}

// Niveles del estirado sobre una muestra del apilado (no hace falta mirar
// todos los píxeles para saber dónde está el fondo).
function levels() {
  const step = Math.max(1, Math.floor(_acc.length / 30000)), sample = [];
  for (let j = 0; j < _acc.length; j += step) sample.push(_acc[j]);
  sample.sort((x, y) => x - y);
  const b = sample[Math.floor(sample.length * BLACK_P)], w = sample[Math.floor((sample.length - 1) * WHITE_P)];
  return [b, Math.max(w, b + 1)];
}

function render() {
  const [b, w] = levels(), scale = (LUT_SIZE - 1) / (w - b), o = _img.data, px = _w * _h;
  for (let p = 0, i = 0; p < px; p++, i += 4) {
    const j = p * 3;
    o[i] = LUT[Math.min(LUT_SIZE - 1, Math.max(0, (_acc[j] - b) * scale | 0))];
    o[i + 1] = LUT[Math.min(LUT_SIZE - 1, Math.max(0, (_acc[j + 1] - b) * scale | 0))];
    o[i + 2] = LUT[Math.min(LUT_SIZE - 1, Math.max(0, (_acc[j + 2] - b) * scale | 0))];
    o[i + 3] = 255;
  }
  if (out.width !== _w || out.height !== _h) { out.width = _w; out.height = _h; }
  octx.putImageData(_img, 0, 0);
}

function cycleDepth() {
  _depthIdx = (_depthIdx + 1) % DEPTHS.length;
  store.set("stackDepth", _depthIdx);
  $("stackDepth").textContent = DEPTHS[_depthIdx];
}

// =================================================== inicialización (inline)
$("tStack").onclick = () => setOn(!_on);
$("stackReset").onclick = reset;
$("stackDepth").onclick = cycleDepth;
$("stackDepth").textContent = DEPTHS[_depthIdx];
