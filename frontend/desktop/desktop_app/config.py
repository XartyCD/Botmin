from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import List

BASE_DIR = Path(__file__).resolve().parent
DESKTOP_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_ROOT = DESKTOP_ROOT.parent
PROJECT_ROOT = FRONTEND_ROOT.parent
REPO_ENV = DESKTOP_ROOT / ".env"
BACKEND_ENV = PROJECT_ROOT / "backend" / ".env"
DEFAULT_ENV = BASE_DIR / "defaults" / "env"
SYSTEM_ENV = Path("/etc/botmin-desktop/env")
USER_ENV = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "botmin-desktop" / "env"
AUTO_CONNECT = False
AUTO_CONNECT_NAME = ""


def _consume_launch_flags() -> None:
    global AUTO_CONNECT, AUTO_CONNECT_NAME
    argv = sys.argv
    if "--autoconnect" in argv:
        idx = argv.index("--autoconnect")
        AUTO_CONNECT = True
        if idx + 1 < len(argv):
            AUTO_CONNECT_NAME = argv[idx + 1]
            del argv[idx : idx + 2]
        else:
            del argv[idx]


def load_env_file(path: Path) -> bool:
    if not path or not path.exists():
        return False
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    return True


def env_default(key: str, fallback: str = "") -> str:
    return os.getenv(key, fallback)


def env_bool(key: str, fallback: bool = False) -> bool:
    value = os.getenv(key)
    if value is None:
        return fallback
    return value.strip().lower() in {"1", "true", "yes", "on"}


def env_int(key: str, fallback: int) -> int:
    value = os.getenv(key)
    if value is None or not value.strip():
        return fallback
    try:
        return int(value.strip())
    except ValueError:
        return fallback


def cidr_prefix(cidr: str) -> int:
    if "/" not in cidr:
        return 24
    try:
        return int(cidr.split("/", 1)[1])
    except ValueError:
        return 24


@dataclass
class RuntimeConfig:
    ws_url: str
    token: str
    tun_enabled: bool
    tun_iface: str
    tun_mtu: int
    tun_cidr: str
    host_cmd: List[str]
    default_name: str


def load_runtime_config() -> RuntimeConfig:
    load_configuration_env()
    ws_url = env_default("SIGNAL_URL", "ws://localhost:8080/ws")
    token = env_default("SIGNAL_TOKEN")
    if not token:
        raise RuntimeError("SIGNAL_TOKEN must be set in env/.env")
    tun_enabled = env_bool("SIGNAL_TUN_ENABLE", False)
    tun_iface = env_default("SIGNAL_TUN_IFACE", "tunbot0")
    tun_mtu = env_int("SIGNAL_TUN_MTU", 1380)
    tun_cidr = env_default("SIGNAL_TUN_CIDR", "10.55.0.0/24")
    host_cmd_raw = env_default("SIGNAL_HOST_CMD", "").strip()
    host_cmd = host_cmd_raw.split() if host_cmd_raw else []
    default_name = env_default("SIGNAL_CLIENT_NAME", "")
    return RuntimeConfig(
        ws_url=ws_url,
        token=token,
        tun_enabled=tun_enabled,
        tun_iface=tun_iface,
        tun_mtu=tun_mtu,
        tun_cidr=tun_cidr,
        host_cmd=host_cmd,
        default_name=default_name,
    )

def load_configuration_env() -> Path | None:
    candidates = []
    override = os.getenv("BOTMIN_ENV")
    if override:
        candidates.append(Path(override))
    candidates.extend([USER_ENV, SYSTEM_ENV, REPO_ENV, BACKEND_ENV, DEFAULT_ENV])
    for candidate in candidates:
        if load_env_file(candidate):
            return candidate
    return None


_consume_launch_flags()
