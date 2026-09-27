// Ayuda de enfoque: lupa a resolución real, nitidez en el punto elegido y su
// evolución. La imagen del vídeo se ve reducida para caber en la pantalla, y
// reducida cualquier imagen parece nítida: hay que enfocar mirando píxeles reales.
import { $, imageRect } from "./util.js";

// ======================================================= estado y constantes
const view = $("view"), stage = $("stage");
// Lado (px del sensor) de la zona donde se mide la nitidez.
const METRIC_SIZE = 128;
const METRIC_MS = 300;
// Historia de la gráfica (30 s a 300 ms) y media móvil que filtra la turbulencia.
const HISTORY = 100, SMOOTH = 5;
const LOUPE_ZOOMS = [2, 4, 1];

const mcv = document.createElement("canvas"), mctx = mcv.getContext("2d", { willReadFrequently: true });
const loupe = $("focusLoupe"), lctx = loupe.getContext("2d");
const graph = $("focusGraph"), gctx = graph.getContext("2d");
// Punto de enfoque en fracciones de la imagen (el centro hasta que se elija otro).
let _pt = { x: 0.5, y: 0.5 };
let _zoomIdx = 0, _timer = null, _history = [], _best = 0;

// =============================================================== API pública
export function isOn() { return stage.classList.contains("focus"); }

export function setOn(on) {
  stage.classList.toggle("focus", on); $("tFocus").classList.toggle("active", on);
  clearInterval(_timer); _timer = on ? setInterval(measure, METRIC_MS) : null;
  reset();
  placeBox();
}

// Clic sobre la imagen: nuevo punto de enfoque.
export function pick(e) {
  const r = imageRect(view);
  if (!r) return;
  _pt = { x: clamp01((e.clientX - r.left) / r.width), y: clamp01((e.clientY - r.top) / r.height) };
  reset();
  placeBox();
  onFrame();
}

// Con cada frame nuevo: la lupa sigue al vídeo sin esperar a la medida.
export function onFrame() {
  if (!isOn() || !view.naturalWidth) return;
  const z = LOUPE_ZOOMS[_zoomIdx], side = loupe.width / z;
  const [sx, sy] = regionOrigin(side);
  lctx.imageSmoothingEnabled = false;  // píxeles reales, sin suavizar
  lctx.clearRect(0, 0, loupe.width, loupe.height);
  lctx.drawImage(view, sx, sy, side, side, 0, 0, loupe.width, loupe.height);
  placeBox();
}

// ======================================================= funciones privadas
function clamp01(v) { return Math.min(1, Math.max(0, v)); }

// Esquina superior izquierda (px del sensor) de un cuadrado de lado ``side``
// centrado en el punto de enfoque, sin salirse de la imagen.
function regionOrigin(side) {
  const w = view.naturalWidth, h = view.naturalHeight;
  return [Math.round(Math.min(Math.max(0, _pt.x * w - side / 2), Math.max(0, w - side))),
          Math.round(Math.min(Math.max(0, _pt.y * h - side / 2), Math.max(0, h - side)))];
}

// Recuadro sobre el vídeo que marca la zona medida.
function placeBox() {
  const box = $("focusBox"), r = isOn() && view.naturalWidth ? imageRect(view) : null;
  if (!r) { box.style.display = "none"; return; }
  const s = stage.getBoundingClientRect(), k = r.width / view.naturalWidth;
  const side = Math.min(METRIC_SIZE, view.naturalWidth, view.naturalHeight), [sx, sy] = regionOrigin(side);
  Object.assign(box.style, { display: "block", left: r.left - s.left + sx * k + "px", top: r.top - s.top + sy * k + "px",
                             width: side * k + "px", height: side * k + "px" });
}

// Nitidez: media del cuadrado del gradiente (Tenengrad) dividida por el brillo
// medio, para que un cambio de brillo no parezca un cambio de enfoque. Solo
// tiene sentido comparada: se enfoca buscando el máximo.
function metric() {
  if (!view.naturalWidth) return null;
  const s = Math.min(METRIC_SIZE, view.naturalWidth, view.naturalHeight), [sx, sy] = regionOrigin(s);
  mcv.width = mcv.height = s;
  mctx.drawImage(view, sx, sy, s, s, 0, 0, s, s);
  const d = mctx.getImageData(0, 0, s, s).data, lum = new Float32Array(s * s);
  let sum = 0;
  for (let i = 0, p = 0; p < lum.length; i += 4, p++) { lum[p] = d[i] * 0.3 + d[i + 1] * 0.59 + d[i + 2] * 0.11; sum += lum[p]; }
  let g = 0;
  for (let y = 1; y < s - 1; y++) for (let x = 1; x < s - 1; x++) {
    const p = y * s + x, gx = lum[p + 1] - lum[p - 1], gy = lum[p + s] - lum[p - s];
    g += gx * gx + gy * gy;
  }
  return g / ((s - 2) * (s - 2)) / (sum / lum.length + 1);
}

function measure() {
  const v = metric();
  if (v == null) { $("focusState").textContent = "sin imagen"; return; }
  _history.push(v);
  if (_history.length > HISTORY) _history.shift();
  const smooth = average(_history.slice(-SMOOTH));
  _best = Math.max(_best, smooth);
  const pct = _best ? smooth / _best : 0;
  $("focusState").textContent = "";
  $("focusVal").textContent = smooth.toFixed(1);
  $("focusBest").textContent = _best.toFixed(1);
  $("focusBar").style.width = (pct * 100).toFixed(0) + "%";
  $("focusBar").style.background = barColor(pct);
  drawGraph();
}

function average(a) { return a.reduce((x, y) => x + y, 0) / a.length; }
function barColor(pct) { return pct > 0.95 ? "var(--ok)" : pct > 0.8 ? "var(--warn)" : "var(--bad)"; }

// Gráfica: cada medida (fina), su media móvil (gruesa) y el mejor valor. Con
// turbulencia el valor salta; la media deja ver hacia dónde va al mover el
// enfocador, y pasado el pico se nota que baja.
function drawGraph() {
  const W = graph.width, H = graph.height, n = _history.length;
  gctx.clearRect(0, 0, W, H);
  if (!n) return;
  const top = Math.max(_best, ..._history) * 1.1 || 1;
  const x = i => (i + HISTORY - n) * W / (HISTORY - 1), y = v => H - v / top * H;
  gctx.strokeStyle = "rgba(46,204,113,.8)"; gctx.setLineDash([3, 3]); gctx.beginPath();
  gctx.moveTo(0, y(_best)); gctx.lineTo(W, y(_best)); gctx.stroke(); gctx.setLineDash([]);
  gctx.strokeStyle = "rgba(159,198,255,.45)"; gctx.lineWidth = 1; gctx.beginPath();
  _history.forEach((v, i) => i ? gctx.lineTo(x(i), y(v)) : gctx.moveTo(x(i), y(v))); gctx.stroke();
  gctx.strokeStyle = "#9fc6ff"; gctx.lineWidth = 2; gctx.beginPath();
  _history.forEach((v, i) => {
    const m = average(_history.slice(Math.max(0, i - SMOOTH + 1), i + 1));
    i ? gctx.lineTo(x(i), y(m)) : gctx.moveTo(x(i), y(m));
  });
  gctx.stroke(); gctx.lineWidth = 1;
}

function reset() {
  _history = []; _best = 0;
  $("focusVal").textContent = $("focusBest").textContent = "–";
  $("focusBar").style.width = "0";
  gctx.clearRect(0, 0, graph.width, graph.height);
}

function cycleZoom() {
  _zoomIdx = (_zoomIdx + 1) % LOUPE_ZOOMS.length;
  $("focusZoom").textContent = "×" + LOUPE_ZOOMS[_zoomIdx];
  onFrame();
}

// =================================================== inicialización (inline)
$("tFocus").onclick = () => setOn(!isOn());
$("focusReset").onclick = reset;
$("focusZoom").onclick = cycleZoom;
window.addEventListener("resize", placeBox);
