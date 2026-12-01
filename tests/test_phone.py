"""Phones on the home network: a certificate made here, and pairing links that open on the phone."""
import ipaddress
import os
import stat

from cryptography import x509

from test_resident import make
from vestibule.phone import ensure_cert


def test_certificate_is_made_once_and_remade_when_the_address_changes(tmp_path):
    cert, key = ensure_cert(tmp_path / "certs", "192.168.1.20")
    assert stat.S_IMODE(os.stat(key).st_mode) == 0o600 and stat.S_IMODE(os.stat(tmp_path / "certs").st_mode) == 0o700
    c = x509.load_pem_x509_certificate(cert.read_bytes())
    san = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert ipaddress.ip_address("192.168.1.20") in san.get_values_for_type(x509.IPAddress)
    assert (c.not_valid_after_utc - c.not_valid_before_utc).days <= 398   # Apple's limit for server certificates
    first = cert.read_bytes()
    assert ensure_cert(tmp_path / "certs", "192.168.1.20")[0].read_bytes() == first          # reused
    moved = x509.load_pem_x509_certificate(ensure_cert(tmp_path / "certs", "192.168.1.5")[0].read_bytes())
    assert ipaddress.ip_address("192.168.1.5") in moved.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.IPAddress)


def test_pairing_links_point_at_the_phone_listener(monkeypatch):
    m, b, pol, c = make()
    c.post("/api/cameras", json={"id": "phone", "name": "Phone", "room": "gym"})
    plain = c.post("/api/cameras/phone/pair").json()
    assert plain["link"].startswith("http://testserver/cam#cam=phone&token=") and not plain["phone_ready"]   # made on this computer
    monkeypatch.setenv("VESTIBULE_PHONE_URL", "https://192.168.1.20:8443")
    r = c.post("/api/cameras/phone/pair").json()
    assert r["phone_ready"] and r["link"].startswith("https://192.168.1.20:8443/cam#cam=phone&token=cam_")
    assert r["workout"].startswith("https://192.168.1.20:8443/workout#cam=phone&token=cam_")
    assert r["link"].split("token=")[1] == r["workout"].split("token=")[1]
