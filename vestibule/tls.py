"""Self-signed LAN TLS certificate management using cryptography (zero external tools needed)."""
from __future__ import annotations

import ipaddress
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


MAX_DAYS = 397  # Apple platforms refuse server certificates valid for longer


def _san_entries(hosts: Optional[Iterable[str]]) -> list:
    names: list = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
        x509.IPAddress(ipaddress.ip_address("::1")),
    ]
    seen = {"localhost", "127.0.0.1", "::1"}
    for h in hosts or ():
        s = str(h).strip()
        if not s or s in seen:
            continue
        seen.add(s)
        try:
            names.append(x509.IPAddress(ipaddress.ip_address(s)))
        except ValueError:
            names.append(x509.DNSName(s))
    return names


def ensure_lan_cert(cert_dir: Path, hosts: Optional[Iterable[str]] = None,
                    days: int = 365) -> Dict[str, Any]:
    """Ensure a valid self-signed ECDSA P-256 cert/key pair exists in `cert_dir`.

    Reuses an existing pair when >30 days of validity remain.
    """
    cert_dir = Path(cert_dir)
    cert_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(cert_dir, 0o700)
    cert_path = cert_dir / "cert.pem"
    key_path = cert_dir / "key.pem"
    now = datetime.now(timezone.utc)

    if cert_path.is_file() and key_path.is_file():
        try:
            existing = x509.load_pem_x509_certificate(cert_path.read_bytes())
            san = existing.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            existing_ips = set(san.get_values_for_type(x509.IPAddress))
            existing_dns = set(san.get_values_for_type(x509.DNSName))
            hosts_ok = True
            for h in hosts or ():
                s = str(h).strip()
                if not s:
                    continue
                try:
                    if ipaddress.ip_address(s) not in existing_ips:
                        hosts_ok = False
                        break
                except ValueError:
                    if s not in existing_dns:
                        hosts_ok = False
                        break
            if hosts_ok and existing.not_valid_after_utc > now + timedelta(days=30):
                return {
                    "cert": cert_path,
                    "key": key_path,
                    "fingerprint_sha256": existing.fingerprint(hashes.SHA256()).hex(),
                    "created": False,
                }
        except Exception:  # noqa: BLE001
            pass

    key = ec.generate_private_key(ec.SECP256R1())
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "vestibule.local")])
    ttl_days = min(MAX_DAYS, max(31, int(days)))
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=ttl_days))
        .add_extension(x509.SubjectAlternativeName(_san_entries(hosts)), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )

    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)

    if key_path.exists():
        key_path.unlink()
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(key_pem)
    cert_path.write_bytes(cert_pem)
    os.chmod(cert_path, 0o644)

    return {
        "cert": cert_path,
        "key": key_path,
        "fingerprint_sha256": cert.fingerprint(hashes.SHA256()).hex(),
        "created": True,
    }
