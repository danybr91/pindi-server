"""PID 1 wrapper para servicios que no capturan señales por sí mismos.

Los procesos que hacen de PID 1 en un namespace ignoran las señales con
disposición por defecto (man pid_namespaces), así que servicios como indiserver
no se paran con SIGTERM. Este wrapper captura SIGTERM/SIGINT y los reenvía al
grupo de procesos del hijo, esperando su cierre.
"""

import os
import signal
import subprocess
import sys
import time


def main():
    cmd = sys.argv[1:]
    if not cmd:
        sys.exit("uso: entrypoint.py <comando> [args...]")
    proc = subprocess.Popen(cmd, start_new_session=True)

    def forward(signum, frame):
        try:
            os.killpg(proc.pid, signum)
        except ProcessLookupError:
            pass

    signal.signal(signal.SIGTERM, forward)
    signal.signal(signal.SIGINT, forward)

    try:
        rc = proc.wait()
    except KeyboardInterrupt:
        rc = 128 + signal.SIGINT
    # el comando murió: limpiar posibles huérfanos del grupo
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    time.sleep(0.3)
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    sys.exit(rc)


if __name__ == "__main__":
    main()
