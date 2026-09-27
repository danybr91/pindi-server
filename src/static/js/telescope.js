// Pestaña Telescopio: cruceta con paro de seguridad, velocidad, tracking y goto.
import { $, api, act, fillSelect, setBadge } from "./util.js";

let _tel = null;

// Paro de seguridad: mientras el botón está pulsado se repite /move cada 300 ms;
// si el servidor deja de recibirlo (red caída, pestaña cerrada) para la montura.
let _telDir = null, _telBeat = null;
function telMove(dir) {
  telStopMove(false);
  _telDir = dir;
  const send = () => api("POST", "/api/telescope/move", { dir }).catch(() => {});
  send(); _telBeat = setInterval(send, 300);
}
export function telStopMove(sendStop = true) {
  if (_telBeat) { clearInterval(_telBeat); _telBeat = null; }
  if (_telDir && sendStop) api("POST", "/api/telescope/stop").catch(() => {});
  _telDir = null;
}
document.querySelectorAll(".pad button[data-dir]").forEach(btn => {
  btn.addEventListener("pointerdown", e => { e.preventDefault(); btn.setPointerCapture(e.pointerId); telMove(btn.dataset.dir); });
  ["pointerup", "pointercancel", "lostpointercapture"].forEach(ev => btn.addEventListener(ev, () => telStopMove()));
  btn.addEventListener("contextmenu", e => e.preventDefault());
});
window.addEventListener("blur", () => telStopMove());
document.addEventListener("visibilitychange", () => { if (document.hidden) telStopMove(); });

$("telConnect").onclick = act(async function() {
  this.disabled = true;
  try { await api("POST", "/api/telescope/" + (_tel && _tel.connected ? "disconnect" : "connect")); }
  finally { this.disabled = false; }
}, $("telState"));
$("telStop").onclick = () => { telStopMove(false); api("POST", "/api/telescope/stop").catch(() => {}); };
$("telAbort").onclick = () => api("POST", "/api/telescope/abort").catch(() => {});
$("rate").onchange = () => api("POST", "/api/telescope/rate", { rate: $("rate").value }).catch(() => {});
$("telTrack").onclick = () => api("POST", "/api/telescope/tracking", { on: !(_tel && _tel.tracking === "On") }).catch(() => {});
$("telDevice").onchange = act(async function() { await api("POST", "/api/telescope/device", { device: this.value }); }, $("telState"));

// ---- goto: sexagesimal o decimal, y catálogo de objetos (J2000) ----
function parseAngle(text) {
  const t = String(text).trim().replace(/[hdms°'"]/gi, " ").trim();
  if (!t) return NaN;
  const neg = t.startsWith("-");
  const parts = t.replace(/^[+-]/, "").trim().split(/[\s:]+/).map(Number);
  if (parts.some(isNaN)) return NaN;
  const v = parts[0] + (parts[1] || 0) / 60 + (parts[2] || 0) / 3600;
  return neg ? -v : v;
}
const CATALOG = [
  ["M1 Nebulosa del Cangrejo", 5.5755, 22.015], ["M3 Cúmulo globular", 13.7034, 28.377],
  ["M8 Nebulosa de la Laguna", 18.0605, -24.387], ["M13 Cúmulo de Hércules", 16.6948, 36.461],
  ["M16 Nebulosa del Águila", 18.3129, -13.791], ["M17 Nebulosa Omega", 18.3471, -16.172],
  ["M20 Nebulosa Trífida", 18.0433, -23.030], ["M22 Cúmulo globular", 18.6066, -23.905],
  ["M27 Nebulosa Dumbbell", 19.9934, 22.721], ["M31 Galaxia de Andrómeda", 0.7123, 41.269],
  ["M33 Galaxia del Triángulo", 1.5641, 30.660], ["M35 Cúmulo abierto", 6.1483, 24.333],
  ["M42 Nebulosa de Orión", 5.5881, -5.391], ["M44 El Pesebre", 8.6700, 19.667],
  ["M45 Pléyades", 3.7833, 24.117], ["M51 Galaxia del Remolino", 13.4983, 47.195],
  ["M57 Nebulosa del Anillo", 18.8932, 33.029], ["M81 Galaxia de Bode", 9.9259, 69.065],
  ["M82 Galaxia del Cigarro", 9.9319, 69.680], ["M92 Cúmulo globular", 17.2854, 43.136],
  ["M97 Nebulosa del Búho", 11.2466, 55.019], ["M101 Galaxia del Molinete", 14.0535, 54.349],
  ["M104 Galaxia del Sombrero", 12.6664, -11.623], ["NGC 869/884 Doble cúmulo", 2.3192, 57.133],
  ["Albireo", 19.5120, 27.960], ["Aldebarán", 4.5987, 16.509], ["Altair", 19.8464, 8.868],
  ["Antares", 16.4901, -26.432], ["Arturo", 14.2610, 19.182], ["Betelgeuse", 5.9195, 7.407],
  ["Capella", 5.2782, 45.998], ["Deneb", 20.6905, 45.280], ["Espiga", 13.4199, -11.161],
  ["Mizar", 13.3988, 54.925], ["Polaris", 2.5303, 89.264], ["Pólux", 7.7553, 28.026],
  ["Proción", 7.6550, 5.225], ["Régulo", 10.1395, 11.967], ["Rigel", 5.2423, -8.202],
  ["Sirio", 6.7525, -16.716], ["Vega", 18.6156, 38.784],
];
// La montura trabaja en coordenadas de la fecha (EOD): precesión aproximada desde J2000.
function precess(raH, decD) {
  const years = (Date.now() - Date.UTC(2000, 0, 1, 12)) / 31557600000;
  const ra = raH * Math.PI / 12, dec = decD * Math.PI / 180;
  const dRaSec = (3.075 + 1.336 * Math.sin(ra) * Math.tan(dec)) * years;
  const dDecArcsec = 20.04 * Math.cos(ra) * years;
  return [((raH + dRaSec / 3600) % 24 + 24) % 24, Math.max(-90, Math.min(90, decD + dDecArcsec / 3600))];
}
function fmtSexa(v, hours) {
  const sign = v < 0 ? "-" : (hours ? "" : "+"); v = Math.abs(v);
  let d = Math.floor(v), m = Math.floor((v - d) * 60), s = Math.round(((v - d) * 60 - m) * 60);
  if (s === 60) { s = 0; m++; } if (m === 60) { m = 0; d++; }
  return sign + String(d).padStart(2, "0") + ":" + String(m).padStart(2, "0") + ":" + String(s).padStart(2, "0");
}
CATALOG.forEach(([name], i) => $("gotoObj").add(new Option(name, i)));
$("gotoObj").onchange = () => {
  if ($("gotoObj").value === "") return;
  const [, ra, dec] = CATALOG[+$("gotoObj").value];
  const [r, d] = precess(ra, dec);
  $("gotoRa").value = fmtSexa(r, true); $("gotoDec").value = fmtSexa(d, false);
};
$("gotoBtn").onclick = act(async () => {
  const ra = parseAngle($("gotoRa").value), dec = parseAngle($("gotoDec").value);
  if (!(ra >= 0 && ra < 24) || !(dec >= -90 && dec <= 90)) throw new Error("RA 0–24 h y DEC ±90° (decimal o HH:MM:SS)");
  await api("POST", "/api/telescope/goto", { ra, dec });
  $("gotoMsg").textContent = "Goto enviado";
}, $("gotoMsg"));

// ------------------------------------------------------------------ estado
export function update(s) {
  fillSelect($("telDevice"), s.devices.telescopes, s.devices.active_telescope);
  const tel = _tel = s.telescope;
  const pos = tel.position, slewing = !!(pos && pos.slewing);
  setBadge($("bTel"), !tel.connected ? "off" : slewing ? "busy" : "on",
           "Telescopio: " + (!tel.connected ? "apagado" : slewing ? "moviendo" : "conectado"));
  $("telConnect").innerHTML = tel.connected ? "&#9209;" : "&#9654;";
  $("telConnect").title = tel.connected ? "Desconectar" : "Conectar";
  $("telTrack").textContent = tel.tracking === "On" ? "ON" : "OFF";
  $("telTrack").classList.toggle("active", tel.tracking === "On");
  if (tel.rate && tel.rate[0] && document.activeElement !== $("rate")) $("rate").value = tel.rate[0];
  const moving = tel.moving || [];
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
