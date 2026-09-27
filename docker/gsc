#!/bin/sh
# gsc sintético: genera un campo de estrellas ficticio para los simuladores INDI.
#
# El simulador de cámara (indi_simulator_ccd / indi_simulator_telescope) invoca
# la herramienta real `gsc` (Guide Star Catalog) para dibujar el cielo, una vez
# por frame, y emite una línea por estrella con 12 campos (sscanf
# "%10s %f %f %f %f %f %d %d %4s %2s %f %d"). El paquete `gsc` de Debian
# desapareció de las versiones actuales y su fuente original ya no está
# disponible, así que este shim emite un campo sintético determinista (mismo
# campo para el mismo centro), suficiente para la simulación y el desarrollo.
#
# Invocación esperada (ver SkyRenderer::renderFrame en INDI):
#     gsc -c <RA> <DEC> -r <radio_arcmin> -m 0 <mag_limite> -n <nmax>
#
# Implementado en mawk (el contenedor no trae gawk ni sin/cos): rápido de
# arrancar (~4 ms) porque se ejecuta una vez por frame.

ra=0
dec=0
rad=30
mag=17
nmax=3000

while [ "$#" -gt 0 ]; do
    case "$1" in
        -c) ra=$2; dec=$3; shift 3 ;;
        -r) rad=$2; shift 2 ;;
        -m) mag=$3; shift 3 ;;
        -n) nmax=$2; shift 2 ;;
        *) shift ;;
    esac
done

exec awk -v ra="$ra" -v dec="$dec" -v rad="$rad" -v maglim="$mag" -v nmax="$nmax" '
BEGIN {
    r = rad / 60.0;                      # radio en grados
    seed = (int(ra * 1000) * 7919 + int(dec * 1000) * 104729 + int(rad * 100)) % 2147483647
    srand(seed)
    n = rad * rad * 8.0;
    if (n > nmax) n = nmax;
    n = int(n);
    for (i = 1; i <= n; i++) {
        x = 2 * r * rand() - r;
        y = 2 * r * rand() - r;
        while (x * x + y * y > r * r) {   # rechazo -> disco uniforme
            x = 2 * r * rand() - r;
            y = 2 * r * rand() - r;
        }
        printf "%010d %9.6f %+9.6f %7.3f %6.2f %6.2f %2d %3d %04d %02d %8.1f %3d\n",
               int(rand() * 10000000000),
               ra + x, dec + y, 90.0,
               maglim - 13.0 * rand(), 0.05, 0, int(rand() * 300),
               int(rand() * 10000), int(rand() * 100),
               sqrt(x * x + y * y) * 3600.0, 0;
    }
}
'
