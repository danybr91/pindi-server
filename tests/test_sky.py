"""Tests de sky.py: efeméride incluida, catálogo, precesión y alt/az.

Uso: python3 tests/test_sky.py  (desde la raíz del proyecto)
"""

import calendar
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import sky  # noqa: E402


def _sep_arcmin(ra1, dec1, ra2, dec2):
    import math
    return math.hypot((ra1 - ra2) * 15 * math.cos(math.radians(dec1)), dec1 - dec2) * 60


def main():
    t = calendar.timegm((2026, 9, 27, 0, 0, 0))

    # Posiciones aparentes de JPL Horizons (de la fecha) a 2026-09-27 00:00 UT.
    # La app no aplica nutación ni aberración: < 1' de diferencia.
    for body, ra, dec in (("jupiter", 9.4321, 15.7267), ("saturn", 0.7995, 2.2065),
                          ("mars", 8.1137, 21.2141), ("sun", 12.2394, -1.5553),
                          ("moon", 0.3858, 5.9978)):
        p = sky.body_position(body, t)
        err = _sep_arcmin(p["ra"], p["dec"], ra, dec)
        assert err < 1.0, (body, err)
    print("OK: sistema solar frente a JPL Horizons (< 1')")

    # Paralaje: desde Madrid la Luna se ve desplazada ~1° respecto al geocentro.
    geo = sky.body_position("moon", t)
    topo = sky.body_position("moon", t, site=(40.4, -3.7))
    shift = _sep_arcmin(geo["ra"], geo["dec"], topo["ra"], topo["dec"])
    assert 5 < shift < 62, shift
    assert "alt" in topo and "alt" not in geo
    print("OK: paralaje de la Luna (%.0f')" % shift)

    try:
        sky.body_position("mars", calendar.timegm((2070, 1, 1, 0, 0, 0)))
        raise AssertionError("fuera de la efeméride debe fallar")
    except sky.SkyError:
        pass

    # Búsqueda: planetas en español o inglés, Messier con o sin espacio, nombres comunes.
    assert sky.search("Júpiter", t=t)[0]["body"] == "jupiter"
    assert sky.search("saturn", t=t)[0]["body"] == "saturn"
    m42 = sky.search("m 42", t=t)[0]
    assert m42["name"] == "M42" and "Nebulosa de Orión" in m42["names"]
    # M42 J2000 05:35:17 -05:23:28, precesado a 2026 (+~1,4' en AR)
    assert _sep_arcmin(m42["ra"], m42["dec"], 5.5881, -5.391) < 20
    assert any(r["name"] == "M42" for r in sky.search("orion", t=t))
    assert sky.search("ngc7000", t=t)[0]["name"] == "NGC 7000"
    assert sky.search("Vega", t=t)[0]["type"] == "Estrella"
    assert sky.search("", t=t) == []
    print("OK: búsqueda en el catálogo")

    alt, az = sky.alt_az(0.0, 90.0, 40.0, 0.0)  # la polar: alt = latitud, az = norte
    assert abs(alt - 40.0) < 1e-6 and (round(az) % 360) == 0
    assert len(sky.solar_system(t)) == len(sky.BODIES)
    print("OK: todos los tests de sky")
    return 0


if __name__ == "__main__":
    sys.exit(main())
