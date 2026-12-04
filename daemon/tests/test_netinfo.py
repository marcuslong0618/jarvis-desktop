"""Windows adapter discovery for the pairing address picker.

The bug this file pinpoints: ``netinfo`` used only a UDP default-route probe and
``getaddrinfo(hostname)``. On a Windows host running a Clash/TUN adapter both of
those resolve to the TUN address (``198.18.0.1``), which is RFC 2544 and correctly
rejected — so the console offered *no* addresses even though a perfectly good Wi-Fi
NIC was bound to ``192.168.1.42``. Enumerating the adapter table is the fix, and it
cannot be exercised through ``JARVIS_DESKTOP_PAIRING_HOSTS`` (that override skips
discovery entirely), hence the direct ``ipconfig`` parsing tests here.
"""
from __future__ import annotations

import subprocess
import sys

import pytest

from app.services import netinfo


def _fake_ipconfig(stdout: str):
    class _Completed:
        returncode = 0

        def __init__(self, text: str) -> None:
            self.stdout = text

    def runner(*args, **kwargs):
        return _Completed(stdout)

    return runner


#: Trimmed from a real Windows 11 ``ipconfig`` on a host with a Clash TUN adapter.
#: Kept verbatim, including the dot-leaded field labels and the empty-value lines
#: that also end in a colon — those are what broke the first parser attempt.
REAL_TABLE = """
Windows IP Configuration


Unknown adapter Meta:

   Connection-specific DNS Suffix  . :
   IPv6 Address. . . . . . . . . . . : fdfe:dcba:9876::1
   IPv4 Address. . . . . . . . . . . : 198.18.0.1
   Subnet Mask . . . . . . . . . . . : 255.255.255.252
   Default Gateway . . . . . . . . . : fdfe:dcba:9876::2
                                       198.18.0.2

Ethernet adapter cfw-tap:

   Media State . . . . . . . . . . . : Media disconnected

Ethernet adapter vEthernet (Default Switch):

   Connection-specific DNS Suffix  . :
   IPv4 Address. . . . . . . . . . . : 172.29.80.1
   Subnet Mask . . . . . . . . . . . : 255.255.240.0
   Default Gateway . . . . . . . . . :

Wireless LAN adapter WLAN:

   Connection-specific DNS Suffix  . :
   IPv6 Address. . . . . . . . . . . : 240e:390::1
   IPv4 Address. . . . . . . . . . . : 192.168.1.42
   Subnet Mask . . . . . . . . . . . : 255.255.255.0
   Default Gateway . . . . . . . . . : 192.168.1.1

Ethernet adapter Tailscale:

   Connection-specific DNS Suffix  . :
   IPv4 Address. . . . . . . . . . . : 100.101.102.103
   Subnet Mask . . . . . . . . . . . : 255.192.0.0
"""


@pytest.fixture()
def windows_only(monkeypatch):
    monkeypatch.setattr(netinfo.sys, "platform", "win32")


def test_adapter_table_is_parsed_and_virtual_adapters_skipped(monkeypatch, windows_only) -> None:
    monkeypatch.setattr(subprocess, "run", _fake_ipconfig(REAL_TABLE))
    found = netinfo._windows_adapter_addresses()
    # cfw-tap / vEthernet / Npcap are virtual; Meta is kept but its 198.18.x is
    # dropped later by classify(). Tailscale must survive: it is the supported way
    # to pair a phone that is not on the same Wi-Fi.
    assert "192.168.1.42" in found
    assert "100.101.102.103" in found
    assert "172.29.80.1" not in found
    assert "169.254.61.87" not in found


def test_classify_rejects_tun_and_accepts_the_real_nic(monkeypatch, windows_only) -> None:
    monkeypatch.setattr(subprocess, "run", _fake_ipconfig(REAL_TABLE))
    kinds = {item["ip"]: item["kind"] for item in netinfo.network_candidates()}
    assert kinds.get("198.18.0.1") is None, "RFC 2544 must never be offered"
    assert kinds.get("192.168.1.42") == "lan"
    assert kinds.get("100.101.102.103") == "tailscale"


def test_a_field_line_ending_in_colon_must_not_reset_the_adapter(monkeypatch, windows_only) -> None:
    """Regression: ``Connection-specific DNS Suffix  . :`` ends in a colon too.

    The first parser treated every colon-terminated line as an adapter header, so by
    the time the IPv4 line was reached the adapter name was the field label and the
    virtual-adapter filter never matched.
    """
    table = """
Ethernet adapter vEthernet (Default Switch):

   Connection-specific DNS Suffix  . :
   IPv4 Address. . . . . . . . . . . : 172.29.80.1

Wireless LAN adapter WLAN:

   Connection-specific DNS Suffix  . :
   IPv4 Address. . . . . . . . . . . : 192.168.1.42
"""
    monkeypatch.setattr(subprocess, "run", _fake_ipconfig(table))
    found = netinfo._windows_adapter_addresses()
    assert found == ["192.168.1.42"]


def test_missing_ipconfig_never_raises(monkeypatch, windows_only) -> None:
    def boom(*args, **kwargs):
        raise OSError("ipconfig is not on PATH")

    monkeypatch.setattr(subprocess, "run", boom)
    assert netinfo._windows_adapter_addresses() == []


def test_non_windows_skips_the_adapter_table(monkeypatch) -> None:
    """Never shell out to ``ipconfig`` on POSIX: it does not exist there."""
    calls = []

    def spy(*args, **kwargs):
        calls.append(args)
        raise AssertionError("ipconfig must not run on POSIX")

    monkeypatch.setattr(subprocess, "run", spy)
    monkeypatch.setattr(netinfo.sys, "platform", "darwin")
    assert netinfo._windows_adapter_addresses() == []
    assert calls == []


def test_override_still_wins_over_discovery(monkeypatch) -> None:
    """The env override is the deterministic escape hatch and must stay authoritative."""
    monkeypatch.setenv(netinfo.OVERRIDE_ENV, "192.168.50.7")
    monkeypatch.setattr(
        netinfo,
        "_windows_adapter_addresses",
        lambda: ["10.1.2.3"],
    )
    ips = [item["ip"] for item in netinfo.network_candidates()]
    assert ips == ["192.168.50.7"]
