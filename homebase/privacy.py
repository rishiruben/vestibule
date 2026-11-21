"""Where pixels may go. The one rule the whole product rests on, enforced in code.

Every frame carries a provenance:
- HOME: from the resident's cameras. May only be sent to a loopback or private-LAN IP address
  (or `localhost` / an mDNS `.local` name). Public hostnames are refused even if they happen to
  resolve to a private address, so DNS can never redirect home frames out of the house.
- PUBLIC: a public or synthetic image (CC0 eval set, benchmark clips). May go to any endpoint,
  including a cloud-hosted open-weights model used for the model-size comparison.

The check runs before any network call, and the HTTP client never follows redirects.
"""
from __future__ import annotations

import enum
import ipaddress
from urllib.parse import urlparse


class Provenance(str, enum.Enum):
    HOME = "home"
    PUBLIC = "public"


class PrivacyError(RuntimeError):
    """Raised when a frame would leave the house."""


def is_local_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if ip.is_unspecified or ip.is_multicast:
        return False
    return ip.is_loopback or ip.is_private or ip.is_link_local


def check_frame_destination(provenance: Provenance, url: str) -> None:
    """Raise PrivacyError unless a frame of this provenance may be sent to `url`."""
    if Provenance(provenance) is Provenance.HOME and not is_local_url(url):
        host = urlparse(url).hostname or url
        raise PrivacyError(f"Refused: home frames may only go to a local model, not {host}.")
