from __future__ import annotations

import asyncio
import ipaddress
import locale
import logging
import os
import re
import socket
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = PROJECT_ROOT / "config.js"

DEFAULT_SYNC_INTERVAL_SECONDS = 10.0
_API_BASE_URL_PATTERN = re.compile(
    r"apiBaseUrl\s*:\s*(?P<quote>['\"])(?P<url>https?://[^'\"]+)(?P=quote)"
)
_IPV4_LINE_PATTERN = re.compile(
    r"\bIPv4[^:：]*[:：]\s*(\d{1,3}(?:\.\d{1,3}){3})",
    re.IGNORECASE,
)
_WIRELESS_ADAPTER_PATTERN = re.compile(
    r"wireless|wi-?fi|wlan|无线",
    re.IGNORECASE,
)
_PHYSICAL_ETHERNET_PATTERN = re.compile(r"ethernet|以太网", re.IGNORECASE)
_EXCLUDED_ADAPTER_PATTERN = re.compile(
    (
        r"vpn|radmin|tailscale|zerotier|wireguard|tunnel|loopback|"
        r"vethernet|wsl|docker|vmware|virtualbox|hyper-v|bluetooth|"
        r"teredo|isatap|pseudo|虚拟|隧道|环回"
    ),
    re.IGNORECASE,
)


@dataclass(frozen=True)
class DevIpSyncResult:
    previous_url: str
    current_url: str
    changed: bool


def auto_sync_enabled() -> bool:
    value = os.getenv("COMMUNITY_AUTO_SYNC_DEV_IP", "1").strip().lower()
    return value not in {"0", "false", "off", "no"}


def sync_interval_seconds() -> float:
    raw_value = os.getenv(
        "COMMUNITY_DEV_IP_SYNC_INTERVAL_SECONDS",
        str(DEFAULT_SYNC_INTERVAL_SECONDS),
    )
    try:
        return max(2.0, float(raw_value))
    except ValueError:
        return DEFAULT_SYNC_INTERVAL_SECONDS


def detect_lan_ipv4() -> str | None:
    override = os.getenv("COMMUNITY_DEV_HOST", "").strip()
    if override:
        try:
            ipaddress.IPv4Address(override)
        except ipaddress.AddressValueError:
            logger.warning("Ignoring invalid COMMUNITY_DEV_HOST: %s", override)
        else:
            return override

    if sys.platform == "win32":
        adapters = _windows_ipv4_adapters()
        return _select_preferred_lan_ipv4(adapters)

    return _default_route_ipv4()


def sync_miniprogram_api_base_url(
    config_path: Path = CONFIG_PATH,
) -> DevIpSyncResult | None:
    try:
        with config_path.open("r", encoding="utf-8", newline="") as config_file:
            original_text = config_file.read()
    except OSError:
        return None

    match = _API_BASE_URL_PATTERN.search(original_text)
    if match is None:
        return None

    lan_ip = detect_lan_ipv4()
    if lan_ip is None:
        return None

    previous_url = match.group("url")
    parsed_url = urlsplit(previous_url)
    port = parsed_url.port or 8000

    configured_port = os.getenv("COMMUNITY_API_PORT", "").strip()
    if configured_port:
        try:
            parsed_port = int(configured_port)
        except ValueError:
            logger.warning("Ignoring invalid COMMUNITY_API_PORT: %s", configured_port)
        else:
            if 1 <= parsed_port <= 65535:
                port = parsed_port

    current_url = f"{parsed_url.scheme or 'http'}://{lan_ip}:{port}"
    changed = current_url != previous_url
    if changed:
        updated_text = (
            original_text[: match.start("url")]
            + current_url
            + original_text[match.end("url") :]
        )
        try:
            with config_path.open("w", encoding="utf-8", newline="") as config_file:
                config_file.write(updated_text)
        except OSError:
            logger.exception("Failed to update miniprogram config.js")
            return None
        logger.info(
            "Updated miniprogram API base URL: %s -> %s",
            previous_url,
            current_url,
        )

    return DevIpSyncResult(
        previous_url=previous_url,
        current_url=current_url,
        changed=changed,
    )


async def watch_miniprogram_api_base_url() -> None:
    while True:
        await asyncio.sleep(sync_interval_seconds())
        try:
            await asyncio.to_thread(sync_miniprogram_api_base_url)
        except Exception:
            logger.exception("Failed while checking the development computer IP")


def _windows_ipv4_adapters() -> list[tuple[str, str]]:
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = subprocess.run(
            ["ipconfig"],
            capture_output=True,
            check=False,
            timeout=3,
            creationflags=creation_flags,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return _parse_ipconfig_adapters(_decode_command_output(completed.stdout))


def _decode_command_output(payload: bytes) -> str:
    encodings = [
        locale.getpreferredencoding(False),
        "utf-8",
        "mbcs",
    ]
    attempted: set[str] = set()
    for encoding in encodings:
        normalized = encoding.lower()
        if normalized in attempted:
            continue
        attempted.add(normalized)
        try:
            return payload.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return payload.decode("utf-8", errors="replace")


def _parse_ipconfig_adapters(output: str) -> list[tuple[str, str]]:
    adapters: list[tuple[str, str]] = []
    current_adapter: str | None = None

    for line in output.splitlines():
        stripped = line.strip()
        if not stripped:
            continue

        if not line[0].isspace() and stripped.endswith((":", "：")):
            current_adapter = stripped[:-1].strip()
            continue

        if current_adapter is None:
            continue
        ipv4_match = _IPV4_LINE_PATTERN.search(line)
        if ipv4_match is not None:
            adapters.append((current_adapter, ipv4_match.group(1)))

    return adapters


def _select_preferred_lan_ipv4(adapters: list[tuple[str, str]]) -> str | None:
    candidates: list[tuple[int, int, str]] = []
    for index, (adapter_name, ip_text) in enumerate(adapters):
        if _EXCLUDED_ADAPTER_PATTERN.search(adapter_name):
            continue
        try:
            address = ipaddress.IPv4Address(ip_text)
        except ipaddress.AddressValueError:
            continue
        if (
            address.is_loopback
            or address.is_link_local
            or address.is_unspecified
            or address.is_multicast
        ):
            continue

        if _WIRELESS_ADAPTER_PATTERN.search(adapter_name):
            priority = 0
        elif _PHYSICAL_ETHERNET_PATTERN.search(adapter_name):
            priority = 1
        else:
            priority = 2
        candidates.append((priority, index, str(address)))

    if not candidates:
        return None
    candidates.sort()
    return candidates[0][2]


def _default_route_ipv4() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as connection:
            connection.connect(("192.0.2.1", 80))
            address = ipaddress.IPv4Address(connection.getsockname()[0])
    except (OSError, ipaddress.AddressValueError):
        return None
    if address.is_loopback or address.is_link_local or address.is_unspecified:
        return None
    return str(address)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    sync_result = sync_miniprogram_api_base_url()
    if sync_result is None:
        raise SystemExit("无法检测到可用的局域网 IPv4 地址，config.js 未修改")
    print(f"Mini program API base URL: {sync_result.current_url}")
