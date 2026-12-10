# SPDX-License-Identifier: LicenseRef-PolyForm-Strict-1.0.0
"""BMW ENET & ZGW (diagnostic gateway) auto-discovery."""

from __future__ import annotations

import re
import socket
import subprocess
from typing import Any

# Supported NBTevo firmware versions listed by community ID6 apps (e.g. BEAMer, BoostDeck, HUD Gauges)
KNOWN_SUPPORTED_NBTEVO = {
    "K17052I", "L17252I", "M17345I", "M17365I", "N18032I", "N18092I",
    "O18184I", "P18362I", "Q18491I", "R19101I", "R19144I", "S19221I",
    "S19322I", "T18501I", "T21424I", "T23235J", "T24081I", "U19384I",
    "V20153I", "W20204I", "X20511I", "Y21432J", "Y22292I", "Y23236I",
    "Y24073J",
}

ZGW_DISCOVERY_PACKET = b"\x00\x00\x00\x00\x00\x11"
ZGW_UDP_PORT = 6811
DEFAULT_HU_IP = "169.254.199.99"


def find_link_local_ips() -> list[str]:
    """Return local 169.254.x.x IPv4 addresses (typical for BMW ENET adapters)."""
    ips: list[str] = []
    try:
        out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=3.0).stdout
        for m in re.finditer(r"\binet\s+(169\.254\.\d+\.\d+)\b", out):
            ip = m.group(1)
            if ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    return ips


def parse_zgw_reply(data: bytes, ip: str) -> dict[str, Any]:
    text = data.decode("ascii", errors="ignore")
    diag_m = re.search(r"DIAGADR([0-9A-Fa-f]{2})", text)
    mac_m = re.search(r"BMWMAC([0-9A-Fa-f]{12})", text)
    vin_m = re.search(r"BMWVIN([A-HJ-NPR-Z0-9]{17})", text)
    mac_raw = mac_m.group(1).upper() if mac_m else None
    mac_fmt = ":".join(mac_raw[i : i + 2] for i in range(0, 12, 2)) if mac_raw else None
    return {
        "ip": ip,
        "diag_addr": f"DIAGADR{diag_m.group(1).upper()}" if diag_m else None,
        "mac": mac_fmt,
        "vin": vin_m.group(1) if vin_m else None,
    }


def discover_zgw(timeout: float = 1.8) -> list[dict[str, Any]]:
    """Broadcast BMW ZGW discovery on local 169.254.x.x ENET interfaces."""
    found: dict[str, dict[str, Any]] = {}
    bind_ips = find_link_local_ips() or ["0.0.0.0"]
    for local_ip in bind_ips:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            s.bind((local_ip, 0))
            s.settimeout(timeout)
            s.sendto(ZGW_DISCOVERY_PACKET, ("169.254.255.255", ZGW_UDP_PORT))
            while True:
                try:
                    data, addr = s.recvfrom(1024)
                    gw_ip = addr[0]
                    if gw_ip not in found:
                        found[gw_ip] = parse_zgw_reply(data, gw_ip)
                except socket.timeout:
                    break
        except OSError:
            pass
        finally:
            s.close()
    return list(found.values())


def probe_tcp(ip: str, port: int, timeout: float = 1.2) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect((ip, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def discover_car_network() -> dict[str, Any]:
    """Detect ENET link, BMW ZGW diagnostic gateway, and NBT Evo SSH reachability."""
    enet_ips = find_link_local_ips()
    gateways = discover_zgw()
    hu_ssh_open = probe_tcp(DEFAULT_HU_IP, 22, timeout=1.2)
    return {
        "enet_ips": enet_ips,
        "enet_connected": len(enet_ips) > 0,
        "headunit_ip": DEFAULT_HU_IP,
        "headunit_ssh_open": hu_ssh_open,
        "gateways": gateways,
        "primary_gateway": gateways[0] if gateways else None,
    }


def is_supported_nbtevo_firmware(version_text: str | None) -> bool | None:
    if not version_text:
        return None
    m = re.search(r"NBTevo_([A-Z]\d{5}[A-Z])", version_text)
    if not m:
        return None
    return m.group(1) in KNOWN_SUPPORTED_NBTEVO
