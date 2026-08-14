"""Smoke test del telescopio por serial directo (protocolo NexStar oficial).

Uso: python3 tests/test_telescope.py  (desde la raíz del proyecto)

Sustituye el puerto serial por un objeto simulado (inyectado con serial_obj)
que responde según el manual Celestron y verifica el descubrimiento de posición
("E#"), el movimiento a tasa fija ("P\x02...") con tracking desactivado/restaurado
y el manejo de errores de timeout.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class FakeSerial:
    """Reemplaza pyserial: responde a los comandos del protocolo NexStar."""

    def __init__(self, responses=None, no_reply=False):
        self.responses = responses or {}
        self.no_reply = no_reply
        self.writes = []
        self._buffer = b""

    def reset_input_buffer(self):
        self._buffer = b""

    def write(self, payload):
        payload = bytes(payload)
        self.writes.append(payload)
        if self.no_reply:
            return
        self._buffer += self.responses.get(payload, b"#")

    def read(self, n=1):
        if self._buffer:
            out, self._buffer = self._buffer[:n], self._buffer[n:]
            return out
        return b""


def _expect_written(fake, payload):
    assert payload in fake.writes, (
        f"no se envió {payload!r}; escritos: {[w for w in fake.writes]}"
    )


def main():
    import config
    config.SERIAL_RESPONSE_TIMEOUT = 0.3
    from telescope import NexStarController, TelescopeError

    # --- mock (DEV_MODE) -------------------------------------------------
    m = NexStarController(mock=True)
    assert m.available() and m.status()["mock"]
    m.move("e")
    ra, dec = m.get_position()
    assert ":" in ra and "*" in dec
    m.stop()
    assert m.get_slew_status() == 0
    print("OK: mock")

    # --- posición RA/DEC desde "E#" --------------------------------------
    fake = FakeSerial({b"E#": b"34AB,12CE#"})
    t = NexStarController(mock=False, serial_obj=fake)
    assert t.available() and not t.status()["mock"]
    ra, dec = t.get_position()
    assert ra == "04:56:15", f"RA inesperada: {ra}"
    assert dec == "+26*26:39", f"Dec inesperada: {dec}"
    _expect_written(fake, b"E#")
    print("OK: posición RA/DEC (E#) -> 04:56:15 / +26*26:39")

    # --- movimiento y parada ----------------------------------------------
    fake = FakeSerial({b"t#": b"\x01#", b"E#": b"34AB,12CE#"})
    t = NexStarController(mock=False, serial_obj=fake)
    t.set_rate(9)
    assert t.rate == 9
    t.move("n")
    assert t.get_slew_status() == 1
    _expect_written(fake, b"t#")                      # consulta del tracking
    _expect_written(fake, b"T\x00#")                  # tracking off antes de mover
    _expect_written(fake, b"P\x02\x11$\t\x00\x00\x00#")  # Alt/DEC positivo, tasa 9
    t.move("w")
    _expect_written(fake, b"P\x02\x10%\t\x00\x00\x00#")  # Azm/RA negativo
    t.stop()
    assert t.get_slew_status() == 0
    _expect_written(fake, b"P\x02\x10$\x00\x00\x00\x00#")  # para Azm
    _expect_written(fake, b"P\x02\x11$\x00\x00\x00\x00#")  # para Alt
    _expect_written(fake, b"T\x01#")                  # tracking restaurado
    print("OK: movimiento (P slew) con tracking off y restauración en stop")

    # --- error: el dispositivo no responde ---------------------------------
    fake = FakeSerial({b"E#": b"34AB,12CE#"}, no_reply=True)
    t = NexStarController(mock=False, serial_obj=fake)
    try:
        t.get_position()
    except TelescopeError as exc:
        assert "Sin respuesta" in str(exc)
    else:
        raise AssertionError("debería haber lanzado TelescopeError por timeout")
    print("OK: timeout sin respuesta del telescopio")


if __name__ == "__main__":
    main()
