// Pestaña Cámara: conexión, ajustes construidos desde INDI, capturas y grabación.
import { $, api, act, deb, fillSelect, fmtBytes, fmtDur, setBadge, store } from "./util.js";

// ======================================================= estado y constantes
let _cam = null;

// ---- controles de cámara construidos desde INDI ----
const _CAM_LABELS = { exposure: "Exp. captura", stream_exposure: "Exp. stream", gain: "Gain", offset: "Offset",
  temperature: "Temperatura", binning: "Binning", frame_type: "Tipo de frame" };
const _CAM_ORDER = ["exposure", "stream_exposure", "gain", "offset", "binning", "frame_type", "temperature"];
const _EXPOSURE_PRESETS = [0.001, 0.005, 0.01, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 30, 60, 120, 300];
const _camSig = {};

// ---- grabaciones ----
// Selección de archivos: se conserva aunque la lista se vuelva a pintar (el
// servidor la reenvía por SSE cada vez que cambia).
const _selected = new Set();
let _files = [];

// =============================================================== API pública
export function renderRecordings(files) {
  _files = files;
  const names = new Set(files.map(f => f.name));
  [..._selected].forEach(n => { if (!names.has(n)) _selected.delete(n); });
  const list = $("recList"); list.innerHTML = "";
  files.slice().sort((a, b) => b.mtime - a.mtime).forEach(f => {
    const d = document.createElement("div");
    d.innerHTML = "<input type='checkbox'><a download></a><span class='grow'></span><span></span>";
    const box = d.querySelector("input");
    box.checked = _selected.has(f.name);
    box.onchange = () => { if (box.checked) _selected.add(f.name); else _selected.delete(f.name); updateRecBar(); };
    const a = d.querySelector("a");
    a.href = "/recordings/" + encodeURIComponent(f.name); a.textContent = f.name;
    d.querySelector("span:not(.grow)").textContent = fmtBytes(f.size);
    list.appendChild(d);
  });
  $("recCount").textContent = files.length ? files.length : "";
  updateRecBar();
}

export function update(s) {
  fillSelect($("camDevice"), s.devices.cameras, s.devices.active_camera);
  const cam = _cam = s.camera;
  setBadge($("bCam"), cam.connected ? "on" : "off", "Cámara: " + (cam.connected ? "conectada" : "apagada"));
  $("camConnect").textContent = cam.connected ? "Desconectar" : "Conectar";
  $("camConnect").classList.toggle("primary", !cam.connected);
  $("camStream").classList.toggle("active", !!cam.streaming);
  $("camStream").disabled = !cam.connected;
  if (cam.connected) renderCamProps(cam.properties); else $("camProps").innerHTML = "";

  const cap = cam.capture || { state: "idle" };
  const exposing = cap.state === "exposing";
  $("camSnapshot").disabled = !cam.connected || exposing;
  $("capAbort").style.display = exposing ? "" : "none";
  $("capOvl").style.display = exposing ? "block" : "none";
  if (exposing) {
    const txt = cap.remaining > 0 ? "Exponiendo " + cap.exposure + " s · quedan " + cap.remaining.toFixed(1) + " s"
                                  : "Descargando imagen…";
    $("capOvl").textContent = "📸 " + txt; $("capMsg").textContent = txt; $("capMsg").classList.remove("err");
  } else if (cap.state === "done") { $("capMsg").textContent = "Guardada: " + cap.file; $("capMsg").classList.remove("err"); }
  else if (cap.state === "error") { $("capMsg").textContent = cap.error; $("capMsg").classList.add("err"); }

  const rec = s.recording || {};
  $("recStart").disabled = !!rec.recording || !cam.connected;
  $("recStop").disabled = !rec.recording;
  setBadge($("bRec"), rec.recording ? "off" : "", rec.recording ? "● Grabando · " + fmtDur(rec.duration) : "Grabación: inactiva");
  if (rec.recording) $("recDur").textContent = fmtDur(rec.duration) + (rec.limit ? " / " + fmtDur(rec.limit) : "") +
    " · " + rec.frames + " frames" + (rec.fps ? " · " + rec.fps + " fps" : "");
  $("recLimit").disabled = !!rec.recording;

  // Punto de estado en la pestaña: se ve desde cualquier otra pestaña.
  return !cam.connected ? "" : rec.recording || exposing ? "Busy" : "Ok";
}

// ======================================================= funciones privadas
// ---- controles de cámara construidos desde INDI ----
function sendCamProp(name, value) { return act(() => api("POST", "/api/camera/property", { name, value }), $("camErr"))(); }
function fmtNum(v, step) { return (+v).toFixed(step >= 1 ? 0 : 2); }

function camRow(name, info) {
  const row = document.createElement("div"); row.className = "row"; row.dataset.prop = name;
  const lbl = document.createElement("label"); lbl.textContent = _CAM_LABELS[name] || info.label || name;
  row.appendChild(lbl);
  if (info.options) {
    const sel = document.createElement("select"); sel.style.flex = "1";
    for (const [k, v] of Object.entries(info.options)) sel.add(new Option(v, k));
    sel.onchange = () => sendCamProp(name, sel.value);
    row.appendChild(sel);
  } else if (name.includes("exposure")) {
    // Número + valores rápidos: un slider lineal 0–3600 s no permite elegir 0,5 s.
    const inp = document.createElement("input"); inp.type = "number"; inp.step = "any"; inp.style.flex = "1";
    inp.min = info.min; if (info.max > info.min) inp.max = info.max;
    const sel = document.createElement("select"); sel.title = "Valores rápidos";
    sel.add(new Option("s", ""));
    _EXPOSURE_PRESETS.filter(p => p >= info.min && (info.max <= info.min || p <= info.max))
      .forEach(p => sel.add(new Option(p, p)));
    const send = () => { if (inp.value !== "") sendCamProp(name, parseFloat(inp.value)); };
    inp.onchange = send;
    sel.onchange = () => { if (sel.value) { inp.value = sel.value; send(); } sel.value = ""; };
    row.appendChild(inp); row.appendChild(sel);
  } else {
    const rng = document.createElement("input"); rng.type = "range";
    rng.min = info.min; rng.max = info.max; rng.step = info.step > 0 ? info.step : "any";
    const val = document.createElement("span"); val.className = "val";
    rng.oninput = () => val.textContent = fmtNum(rng.value, info.step);
    rng.onchange = deb(() => sendCamProp(name, parseFloat(rng.value)), 250);
    row.appendChild(rng); row.appendChild(val);
  }
  return row;
}
// Solo se reconstruye una fila si cambian sus límites u opciones; si no, se
// actualiza el valor. Y nunca el control que el usuario está tocando.
function renderCamProps(props) {
  const c = $("camProps");
  const names = Object.keys(props || {}).filter(n => !n.startsWith("resolution_"))
    .sort((a, b) => (_CAM_ORDER.indexOf(a) + 1 || 99) - (_CAM_ORDER.indexOf(b) + 1 || 99));
  for (const name of names) {
    const info = props[name];
    const sig = JSON.stringify([info.min, info.max, info.step, info.options]);
    let row = c.querySelector('[data-prop="' + name + '"]');
    if (!row || _camSig[name] !== sig) {
      const fresh = camRow(name, info);
      if (row) c.replaceChild(fresh, row); else c.appendChild(fresh);
      row = fresh; _camSig[name] = sig;
    }
    const inp = row.querySelector("input, select");
    if (document.activeElement === inp) continue;
    if (info.options) inp.value = (info.value && info.value[0]) || "";
    else if (inp.type === "number") inp.value = +(+info.value).toPrecision(6);
    else { inp.value = info.value; row.querySelector(".val").textContent = fmtNum(info.value, info.step); }
  }
  c.querySelectorAll("[data-prop]").forEach(r => { if (!names.includes(r.dataset.prop)) { r.remove(); delete _camSig[r.dataset.prop]; } });
}

// ---- grabaciones ----
function updateRecBar() {
  const n = _selected.size;
  $("recBar").hidden = !_files.length;
  $("recAll").checked = n > 0 && n === _files.length;
  $("recAll").indeterminate = n > 0 && n < _files.length;
  $("recSel").textContent = n ? n + " de " + _files.length : "";
  $("recZip").textContent = n ? "Descargar (" + n + ")" : "Descargar todo";
  $("recDel").disabled = !n;
  $("recDel").textContent = n ? "Borrar (" + n + ")" : "Borrar";
}

// =================================================== inicialización (inline)
// ---- conexión, vídeo y capturas ----
$("camConnect").onclick = act(async function() {
  this.disabled = true;
  try { await api("POST", "/api/camera/" + (_cam && _cam.connected ? "disconnect" : "connect")); }
  finally { this.disabled = false; }
}, $("camErr"));
$("camStream").onclick = act(async () => {
  await api("POST", "/api/camera/stream/" + (_cam && _cam.streaming ? "stop" : "start"));
}, $("camErr"));
$("camSnapshot").onclick = act(async () => { await api("POST", "/api/camera/snapshot", {}); }, $("capMsg"));
$("capAbort").onclick = act(async () => { await api("POST", "/api/camera/snapshot/abort"); }, $("capMsg"));
$("camDevice").onchange = act(async function() { await api("POST", "/api/camera/device", { device: this.value }); }, $("camErr"));

// ---- grabación ----
// Duración fija y nombre del objeto: en planetaria se graban tandas de
// 60-90 s por objeto (Júpiter_20260927_2130.avi) para apilarlas después.
$("recStart").onclick = act(async () => {
  await api("POST", "/api/record/start", { duration: +$("recLimit").value || null, label: $("recLabel").value.trim() });
}, $("recDur"));
$("recLimit").value = store.get("recLimit", "");
$("recLimit").onchange = () => store.set("recLimit", $("recLimit").value);
$("recStop").onclick = act(async () => {
  const info = await api("POST", "/api/record/stop");
  $("recDur").textContent = "Guardado: " + fmtDur(info.duration) + " · " + info.frames + " frames";
}, $("recDur"));

// ---- lista de grabaciones ----
$("recAll").onchange = () => {
  _selected.clear();
  if ($("recAll").checked) _files.forEach(f => _selected.add(f.name));
  $("recList").querySelectorAll("input[type=checkbox]").forEach(c => c.checked = $("recAll").checked);
  updateRecBar();
};
// Sin selección se descargan todos. Un único ZIP: el navegador bloquea
// muchas descargas seguidas.
$("recZip").onclick = () => {
  location.href = "/recordings.zip" + (_selected.size
    ? "?" + [..._selected].map(n => "name=" + encodeURIComponent(n)).join("&") : "");
};
$("recDel").onclick = async () => {
  const names = [..._selected];
  if (!confirm("¿Borrar " + names.length + " archivo(s)?\n\n" + names.join("\n"))) return;
  for (const name of names) {
    try { await api("DELETE", "/api/recordings/" + encodeURIComponent(name)); _selected.delete(name); }
    catch (e) { alert(name + ": " + e.message); break; }
  }
  updateRecBar();
};
