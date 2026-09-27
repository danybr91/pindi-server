// Utilidades comunes: acceso al DOM, formato, almacenamiento local y API.

// ======================================================= estado y constantes
let _loginShown = false;

// =============================================================== API pública
export const $ = id => document.getElementById(id);
export const sleep = ms => new Promise(r => setTimeout(r, ms));
export const fmtBytes = n => n > 1e6 ? (n/1e6).toFixed(1)+" MB" : n > 1e3 ? (n/1e3).toFixed(0)+" kB" : n+" B";
export const fmtDur = s => { s = Math.max(0, Math.floor(s)); const h = Math.floor(s/3600), m = Math.floor(s%3600/60);
  return (h?h+"h ":"")+m+"m "+String(s%60).padStart(2,"0")+"s"; };
export const deb = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };

// localStorage puede no existir o fallar (modo privado): solo para preferencias
// de este navegador (pestaña, grupos abiertos, filtros de vista...).
export const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} },
};

export function serverLog(level, msg) {
  fetch("/api/logs", { method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ level, msg }) }).catch(() => {});
}

// Llamada a la API: devuelve ``data`` o lanza Error con el mensaje del
// servidor (que también queda en el log del servidor).
export async function api(method, url, body) {
  const opts = { method, headers: {} };
  if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  const r = await fetch(url, opts);
  let j = null;
  try { j = await r.json(); } catch (e) {}
  if (r.status === 401 && j && j.auth) { await login(); throw new Error("Token requerido"); }
  if (!r.ok || (j && j.ok === false)) {
    const msg = (j && j.error) || ("HTTP " + r.status);
    serverLog("ERROR", method + " " + url + ": " + msg);
    throw new Error(msg);
  }
  return j && j.data;
}

// Envuelve un manejador: los errores se muestran en ``errEl``.
export const act = (fn, errEl) => async function(...a) {
  if (errEl) { errEl.textContent = ""; errEl.classList.remove("err"); }
  try { await fn.apply(this, a); } catch (e) { if (errEl) { errEl.textContent = e.message; errEl.classList.add("err"); } }
};

// Zona que ocupa la imagen dentro de un <img> con object-fit: contain (ya con
// el zoom aplicado), en coordenadas de la ventana. null sin imagen.
export function imageRect(img) {
  if (!img.naturalWidth) return null;
  const r = img.getBoundingClientRect(), s = Math.min(r.width / img.naturalWidth, r.height / img.naturalHeight);
  const w = img.naturalWidth * s, h = img.naturalHeight * s;
  return { left: r.left + (r.width - w) / 2, top: r.top + (r.height - h) / 2, width: w, height: h };
}

export function setBadge(el, cls, text) { el.textContent = text; el.className = "badge " + cls; }

// Rellena un <select> solo si cambian las opciones, y nunca mientras el
// usuario lo tiene abierto.
export function fillSelect(sel, names, active) {
  if (document.activeElement === sel) return;
  if (names.join("|") !== [...sel.options].map(o => o.value).join("|")) {
    sel.innerHTML = ""; names.forEach(n => sel.add(new Option(n, n)));
  }
  if (names.includes(active)) sel.value = active;
}

// ======================================================= funciones privadas
async function login() {
  if (_loginShown) return; _loginShown = true;
  const token = prompt("Token de acceso de Pi-Telescope:");
  if (token) {
    const r = await fetch("/api/login", { method: "POST", headers: {"Content-Type": "application/json"},
                                          body: JSON.stringify({ token }) });
    if (r.ok) { location.reload(); return; }
    alert("Token incorrecto");
  }
  _loginShown = false;
}
