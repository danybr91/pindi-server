// Controles del driver en la pestaña Cámara: las propiedades que el usuario
// fija con 📌 en la pestaña INDI (accesos directos a ajustes propios del
// driver, como el modo de exposición de una webcam), con los mismos controles.
import { $, api } from "./util.js";
import { propBox, updatePropBox } from "./indi.js";

// ======================================================= estado y constantes
const POLL_MS = 2000;
let _sig = "";

// =============================================================== API pública
export async function refresh() {
  const device = $("camDevice").value;
  if ($("tab-camera").hidden || !device) return;
  let names = [];
  try { names = (await api("GET", "/api/camera/presets")).pinned || []; } catch (e) { return; }
  // Una petición por propiedad: son pocas, y así no se descarga el driver entero.
  const props = (await Promise.all(names.map(n =>
    api("GET", "/api/device/" + encodeURIComponent(device) + "/" + encodeURIComponent(n)).catch(() => null))))
    .filter(Boolean);
  render(device, props);
}

// ======================================================= funciones privadas
function render(device, props) {
  $("camPinnedGroup").hidden = !props.length;
  const c = $("camPinned");
  const sig = device + "|" + props.map(p => p.name + ":" + Object.keys(p.elements).join(",")).join("|");
  if (sig !== _sig) {
    c.innerHTML = "";
    props.forEach(p => c.appendChild(propBox(device, p, { onSent: refresh })));
    _sig = sig;
  }
  props.forEach(p => {
    const box = c.querySelector('.prop[data-name="' + CSS.escape(p.name) + '"]');
    if (box) updatePropBox(box, p);
  });
}

// =================================================== inicialización (inline)
setInterval(refresh, POLL_MS);
