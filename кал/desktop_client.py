#!/usr/bin/env python3
"""
Desktop client for Botmin VPN using Tkinter.

Features:
    * single input for nickname (server URLs + token come from env/.env)
    * connect/disconnect buttons
    * live peer list (from WebSocket signalling)
    * presence list (polling REST /presence)
    * optional TUN bridge (SIGNAL_TUN_ENABLE=1) for real LAN connectivity

Requirements:
    pip install websockets
    (Tkinter ships with the standard CPython builds on Windows/Linux)
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import os
import struct
import subprocess
import sys
import threading
import customtkinter as ctk
from dataclasses import dataclass
from pathlib import Path
from tkinter import messagebox
from typing import ClassVar, List, Optional
import fcntl

import websockets

DEFAULT_ENV = Path(__file__).resolve().parents[1] / ".env"
AUTO_CONNECT = False
AUTO_CONNECT_NAME = ""


def _consume_launch_flags():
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


_consume_launch_flags()


def load_env_file(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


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
class ClientConfig:
    ws_url: str
    token: str
    name: str
    tun_enabled: bool
    tun_iface: str
    tun_mtu: int
    tun_cidr: str


class TunDevice:
    """Minimal /dev/net/tun wrapper for Linux."""

    TUN_PATH = "/dev/net/tun"
    _host_cmd: ClassVar[List[str]] = []
    TUNSETIFF = 0x400454CA
    IFF_TUN = 0x0001
    IFF_NO_PI = 0x1000

    def __init__(self, name: str, addr_cidr: str, mtu: int):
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
        commands = [
            [*self.host_cmd(), "ip", "link", "set", self.name, "mtu", str(self.mtu)],
        ]
        if self.addr:
            commands.append(
                [*self.host_cmd(), "ip", "addr", "replace", self.addr, "dev", self.name]
            )
        commands.append([*self.host_cmd(), "ip", "link", "set", self.name, "up"])
        for cmd in commands:
            subprocess.run(cmd, check=True)

    def read(self, size: int = 2048) -> bytes:
        return os.read(self.fd, size)

    def write(self, data: bytes) -> None:
        os.write(self.fd, data)

    def close(self) -> None:
        if getattr(self, "fd", 0):
            os.close(self.fd)
            self.fd = 0

    @classmethod
    def configure_host_prefix(cls, prefix: List[str]) -> None:
        cls._host_cmd = prefix

    @classmethod
    def host_cmd(cls) -> List[str]:
        return cls._host_cmd or []


class SignalClient:
    def __init__(self, cfg: ClientConfig, ui: "App"):
        self.cfg = cfg
        self.ui = ui
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.thread: Optional[threading.Thread] = None
        self.ws: Optional[websockets.WebSocketClientProtocol] = None
        self.stop_event: Optional[asyncio.Event] = None
        self.self_ip: str = ""
        self.tun: Optional[TunDevice] = None
        self._tun_task: Optional[asyncio.Task] = None

    def start(self):
        self.thread = threading.Thread(target=self._thread_main, daemon=True)
        self.thread.start()

    def stop(self):
        loop = self.loop
        if not loop:
            return
        asyncio.run_coroutine_threadsafe(self._request_stop(), loop)

    async def _request_stop(self):
        if self.stop_event and not self.stop_event.is_set():
            self.stop_event.set()
        if self.ws:
            await self.ws.close()

    def _thread_main(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.stop_event = asyncio.Event()
        self.loop.create_task(self._run())
        self.loop.run_forever()
        self.loop.close()
        self.loop = None
        self.stop_event = None
        self.ui.post(self.ui.on_client_stopped)

    async def _run(self):
        try:
            self.ui.post(lambda: self.ui.set_status("Connecting…", online=False))
            async with websockets.connect(self.cfg.ws_url, ping_interval=None) as ws:
                self.ws = ws
                await ws.send(json.dumps({"type": "auth", "data": {"token": self.cfg.token}}))
                await self._handle_messages(ws)
        except Exception as err:
            self.ui.post(lambda: self.ui.show_error(f"Connection error: {err}"))
            self.ui.post(lambda: self.ui.set_status("Offline", online=False))
        finally:
            await self._teardown_tun()
            self.ws = None
            if self.loop:
                self.loop.call_soon(self.loop.stop)

    async def _handle_messages(self, ws: websockets.WebSocketClientProtocol):
        recv_task = asyncio.create_task(self._receiver(ws))
        await self.stop_event.wait()
        recv_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await recv_task

    async def _receiver(self, ws: websockets.WebSocketClientProtocol):
        async for raw in ws:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            typ = msg.get("type")
            if typ == "welcome":
                await ws.send(
                    json.dumps(
                        {
                            "type": "join",
                            "data": {"name": self.cfg.name},
                        }
                    )
                )
            elif typ == "peer_list":
                data = msg.get("data", {})
                peers = data.get("peers", [])
                self_info = data.get("self") or {}
                self.ui.post(lambda p=peers: self.ui.update_peers(p))
                self.ui.post(lambda: self.ui.set_status("Online", online=True))
                self.ui.post(lambda info=self_info: self.ui.update_self(info))
                lan_ip = (self_info.get("lan") or "").strip()
                await self._ensure_tun(lan_ip)
                self.self_ip = lan_ip
            elif typ == "peer_joined":
                self.ui.post(lambda: self.ui.add_peer(msg.get("data")))
            elif typ == "peer_left":
                self.ui.post(lambda: self.ui.remove_peer(msg.get("data", {}).get("peer_id")))
            elif typ == "tun_data":
                await self._handle_tun_payload(msg)
            elif typ == "error":
                err = msg.get("data", {}).get("message", "server error")
                self.ui.post(lambda e=err: self.ui.show_error(e))
        self.stop_event.set()

    async def _ensure_tun(self, ip_addr: str) -> None:
        if not self.cfg.tun_enabled or not ip_addr:
            return
        if self.tun and self.self_ip == ip_addr:
            return
        if self.tun:
            await self._teardown_tun()
        geteuid = getattr(os, "geteuid", None)
        if geteuid is None or geteuid() != 0:
            self.ui.post(
                lambda: self.ui.show_error(
                    "TUN mode requires Linux root privileges (CAP_NET_ADMIN)."
                )
            )
            return
        prefix = cidr_prefix(self.cfg.tun_cidr)
        addr_cidr = f"{ip_addr}/{prefix}"
        try:
            self.tun = await asyncio.to_thread(
                TunDevice,
                self.cfg.tun_iface,
                addr_cidr,
                self.cfg.tun_mtu,
            )
            await asyncio.to_thread(
                subprocess.run,
                [*TunDevice.host_cmd(), "ip", "route", "replace", self.cfg.tun_cidr, "dev", self.tun.name],
                check=True,
            )
        except Exception as err:
            self.ui.post(lambda e=str(err): self.ui.show_error(f"TUN setup failed: {e}"))
            await self._teardown_tun()
            return
        self._tun_task = asyncio.create_task(self._pump_tun_to_ws())

    async def _pump_tun_to_ws(self) -> None:
        assert self.tun
        try:
            while self.stop_event and not self.stop_event.is_set():
                data = await asyncio.to_thread(self.tun.read)
                if not data or not self.ws:
                    continue
                payload = base64.b64encode(data).decode()
                try:
                    await self.ws.send(json.dumps({"type": "tun_data", "data": {"payload": payload}}))
                except Exception:
                    return
        except asyncio.CancelledError:
            return

    async def _handle_tun_payload(self, msg: dict) -> None:
        if not self.cfg.tun_enabled or not self.tun:
            return
        data = msg.get("data") or {}
        body = data.get("body") or {}
        payload = body.get("payload")
        if not payload:
            return
        try:
            packet = base64.b64decode(payload)
        except binascii.Error:
            return
        await asyncio.to_thread(self.tun.write, packet)

    async def _teardown_tun(self) -> None:
        if self._tun_task:
            self._tun_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._tun_task
            self._tun_task = None
        if self.tun:
            tun_name = self.tun.name
            await asyncio.to_thread(self.tun.close)
            self.tun = None
            def drop_route():
                subprocess.run(
                    [*TunDevice.host_cmd(), "ip", "route", "del", self.cfg.tun_cidr, "dev", tun_name],
                    check=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            await asyncio.to_thread(drop_route)
        self.self_ip = ""


class App(ctk.CTk):
    def __init__(self):
        load_env_file(DEFAULT_ENV)
        self.ws_url = env_default("SIGNAL_URL", "ws://localhost:8080/ws")
        self.token = env_default("SIGNAL_TOKEN")
        if not self.token:
            raise RuntimeError("SIGNAL_TOKEN must be set in environment/.env")
        self.tun_enabled = env_bool("SIGNAL_TUN_ENABLE", False)
        self.tun_iface = env_default("SIGNAL_TUN_IFACE", "tunbot0")
        self.tun_mtu = env_int("SIGNAL_TUN_MTU", 1380)
        self.tun_cidr = env_default("SIGNAL_TUN_CIDR", "10.55.0.0/24")
        host_cmd = env_default("SIGNAL_HOST_CMD", "")
        if host_cmd:
            TunDevice.configure_host_prefix(host_cmd.split())
        self.auto_connect = AUTO_CONNECT
        self.auto_connect_name = AUTO_CONNECT_NAME

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")
        super().__init__()
        self.title("Botmin Presence")
        self.geometry("420x560")
        self.resizable(False, False)

        self.client: Optional[SignalClient] = None
        self.peers: dict[str, tuple[str, str, str]] = {}
        self.self_info: Optional[dict] = None
        self.toast_job: Optional[str] = None

        default_name = self.auto_connect_name or env_default("SIGNAL_CLIENT_NAME", "")
        self.name_var = ctk.StringVar(value=default_name)
        self.display_name = default_name.strip()

        self.status_var = ctk.StringVar(value="Offline")
        self.ip_var = ctk.StringVar(value="LAN IP: -")
        self.toast_var = ctk.StringVar(value="")

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        if self.auto_connect:
            self.after(300, self.on_connect)

    # UI construction -----------------------------------------------------
    def _build_ui(self):
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=18, pady=(16, 6))
        ctk.CTkLabel(
            header,
            text="Botmin VPN",
            font=("Inter SemiBold", 20),
        ).pack(anchor="w")
        entry_row = ctk.CTkFrame(header, fg_color="transparent")
        entry_row.pack(fill="x", pady=(8, 0))
        ctk.CTkLabel(
            entry_row,
            text="Ник:",
            font=("Inter", 13),
            width=40,
        ).pack(side="left", padx=(0, 6))
        self.name_entry = ctk.CTkEntry(entry_row, textvariable=self.name_var, placeholder_text="Например, meow")
        self.name_entry.pack(side="left", fill="x", expand=True)
        btn_row = ctk.CTkFrame(header, fg_color="transparent")
        btn_row.pack(fill="x", pady=(8, 0))
        self.connect_btn = ctk.CTkButton(btn_row, text="Подключиться", command=self.on_connect)
        self.connect_btn.pack(side="left", padx=(0, 8))
        self.disconnect_btn = ctk.CTkButton(
            btn_row, text="Отключиться", command=self.on_disconnect, state=ctk.DISABLED
        )
        self.disconnect_btn.pack(side="left")

        status_card = ctk.CTkFrame(self, corner_radius=14)
        status_card.pack(fill="x", padx=18, pady=(0, 12))
        self.status_label = ctk.CTkLabel(
            status_card,
            textvariable=self.status_var,
            font=("Inter SemiBold", 16),
        )
        self.status_label.pack(anchor="w", padx=14, pady=(12, 2))
        ctk.CTkLabel(
            status_card,
            textvariable=self.ip_var,
            font=("Inter", 13),
            text_color="#94a3b8",
        ).pack(anchor="w", padx=14, pady=(0, 12))
        ctk.CTkLabel(
            status_card,
            text="Клик по карточке копирует LAN IP",
            font=("Inter", 11),
            text_color="#cbd5f5",
        ).pack(anchor="w", padx=14, pady=(0, 12))

        self.cards = ctk.CTkScrollableFrame(self, label_text="Активные участники", width=360)
        self.cards.pack(fill="both", expand=True, padx=18, pady=(0, 10))
        self.empty_label = ctk.CTkLabel(
            self.cards,
            text="Пока никого нет",
            font=("Inter", 13),
            text_color="#94a3b8",
        )
        self.empty_label.pack(pady=40)

        self.toast_label = ctk.CTkLabel(
            self,
            textvariable=self.toast_var,
            font=("Inter", 12),
            text_color="#a5b4fc",
        )
        self.toast_label.pack(pady=(0, 12))

    # UI helpers ----------------------------------------------------------
    def post(self, func):
        self.after(0, func)

    def set_status(self, text: str, online: bool):
        self.status_var.set(text)
        self.status_label.configure(
            text_color="#34d399" if online else "#f87171"
        )
        if not online:
            self.ip_var.set("LAN IP: -")

    def update_self(self, info: dict):
        ip = info.get("lan") or "-"
        self.ip_var.set(f"LAN IP: {ip}")
        if info:
            self.self_info = {
                "name": info.get("name") or self.display_name or "You",
                "lan": info.get("lan") or "",
                "ip": info.get("ip") or "",
                "active": True,
            }
        else:
            self.self_info = None
        self._refresh_presence()

    def update_peers(self, peers: List[dict]):
        self.peers = {
            p.get("peer_id"): (
                p.get("name") or "Unnamed",
                p.get("ip") or "",
                p.get("lan") or "",
            )
            for p in peers
        }
        self._refresh_presence()

    def add_peer(self, data: Optional[dict]):
        if not data:
            return
        pid = data.get("peer_id")
        name = data.get("name") or "Unnamed"
        ip = data.get("ip") or ""
        lan = data.get("lan") or ""
        self.peers[pid] = (name, data.get("ip") or "", lan)
        self.update_peers(
            [
                {"peer_id": k, "name": v[0], "ip": v[1], "lan": v[2]}
                for k, v in self.peers.items()
            ]
        )

    def remove_peer(self, peer_id: Optional[str]):
        if not peer_id:
            return
        self.peers.pop(peer_id, None)
        self.update_peers(
            [
                {"peer_id": k, "name": v[0], "ip": v[1], "lan": v[2]}
                for k, v in self.peers.items()
            ]
        )

    def _refresh_presence(self):
        entries: List[dict] = []
        if self.self_info:
            entries.append(self.self_info.copy())
        for name, ip, lan in self.peers.values():
            entries.append(
                {
                    "name": name or "Unnamed",
                    "ip": ip,
                    "lan": lan,
                    "active": True,
                }
            )
        self._render_presence(entries)

    def _render_presence(self, members: List[dict]):
        container = getattr(self.cards, "scrollable_frame", self.cards)
        for child in container.winfo_children():
            child.destroy()
        if not members:
            self.empty_label = ctk.CTkLabel(
                container,
                text="Пока никого нет",
                font=("Inter", 13),
                text_color="#94a3b8",
            )
            self.empty_label.pack(pady=40)
            return
        for member in members:
            name = member.get("name") or "Unnamed"
            ip = member.get("ip") or "-"
            lan = member.get("lan") or ""
            card = ctk.CTkFrame(container, corner_radius=12)
            card.pack(fill="x", expand=True, padx=10, pady=6)
            title = ctk.CTkLabel(card, text=name, font=("Inter SemiBold", 15))
            title.pack(anchor="w", padx=14, pady=(10, 2))
            subtitle = ctk.CTkLabel(
                card,
                text=f"LAN {lan or '—'}   •   Ext {ip}",
                font=("Inter", 12),
                text_color="#94a3b8",
            )
            subtitle.pack(anchor="w", padx=14, pady=(0, 10))
            for widget in (card, title, subtitle):
                widget.bind("<Button-1>", lambda e, addr=lan: self.copy_ip(addr))

    def copy_ip(self, ip: str) -> None:
        if not ip:
            self._set_toast("LAN адрес недоступен")
            return
        self.clipboard_clear()
        self.clipboard_append(ip)
        self._set_toast(f"Скопировано: {ip}")

    def _set_toast(self, text: str):
        self.toast_var.set(text)
        if self.toast_job:
            self.after_cancel(self.toast_job)
        self.toast_job = self.after(1800, lambda: self.toast_var.set(""))

    def show_error(self, message: str):
        messagebox.showerror("Botmin VPN", message)
        self.focus_force()

    def on_client_stopped(self):
        self.client = None
        self.set_status("Offline", online=False)
        self.self_info = None
        self.update_peers([])
        self.connect_btn.configure(state=ctk.NORMAL)
        self.disconnect_btn.configure(state=ctk.DISABLED)
        self.name_entry.configure(state=ctk.NORMAL)

    def on_connect(self):
        if self.client:
            return
        name = self.name_var.get().strip()
        if not name:
            self._set_toast("Введите ник")
            self.name_entry.focus_set()
            return
        self.display_name = name
        if not self._ensure_privileges(name):
            return
        cfg = ClientConfig(
            ws_url=self.ws_url,
            token=self.token,
            name=name,
            tun_enabled=self.tun_enabled,
            tun_iface=self.tun_iface,
            tun_mtu=self.tun_mtu,
            tun_cidr=self.tun_cidr,
        )
        self.client = SignalClient(cfg, self)
        self.client.start()
        self.connect_btn.configure(state=ctk.DISABLED)
        self.disconnect_btn.configure(state=ctk.NORMAL)
        self.name_entry.configure(state=ctk.DISABLED)
        self.set_status("Connecting…", online=False)

    def on_disconnect(self):
        if self.client:
            self.client.stop()
            self.client = None
        self.connect_btn.configure(state=ctk.NORMAL)
        self.disconnect_btn.configure(state=ctk.DISABLED)
        self.name_entry.configure(state=ctk.NORMAL)
        self.set_status("Offline", online=False)
        self.self_info = None
        self.update_peers([])

    def on_close(self):
        if self.client:
            self.client.stop()
        self.destroy()

    def _ensure_privileges(self, name: str) -> bool:
        if not self.tun_enabled:
            return True
        geteuid = getattr(os, "geteuid", None)
        if geteuid is None or geteuid() == 0:
            return True
        script = Path(__file__).resolve()
        cmd = ["pkexec", "env"]
        for key in ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR"):
            val = os.environ.get(key)
            if val:
                cmd.append(f"{key}={val}")
        cmd += [sys.executable, str(script)]
        if name:
            cmd += ["--autoconnect", name]
        try:
            os.execvp("pkexec", cmd)
        except FileNotFoundError:
            self.show_error(
                "Не найден pkexec. Установи polkit-агент (пакет polkit) или запусти через sudo."
            )
            return False
        except Exception as err:
            self.show_error(f"Не удалось запустить pkexec: {err}")
            return False


def main():
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
