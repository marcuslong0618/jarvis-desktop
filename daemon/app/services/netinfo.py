"""Non-loopback IPv4 candidates a phone can reach over Wi-Fi / Tailscale.

The console lets the operator pick which address goes into the QR code, because a
desktop usually has several: the Wi-Fi NIC, a Hyper-V/WSL virtual switch, a VPN
tunnel, and Tailscale's ``100.64.0.0/10`` range. Only addresses a phone can
actually route to are offered, and each one is classified so the console can show
「局域网」/「Tailscale」 instead of a bare IP.

Detection is deliberately dependency-free (no ``psutil``, no ``ifconfig`` parsing,
which differs per OS):

1. a UDP ``connect()`` to a public address — this sends **no packet**, it only asks
   the routing table which local address would be used for the default route;
2. ``getaddrinfo(hostname)`` — catches the multi-homed case where the host name
   resolves to every NIC;
3. on Windows, the local adapter table (see ``_windows_adapter_addresses``) — the
   first two are unreliable there: a Clash/TUN adapter claims both the default
   route *and* the host name, so a machine with a perfectly good Wi-Fi NIC at
   ``192.168.1.42`` reports only ``198.18.0.1`` and then gets filtered out as a
   benchmark address, leaving the operator with an empty picker;
4. ``JARVIS_DESKTOP_PAIRING_HOSTS`` — an explicit comma-separated override, which
   is also how the tests pin a deterministic answer.
"""
from __future__ import annotations

import ipaddress
import os
import socket
import subprocess
import sys
from typing import Any, Dict, Iterable, List, Optional

OVERRIDE_ENV = "JARVIS_DESKTOP_PAIRING_HOSTS"

#: Ranges the console labels explicitly. Everything else is reported as ``other``.
TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")
LAN_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)
LINK_LOCAL_NET = ipaddress.ip_network("169.254.0.0/16")
LOOPBACK_NET = ipaddress.ip_network("127.0.0.0/8")
#: RFC 2544 benchmarking range. Windows boxes running a Clash/TUN VPN adapter report
#: ``198.18.0.1`` as their default-route source; a phone can never dial it, so
#: recommending it would send the operator hunting a phantom. Filtered, not labelled.
BENCHMARK_NET = ipaddress.ip_network("198.18.0.0/15")

KIND_LABEL = {"lan": "局域网", "tailscale": "Tailscale", "other": "其他网络"}


def classify(address: str) -> Optional[str]:
    """``lan`` / ``tailscale`` / ``other``, or ``None`` for an unusable address."""
    try:
        ip = ipaddress.IPv4Address(str(address).strip())
    except (ipaddress.AddressValueError, ValueError):
        return None
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_reserved:
        return None
    if ip in LOOPBACK_NET or ip in LINK_LOCAL_NET or ip in BENCHMARK_NET:
        return None
    if ip in TAILSCALE_NET:
        return "tailscale"
    if any(ip in net for net in LAN_NETS):
        return "lan"
    return "other"


def _udp_probe() -> Optional[str]:
    """Default-route source address. ``connect()`` on UDP does not transmit."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.settimeout(0.4)
        probe.connect(("198.51.100.1", 53))  # TEST-NET-2, never actually contacted
        return probe.getsockname()[0]
    except OSError:
        return None
    finally:
        try:
            probe.close()
        except OSError:
            pass


def _hostname_addresses() -> List[str]:
    try:
        host = socket.gethostname()
        infos = socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return []
    out: List[str] = []
    for info in infos:
        sockaddr = info[4]
        if isinstance(sockaddr, tuple) and sockaddr:
            out.append(str(sockaddr[0]))
    return out


def _override_addresses() -> List[str]:
    raw = os.environ.get(OVERRIDE_ENV, "")
    return [item.strip() for item in raw.split(",") if item.strip()]


#: Skip adapters that are never reachable from a phone. Matched case-insensitively
#: against the adapter name; ``classify()`` still makes the final call on the address.
#:
#: Deliberately absent: ``tailscale`` (its 100.64.0.0/10 address *is* the supported
#: remote-pairing route, and the default-route probe would miss it whenever Wi-Fi is
#: the default) and ``meta`` (Clash Verge names its TUN adapter that, but its address
#: is 198.18.x, which ``classify()`` already rejects on range alone).
_WINDOWS_VIRTUAL_MARKERS = (
    "npcap",
    "loopback",
    "hyper-v",
    "vethernet",
    "default switch",
    "wsl",
    "vmware",
    "virtualbox",
    "tap-windows",
    "cfw-tap",
)


def _windows_adapter_addresses() -> List[str]:
    """Every IPv4 bound to an up, non-virtual Windows adapter.

    This only expands the *candidate pool*; ``classify()`` still decides what is
    usable, so the range guards stay in one place. The reason it exists: the UDP
    probe and ``getaddrinfo`` both follow the default route, and a Clash/TUN adapter
    owns it. On a real machine with a healthy Wi-Fi NIC at ``192.168.1.42``, those two
    sources produced ``198.18.0.1`` and nothing else — which ``classify()`` then
    correctly rejected as RFC 2544, leaving the operator an empty address picker.

    Uses ``ipconfig`` rather than ``Get-NetIPAddress``: one process, no execution
    policy involvement, and no locale-sensitive matching. Never raises — a missing or
    unparsable table just returns ``[]`` and the caller keeps the first two sources.
    """
    if sys.platform != "win32":
        return []
    try:
        completed = subprocess.run(
            ["ipconfig"],
            capture_output=True,
            text=True,
            timeout=8,
            # ipconfig writes the OEM code page; never raise on an odd locale.
            encoding="oem",
            errors="replace",
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []

    out: List[str] = []
    adapter = ""
    for line in (completed.stdout or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        # Adapter headers look like "Ethernet adapter cfw-tap:" or
        # "Wireless LAN adapter WLAN:". They are NOT the only colon-terminated
        # lines: field lines with an empty value also end in ':'
        # ("Connection-specific DNS Suffix  . :", "Default Gateway . . . :"), so a
        # bare endswith(':') test would keep resetting the current adapter and every
        # following address would look unaffiliated. Field labels are dot-leaded
        # (" . " runs), headers are not — that is the discriminator.
        if stripped.endswith(":") and " . " not in stripped:
            adapter = stripped[:-1].lower()
            continue
        if any(marker in adapter for marker in _WINDOWS_VIRTUAL_MARKERS):
            continue
        if " : " not in stripped:
            continue
        label, _, value = stripped.partition(" : ")
        # Labels are localized ("IPv4 Address" / "IPv4 地址"), so match on the token.
        if "ipv4" not in label.lower():
            continue
        value = value.strip()
        if value and value not in out:
            out.append(value)
    return out


def _raw_addresses() -> List[str]:
    overridden = _override_addresses()
    if overridden:
        return overridden
    seen: List[str] = []
    for candidate in [
        _udp_probe(),
        *_hostname_addresses(),
        *_windows_adapter_addresses(),
    ]:
        if candidate and candidate not in seen:
            seen.append(candidate)
    return seen


def network_candidates(extra: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
    """Every IPv4 address a phone on the same network could use, best first."""
    addresses = _raw_addresses()
    for item in extra or ():
        if item and item not in addresses:
            addresses.append(item)

    candidates: List[Dict[str, Any]] = []
    for address in addresses:
        kind = classify(address)
        if kind is None:
            continue
        candidates.append(
            {
                "ip": address,
                "kind": kind,
                "label": KIND_LABEL.get(kind, kind),
                "recommended": False,
            }
        )
    # One entry per IP, LAN before Tailscale (a same-Wi-Fi phone has lower latency),
    # then numeric order so the list is stable across calls.
    unique: Dict[str, Dict[str, Any]] = {}
    for item in candidates:
        unique.setdefault(item["ip"], item)
    ordered = sorted(
        unique.values(),
        key=lambda item: (0 if item["kind"] == "lan" else 1 if item["kind"] == "tailscale" else 2, item["ip"]),
    )
    if ordered:
        ordered[0]["recommended"] = True
    return ordered


def is_known_candidate(address: str) -> bool:
    return any(item["ip"] == str(address).strip() for item in network_candidates())


__all__ = [
    "OVERRIDE_ENV",
    "classify",
    "network_candidates",
    "is_known_candidate",
    "KIND_LABEL",
]
