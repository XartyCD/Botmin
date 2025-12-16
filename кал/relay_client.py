#!/usr/bin/env python3
"""
Minimal Python frontend for the botmin signal server (Radmin-like VPN).

Features:
    * loads configuration from CLI args or .env
    * establishes WebSocket session (/ws), performs auth + join
    * keeps peer list updated and prints realtime events
    * interactive shell with /peers, /ping, /say <peer> <message>, /raw
    * optional TUN bridge to tunnel IP packets between peers

Dependencies:
    pip install websockets
Usage example:
    python3 front/relay_client.py --env .env --name laptop

This is a signalling frontend: it shows peers and lets you exchange simple
messages encapsulated via the signalling channel. Hook your actual VPN/p2p
logic where TODO comments are located.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
import contextlib
import fcntl
import json
import os
import struct
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional
from urllib.parse import urlparse

try:
    import websockets
except ImportError as exc:  # pragma: no cover - dependency hint
    print("websockets package missing. Install via `pip install websockets`", file=sys.stderr)
    raise


def load_env_file(path: str) -> None:
    file_path = Path(path)
    if not file_path.exists():
        return
    for raw in file_path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def env_default(key: str, fallback: str = "") -> str:
    return os.getenv(key, fallback)


def env_bool(key: str, fallback: bool = False) -> bool:
    value = os.getenv(key)
    if value is None:
        return fallback
    return value.strip().lower() in {"1", "true", "yes", "on"}


def cidr_prefix(cidr: str) -> int:
    if "/" not in cidr:
        return 24
    try:
        return int(cidr.split("/", 1)[1])
    except ValueError:
        return 24


@dataclass
class ClientConfig:
    url: str
    token: str
    name: str = ""
    api_base: str = ""
    env_file: Optional[str] = None
    tun_enabled: bool = False
    tun_iface: str = "tunbot0"
    tun_mtu: int = 1380
    tun_cidr: str = "10.55.0.0/24"


@dataclass
class PeerRegistry:
    peers: Dict[str, tuple[str, str]] = field(default_factory=dict)

    def update_list(self, peer_list):
        self.peers = {
            item.get("peer_id"): (item.get("name") or "", item.get("lan") or "")
            for item in peer_list
        }

    def add(self, peer_id: str, name: str, lan: str) -> None:
        self.peers[peer_id] = (name, lan)

    def remove(self, peer_id: str) -> None:
        self.peers.pop(peer_id, None)

    def format(self) -> str:
        if not self.peers:
            return "(empty)"
        lines = []
        for pid, (name, lan) in self.peers.items():
            label = name or pid
            if lan:
                label += f" [{lan}]"
            else:
                label += f" ({pid})"
            lines.append(label)
        return "\n".join(lines)


class TunDevice:
    """Simple /dev/net/tun wrapper for Linux."""

    TUN_PATH = "/dev/net/tun"
    TUNSETIFF = 0x400454ca
    IFF_TUN = 0x0001
    IFF_NO_PI = 0x1000

    def __init__(self, name: str, addr_cidr: str, mtu: int = 1380):
        self.fd = os.open(self.TUN_PATH, os.O_RDWR)
        ifname = name.encode()
        if len(ifname) >= 16:
            raise ValueError("interface name too long")
        ifr = struct.pack("16sH", ifname, self.IFF_TUN | self.IFF_NO_PI)
        res = fcntl.ioctl(self.fd, self.TUNSETIFF, ifr)
        self.name = res[:16].split(b"\x00", 1)[0].decode()
        self.addr = addr_cidr
        self.mtu = mtu
        self._configure()

    def _configure(self) -> None:
        cmds = [
            ["ip", "link", "set", self.name, "mtu", str(self.mtu)],
        ]
        if self.addr:
            cmds.append(["ip", "addr", "replace", self.addr, "dev", self.name])
        cmds.append(["ip", "link", "set", self.name, "up"])
        for cmd in cmds:
            subprocess.run(cmd, check=True)

    def read(self, size: int = 2048) -> bytes:
        return os.read(self.fd, size)

    def write(self, data: bytes) -> None:
        os.write(self.fd, data)

    def close(self) -> None:
        if self.fd:
            os.close(self.fd)
            self.fd = 0


class SignalClient:
    def __init__(self, cfg: ClientConfig):
        self.cfg = cfg
        self.ws: Optional[websockets.WebSocketClientProtocol] = None
        self.peers = PeerRegistry()
        self.peer_id = ""
        self.self_ip = ""
        self._stop = asyncio.Event()
        self.tun: Optional[TunDevice] = None
        self._tun_task: Optional[asyncio.Task] = None

    async def run(self) -> None:
        async with websockets.connect(self.cfg.url, ping_interval=None) as ws:
            self.ws = ws
            await self._authenticate()
            await self._join_room()
            await self._interactive_loop()

    async def _authenticate(self) -> None:
        assert self.ws
        await self._send({"type": "auth", "data": {"token": self.cfg.token}})
        raw = await self.ws.recv()
        msg = json.loads(raw)
        if msg.get("type") != "welcome":
            raise RuntimeError(f"unexpected handshake message: {msg}")
        data = msg.get("data") or {}
        self.peer_id = data.get("peer_id", "")
        print(f"[+] connected as peer {self.peer_id}")

    async def _join_room(self) -> None:
        assert self.ws
        await self._send({"type": "join", "data": {"name": self.cfg.name}})

    async def _interactive_loop(self) -> None:
        assert self.ws
        loop = asyncio.get_running_loop()
        tasks = [
            asyncio.create_task(self._receiver()),
            asyncio.create_task(self._stdin_reader(loop)),
        ]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        for task in done:
            if task.exception():
                raise task.exception()

    async def _ensure_tun(self, ip_addr: str) -> None:
        if not self.cfg.tun_enabled or not ip_addr or self.tun:
            return
        if os.geteuid() != 0:
            raise RuntimeError("TUN requires root privileges (run as root or with CAP_NET_ADMIN)")
        prefix = cidr_prefix(self.cfg.tun_cidr)
        addr_cidr = f"{ip_addr}/{prefix}"
        self.tun = await asyncio.to_thread(
            TunDevice,
            self.cfg.tun_iface,
            addr_cidr,
            self.cfg.tun_mtu,
        )
        print(f"[tun] {self.tun.name} up at {addr_cidr}")
        await asyncio.to_thread(
            subprocess.run,
            ["ip", "route", "replace", self.cfg.tun_cidr, "dev", self.tun.name],
            check=True,
        )
        self._tun_task = asyncio.create_task(self._pump_tun_to_ws())

    async def _pump_tun_to_ws(self) -> None:
        assert self.tun
        try:
            while not self._stop.is_set():
                data = await asyncio.to_thread(self.tun.read)
                if not data:
                    continue
                payload = base64.b64encode(data).decode()
                await self._send({"type": "tun_data", "data": {"payload": payload}})
        except asyncio.CancelledError:
            return
        except Exception as err:
            print(f"[tun] send error: {err}")

    async def _receiver(self) -> None:
        assert self.ws
        async for raw in self.ws:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                print(f"[!] invalid JSON: {raw}")
                continue
            await self._handle_message(msg)

    async def _stdin_reader(self, loop) -> None:
        print(
            "Commands: /peers, /ping, /say <peer_id> <message>, /raw <json>, /quit",
            flush=True,
        )
        while not self._stop.is_set():
            line = await loop.run_in_executor(None, sys.stdin.readline)
            if not line:
                self._stop.set()
                break
            line = line.strip()
            if not line:
                continue
            if line in ("/quit", "/exit"):
                self._stop.set()
                break
            if line == "/peers":
                print("[peers]\n" + self.peers.format())
                continue
            if line == "/ping":
                await self._send({"type": "ping"})
                continue
            if line.startswith("/say "):
                parts = line.split(" ", 2)
                if len(parts) < 3:
                    print("usage: /say <peer_id> <message>")
                    continue
                target, message = parts[1], parts[2]
                body = {"text": message}
                await self._signal_peer(target, body, msg_type="candidate")
                continue
            if line.startswith("/raw "):
                payload = line[len("/raw ") :]
                try:
                    json.loads(payload)
                except json.JSONDecodeError as err:
                    print(f"invalid json: {err}")
                    continue
                await self._send_raw(payload)
                continue
            print(f"unknown command: {line}")
        await self._shutdown()

    async def _send_raw(self, payload: str) -> None:
        assert self.ws
        await self.ws.send(payload)

    async def _signal_peer(self, peer_id: str, body: dict, msg_type: str = "candidate") -> None:
        payload = {"type": msg_type, "to": peer_id, "data": body}
        await self._send(payload)

    async def _send(self, payload: dict) -> None:
        assert self.ws
        await self.ws.send(json.dumps(payload))

    async def _handle_message(self, msg: dict) -> None:
        typ = msg.get("type")
        if typ == "peer_list":
            data = msg.get("data") or {}
            self_info = data.get("self") or {}
            self.self_ip = self_info.get("lan", "")
            peers = data.get("peers") or []
            self.peers.update_list(peers)
            print(f"[+] joined network with peers:\n{self.peers.format()}")
            await self._ensure_tun(self.self_ip)
            return
        if typ == "peer_joined":
            data = msg.get("data") or {}
            peer_id = data.get("peer_id")
            name = data.get("name", "")
            lan = data.get("lan", "")
            self.peers.add(peer_id, name, lan)
            print(f"[+] peer joined: {peer_id} ({name})")
            return
        if typ == "peer_left":
            data = msg.get("data") or {}
            peer_id = data.get("peer_id")
            if peer_id:
                self.peers.remove(peer_id)
                print(f"[-] peer left: {peer_id}")
            return
        if typ == "tun_data":
            await self._handle_tun_payload(msg)
            return
        if typ in {"candidate", "offer", "answer"}:
            data = msg.get("data") or {}
            sender = data.get("from")
            body = data.get("body")
            print(f"[signal:{typ}] from {sender}: {json.dumps(body)}")
            # TODO: plug your actual VPN/WebRTC transport here.
            return
        if typ == "pong":
            print("[pong]")
            return
        if typ == "error":
            data = msg.get("data") or {}
            print(f"[error] {data.get('message')}")
            return
        print(f"[server] {json.dumps(msg)}")

    async def _shutdown(self) -> None:
        assert self.ws
        await self.ws.close()
        self._stop.set()
        if self._tun_task:
            self._tun_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._tun_task
        if self.tun:
            await asyncio.to_thread(self.tun.close)

    async def _handle_tun_payload(self, msg: dict) -> None:
        if not self.tun:
            return
        data = msg.get("data") or {}
        body = data.get("body") or {}
        payload = body.get("payload")
        if not payload:
            return
        try:
            packet = base64.b64decode(payload)
        except binascii.Error as err:
            print(f"[tun] decode error: {err}")
            return
        await asyncio.to_thread(self.tun.write, packet)


DEFAULT_ENV = Path(__file__).resolve().parents[1] / ".env"


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Python frontend for botmin signal server")
    parser.add_argument(
        "--env",
        default=str(DEFAULT_ENV),
        help=f"path to env file (default: {DEFAULT_ENV})",
    )
    parser.add_argument("--url", default=None, help="websocket URL (default from SIGNAL_URL)")
    parser.add_argument("--token", default=None, help="SIGNAL_TOKEN")
    parser.add_argument("--name", default="", help="display name")
    parser.add_argument("--tun", action="store_true", help="enable TUN bridge")
    parser.add_argument(
        "--tun-iface", default=None, help="TUN interface name (default SIGNAL_TUN_IFACE)"
    )
    parser.add_argument("--tun-mtu", type=int, default=None, help="TUN MTU")
    return parser.parse_args(argv)


def build_config(args: argparse.Namespace) -> ClientConfig:
    load_env_file(args.env)
    url = args.url or env_default("SIGNAL_URL", "ws://127.0.0.1:8085/ws")
    token = args.token or env_default("SIGNAL_TOKEN")
    name = args.name or ""
    tun_enabled = args.tun or env_bool("SIGNAL_TUN_ENABLE", False)
    tun_iface = args.tun_iface or env_default("SIGNAL_TUN_IFACE", "tunbot0")
    tun_mtu = args.tun_mtu or int(env_default("SIGNAL_TUN_MTU", "1380"))
    tun_cidr = env_default("SIGNAL_TUN_CIDR", "10.55.0.0/24")
    missing = [k for k, v in [("SIGNAL_URL", url), ("SIGNAL_TOKEN", token)] if not v]
    if missing:
        raise SystemExit(f"Missing configuration values: {', '.join(missing)}")
    return ClientConfig(
        url=url,
        token=token,
        name=name,
        env_file=args.env,
        tun_enabled=tun_enabled,
        tun_iface=tun_iface,
        tun_mtu=tun_mtu,
        tun_cidr=tun_cidr,
    )


async def main_async(argv=None) -> None:
    args = parse_args(argv)
    cfg = build_config(args)
    client = SignalClient(cfg)
    await client.run()


def main():
    try:
        asyncio.run(main_async())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
