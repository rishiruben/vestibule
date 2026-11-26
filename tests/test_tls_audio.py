import math
import os
import stat
import struct
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from cryptography import x509

from vestibule.agent_api import AgentAPI
from vestibule.audio import AudioEvent, AudioIngest, classify_pcm
from vestibule.boundaries import Boundaries, Rule
from vestibule.memory import Memory
from vestibule.policy import Policy
from vestibule.tls import ensure_lan_cert

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 11, 26, 19, 0, tzinfo=TZ).astimezone(timezone.utc)


def _tone_pcm16(freq_hz: float, seconds: float = 0.2, sample_rate: int = 16000, amp: float = 0.5) -> bytes:
    n = int(seconds * sample_rate)
    samples = [int(max(-1.0, min(1.0, amp * math.sin(2.0 * math.pi * freq_hz * i / sample_rate))) * 32767)
               for i in range(n)]
    return struct.pack(f"<{n}h", *samples)


def test_ensure_lan_cert_generates_san_cert_and_reuses(tmp_path):
    cert_dir = tmp_path / "certs"
    r1 = ensure_lan_cert(cert_dir, hosts=["192.168.1.42", "vestibule.lan"])
    assert r1["created"] is True
    assert len(r1["fingerprint_sha256"]) == 64
    assert stat.S_IMODE(os.stat(r1["key"]).st_mode) == 0o600

    cert = x509.load_pem_x509_certificate(r1["cert"].read_bytes())
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    dns = san.get_values_for_type(x509.DNSName)
    ips = [str(ip) for ip in san.get_values_for_type(x509.IPAddress)]
    assert "localhost" in dns and "vestibule.lan" in dns
    assert "127.0.0.1" in ips and "192.168.1.42" in ips

    r2 = ensure_lan_cert(cert_dir, hosts=["192.168.1.42"])
    assert r2["created"] is False and r2["fingerprint_sha256"] == r1["fingerprint_sha256"]


def test_classify_pcm_smoke_alarm_vs_silence():
    silence = b"\x00\x00" * 1024
    assert classify_pcm(silence) is None
    hit = classify_pcm(_tone_pcm16(3100.0))
    assert hit is not None and hit[0] == "smoke_alarm" and hit[1] >= 0.6


def test_audio_ingest_zero_files_and_boundary_enforcement(tmp_path):
    m = Memory()
    m.add_camera("hall", "Hallway cam", "hallway")
    b = Boundaries(m, TZ)
    pol = Policy(m)
    api = AgentAPI(m, pol, clock=lambda: NOW, tz=TZ, boundaries=b)
    ing = AudioIngest(m, boundaries=b)

    r1 = ing.process_event(AudioEvent("doorbell", 0.95, "hall", NOW - timedelta(minutes=5)))
    r_dog = ing.process_event(AudioEvent("dog_bark", 0.9, "hall", NOW - timedelta(minutes=4)))
    r2 = ing.process_pcm("hall", _tone_pcm16(3100.0), ts=NOW - timedelta(minutes=3))
    r3 = ing.process_event(AudioEvent("baby_crying", 0.9, "hall", NOW - timedelta(minutes=1)))
    assert r1["ok"] and r_dog["ok"] and r2["ok"] and r2["kind"] == "smoke_alarm" and "children" in r3["tags"]
    assert list(tmp_path.iterdir()) == []

    g, _ = pol.add_grant("Hermes", kinds=["audio"], detail="summary", history_hours=24, now=NOW)
    evs = [e["what"] for e in api.recent_events(g, hours=1)["events"]]
    assert any("doorbell" in x for x in evs) and any("dog bark" in x for x in evs)
    assert not any("baby" in x for x in evs)

    # Record-scope allowlist excluding audio blocks recording
    b.save(Rule("hall-no-audio", "allowlist", "record", True, {"cameras": ["hall"], "kinds": ["presence"]}))
    r4 = ing.process_event(AudioEvent("doorbell", 0.9, "hall", NOW))
    assert r4["blocked_by"] == "hall-no-audio"
