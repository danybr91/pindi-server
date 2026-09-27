// Pestaña Telescopio: cruceta con paro de seguridad, velocidad, tracking y goto.
import { $, api, act, deb, fillSelect, setBadge } from "./util.js";

// ======================================================= estado y constantes
// Paro de seguridad: mientras el botón está pulsado se repite /move; si el
// servidor deja de recibirlo (red caída, pestaña cerrada) para la montura. Debe
// ser bastante menor que PISERVER_TELESCOPE_MOTION_TIMEOUT (1 s por defecto).
const MOVE_HEARTBEAT_MS = 300;
// Posiciones del sistema solar: los planetas se mueven despacio.
const SOLAR_REFRESH_MS = 60000;
// Espera tras la última tecla antes de buscar en el catálogo.
const SEARCH_DEBOUNCE_MS = 250;

let _tel = null;
let _telDir = null, _telBeat = null;
// Objeto elegido en el goto y las coordenadas con que rellenó los campos: si
// no se han tocado, el goto lleva su nombre (ficha para los espectadores).
let _picked = null;

const fmtAlt = o => o.alt == null ? "" : o.alt.toFixed(0) + "°";

// =============================================================== API pública
export function telStopMove(sendStop = true) {
  if (_telBeat) { clearInterval(_telBeat); _telBeat = null; }
  if (_telDir && sendStop) api("POST", "/api/telescope/stop").catch(() => {});
  _telDir = null;
}

export function activate() { loadSolar(); }

export function update(s) {
  fillSelect($("telDevice"), s.devices.telescopes, s.devices.active_telescope);
  const tel = _tel = s.telescope;
  const pos = tel.position, slewing = !!(pos && pos.slewing);
  setBadge($("bTel"), !tel.connected ? "off" : slewing ? "busy" : "on",
           "Telescopio: " + (!tel.connected ? "apagado" : slewing ? "moviendo" : "conectado"));
  $("telConnect").textContent = tel.connected ? "Desconectar" : "Conectar";
  $("telConnect").classList.toggle("primary", !tel.connected);
  $("telTrack").textContent = tel.tracking === "On" ? "ON" : "OFF";
  $("telTrack").classList.toggle("active", tel.tracking === "On");
  if (tel.rate && tel.rate[0] && document.activeElement !== $("rate")) $("rate").value = tel.rate[0];
  const moving = tel.moving || [];
  // Parar solo tiene sentido si algo se mueve (goto o cruceta): en reposo se
  // apaga. _telDir cubre el instante antes de que el servidor lo confirme.
  $("telHalt").disabled = !tel.connected || !(slewing || moving.length || _telDir);
  document.querySelectorAll(".pad button[data-dir]").forEach(b =>
    b.classList.toggle("moving", moving.includes(b.dataset.dir)));
  $("cRa").textContent = pos ? pos.ra : "--";
  $("cDec").textContent = pos ? pos.dec : "--";
  $("cAlt").textContent = pos && pos.alt != null ? pos.alt.toFixed(1) + "°" : "--";
  $("cAz").textContent = pos && pos.az != null ? pos.az.toFixed(1) + "°" : "--";
  if (!$("telState").classList.contains("err"))
    $("telState").textContent = !tel.connected ? "" : (slewing ? "Goto en curso… " : "") + (tel.message || "");
  return !tel.connected ? "" : slewing || moving.length ? "Busy" : "Ok";
}

// ======================================================= funciones privadas
function telMove(dir) {
  telStopMove(false);
  _telDir = dir;
  $("telHalt").disabled = false;
  const send = () => api("POST", "/api/telescope/move", { dir }).catch(() => {});
  send(); _telBeat = setInterval(send, MOVE_HEARTBEAT_MS);
}

// ---- goto: coordenadas sexagesimales o decimales ----
function parseAngle(text) {
  const t = String(text).trim().replace(/[hdms°'"]/gi, " ").trim();
  if (!t) return NaN;
  const neg = t.startsWith("-");
  const parts = t.replace(/^[+-]/, "").trim().split(/[\s:]+/).map(Number);
  if (parts.some(isNaN)) return NaN;
  const v = parts[0] + (parts[1] || 0) / 60 + (parts[2] || 0) / 3600;
  return neg ? -v : v;
}
function fmtSexa(v, hours) {
  const sign = v < 0 ? "-" : (hours ? "" : "+"); v = Math.abs(v);
  let d = Math.floor(v), m = Math.floor((v - d) * 60), s = Math.round(((v - d) * 60 - m) * 60);
  if (s === 60) { s = 0; m++; } if (m === 60) { m = 0; d++; }
  return sign + String(d).padStart(2, "0") + ":" + String(m).padStart(2, "0") + ":" + String(s).padStart(2, "0");
}

// ---- objetos: sistema solar y catálogo, sin conexión (src/skydata/) ----
// El servidor da AR/Dec de la fecha, listas para la montura (precesión y, en la
// Luna, paralaje incluidas). Al elegir un objeto se rellenan los campos.
function describe(o) {
  const parts = [o.type];
  if (o.mag != null) parts.push("mag " + o.mag);
  if (o.diameter != null) parts.push(o.diameter >= 60 ? (o.diameter / 60).toFixed(1) + "′" : o.diameter + "″");
  if (o.illuminated != null && o.body !== "sun") parts.push(Math.round(o.illuminated * 100) + " % iluminado");
  if (o.alt != null) parts.push("alt " + fmtAlt(o) + (o.alt < 0 ? " (bajo el horizonte)" : ""));
  return parts.join(" · ");
}
function selectObject(o) {
  if (o.body === "sun" && !confirm("⚠ Apuntar al Sol sin un filtro solar homologado delante del tubo " +
      "destruye la cámara y puede causar ceguera. ¿Continuar?")) return;
  $("gotoRa").value = fmtSexa(o.ra, true); $("gotoDec").value = fmtSexa(o.dec, false);
  _picked = { name: o.name, ra: $("gotoRa").value, dec: $("gotoDec").value };
  $("gotoInfo").textContent = o.name + " · " + describe(o);
  $("recLabel").value = o.name;  // nombre de las grabaciones de este objeto
  $("gotoInfo").classList.toggle("err", o.alt != null && o.alt < 0);
  $("gotoMsg").textContent = "";
}
function renderSolar(list) {
  const bar = $("solarBar"); bar.innerHTML = "";
  list.forEach(o => {
    const b = document.createElement("button");
    b.textContent = (o.body === "sun" ? "⚠ " : "") + o.name + (o.alt != null ? " " + fmtAlt(o) : "");
    b.title = describe(o);
    b.classList.toggle("low", o.alt != null && o.alt < 0);
    b.onclick = () => selectObject(o);
    bar.appendChild(b);
  });
}
async function loadSolar() {
  if ($("tab-telescope").hidden) return;
  try { renderSolar((await api("GET", "/api/sky/solar-system")).results); } catch (e) {}
}
function renderSearch(res) {
  const box = $("gotoResults");
  box.innerHTML = "";
  if (!res.length) { box.innerHTML = "<div class='low'>Sin resultados</div>"; return; }
  res.forEach(o => {
    const d = document.createElement("div");
    d.innerHTML = "<span></span><span class='grow'></span><span></span>";
    d.children[0].textContent = o.name + (o.names && o.names[1] ? " · " + o.names.slice(1, 3).join(", ") : "");
    d.children[1].textContent = o.type;
    d.children[2].textContent = fmtAlt(o);
    d.classList.toggle("low", o.alt != null && o.alt < 0);
    d.onclick = () => { selectObject(o); box.innerHTML = ""; $("gotoSearch").value = o.name; };
    box.appendChild(d);
  });
}

// =================================================== inicialización (inline)
// ---- cruceta ----
document.querySelectorAll(".pad button[data-dir]").forEach(btn => {
  btn.addEventListener("pointerdown", e => {
    e.preventDefault();
    try { btn.setPointerCapture(e.pointerId); } catch (err) {}  // soltar fuera del botón también para
    telMove(btn.dataset.dir);
  });
  ["pointerup", "pointercancel", "lostpointercapture"].forEach(ev => btn.addEventListener(ev, () => telStopMove()));
  btn.addEventListener("contextmenu", e => e.preventDefault());
});
window.addEventListener("blur", () => telStopMove());
document.addEventListener("visibilitychange", () => { if (document.hidden) telStopMove(); });

// ---- conexión, velocidad y tracking ----
$("telConnect").onclick = act(async function() {
  this.disabled = true;
  try { await api("POST", "/api/telescope/" + (_tel && _tel.connected ? "disconnect" : "connect")); }
  finally { this.disabled = false; }
}, $("telState"));
$("telHalt").onclick = () => { telStopMove(false); api("POST", "/api/telescope/abort").catch(() => {}); };
$("rate").onchange = () => api("POST", "/api/telescope/rate", { rate: $("rate").value }).catch(() => {});
$("telTrack").onclick = () => api("POST", "/api/telescope/tracking", { on: !(_tel && _tel.tracking === "On") }).catch(() => {});
$("telDevice").onchange = act(async function() { await api("POST", "/api/telescope/device", { device: this.value }); }, $("telState"));

// ---- goto ----
setInterval(loadSolar, SOLAR_REFRESH_MS);
$("gotoSearch").oninput = deb(async () => {
  const q = $("gotoSearch").value.trim();
  if (!q) { $("gotoResults").innerHTML = ""; return; }
  let res = [];
  try { res = (await api("GET", "/api/sky/search?q=" + encodeURIComponent(q))).results; } catch (e) {}
  renderSearch(res);
}, SEARCH_DEBOUNCE_MS);
$("gotoBtn").onclick = act(async () => {
  const ra = parseAngle($("gotoRa").value), dec = parseAngle($("gotoDec").value);
  if (!(ra >= 0 && ra < 24) || !(dec >= -90 && dec <= 90)) throw new Error("RA 0–24 h y DEC ±90° (decimal o HH:MM:SS)");
  const name = _picked && _picked.ra === $("gotoRa").value && _picked.dec === $("gotoDec").value
    ? _picked.name : undefined;
  await api("POST", "/api/telescope/goto", { ra, dec, name });
  $("gotoMsg").textContent = "Goto enviado";
}, $("gotoMsg"));
