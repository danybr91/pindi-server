// Página de espectadores (/ver): vídeo a pantalla completa y ficha del objeto
// que se está mirando, sin ningún control del equipo. Para divulgación: el
// público mira desde su móvil o en un proyector mientras el operador maneja.
import { $, api } from "./util.js";
import { playFrames } from "./frames.js";
import * as stack from "./stack.js";

// ======================================================= estado y constantes
// Estado cada 5 s en vez del canal SSE: la ficha cambia poco y así cada
// espectador ocupa un solo hilo del servidor (el del vídeo).
const POLL_MS = 5000;
const AU_KM = 149597870.7, LIGHT_S_PER_AU = 499.005;
const view = $("view");
// Identificador de esta página, para que el servidor cuente espectadores.
const _id = Math.random().toString(36).slice(2, 12);
let _stop = null, _targetName = null, _wakeLock = null;

// ======================================================= funciones privadas
async function poll() {
  try {
    const d = await api("GET", "/api/viewer?id=" + _id);
    setStreaming(d.streaming);
    showTarget(d.target);
  } catch (e) {
    setStreaming(false);
  }
}

function setStreaming(on) {
  if (on === !!_stop) return;
  if (on) { _stop = playFrames(view, () => stack.onFrame(view)); keepAwake(); }
  else { _stop(); _stop = null; }
  $("stageMsg").style.display = on ? "none" : "";
}

// En un proyector o una tablet, que la pantalla no se apague mientras se mira.
async function keepAwake() {
  try { if (!_wakeLock && navigator.wakeLock) _wakeLock = await navigator.wakeLock.request("screen"); } catch (e) {}
}

function showTarget(o) {
  $("card").hidden = !o;
  if (!o) { _targetName = null; return; }
  // Otro objeto: lo apilado era del anterior.
  if (o.name !== _targetName) { _targetName = o.name; if (stack.isOn()) stack.setOn(true); }
  $("cardName").textContent = o.name;
  $("cardType").textContent = o.type || "";
  $("cardInfo").textContent = details(o).join(" · ");
}

function num(v, digits) { return v.toLocaleString("es-ES", { maximumFractionDigits: digits }); }

// Datos para el público: tamaño aparente, fase, distancia (con lo que tarda
// la luz en llegar), brillo y altura sobre el horizonte.
function details(o) {
  const out = [];
  if (o.names && o.names.length > 1) out.push(o.names.slice(1, 3).join(", "));
  if (o.diameter != null) out.push("se ve de " + (o.diameter >= 60 ? num(o.diameter / 60, 1) + "′" : num(o.diameter, 0) + "″"));
  if (o.illuminated != null) out.push(num(o.illuminated * 100, 0) + " % iluminado");
  if (o.distance_au != null) {
    if (o.body === "moon") out.push("a " + num(Math.round(o.distance_au * AU_KM / 100) * 100, 0) + " km");
    else {
      const min = o.distance_au * LIGHT_S_PER_AU / 60;
      out.push("a " + num(o.distance_au, 2) + " UA · su luz tarda " +
               (min >= 60 ? num(min / 60, 1) + " h" : num(min, 0) + " min") + " en llegar");
    }
  }
  if (o.mag != null) out.push("magnitud " + num(o.mag, 1));
  if (o.size != null) out.push("tamaño " + num(o.size, 1) + "′");
  if (o.alt != null) out.push(o.alt < 0 ? "bajo el horizonte" : "a " + num(o.alt, 0) + "° sobre el horizonte");
  return out;
}

// =================================================== inicialización (inline)
$("tFull").onclick = () => document.fullscreenElement ? document.exitFullscreen()
  : document.documentElement.requestFullscreen().catch(() => {});
document.addEventListener("visibilitychange", () => { if (!document.hidden) { _wakeLock = null; if (_stop) keepAwake(); } });
poll();
setInterval(poll, POLL_MS);
