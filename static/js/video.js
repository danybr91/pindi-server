// Vídeo en vivo, zoom/retícula/pantalla completa, filtros de vista e histograma.
import { $, sleep, store } from "./util.js";

// ------------------------------------------------------------------ vídeo
// Long-polling de /stream/frame?next=1: el servidor responde con el siguiente
// frame nuevo, así que se pide uno tras otro sin duplicados.
// Antes se pedía un frame en cada requestAnimationFrame (~60 peticiones/s con
// una cámara de 10 fps) y se pintaba en un <canvas> estirado (imagen
// deformada). Ahora hay una petición por frame real y un <img> con
// object-fit: contain, que el navegador decodifica y escala por hardware.
const view = $("view");
let _videoOn = false, _videoGen = 0, _frameTimes = [];

async function videoLoop(gen) {
  while (_videoOn && gen === _videoGen) {
    try {
      const resp = await fetch("/stream/frame?next=1", { cache: "no-store" });
      if (resp.status !== 200) { await sleep(500); continue; }
      // blob: URL local; se libera (revokeObjectURL) al pintar el siguiente,
      // si no cada frame de ~150 KB se quedaría en memoria.
      const url = URL.createObjectURL(await resp.blob());
      if (!_videoOn || gen !== _videoGen) { URL.revokeObjectURL(url); break; }
      const old = view.src;
      view.src = url;
      // Espera a que el frame esté decodificado antes de liberar el anterior:
      // así no hay parpadeo entre frames.
      await view.decode().catch(() => {});
      if (old) URL.revokeObjectURL(old);
      const now = performance.now();
      _frameTimes.push(now);
      while (_frameTimes.length && now - _frameTimes[0] > 3000) _frameTimes.shift();
    } catch (e) {
      await sleep(1000);
    }
  }
}
// _videoGen identifica el bucle vigente: si se para y se vuelve a arrancar
// rápido, el bucle viejo lo detecta y termina (no quedan dos pidiendo frames).
function startVideo() {
  if (_videoOn) return;
  _videoOn = true; _frameTimes = [];
  $("stageMsg").style.display = "none";
  videoLoop(++_videoGen);
}
function stopVideo() {
  _videoOn = false;
  if (view.src) URL.revokeObjectURL(view.src);
  view.removeAttribute("src");
  $("stageMsg").style.display = "";
}
function clientFps() {
  const n = _frameTimes.length;
  return n > 1 ? (n - 1) * 1000 / (_frameTimes[n - 1] - _frameTimes[0]) : 0;
}

// Estado de la cámara → vídeo y superposiciones (fps, resolución, mensaje).
export function update(cam) {
  const wantVideo = cam.connected && cam.streaming;
  if (wantVideo !== _videoOn) { if (wantVideo) startVideo(); else stopVideo(); }
  const info = [];
  if (wantVideo) {
    info.push(clientFps().toFixed(1) + " fps");
    if (view.naturalWidth) info.push(view.naturalWidth + "×" + view.naturalHeight);
    if (cam.frame_age != null) info.push("frame " + cam.frame_age.toFixed(1) + " s");
  }
  if (cam.connected && cam.sensor_temperature != null) info.push(cam.sensor_temperature.toFixed(1) + " °C");
  $("info").textContent = info.join(" · ");
  $("info").style.display = info.length ? "" : "none";
  $("drvMsg").textContent = cam.connected ? (cam.message || "") : "";
}

// --------------------------------------------------- zoom / retícula / pantalla
const stage = $("stage"), viewport = $("viewport");
let zoom = 1, panX = 0, panY = 0;
function applyZoom() {
  if (zoom <= 1) { zoom = 1; panX = panY = 0; }
  viewport.style.transform = "translate(" + panX + "px," + panY + "px) scale(" + zoom + ")";
  $("zReset").textContent = zoom === 1 ? "1:1" : zoom.toFixed(1) + "×";
}
$("zIn").onclick = () => { zoom = Math.min(16, zoom * 1.5); panX *= 1.5; panY *= 1.5; applyZoom(); };
$("zOut").onclick = () => { zoom /= 1.5; panX /= 1.5; panY /= 1.5; applyZoom(); };
$("zReset").onclick = () => { zoom = 1; applyZoom(); };
stage.addEventListener("wheel", e => {
  e.preventDefault();
  const f = e.deltaY < 0 ? 1.2 : 1 / 1.2;
  zoom = Math.min(16, zoom * f); panX *= f; panY *= f; applyZoom();
}, { passive: false });
let _drag = null;
stage.addEventListener("pointerdown", e => {
  if (zoom <= 1 || e.target.closest("#tools")) return;
  _drag = { x: e.clientX - panX, y: e.clientY - panY }; stage.setPointerCapture(e.pointerId);
});
stage.addEventListener("pointermove", e => { if (_drag) { panX = e.clientX - _drag.x; panY = e.clientY - _drag.y; applyZoom(); } });
stage.addEventListener("pointerup", () => _drag = null);
function setStageClass(cls, btn, key, on) {
  stage.classList.toggle(cls, on); btn.classList.toggle("active", on); store.set(key, on);
}
$("tReticle").onclick = () => setStageClass("reticle", $("tReticle"), "reticle", !stage.classList.contains("reticle"));
$("tHisto").onclick = () => setStageClass("histo", $("tHisto"), "histo", !stage.classList.contains("histo"));
setStageClass("reticle", $("tReticle"), "reticle", store.get("reticle", false));
setStageClass("histo", $("tHisto"), "histo", store.get("histo", true));
$("tFull").onclick = () => document.fullscreenElement ? document.exitFullscreen() : stage.requestFullscreen().catch(() => {});

// ------------------------------------------------------- filtros de vista
// Niveles (negro/blanco) y gamma con un filtro SVG; brillo/contraste/saturación
// con filtros CSS. Solo cambian lo que se ve, no la imagen del servidor.
// Los aplica el navegador (en GPU) al <img>: no se procesa ningún píxel en
// JavaScript, así que no cuesta CPU aunque lleguen 10 frames por segundo.
// Niveles: salida = (entrada - negro) / (blanco - negro), una función lineal
// (slope/intercept) de feComponentTransfer.
const _VIEW = { vBlack: 0, vWhite: 1, vGamma: 1, vBright: 1, vContrast: 1, vSat: 1 };
let _bypass = false;
function applyFilters() {
  const b = +$("vBlack").value, w = Math.max(+$("vWhite").value, b + 0.002);
  const slope = 1 / (w - b);
  document.querySelectorAll("#levels feComponentTransfer:first-child > *")
    .forEach(f => { f.setAttribute("slope", slope); f.setAttribute("intercept", -b * slope); });
  document.querySelectorAll("#levels feComponentTransfer:last-child > *")
    .forEach(f => f.setAttribute("exponent", 1 / +$("vGamma").value));
  view.style.filter = _bypass ? "none" : "url(#levels) brightness(" + $("vBright").value +
    ") contrast(" + $("vContrast").value + ") saturate(" + $("vSat").value + ")";
  Object.keys(_VIEW).forEach(id => $(id + "V").textContent = Number($(id).value).toFixed(2));
}
function saveView() { const v = {}; Object.keys(_VIEW).forEach(id => v[id] = +$(id).value); store.set("view", v); }
Object.keys(_VIEW).forEach(id => $(id).oninput = () => { applyFilters(); saveView(); });
$("vReset").onclick = () => { Object.entries(_VIEW).forEach(([id, v]) => $(id).value = v); $("vAutoLive").checked = false; applyFilters(); saveView(); };
$("vBypass").onclick = () => {
  _bypass = !_bypass;
  $("vBypass").classList.toggle("active", _bypass);
  $("vBypass").title = _bypass ? "Activar filtros" : "Desactivar filtros";
  applyFilters();
};
Object.entries(store.get("view", {})).forEach(([id, v]) => { if ($(id)) $(id).value = v; });
applyFilters();

// --------------------------------------------------------------- histograma
const hcv = document.createElement("canvas"), hctx = hcv.getContext("2d", { willReadFrequently: true });
const hg = $("histo").getContext("2d");
let _hist = null;
// El histograma se calcula sobre una copia reducida a 200 px de ancho y cada
// 700 ms, no en cada frame: ~30 000 píxeles en vez de ~900 000 (1280x720) y
// sin frenar el vídeo. drawImage lee el frame original, sin los filtros CSS.
function computeHist() {
  if (!_videoOn || !view.naturalWidth) return null;
  const w = 200, h = Math.max(1, Math.round(200 * view.naturalHeight / view.naturalWidth));
  hcv.width = w; hcv.height = h;
  hctx.drawImage(view, 0, 0, w, h);
  const d = hctx.getImageData(0, 0, w, h).data, bins = new Uint32Array(256);
  // Luminancia con enteros (0,30·R + 0,59·G + 0,11·B escalado por 256): más
  // rápido que con decimales.
  for (let i = 0; i < d.length; i += 4) bins[(d[i] * 77 + d[i + 1] * 150 + d[i + 2] * 29) >> 8]++;
  return { bins, total: w * h };
}
function percentile(hist, p) {
  let acc = 0; const target = hist.total * p;
  for (let i = 0; i < 256; i++) { acc += hist.bins[i]; if (acc >= target) return i / 255; }
  return 1;
}
function drawHist() {
  const c = $("histo"), W = c.width, H = c.height;
  hg.clearRect(0, 0, W, H);
  if (!_hist) return;
  const max = Math.log1p(Math.max(..._hist.bins));
  hg.fillStyle = "#9fc6ff";
  for (let i = 0; i < 256; i++) {
    const v = Math.log1p(_hist.bins[i]) / max * (H - 4);
    hg.fillRect(i * W / 256, H - v, Math.ceil(W / 256), v);
  }
  hg.fillStyle = "#ff4d4d";
  hg.fillRect(+$("vBlack").value * W, 0, 1, H);
  hg.fillRect(+$("vWhite").value * W - 1, 0, 1, H);
}
// Auto-estirado: el negro en el percentil 0,5 % y el blanco en el 99,95 %, así
// unos pocos píxeles saturados (estrellas brillantes, píxeles calientes) no
// impiden estirar el fondo del cielo.
function autoStretch() {
  if (!_hist) return;
  const b = percentile(_hist, 0.005), w = Math.max(percentile(_hist, 0.9995), b + 0.02);
  $("vBlack").value = b; $("vWhite").value = w;
  applyFilters(); saveView();
}
$("vAuto").onclick = () => { _hist = computeHist(); autoStretch(); drawHist(); };
setInterval(() => {
  const needed = stage.classList.contains("histo") || $("vAutoLive").checked;
  _hist = needed ? computeHist() : null;
  if ($("vAutoLive").checked) autoStretch();
  drawHist();
}, 700);
