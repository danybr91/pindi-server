"""Genera los datos del cielo que la app usa sin conexión (src/skydata/).

Necesita internet; la app no. Se ejecuta a mano cuando se quiera actualizar:

    python3 tools/build_sky_data.py

- ``catalog.json``: objetos de cielo profundo de OpenNGC (todos los Messier,
  los que tienen nombre común y los de magnitud <= 11) y estrellas con nombre
  propio de HYG (magnitud < 5). Ambas bases son CC BY-SA 4.0.
- ``ephemeris.json.gz``: posiciones geocéntricas astrométricas (J2000) del Sol,
  la Luna y los planetas, de JPL Horizons. La app interpola entre filas.
"""

import csv
import gzip
import io
import json
import math
import os
import re
import sys
import time
import urllib.parse
import urllib.request

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "skydata")

OPENNGC = "https://raw.githubusercontent.com/mattiaverga/OpenNGC/master/database_files/%s"
HYG = "https://raw.githubusercontent.com/astronexus/HYG-Database/main/hyg/CURRENT/hygdata_v41.csv"
HORIZONS = "https://ssd.jpl.nasa.gov/api/horizons.api"

START, END = 2025, 2050
"""Años cubiertos por la efeméride (del 1 de enero de START al 31 de diciembre de END)."""

BODIES = {
    # cuerpo: (código Horizons, paso). El paso es el mayor que, interpolando con
    # un polinomio cúbico, da un error muy por debajo de 1".
    "sun": ("10", "1d"), "moon": ("301", "6h"),
    "mercury": ("199", "1d"), "venus": ("299", "1d"), "mars": ("499", "1d"),
    "jupiter": ("599", "4d"), "saturn": ("699", "4d"), "uranus": ("799", "4d"), "neptune": ("899", "4d"),
}

DSO_MAG_LIMIT = 11.0
STAR_MAG_LIMIT = 5.0

# Nombres en español de los objetos más conocidos (se buscan igual que los del catálogo).
SPANISH = {
    "M1": "Nebulosa del Cangrejo", "M8": "Nebulosa de la Laguna", "M13": "Cúmulo de Hércules",
    "M16": "Nebulosa del Águila", "M17": "Nebulosa Omega", "M20": "Nebulosa Trífida",
    "M27": "Nebulosa Dumbbell", "M31": "Galaxia de Andrómeda", "M33": "Galaxia del Triángulo",
    "M42": "Nebulosa de Orión", "M44": "El Pesebre", "M45": "Pléyades", "M51": "Galaxia del Remolino",
    "M57": "Nebulosa del Anillo", "M64": "Galaxia del Ojo Negro", "M81": "Galaxia de Bode",
    "M82": "Galaxia del Cigarro", "M97": "Nebulosa del Búho", "M101": "Galaxia del Molinete",
    "M104": "Galaxia del Sombrero", "NGC0869": "Doble Cúmulo de Perseo", "NGC7000": "Nebulosa Norteamérica",
    "Sirius": "Sirio", "Arcturus": "Arturo", "Spica": "Espiga", "Pollux": "Pólux", "Procyon": "Proción",
    "Regulus": "Régulo", "Aldebaran": "Aldebarán", "Polaris": "Estrella Polar",
    "Castor": "Cástor", "Canopus": "Canopo",
}

TYPES = {
    "G": "Galaxia", "GPair": "Pareja de galaxias", "GTrpl": "Trío de galaxias", "GGroup": "Grupo de galaxias",
    "OCl": "Cúmulo abierto", "GCl": "Cúmulo globular", "Cl+N": "Cúmulo con nebulosa", "*Ass": "Asociación estelar",
    "PN": "Nebulosa planetaria", "EmN": "Nebulosa de emisión", "HII": "Región HII", "RfN": "Nebulosa de reflexión",
    "Neb": "Nebulosa", "SNR": "Resto de supernova", "DrkN": "Nebulosa oscura", "Nova": "Nova",
    "*": "Estrella", "**": "Estrella doble", "Other": "Otro",
}


def fetch(url, timeout=120):
    print("  descargando", url[:100])
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read().decode("utf-8")


def sexa(text, hours):
    """'05:35:17.3' → horas (o grados con signo)."""
    d, m, s = (float(p) for p in text.split(":"))
    # copysign y no el signo de d: "-00:30:00" da d = -0.0, que es negativo.
    return math.copysign(abs(d) + m / 60 + s / 3600, d)


def _mag(row):
    for key in ("V-Mag", "B-Mag"):
        try:
            return float(row[key])
        except ValueError:
            pass
    return None


def openngc():
    rows = []
    for name in ("NGC.csv", "addendum.csv"):
        rows += list(csv.DictReader(io.StringIO(fetch(OPENNGC % name)), delimiter=";"))
    out = []
    for r in rows:
        mag = _mag(r)
        if r["Type"] in ("Dup", "NonEx") or not r["RA"]:
            continue
        if not (r["M"] or r["Common names"] or (mag is not None and mag <= DSO_MAG_LIMIT)):
            continue
        # NGC0224 → NGC 224; el Messier va primero: es como lo busca todo el mundo.
        ident = re.sub(r"^(NGC|IC|Mel|M)0*(\d+)", r"\1 \2", r["Name"])
        names = []
        if r["M"]:
            names.append("M%d" % int(r["M"]))
        if not ident.startswith("M "):  # los del apéndice se llaman "M040": ya está como M40
            names.append(ident)
        for key in (("M" + str(int(r["M"]))) if r["M"] else None, r["Name"]):
            if key in SPANISH:
                names.append(SPANISH[key])
        names += [n for n in r["Common names"].split(",") if n]
        try:
            size = float(r["MajAx"])
        except ValueError:
            size = None
        out.append([names, TYPES.get(r["Type"], r["Type"]), round(sexa(r["RA"], True), 6),
                    round(sexa(r["Dec"], False), 5), mag, size, r["Const"]])
    return out


def stars():
    out = []
    for r in csv.DictReader(io.StringIO(fetch(HYG))):
        if not r["proper"] or r["proper"] == "Sol" or float(r["mag"]) >= STAR_MAG_LIMIT:
            continue
        names = [r["proper"]]
        if r["proper"] in SPANISH:
            names.append(SPANISH[r["proper"]])
        if r["bayer"] and r["con"]:
            names.append("%s %s" % (r["bayer"], r["con"]))
        out.append([names, "Estrella", round(float(r["ra"]), 6), round(float(r["dec"]), 5),
                    float(r["mag"]), None, r["con"]])
    return out


def horizons(code, step, start, stop):
    """Tabla de posiciones de un cuerpo del sistema solar, de JPL Horizons.

    Horizons es el servicio de efemérides del Jet Propulsion Laboratory
    (NASA): da la posición de cualquier cuerpo del sistema solar en una fecha,
    calculada con sus modelos de referencia. Sol, Luna y planetas no están en
    el catálogo (se mueven), así que para apuntarles sin conexión la app
    necesita sus posiciones precalculadas: se piden aquí, una fila cada
    ``step`` entre ``start`` y ``stop``, y ``sky.py`` interpola entre filas.

    Devuelve filas ``[AR°, Dec°, iluminación 0..1, distancia UA]``.
    """
    params = {
        "format": "text", "COMMAND": "'%s'" % code, "EPHEM_TYPE": "OBSERVER", "CENTER": "'500@399'",
        "START_TIME": "'%s'" % start, "STOP_TIME": "'%s'" % stop, "STEP_SIZE": "'%s'" % step,
        # 1: AR/Dec astrométricas (J2000); 10: fracción iluminada; 20: distancia (UA).
        "QUANTITIES": "'1,10,20'", "ANG_FORMAT": "DEG", "CSV_FORMAT": "YES", "EXTRA_PREC": "YES",
    }
    text = fetch(HORIZONS + "?" + urllib.parse.urlencode(params), timeout=300)
    body = text.split("$$SOE")[1].split("$$EOE")[0]
    rows = []
    for line in body.strip().splitlines():
        f = [x.strip() for x in line.split(",")]
        illu = float(f[5]) if f[5] not in ("", "n.a.") else 100.0
        rows.append([round(float(f[3]), 6), round(float(f[4]), 6), round(illu / 100, 4), float("%.9g" % float(f[6]))])
    return rows


def ephemeris():
    out = {"start": "%d-01-01T00:00:00Z" % START, "bodies": {}}
    for body, (code, step) in BODIES.items():
        # Todo el rango de una vez (la rejilla debe ser uniforme); la Luna, con
        # muchas más filas, por años: 6 h divide el día y la rejilla se mantiene.
        spans = [(START, END + 1)] if body != "moon" else [(y, y + 1) for y in range(START, END + 1)]
        rows = []
        for y0, y1 in spans:
            chunk = horizons(code, step, "%d-01-01" % y0, "%d-01-01" % y1)
            rows += chunk if not rows else chunk[1:]  # el 1 de enero va en los dos tramos
            time.sleep(0.5)
        hours = int(step[:-1]) * (24 if step.endswith("d") else 1)
        out["bodies"][body] = {"step_hours": hours, "rows": rows}
        print("  %s: %d filas" % (body, len(rows)))
    return out


def main():
    os.makedirs(OUT, exist_ok=True)
    print("Catálogo")
    cat = {"columns": ["names", "type", "ra_j2000_h", "dec_j2000_deg", "mag", "size_arcmin", "const"],
           "sources": {"OpenNGC": "https://github.com/mattiaverga/OpenNGC (CC BY-SA 4.0)",
                       "HYG": "https://github.com/astronexus/HYG-Database (CC BY-SA 4.0)"},
           "generated": time.strftime("%Y-%m-%d"),
           "objects": openngc() + stars()}
    with open(os.path.join(OUT, "catalog.json"), "w") as fh:
        json.dump(cat, fh, ensure_ascii=False, separators=(",", ":"))
    print("  %d objetos" % len(cat["objects"]))
    print("Efemérides (JPL Horizons)")
    eph = ephemeris()
    eph["source"] = "JPL Horizons (https://ssd.jpl.nasa.gov/horizons/), geocéntricas astrométricas J2000"
    eph["generated"] = time.strftime("%Y-%m-%d")
    with gzip.open(os.path.join(OUT, "ephemeris.json.gz"), "wt") as fh:
        json.dump(eph, fh, separators=(",", ":"))
    print("Hecho:", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
