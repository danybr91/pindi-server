// Vídeo en vivo, zoom/retícula/pantalla completa, filtros de vista e histograma.
import { $, api, sleep, store } from "./util.js";
import * as exposure from "./exposure.js";

// ======================================================= estado y constantes
// ---- vídeo ----
const view = $("view");
let _videoOn = false, _videoGen = 0, _frameTimes = [];

// ---- zoom / retícula / pantalla ----
const stage = $("stage"), viewport = $("viewport");
let zoom = 1, panX = 0, panY = 0;
let _drag = null;

// ---- recorte (ROI) ----
let _roi = null;

// ---- filtros de vista ----
const _VIEW = { vBlack: 0, vWhite: 1, vGamma: 1, vBright: 1, vContrast: 1, vSat: 1 };
let _bypass = false;

// ---- histograma ----
const hcv = document.createElement("canvas"), hctx = hcv.getContext("2d", { willReadFrequently: true });
const hg = $("histo").getContext("2d");
let _hist = null;

// ---- enfoque ----
const fcv = document.createElement("canvas"), fctx = fcv.getContext("2d", { willReadFrequently: true });
let _bestFocus = 0, _focusTimer = null;

// =============================================================== API pública
// Estado de la cámara → vídeo y superposiciones (fps, resolución, mensaje).
export function update(cam, recording) {
  exposure.setState(cam, recording);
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
  const sf = cam.stream_frame;
  $("tRoiReset").hidden = !(sf && (sf.width < sf.max_width || sf.height < sf.max_height));
  $("tRoi").hidden = !sf;
}

// ======================================================= funciones privadas
// ---- vídeo ----
// Long-polling de /stream/frame?next=1: el servidor responde con el siguiente
// frame nuevo, así que se pide uno tras otro sin duplicados (una petición por
// frame real). Se pinta en un <img> con object-fit: contain, que el navegador
// decodifica y escala por hardware sin deformar la imagen.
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

// ---- zoom / retícula / pantalla ----
function applyZoom() {
  if (zoom <= 1) { zoom = 1; panX = panY = 0; }
  viewport.style.transform = "translate(" + panX + "px," + panY + "px) scale(" + zoom + ")";
  $("zReset").textContent = zoom === 1 ? "1:1" : zoom.toFixed(1) + "×";
}
function setStageClass(cls, btn, key, on) {
  stage.classList.toggle(cls, on); btn.classList.toggle("active", on); store.set(key, on);
}

// ---- recorte (ROI) ----
// Se arrastra un rectángulo sobre la imagen y el servidor recorta el stream
// del driver (CCD_STREAM_FRAME): menos datos por frame y, según la cámara,
// más fps. Se manda en fracciones del frame visible; el servidor lo pasa a
// píxeles del sensor.
function imageRect() {
  // Zona que ocupa la imagen dentro del <img> (object-fit: contain), ya con el zoom.
  const r = view.getBoundingClientRect(), s = Math.min(r.width / view.naturalWidth, r.height / view.naturalHeight);
  const w = view.naturalWidth * s, h = view.naturalHeight * s;
  return { left: r.left + (r.width - w) / 2, top: r.top + (r.height - h) / 2, width: w, height: h };
}
function roiStart(e) {
  if (e.target.closest("#tools, #meters") || !view.naturalWidth) return;
  _roi = { x: e.clientX, y: e.clientY };
  try { stage.setPointerCapture(e.pointerId); } catch (err) {}  // seguir el arrastre fuera del vídeo
  roiDraw(e);
  $("roiBox").style.display = "block";
}
function roiDraw(e) {
  const s = stage.getBoundingClientRect(), b = $("roiBox").style;
  b.left = Math.min(_roi.x, e.clientX) - s.left + "px"; b.top = Math.min(_roi.y, e.clientY) - s.top + "px";
  b.width = Math.abs(e.clientX - _roi.x) + "px"; b.height = Math.abs(e.clientY - _roi.y) + "px";
}
function roiEnd(e) {
  const img = imageRect();
  const x0 = (Math.min(_roi.x, e.clientX) - img.left) / img.width, y0 = (Math.min(_roi.y, e.clientY) - img.top) / img.height;
  const w = Math.abs(e.clientX - _roi.x) / img.width, h = Math.abs(e.clientY - _roi.y) / img.height;
  _roi = null; $("roiBox").style.display = "none"; setRoiMode(false);
  if (w < 0.02 || h < 0.02) return;  // un clic sin arrastrar: nada
  zoom = 1; applyZoom();
  api("POST", "/api/camera/roi", { x: x0, y: y0, width: w, height: h }).catch(err => alert("Recorte: " + err.message));
}
function setRoiMode(on) { stage.classList.toggle("roi", on); $("tRoi").classList.toggle("active", on); }

// ---- filtros de vista ----
// Niveles (negro/blanco) y gamma con un filtro SVG; brillo/contraste/saturación
// con filtros CSS. Solo cambian lo que se ve, no la imagen del servidor.
// Los aplica el navegador (en GPU) al <img>: no se procesa ningún píxel en
// JavaScript, así que no cuesta CPU aunque lleguen 10 frames por segundo.
// Niveles: salida = (entrada - negro) / (blanco - negro), una función lineal
// (slope/intercept) de feComponentTransfer.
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
// Auto-estirado: el negro en el percentil 0,5 % y el blanco en el 99,95 %, así
// unos pocos píxeles saturados (estrellas brillantes, píxeles calientes) no
// impiden estirar el fondo del cielo.
function autoStretch() {
  if (!_hist) return;
  const b = percentile(_hist, 0.005), w = Math.max(percentile(_hist, 0.9995), b + 0.02);
  $("vBlack").value = b; $("vWhite").value = w;
  applyFilters(); saveView();
}

// ---- histograma ----
// El histograma se calcula sobre una copia reducida a 200 px de ancho y cada
// 700 ms, no en cada frame: ~30 000 píxeles en vez de ~900 000 (1280x720) y
// sin frenar el vídeo. drawImage lee el frame original, sin los filtros CSS.
function computeHist() {
  if (!_videoOn || !view.naturalWidth) return null;
  const w = 200, h = Math.max(1, Math.round(200 * view.naturalHeight / view.naturalWidth));
  hcv.width = w; hcv.height = h;
  // Sin suavizado: cada muestra es un píxel real. Promediando, un planeta
  // quemado de pocos píxeles se diluiría y no se vería saturado.
  hctx.imageSmoothingEnabled = false;
  hctx.drawImage(view, 0, 0, w, h);
  const d = hctx.getImageData(0, 0, w, h).data, bins = new Uint32Array(256), peak = new Uint32Array(256);
  let saturated = 0;
  // Luminancia con enteros (0,30·R + 0,59·G + 0,11·B escalado por 256): más
  // rápido que con decimales. Saturado: algún canal a tope (>= 250, el JPEG
  // no deja siempre el 255 exacto); ahí se pierde el detalle.
  for (let i = 0; i < d.length; i += 4) {
    bins[(d[i] * 77 + d[i + 1] * 150 + d[i + 2] * 29) >> 8]++;
    // Canal más alto (para el exposímetro): lo que se quema primero.
    const m = Math.max(d[i], d[i + 1], d[i + 2]);
    peak[m]++;
    if (m >= 250) saturated++;
  }
  return { bins, peak, total: w * h, saturated };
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
  // Aviso de saturación: con píxeles quemados hay que bajar exposición o gain.
  const pct = _hist.saturated * 100 / _hist.total;
  hg.font = "11px ui-monospace, monospace";
  hg.fillStyle = pct > 0 ? "#ff4d4d" : "#9fc6ff";
  hg.fillText(pct > 0 ? "saturado " + (pct < 0.1 ? "<0,1" : pct.toFixed(1)) + " %" : "sin saturar", 4, 12);
}
function refreshHist() {
  const metering = stage.classList.contains("exposure");
  const needed = metering || stage.classList.contains("histo") || $("vAutoLive").checked;
  _hist = needed ? computeHist() : null;
  if ($("vAutoLive").checked) autoStretch();
  if (metering) exposure.update(_hist);
  drawHist();
}
function setExposureMeter(on) {
  stage.classList.toggle("exposure", on); $("tExp").classList.toggle("active", on);
  if (!on) exposure.setAuto(false);  // oculto no debe seguir cambiando la exposición
}

// ---- enfoque ----
// Nitidez del centro de la imagen a resolución completa (256×256 px): media
// del cuadrado del gradiente (Tenengrad) dividida por el brillo medio, para que
// un cambio de brillo no parezca un cambio de enfoque. Solo tiene sentido
// comparado: se enfoca buscando el máximo, que se muestra como referencia.
function focusMetric() {
  if (!_videoOn || !view.naturalWidth) return null;
  const s = Math.min(256, view.naturalWidth, view.naturalHeight);
  fcv.width = fcv.height = s;
  fctx.drawImage(view, (view.naturalWidth - s) / 2, (view.naturalHeight - s) / 2, s, s, 0, 0, s, s);
  const d = fctx.getImageData(0, 0, s, s).data, lum = new Float32Array(s * s);
  let sum = 0;
  for (let i = 0, p = 0; p < lum.length; i += 4, p++) { lum[p] = d[i] * 0.3 + d[i + 1] * 0.59 + d[i + 2] * 0.11; sum += lum[p]; }
  let g = 0;
  for (let y = 1; y < s - 1; y++) for (let x = 1; x < s - 1; x++) {
    const p = y * s + x, gx = lum[p + 1] - lum[p - 1], gy = lum[p + s] - lum[p - s];
    g += gx * gx + gy * gy;
  }
  return g / ((s - 2) * (s - 2)) / (sum / lum.length + 1);
}
function updateFocus() {
  const v = focusMetric();
  if (v == null) { $("focusOvl").textContent = "Enfoque: sin imagen"; return; }
  _bestFocus = Math.max(_bestFocus, v);
  const pct = _bestFocus ? v / _bestFocus : 0;
  $("focusVal").textContent = v.toFixed(1);
  $("focusBest").textContent = _bestFocus.toFixed(1);
  $("focusBar").style.width = (pct * 100).toFixed(0) + "%";
  $("focusBar").style.background = pct > 0.95 ? "var(--ok)" : pct > 0.8 ? "var(--warn)" : "var(--bad)";
}
function setFocus(on) {
  stage.classList.toggle("focus", on); $("tFocus").classList.toggle("active", on);
  clearInterval(_focusTimer); _focusTimer = on ? setInterval(updateFocus, 300) : null;
  _bestFocus = 0;
}

// =================================================== inicialización (inline)
// ---- zoom / retícula / pantalla ----
$("zIn").onclick = () => { zoom = Math.min(16, zoom * 1.5); panX *= 1.5; panY *= 1.5; applyZoom(); };
$("zOut").onclick = () => { zoom /= 1.5; panX /= 1.5; panY /= 1.5; applyZoom(); };
$("zReset").onclick = () => { zoom = 1; applyZoom(); };
stage.addEventListener("wheel", e => {
  e.preventDefault();
  const f = e.deltaY < 0 ? 1.2 : 1 / 1.2;
  zoom = Math.min(16, zoom * f); panX *= f; panY *= f; applyZoom();
}, { passive: false });
// El arrastre sobre la imagen recorta (modo ROI) o desplaza (con zoom).
stage.addEventListener("pointerdown", e => {
  if (stage.classList.contains("roi")) return roiStart(e);
  if (zoom <= 1 || e.target.closest("#tools, #meters")) return;
  _drag = { x: e.clientX - panX, y: e.clientY - panY }; stage.setPointerCapture(e.pointerId);
});
stage.addEventListener("pointermove", e => {
  if (_roi) roiDraw(e);
  else if (_drag) { panX = e.clientX - _drag.x; panY = e.clientY - _drag.y; applyZoom(); }
});
stage.addEventListener("pointerup", e => {
  if (_roi) roiEnd(e);
  _drag = null;
});
$("tReticle").onclick = () => setStageClass("reticle", $("tReticle"), "reticle", !stage.classList.contains("reticle"));
$("tHisto").onclick = () => setStageClass("histo", $("tHisto"), "histo", !stage.classList.contains("histo"));
setStageClass("reticle", $("tReticle"), "reticle", store.get("reticle", false));
setStageClass("histo", $("tHisto"), "histo", store.get("histo", true));
$("tFull").onclick = () => document.fullscreenElement ? document.exitFullscreen() : stage.requestFullscreen().catch(() => {});

// ---- recorte (ROI) ----
$("tRoi").onclick = () => setRoiMode(!stage.classList.contains("roi"));
$("tRoiReset").onclick = () => api("POST", "/api/camera/roi", {}).catch(err => alert("Recorte: " + err.message));

// ---- filtros de vista ----
Object.keys(_VIEW).forEach(id => $(id).oninput = () => { applyFilters(); saveView(); });
$("vReset").onclick = () => { Object.entries(_VIEW).forEach(([id, v]) => $(id).value = v); $("vAutoLive").checked = false; applyFilters(); saveView(); };
$("vBypass").onclick = () => {
  _bypass = !_bypass;
  $("vBypass").classList.toggle("active", _bypass);
  $("vBypass").title = _bypass ? "Activar filtros" : "Desactivar filtros";
  applyFilters();
};
$("vAuto").onclick = () => { _hist = computeHist(); autoStretch(); drawHist(); };
Object.entries(store.get("view", {})).forEach(([id, v]) => { if ($(id)) $(id).value = v; });
applyFilters();

// ---- histograma y enfoque ----
setInterval(refreshHist, 700);
$("tFocus").onclick = () => setFocus(!stage.classList.contains("focus"));
$("tExp").onclick = () => setExposureMeter(!stage.classList.contains("exposure"));
$("focusReset").onclick = () => { _bestFocus = 0; };
