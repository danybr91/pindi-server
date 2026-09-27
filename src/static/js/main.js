// Punto de entrada: pestañas, grupos desplegables, modo nocturno y el canal de
// eventos que reparte el estado a cada pestaña.
import { $, api, serverLog, setBadge, store } from "./util.js";
import * as video from "./video.js";
import * as camera from "./camera.js";
import * as telescope from "./telescope.js";
import * as indi from "./indi.js";
import * as pinned from "./pinned.js";
import { appendLog, clearLog, scrollLog } from "./log.js";

// ======================================================= estado y constantes
const tabs = [...document.querySelectorAll("#tabs [role=tab]")];
const _groups = store.get("groups", {});

// ======================================================= funciones privadas
// ---- pestañas ----
// Solo se ve una sección a la vez: la cruceta del telescopio no queda debajo
// de todos los ajustes de la cámara. La pestaña elegida se recuerda.
function showTab(name) {
  if (!tabs.some(t => t.dataset.tab === name)) name = tabs[0].dataset.tab;
  tabs.forEach(t => {
    const on = t.dataset.tab === name;
    t.setAttribute("aria-selected", on);
    t.tabIndex = on ? 0 : -1;
    $("tab-" + t.dataset.tab).hidden = !on;
  });
  store.set("tab", name);
  // Soltar la cruceta si se cambia de pestaña con un botón pulsado.
  if (name !== "telescope") telescope.telStopMove();
  if (name === "indi") indi.loadDyn();
  if (name === "telescope") telescope.activate();
  if (name === "camera") pinned.refresh();
}

// ---- modo nocturno ----
function setNight(on) { document.documentElement.classList.toggle("night", on); $("nightBtn").classList.toggle("active", on); store.set("night", on); }

// ---- estado ----
function setTabDot(name, state) { $("tabDot-" + name).className = "dot " + state; }
function applyStatus(s) {
  setBadge($("bIndi"), s.indi_connected ? "on" : "off", "INDI: " + (s.indi_connected ? "conectado" : "sin conexión"));
  video.update(s.camera, s.recording, s.telescope);
  $("bView").textContent = "\u{1F441} Público" + (s.viewers ? " · " + s.viewers : "");
  $("bView").classList.toggle("on", s.viewers > 0);
  setTabDot("camera", camera.update(s));
  setTabDot("telescope", telescope.update(s));
}

// ---- canal de eventos (SSE) ----
// Un único canal empuja estado, log y grabaciones; sustituye a los sondeos.
// EventSource reconecta solo si se corta; al reconectar el servidor vuelve a
// mandar todo el log, por eso se vacía en onopen.
async function connectEvents() {
  try { await api("GET", "/api/camera/capture"); } catch (e) { if (/Token/.test(e.message)) return; }
  const es = new EventSource("/api/events");
  es.onopen = clearLog;
  es.addEventListener("status", e => applyStatus(JSON.parse(e.data)));
  es.addEventListener("log", e => { JSON.parse(e.data).lines.forEach(appendLog); scrollLog(); });
  es.addEventListener("recordings", e => camera.renderRecordings(JSON.parse(e.data).files));
  es.onerror = () => setBadge($("bIndi"), "off", "Web: reconectando…");
}

// =================================================== inicialización (inline)
// Errores de JavaScript al log del servidor (visibles en la ventana Log).
window.addEventListener("error", e => serverLog("ERROR", "JS: " + e.message + " (" + e.filename + ":" + e.lineno + ")"));

// ---- pestañas ----
tabs.forEach((t, i) => {
  t.onclick = () => showTab(t.dataset.tab);
  // Flechas para moverse entre pestañas (patrón de accesibilidad ARIA).
  t.onkeydown = e => {
    const d = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
    if (!d) return;
    const next = tabs[(i + d + tabs.length) % tabs.length];
    showTab(next.dataset.tab); next.focus();
  };
});
showTab(store.get("tab", "camera"));

// ---- grupos desplegables ----
// <details> nativos: se abren y cierran sin JS; aquí solo se recuerda el estado.
document.querySelectorAll("details.group[data-key]").forEach(d => {
  if (d.dataset.key in _groups) d.open = _groups[d.dataset.key];
  d.addEventListener("toggle", () => { _groups[d.dataset.key] = d.open; store.set("groups", _groups); });
});

// ---- modo nocturno ----
$("nightBtn").onclick = () => setNight(!document.documentElement.classList.contains("night"));
setNight(store.get("night", false));

// ---- canal de eventos y reloj ----
connectEvents();
setInterval(() => { $("clock").textContent = new Date().toLocaleTimeString("es-ES"); }, 1000);
