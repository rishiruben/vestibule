"""Serve the app to phones on the home network over HTTPS.

Phone browsers only allow the camera on HTTPS pages, so `vestibule start --phone` (or
`vestibule run --phone-port 8443`) adds a second listener: the same app, on this computer's network
address, with a self-signed certificate made here. The phone shows a certificate warning once.

The plain http://localhost listener stays as it is. Everything the phone listener serves is
reachable from the network anyway; the household's data stays behind the same local-only checks,
because requests from a phone never count as local.
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import ipaddress
import os
import signal
import threading
from pathlib import Path
from typing import Tuple

DAYS = 397   # Apple platforms refuse server certificates valid for longer


def ensure_cert(folder: Path, ip: str) -> Tuple[Path, Path]:
    """A certificate for this computer's network address, made once and remade when the address
    changes or it's near expiry. Returns (cert, key) paths; the key is readable only by you."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    cert_p, key_p = folder / "phone-cert.pem", folder / "phone-key.pem"
    now = dt.datetime.now(dt.timezone.utc)
    if cert_p.exists() and key_p.exists():
        try:
            old = x509.load_pem_x509_certificate(cert_p.read_bytes())
            ips = old.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.IPAddress)
            if ipaddress.ip_address(ip) in ips and old.not_valid_after_utc - now > dt.timedelta(days=30):
                return cert_p, key_p
        except (ValueError, x509.ExtensionNotFound):
            pass
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Vestibule on this network")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5)).not_valid_after(now + dt.timedelta(days=DAYS))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(ip)), x509.DNSName("localhost")]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(key, hashes.SHA256()))
    fd = os.open(key_p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    os.chmod(key_p, 0o600)
    cert_p.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert_p, key_p


GRACE = 2      # seconds to finish requests when stopping


def listener(app, **config):
    """One uvicorn listener. Ctrl+C is `together`'s business, so that several stop as one."""
    import uvicorn

    class Listener(uvicorn.Server):
        @contextlib.contextmanager
        def capture_signals(self):
            yield
    server = Listener(uvicorn.Config(app, **{"log_level": "warning", "timeout_graceful_shutdown": GRACE, **config}))
    if hasattr(app, "state"):
        app.state.listeners = [*getattr(app.state, "listeners", []), server]
    return server


def stopping(app) -> bool:
    """Whether the app is being stopped. An open page holds a live connection, which has to end by itself: cut off,
    every Ctrl+C would end in a screenful of errors."""
    return any(s.should_exit for s in getattr(app.state, "listeners", []))


async def together(main, *others) -> None:
    """Serve on all of them until Ctrl+C, or until the main one stops. Then stop the rest."""
    everyone = (main, *others)

    def stop(*_) -> None:
        for s in everyone:
            s.force_exit, s.should_exit = s.should_exit, True        # pressed twice: don't wait for anything
    before = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)} if threading.current_thread() is threading.main_thread() else {}
    tasks = [asyncio.create_task(o.serve()) for o in others]
    try:
        await main.serve()
    finally:
        for o in others:
            o.should_exit = True
        for t in tasks:
            with contextlib.suppress(BaseException):
                await t
        for sig, was in before.items():
            signal.signal(sig, was)


def https(app, port: int, cert: Path, key: Path, **config):
    """The app on every interface over HTTPS. Startup and shutdown run once, on the main listener."""
    return listener(app, host="0.0.0.0", port=port, ssl_certfile=str(cert), ssl_keyfile=str(key), lifespan="off", **config)


def serve(app, *, host: str, port: int, phone_port: int, cert: Path, key: Path, log_level: str = "warning") -> None:
    """Run the app on host:port (as before) and, alongside it, for phones. One process, so cameras are
    polled once and both listeners share the same state."""
    asyncio.run(together(listener(app, host=host, port=port, log_level=log_level), https(app, phone_port, cert, key, log_level=log_level)))
