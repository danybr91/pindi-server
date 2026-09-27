"""Posiciones del cielo sin conexión: sistema solar, catálogo, precesión y alt/az.

La app funciona sin internet, así que todo sale de ``src/skydata/`` (lo
genera ``tools/build_sky_data.py``, que sí necesita internet):

- **Sol, Luna y planetas**: efeméride de JPL Horizons tabulada (2025-2050) e
  interpolada con un polinomio cúbico. Es más exacta (< 1") y más sencilla que
  calcular órbitas: con los elementos keplerianos aproximados Saturno se
  desviaba hasta 15'.
- **Catálogo**: OpenNGC (cielo profundo) y HYG (estrellas con nombre).

Las posiciones de la tabla son geocéntricas J2000. Para apuntar se precesan a
la fecha (las monturas usan ``EQUATORIAL_EOD_COORD``) y, en la Luna, se corrige
la **paralaje**: vista desde la superficie se desplaza hasta 1° respecto al
centro de la Tierra. No se aplican nutación ni aberración (< 40").
"""

import calendar
import gzip
import json
import math
import os
import threading
import time
import unicodedata

_SKYDATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "skydata")

_J2000 = 2451545.0
_AU_KM = 149597870.7
_EARTH_RADIUS_KM = 6378.14

BODIES = ("moon", "mercury", "venus", "mars", "jupiter", "saturn", "uranus", "neptune", "sun")
"""tuple: Cuerpos del sistema solar que se pueden apuntar."""

NAMES = {"sun": "Sol", "moon": "Luna", "mercury": "Mercurio", "venus": "Venus", "mars": "Marte",
         "jupiter": "Júpiter", "saturn": "Saturno", "uranus": "Urano", "neptune": "Neptuno"}
"""dict: Nombre en español de cada cuerpo."""

_DIAMETER_KM = {"sun": 1392700.0, "moon": 3474.8, "mercury": 4879.4, "venus": 12103.6,
                "mars": 6792.4, "jupiter": 142984.0, "saturn": 120536.0,
                "uranus": 51118.0, "neptune": 49528.0}
"""dict: Diámetro ecuatorial (km), para el tamaño aparente."""


class SkyError(Exception):
    """Objeto desconocido o fecha fuera de la efeméride."""


def julian_day(t):
    """Día juliano (UTC) de un instante epoch."""
    return t / 86400.0 + 2440587.5


# ------------------------------------------------------------ carga de datos

_lock = threading.Lock()
_ephemeris = None
_catalog = None


def _load_ephemeris():
    # Se carga al primer uso (~1,5 MB comprimido): no retrasa el arranque.
    global _ephemeris
    with _lock:
        if _ephemeris is None:
            with gzip.open(os.path.join(_SKYDATA, "ephemeris.json.gz"), "rt") as fh:
                data = json.load(fh)
            data["t0"] = calendar.timegm(time.strptime(data["start"], "%Y-%m-%dT%H:%M:%SZ"))
            _ephemeris = data
    return _ephemeris


def fold(text):
    """Minúsculas, sin tildes ni espacios: "Júpiter" y "jupiter", "M 42" y "m42"."""
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if c.isalnum())


def _load_catalog():
    global _catalog
    with _lock:
        if _catalog is None:
            with open(os.path.join(_SKYDATA, "catalog.json"), encoding="utf-8") as fh:
                data = json.load(fh)
            objects = []
            for names, kind, ra, dec, mag, size, const in data["objects"]:
                objects.append({"names": names, "type": kind, "ra_j2000": ra, "dec_j2000": dec,
                                "mag": mag, "size": size, "const": const,
                                "keys": [fold(n) for n in names]})
            _catalog = objects
    return _catalog


# --------------------------------------------------------------- efeméride

def _interpolate(body, t):
    """AR/Dec J2000 (grados), iluminación y distancia (UA) en ``t``.

    La efeméride solo tiene valores discretos: una fila cada ``step_hours``
    (6 h la Luna, 1 día el Sol y los planetas interiores, 4 días los
    exteriores; ver ``tools/build_sky_data.py``). Para obtener la
    posición en cualquier instante se interpola: se toman las 4 filas que
    rodean ``t`` (dos antes y dos después), se pasa por ellas un polinomio
    cúbico (interpolación de Lagrange) y se evalúa en ``t``. Con esos pasos
    el error queda muy por debajo de 1".

    Cada columna (AR, Dec, iluminación, distancia) se interpola por separado
    con los mismos pesos. La AR es un ángulo que salta de 359° a 0°: antes
    de interpolar se "desenrolla" para que las 4 filas sean continuas.
    """
    eph = _load_ephemeris()
    table = eph["bodies"][body]
    step = table["step_hours"] * 3600.0
    rows = table["rows"]
    # x: posición de t en la tabla, en filas (3,25 = un cuarto entre la 3 y la 4).
    x = (t - eph["t0"]) / step
    # Las 4 filas i..i+3 dejan t entre la 2.ª y la 3.ª: el tramo central, que
    # es donde el polinomio cúbico se ajusta mejor.
    i = int(math.floor(x)) - 1
    if i < 0 or i + 3 >= len(rows):
        raise SkyError("Fecha fuera de la efeméride incluida (desde %s)" % eph["start"][:10])
    pts = rows[i:i + 4]
    u = x - (i + 1)  # posición entre la 2.ª y la 3.ª fila (0..1)
    # Pesos de Lagrange para nodos en -1, 0, 1, 2 evaluados en u: el valor
    # interpolado es la suma de cada fila por su peso. Suman 1, y con u=0
    # (o u=1) dan exactamente la 2.ª (o la 3.ª) fila.
    weights = [-u * (u - 1) * (u - 2) / 6, (u + 1) * (u - 1) * (u - 2) / 2,
               -(u + 1) * u * (u - 2) / 2, (u + 1) * u * (u - 1) / 6]
    # Desenrollado de la AR: cada fila se lleva a menos de 180° de la primera
    # sumando o restando 360 (359°, 0,5° → 359°, 360,5°). Si no, la
    # interpolación entre 359° y 0,5° daría un valor cerca de 180°.
    ras = [p[0] + 360.0 * round((pts[0][0] - p[0]) / 360.0) for p in pts]
    val = [sum(w * v for w, v in zip(weights, col)) for col in (ras, *list(zip(*pts))[1:])]
    return val[0] % 360.0, val[1], val[2], val[3]  # la AR vuelve a 0..360


def precess_from_j2000(ra_hours, dec_deg, jd):
    """Precesión J2000 → fecha (IAU 1976). Devuelve (AR horas, Dec grados)."""
    t = (jd - _J2000) / 36525.0
    zeta = math.radians((2306.2181 * t + 0.30188 * t * t + 0.017998 * t ** 3) / 3600.0)
    z = math.radians((2306.2181 * t + 1.09468 * t * t + 0.018203 * t ** 3) / 3600.0)
    theta = math.radians((2004.3109 * t - 0.42665 * t * t - 0.041833 * t ** 3) / 3600.0)
    ra, dec = math.radians(ra_hours * 15.0), math.radians(dec_deg)
    a = math.cos(dec) * math.sin(ra + zeta)
    b = math.cos(theta) * math.cos(dec) * math.cos(ra + zeta) - math.sin(theta) * math.sin(dec)
    c = math.sin(theta) * math.cos(dec) * math.cos(ra + zeta) + math.cos(theta) * math.sin(dec)
    return (math.degrees(math.atan2(a, b) + z) / 15.0) % 24.0, math.degrees(math.asin(max(-1.0, min(1.0, c))))


def gmst_deg(jd):
    """Tiempo sidéreo medio de Greenwich (grados)."""
    return (280.46061837 + 360.98564736629 * (jd - _J2000)) % 360.0


def alt_az(ra_hours, dec_deg, lat_deg, lon_deg, t=None):
    """Altitud y azimut (grados, azimut desde el norte hacia el este).

    Examples
    --------
    >>> alt, az = alt_az(0.0, 90.0, 40.0, 0.0)  # la polar
    >>> round(alt, 6), round(az) % 360
    (40.0, 0)
    """
    t = time.time() if t is None else t
    ha = math.radians(gmst_deg(julian_day(t)) + lon_deg - ra_hours * 15.0)
    dec, lat = math.radians(dec_deg), math.radians(lat_deg)
    alt = math.asin(math.sin(dec) * math.sin(lat) + math.cos(dec) * math.cos(lat) * math.cos(ha))
    az = math.atan2(-math.cos(dec) * math.sin(ha),
                    math.sin(dec) * math.cos(lat) - math.cos(dec) * math.sin(lat) * math.cos(ha))
    return math.degrees(alt), math.degrees(az) % 360.0


def _topocentric(ra_hours, dec_deg, dist_km, t, lat_deg, lon_deg):
    """Posición vista desde el observador (paralaje; solo importa en la Luna)."""
    r = dist_km / _EARTH_RADIUS_KM
    ra, dec = math.radians(ra_hours * 15.0), math.radians(dec_deg)
    x, y, z = r * math.cos(dec) * math.cos(ra), r * math.cos(dec) * math.sin(ra), r * math.sin(dec)
    lat = math.radians(lat_deg)
    # Latitud geocéntrica y distancia al centro: la Tierra está achatada.
    gclat = lat - math.radians(0.1924) * math.sin(2 * lat)
    rho = 0.99833 + 0.00167 * math.cos(2 * lat)
    lst = math.radians(gmst_deg(julian_day(t)) + lon_deg)
    x -= rho * math.cos(gclat) * math.cos(lst)
    y -= rho * math.cos(gclat) * math.sin(lst)
    z -= rho * math.sin(gclat)
    return (math.degrees(math.atan2(y, x)) / 15.0) % 24.0, math.degrees(math.atan2(z, math.hypot(x, y)))


# --------------------------------------------------------------- objetos

def _with_site(obj, t, site):
    if site:
        obj["alt"], obj["az"] = alt_az(obj["ra"], obj["dec"], site[0], site[1], t)
    return obj


def body_position(body, t=None, site=None):
    """Posición de un cuerpo del sistema solar para apuntarlo.

    Parameters
    ----------
    body : str
        Uno de ``BODIES``.
    t : float, optional
        Instante epoch UTC (por defecto, ahora).
    site : tuple(float, float), optional
        (latitud, longitud este) del observador: paralaje de la Luna y alt/az.

    Returns
    -------
    dict
        ``ra``/``dec`` de la fecha (horas/grados), ``diameter`` (segundos de
        arco), ``illuminated`` (0-1), ``distance_au`` y, con ``site``,
        ``alt``/``az``.
    """
    t = time.time() if t is None else t
    ra_deg, dec, illuminated, dist_au = _interpolate(body, t)
    dist_km = dist_au * _AU_KM
    ra, dec = precess_from_j2000(ra_deg / 15.0, dec, julian_day(t))
    if body == "moon" and site:
        ra, dec = _topocentric(ra, dec, dist_km, t, site[0], site[1])
    return _with_site({
        "name": NAMES[body], "body": body, "type": "Sistema solar", "ra": ra, "dec": dec,
        "diameter": round(math.degrees(2 * math.asin(_DIAMETER_KM[body] / 2 / dist_km)) * 3600.0, 1),
        "illuminated": None if body == "sun" else round(illuminated, 3),
        "distance_au": round(dist_au, 6),
    }, t, site)


def _catalog_position(obj, t, site):
    ra, dec = precess_from_j2000(obj["ra_j2000"], obj["dec_j2000"], julian_day(t))
    return _with_site({"name": obj["names"][0], "names": obj["names"], "type": obj["type"],
                       "mag": obj["mag"], "size": obj["size"], "const": obj["const"],
                       "ra": ra, "dec": dec}, t, site)


def search(query, limit=15, t=None, site=None):
    """Busca por nombre (planetas y catálogo). Primero las coincidencias exactas,
    luego las que empiezan por el texto y luego las que lo contienen."""
    t = time.time() if t is None else t
    q = fold(query)
    if not q:
        return []
    ranked = []
    for body in BODIES:
        keys = (body, fold(NAMES[body]))
        if any(k.startswith(q) for k in keys):
            ranked.append((0 if q in keys else 1, -1.0, ("body", body)))
    for obj in _load_catalog():
        best = min((0 if k == q else 1 if k.startswith(q) else 2 if q in k else 9) for k in obj["keys"])
        if best < 9:
            # A igual coincidencia, primero los más brillantes.
            ranked.append((best, obj["mag"] if obj["mag"] is not None else 99.0, ("obj", obj)))
    ranked.sort(key=lambda r: (r[0], r[1]))
    out = []
    for _, _, (kind, item) in ranked[:limit]:
        out.append(body_position(item, t, site) if kind == "body" else _catalog_position(item, t, site))
    return out


def solar_system(t=None, site=None):
    """Todos los cuerpos del sistema solar, en el orden de ``BODIES``."""
    t = time.time() if t is None else t
    return [body_position(b, t, site) for b in BODIES]

