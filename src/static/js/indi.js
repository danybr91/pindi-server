// Pestaña INDI: todas las propiedades de un dispositivo, un control por
// elemento, agrupadas como en el driver (cada grupo es desplegable) y con el
// estado en color. En la cámara activa, botones para los perfiles.
import { $, api, fmtBytes, store } from "./util.js";

// ======================================================= estado y constantes
// Los campos de entrada quedan vacíos (el valor actual está al lado): lo que
// se deje vacío se envía con su valor actual, así el refresco no pisa lo escrito.
let _dynData = {}, _dynSig = "", _presets = null;
// Perfiles de la cámara: propiedades propias del driver que el video o una
// captura necesitan. La app no conoce ninguna; el usuario las marca aquí.
const PRESET_MODES = [["stream", "vídeo"], ["snapshot", "captura"]];
// Grupos abiertos por "dispositivo|grupo". Cerrados por defecto: un driver
// puede tener más de cien propiedades.
const _groupOpen = store.get("indiGroups", {});
const STATE_RANK = { Alert: 3, Busy: 2, Ok: 1, Idle: 0 };

// =============================================================== API pública
export async function loadDyn() {
  if (!isVisible()) return;
  try {
    if (dynIsCamera()) _presets = await api("GET", "/api/camera/presets");
    const data = await api("GET", "/api/devices");
    _dynData = data.devices || {};
    const sel = $("dynDevice"), names = Object.keys(_dynData);
    if (names.join("|") !== [...sel.options].map(o => o.value).join("|")) {
      const keep = names.includes(sel.value) ? sel.value : names[0];
      sel.innerHTML = ""; names.forEach(n => sel.add(new Option(n, n)));
      sel.value = keep || "";
    }
    renderDyn();
  } catch (e) { console.warn(e); }
}

// ======================================================= funciones privadas
const isVisible = () => !$("tab-indi").hidden;
const dynIsCamera = () => $("dynDevice").value && $("dynDevice").value === $("camDevice").value;
const filterText = () => $("dynFilter").value.trim().toLowerCase();

function sendDyn(device, prop, values, onSent) {
  api("POST", "/api/device/" + encodeURIComponent(device) + "/" + encodeURIComponent(prop.name), { values })
    .then(onSent).catch(e => alert(prop.name + ": " + e.message));
}
// Fijar (📌) una propiedad en la pestaña Cámara: acceso directo a un ajuste
// propio del driver que se usa a menudo.
async function togglePin(name) {
  const cur = (_presets && _presets.pinned) || [];
  const next = cur.includes(name) ? cur.filter(n => n !== name) : [...cur, name];
  try {
    await api("PUT", "/api/camera/pinned", { props: next });
    _presets = await api("GET", "/api/camera/presets");
    renderDyn();
  } catch (e) { alert(e.message); }
}
// Control de exposición en vivo (☀): un elemento numérico del driver que el
// exposímetro usa en vez de STREAMING_EXPOSURE, sin reiniciar el vídeo.
async function toggleLive(prop, elem) {
  const cur = _presets && _presets.live_exposure;
  const on = cur && cur.prop === prop && cur.elem === elem;
  try {
    await api("PUT", "/api/camera/live-exposure", on ? {} : { prop, elem });
    _presets = await api("GET", "/api/camera/presets");
    renderDyn();
  } catch (e) { alert(e.message); }
}
async function togglePreset(mode, p) {
  const cur = (_dynData[$("dynDevice").value] || []).find(q => q.name === p.name) || p;
  const next = JSON.parse(JSON.stringify(_presets || {}));
  delete next.app_managed;
  delete next.live_exposure;
  delete next.pinned;
  next[mode] = next[mode] || {};
  if (next[mode][p.name]) delete next[mode][p.name];
  else {
    // De un switch de opción única basta la opción activa.
    const vals = {};
    Object.entries(cur.elements).forEach(([n, e]) => {
      if (p.kind !== "switch" || p.rule === "AnyOfMany" || e.value === "On") vals[n] = e.value;
    });
    if (!Object.keys(vals).length) return alert(p.name + ": elige antes una opción");
    next[mode][p.name] = vals;
  }
  try { _presets = await api("PUT", "/api/camera/presets", next); renderDyn(); }
  catch (e) { alert(e.message); }
}

function renderDyn() {
  const device = $("dynDevice").value, filt = filterText();
  const props = byGroup((_dynData[device] || []).filter(p => !filt ||
    (p.name + " " + p.label + " " + p.group).toLowerCase().includes(filt)));
  const isCam = dynIsCamera();
  $("dynPresetHint").hidden = !isCam;
  const sig = device + "|" + isCam + !!_presets + "|" + props.map(p => p.name + ":" + Object.keys(p.elements).join(",")).join("|");
  if (sig !== _dynSig) { buildDyn(device, props, !!filt); _dynSig = sig; }
  props.forEach(updateDynProp);
  // Punto de cada grupo: el peor estado de sus propiedades (Alert > Busy > Ok),
  // para ver un fallo sin abrir el grupo.
  $("dynBody").querySelectorAll("details.grp").forEach(det => {
    let worst = "Idle";
    det.querySelectorAll(".prop .dot").forEach(d => {
      const st = d.className.replace("dot", "").trim();
      if ((STATE_RANK[st] || 0) > STATE_RANK[worst]) worst = st;
    });
    det.querySelector("summary .dot").className = "dot " + worst;
  });
  $("dynEmpty").hidden = props.length > 0;
}

// Los drivers definen las propiedades intercaladas entre grupos: se juntan las
// de cada grupo (en el orden en que aparece el grupo) para que salga una vez.
function byGroup(props) {
  const groups = new Map();
  props.forEach(p => { if (!groups.has(p.group)) groups.set(p.group, []); groups.get(p.group).push(p); });
  return [...groups.values()].flat();
}

function groupDetails(device, group, filtering) {
  const key = device + "|" + group;
  const det = document.createElement("details"); det.className = "grp";
  // Con un filtro se abre todo (sin guardarlo): lo que se busca debe verse.
  det.open = filtering || !!_groupOpen[key];
  const sum = document.createElement("summary");
  sum.innerHTML = "<span class='dot'></span><span class='gname'></span><span class='gcount'></span>";
  sum.querySelector(".gname").textContent = group || "Sin grupo";
  det.appendChild(sum);
  det.addEventListener("toggle", () => {
    if (filterText()) return;
    _groupOpen[key] = det.open; store.set("indiGroups", _groupOpen);
  });
  return det;
}

function buildDyn(device, props, filtering) {
  const body = $("dynBody"); body.innerHTML = "";
  let det = null, group = null, count = 0;
  const closeGroup = () => { if (det) det.querySelector(".gcount").textContent = count; };
  props.forEach(p => {
    if (det === null || p.group !== group) {
      closeGroup();
      group = p.group; count = 0;
      det = groupDetails(device, group, filtering);
      body.appendChild(det);
    }
    count++;
    det.appendChild(propBox(device, p, { tools: dynIsCamera(), onSent: loadDyn }));
  });
  closeGroup();
}

// Una propiedad con sus controles. ``tools``: botones de la pestaña INDI
// (📌, perfiles, ☀) para la cámara activa. ``onSent``: tras enviar un valor.
export function propBox(device, p, { tools = false, onSent = () => {} } = {}) {
  const managed = (_presets && _presets.app_managed) || [];
  const box = document.createElement("div"); box.className = "prop"; box.dataset.name = p.name;
  const head = document.createElement("div"); head.className = "prop-head";
  head.innerHTML = "<span class='dot'></span><span class='name'></span><span class='perm'></span>";
  head.querySelector(".name").textContent = p.label || p.name;
  head.querySelector(".name").title = p.name;
  head.querySelector(".perm").textContent = p.perm === "ro" ? "solo lectura" : "";
  box.appendChild(head);
  const writable = p.perm !== "ro";
  if (tools && p.kind !== "blob") {
    const b = document.createElement("button"); b.className = "pre pin"; b.textContent = "\u{1F4CC}";
    b.onclick = () => togglePin(p.name);
    head.appendChild(b);
  }
  if (tools && p.perm === "rw" && p.kind !== "blob" && !managed.includes(p.name)) PRESET_MODES.forEach(([mode, label]) => {
    const b = document.createElement("button"); b.className = "pre"; b.dataset.mode = mode; b.textContent = label;
    b.onclick = () => togglePreset(mode, p);
    head.appendChild(b);
  });
  if (p.kind === "switch") {
    const sw = document.createElement("div"); sw.className = "sw";
    Object.entries(p.elements).forEach(([n, e]) => {
      const b = document.createElement("button"); b.textContent = e.label || n; b.dataset.elem = n; b.disabled = !writable;
      b.onclick = () => {
        const on = b.classList.contains("active");
        if (p.rule === "AnyOfMany" || (p.rule === "AtMostOne" && on)) sendDyn(device, p, { [n]: on ? "Off" : "On" }, onSent);
        else sendDyn(device, p, { [n]: "On" }, onSent);
      };
      sw.appendChild(b);
    });
    box.appendChild(sw);
  } else {
    const grid = document.createElement("div"); grid.className = "elems";
    const liveable = tools && p.kind === "number" && p.perm === "rw" && !managed.includes(p.name)
      && p.name !== "STREAMING_EXPOSURE";
    if (liveable) grid.classList.add("live");
    Object.entries(p.elements).forEach(([n, e]) => {
      const l = document.createElement("span"); l.textContent = e.label || n; l.title = n;
      const cur = document.createElement("span"); cur.className = "cur"; cur.dataset.elem = n;
      grid.appendChild(l); grid.appendChild(cur);
      if (writable && p.kind !== "blob") {
        const inp = document.createElement("input"); inp.dataset.elem = n;
        if (p.kind === "number") {
          inp.type = "number"; inp.step = "any";
          if (e.min !== undefined && +e.max > +e.min) { inp.min = e.min; inp.max = e.max; }
        } else inp.type = "text";
        inp.addEventListener("keydown", ev => { if (ev.key === "Enter") box.querySelector(".send").click(); });
        grid.appendChild(inp);
      } else grid.appendChild(document.createElement("span"));
      if (liveable) {
        const b = document.createElement("button"); b.className = "pre live-exp"; b.dataset.elem = n;
        b.textContent = "\u2600";
        b.onclick = () => toggleLive(p.name, n);
        grid.appendChild(b);
      }
    });
    box.appendChild(grid);
    if (writable && p.kind !== "blob") {
      const send = document.createElement("button"); send.className = "send"; send.textContent = "Enviar";
      send.onclick = () => {
        const values = {};
        box.querySelectorAll("input[data-elem]").forEach(inp => {
          // Vacío: el valor actual (el que muestra la columna de al lado).
          const n = inp.dataset.elem, v = inp.value !== "" ? inp.value : box._prop.elements[n].value;
          values[n] = p.kind === "number" ? parseFloat(v) : v;
          inp.value = "";
        });
        sendDyn(device, p, values, onSent);
      };
      box.appendChild(send);
    }
  }
  box._prop = p;
  return box;
}

function updateDynProp(p) {
  const box = $("dynBody").querySelector('.prop[data-name="' + CSS.escape(p.name) + '"]');
  if (box) updatePropBox(box, p);
}

// Estado, valores y botones de una propiedad construida con propBox().
export function updatePropBox(box, p) {
  box._prop = p;
  const dot = box.querySelector(".dot");
  dot.className = "dot " + p.state; dot.title = p.state + (p.message ? " · " + p.message : "");
  const live = _presets && _presets.live_exposure;
  box.querySelectorAll(".live-exp").forEach(b => {
    const on = !!live && live.prop === p.name && live.elem === b.dataset.elem;
    b.classList.toggle("active", on);
    b.title = on ? "Control de exposición en vivo del exposímetro (otro clic lo quita)"
                 : "Usar este control para la exposición en vivo (exposímetro, sin reiniciar el vídeo)";
  });
  const pinned = !!(_presets && _presets.pinned && _presets.pinned.includes(p.name));
  box.querySelectorAll(".pin").forEach(b => {
    b.classList.toggle("active", pinned);
    b.title = pinned ? "Fijada en la pestaña Cámara (otro clic la quita)" : "Fijar en la pestaña Cámara (acceso directo)";
  });
  box.querySelectorAll(".pre[data-mode]").forEach(b => {
    const saved = _presets && _presets[b.dataset.mode] && _presets[b.dataset.mode][p.name];
    b.classList.toggle("active", !!saved);
    b.title = saved ? "En el perfil: " + JSON.stringify(saved) : "Guardar los valores actuales en el perfil";
  });
  Object.entries(p.elements).forEach(([n, e]) => {
    const sel = '[data-elem="' + CSS.escape(n) + '"]';
    if (p.kind === "switch") {
      const b = box.querySelector("button" + sel); if (b) b.classList.toggle("active", e.value === "On");
    } else {
      const cur = box.querySelector(".cur" + sel); if (!cur) return;
      cur.textContent = e.type === "blob" ? fmtBytes(e.size) + " " + (e.format || "")
        : p.kind === "number" ? +(+e.value).toPrecision(8) : e.value;
    }
  });
}

// =================================================== inicialización (inline)
$("dynDevice").onchange = () => { _dynSig = ""; loadDyn(); };
$("dynFilter").oninput = () => { _dynSig = ""; renderDyn(); };
$("dynExpand").onclick = () => $("dynBody").querySelectorAll("details").forEach(d => d.open = true);
$("dynCollapse").onclick = () => $("dynBody").querySelectorAll("details").forEach(d => d.open = false);
setInterval(loadDyn, 2000);
