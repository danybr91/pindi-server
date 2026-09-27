"""Wrapper PID 1 para servicios Docker que no capturan señales.

Cuando un proceso corre como PID 1 en un namespace de Linux (como dentro
de un contenedor Docker), las señales con disposición por defecto se
ignoran (ver ``man pid_namespaces``). Esto significa que SIGTERM y SIGINT
no matan al proceso, haciendo que ``docker stop`` o ``podman stop`` no
funcionen (el contenedor solo se para con SIGKILL después del timeout).

Este wrapper resuelve el problema ejecutando el comando real como hijo
y reenviando SIGTERM/SIGINT al grupo de procesos del hijo. Cuando el
hijo termina, el wrapper limpia huérfanos y termina con el mismo código
de salida.

Uso en Dockerfile::

    ENTRYPOINT ["python3", "docker/entrypoint.py"]
    CMD ["python3", "src/app.py"]

Esto ejecuta ``python3 src/app.py`` como hijo, reenviando señales correctamente.

Examples
--------
Desde la línea de comandos::

    $ python3 docker/entrypoint.py python3 src/app.py
    # Inicia src/app.py como hijo, reenvía SIGTERM al parar

    $ python3 docker/entrypoint.py indiserver -p 7624
    # Inicia indiserver como hijo

    $ python3 entrypoint.py
    uso: entrypoint.py <comando> [args...]
"""

import os
import signal
import subprocess
import sys
import time


def main():
    """Ejecuta un comando como hijo y reenvía señales de terminación.

    Lanza el comando indicado en ``sys.argv[1:]`` como un subprocesso
    en una nueva sesión de proceso (``start_new_session=True``). Instala
    handlers para SIGTERM y SIGINT que reenvían la señal al grupo del hijo.

    Cuando el hijo termina (por cualquiera razón), el wrapper:
    1. Intenta SIGTERM al grupo (cleanup amable).
    2. Espera 0.3s para dar tiempo al proceso hijo a terminar.
    3. Intenta SIGKILL al grupo (cleanup forzado).
    4. Termina con el mismo código de salida del hijo.

    Raises
    ------
    SystemExit
        Si no se proporciona ningún comando (argv vacío).
        El código de salida es 0 en éxito, o el código del hijo.

    Examples
    --------
    >>> # No se proporcionó ningún comando:
    >>> # main()  # imprime "uso: entrypoint.py <comando> [args...]" y sale

    >>> # Ejecución exitosa:
    >>> # main() con ["python3", "-c", "print('hola')"]
    # Imprime "hola" y termina con código 0
    """
    cmd = sys.argv[1:]
    if not cmd:
        sys.exit("uso: entrypoint.py <comando> [args...]")
    proc = subprocess.Popen(cmd, start_new_session=True)

    def forward(signum, frame):
        """Reenvía una señal al grupo de procesos del hijo.

        Parameters
        ----------
        signum : int
            Número de señal (SIGTERM o SIGINT).
        frame : frame
            Frame actual (ignorado, requerido por signal.signal).
        """
        try:
            os.killpg(proc.pid, signum)
        except ProcessLookupError:
            # El hijo ya terminó; ignorar silenciosamente.
            pass

    signal.signal(signal.SIGTERM, forward)
    signal.signal(signal.SIGINT, forward)

    try:
        rc = proc.wait()
    except KeyboardInterrupt:
        # Ctrl+C en la terminal del wrapper: traducir a SIGINT para el hijo.
        rc = 128 + signal.SIGINT
    # Limpieza de huérfanos: el hijo pudo haber creado procesos hijos
    # que siguen vivos después de que el hijo principal termine.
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
