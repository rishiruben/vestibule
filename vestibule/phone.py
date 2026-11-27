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


def serve(app, *, host: str, port: int, phone_port: int, cert: Path, key: Path, log_level: str = "warning") -> None:
    """Run the app on host:port (as before) and, alongside it, on every interface at phone_port over
    HTTPS. One process, so cameras are polled once and both listeners share the same state."""
    import uvicorn

    class _Second(uvicorn.Server):
        @contextlib.contextmanager
        def capture_signals(self):   # the main listener owns Ctrl+C and stops this one
            yield

    main = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level=log_level))
    phone = _Second(uvicorn.Config(app, host="0.0.0.0", port=phone_port, ssl_certfile=str(cert), ssl_keyfile=str(key),
                                   lifespan="off", log_level=log_level))   # startup and shutdown run once, on main

    async def both():
        second = asyncio.create_task(phone.serve())
        try:
            await main.serve()
        finally:
            phone.should_exit = True
            with contextlib.suppress(BaseException):
                await second

    asyncio.run(both())
