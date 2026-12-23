"""Which ports to use. The usual ones are often taken (8080 by half of all home servers), so without an
explicit choice Vestibule takes the next free one and remembers it: agents and phones keep the address."""
from __future__ import annotations

import socket
from typing import Optional

TRIES = 40


def free(port: int, host: str = "0.0.0.0") -> bool:
    """Nobody listens on it, on any address: a second program on another interface would be just as confusing."""
    for probe in ("127.0.0.1", host):
        if probe not in ("0.0.0.0", ""):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.3)
                if s.connect_ex((probe, port)) == 0:
                    return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError:
            return False
    return True


def pick(memory, name: str, usual: int, asked: Optional[int] = None, host: str = "0.0.0.0", avoid=()) -> int:
    """The port you asked for; else the one used last time; else the usual one or the next free one."""
    if asked:
        if not free(asked, host):
            raise SystemExit(f"! Another program already uses port {asked}. Leave the option out and Vestibule finds a free one.")
        return asked
    ports = dict(memory.get_meta("ports") or {})
    for p in [ports.get(name), usual, *range(usual + 1, usual + TRIES)]:
        if p and p not in avoid and free(p, host):
            if ports.get(name) != p:
                memory.set_meta("ports", {**ports, name: p})
            return p
    raise SystemExit(f"! No free port between {usual} and {usual + TRIES}.")


__all__ = ["free", "pick"]
