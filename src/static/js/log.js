// Ventana de log: líneas del servidor (por SSE), avisos y errores en color.
import { $ } from "./util.js";

// ======================================================= estado y constantes
let _unseen = 0, _inError = false;
const _logPre = $("logPre"), _logBody = $("logBody"), _LOG_TS_RE = /^\d{4}-\d{2}-\d{2} /;

// =============================================================== API pública
export function appendLog(line) {
  const isNew = _LOG_TS_RE.test(line);
  // Las líneas sin fecha (trazas de una excepción) heredan el color de la anterior.
  if (isNew) _inError = line.includes("| ERROR ");
  const span = document.createElement("span");
  if (_inError) span.className = "log-error";
  else if (line.includes("| WARNING ")) span.className = "log-warning";
  span.textContent = line.replace(/\n$/, "") + "\n";
  _logPre.appendChild(span);
  if (isNew && (line.includes("| ERROR ") || line.includes("| WARNING ")) && !$("logOverlay").classList.contains("open")) {
    _unseen++; $("logBadge").textContent = _unseen;
  }
  while (_logPre.childNodes.length > 3000) _logPre.removeChild(_logPre.firstChild);
}
export function scrollLog() { if ($("logAuto").checked) _logBody.scrollTop = _logBody.scrollHeight; }
export function clearLog() { _logPre.textContent = ""; }

// ======================================================= funciones privadas
function openLog() { $("logOverlay").classList.add("open"); _unseen = 0; $("logBadge").textContent = ""; scrollLog(); }
function closeLog() { $("logOverlay").classList.remove("open"); }

// =================================================== inicialización (inline)
$("logBtn").onclick = openLog;
$("logClose").onclick = closeLog;
$("logOverlay").onclick = e => { if (e.target === $("logOverlay")) closeLog(); };
$("logClear").onclick = () => { clearLog(); fetch("/api/logs/clear", { method: "POST" }).catch(() => {}); };
$("logFullscreen").onclick = () => window.open("/api/logs/raw", "_blank");
document.addEventListener("keydown", e => { if (e.key === "Escape") closeLog(); });
