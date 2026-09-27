// Recepción del vídeo: long-polling de /stream/frame?next=1. El servidor
// responde con el siguiente frame nuevo, así que se pide uno tras otro sin
// duplicados (una petición por frame real). Lo usan la página del operador y
// la de espectadores.
import { sleep } from "./util.js";

// =============================================================== API pública
// Muestra los frames en ``img`` hasta que se llame a la función devuelta.
// ``onFrame()`` se llama con cada frame ya decodificado.
export function playFrames(img, onFrame) {
  let on = true;
  (async () => {
    while (on) {
      try {
        const resp = await fetch("/stream/frame?next=1", { cache: "no-store" });
        if (resp.status !== 200) { await sleep(500); continue; }
        // blob: URL local; se libera (revokeObjectURL) al pintar el siguiente,
        // si no cada frame de ~150 KB se quedaría en memoria.
        const url = URL.createObjectURL(await resp.blob());
        if (!on) { URL.revokeObjectURL(url); break; }
        const old = img.src;
        img.src = url;
        // Espera a que el frame esté decodificado antes de liberar el
        // anterior: así no hay parpadeo entre frames.
        await img.decode().catch(() => {});
        if (old) URL.revokeObjectURL(old);
        onFrame();
      } catch (e) {
        await sleep(1000);
      }
    }
  })();
  // Parar: el bucle termina en su siguiente vuelta y no queda otro pidiendo
  // frames aunque se vuelva a arrancar enseguida (cada llamada tiene su ``on``).
  return () => {
    on = false;
    if (img.src) URL.revokeObjectURL(img.src);
    img.removeAttribute("src");
  };
}
