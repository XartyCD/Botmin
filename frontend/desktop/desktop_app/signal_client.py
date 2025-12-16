from __future__ import annotations

import array
import asyncio
import base64
import binascii
import contextlib
import json
import os
import socket
import struct
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import websockets

from .config import cidr_prefix
if sys.platform == "win32":  # pragma: no cover - windows specific
    from .wintun_iface import WintunDevice as WindowsTunDevice, WintunError
    TunDevice = None  # type: ignore
else:
    from .tun import TunDevice
    WindowsTunDevice = None  # type: ignore
    WintunError = RuntimeError


@dataclass
class ClientConfig:
    ws_url: str
    token: str
    name: str
    tun_enabled: bool
    tun_iface: str
    tun_mtu: int
    tun_cidr: str


class SignalClient:
    def __init__(self, cfg: ClientConfig, ui):
        self.cfg = cfg
        self.ui = ui
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.thread: Optional[threading.Thread] = None
        self.ws: Optional[websockets.WebSocketClientProtocol] = None
        self.stop_event: Optional[asyncio.Event] = None
        self.tun: Optional[TunDevice] = None
        self._tun_task: Optional[asyncio.Task] = None
        self.self_ip: str = ""

    def start(self) -> None:
        self.thread = threading.Thread(target=self._thread_main, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        loop = self.loop
        if not loop:
            return
        asyncio.run_coroutine_threadsafe(self._request_stop(), loop)

    async def _request_stop(self) -> None:
        if self.stop_event and not self.stop_event.is_set():
            self.stop_event.set()
        if self.ws:
            await self.ws.close()

    def _thread_main(self) -> None:
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.stop_event = asyncio.Event()
        self.loop.create_task(self._run())
        self.loop.run_forever()
        self.loop.close()
        self.loop = None
        self.stop_event = None
        self.ui.post(self.ui.on_client_stopped)

    async def _run(self) -> None:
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

    async def _handle_messages(self, ws: websockets.WebSocketClientProtocol) -> None:
        recv_task = asyncio.create_task(self._receiver(ws))
        await self.stop_event.wait()
        recv_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await recv_task

    async def _receiver(self, ws: websockets.WebSocketClientProtocol) -> None:
        async for raw in ws:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            typ = msg.get("type")
            if typ == "welcome":
                await ws.send(
                    json.dumps({"type": "join", "data": {"name": self.cfg.name}})
                )
                continue
            if typ == "peer_list":
                data = msg.get("data", {})
                peers = data.get("peers", [])
                self_info = data.get("self") or {}
                self.self_ip = self_info.get("lan", "")
                self.ui.post(lambda p=peers: self.ui.update_peers(p))
                self.ui.post(lambda info=self_info: self.ui.update_self(info))
                self.ui.post(lambda: self.ui.set_status("Online", online=True))
                await self._ensure_tun(self.self_ip)
                continue
            if typ == "peer_joined":
                self.ui.post(lambda d=msg.get("data"): self.ui.add_peer(d))
                continue
            if typ == "peer_left":
                peer_id = (msg.get("data") or {}).get("peer_id")
                self.ui.post(lambda pid=peer_id: self.ui.remove_peer(pid))
                continue
            if typ == "tun_data":
                await self._handle_tun_payload(msg)
                continue
            if typ == "error":
                data = msg.get("data") or {}
                self.ui.post(lambda e=data.get("message"): self.ui.show_error(e or "server error"))
        self.stop_event.set()

    async def _ensure_tun(self, ip_addr: str) -> None:
        if not self.cfg.tun_enabled or not ip_addr or self.tun:
            return
        prefix = cidr_prefix(self.cfg.tun_cidr)
        addr_cidr = f"{ip_addr}/{prefix}"
        if sys.platform == "win32":
            if WindowsTunDevice is None:
                self.ui.post(lambda: self.ui.show_error("Wintun недоступен."))
                return
            try:
                self.tun = await asyncio.to_thread(
                    WindowsTunDevice,
                    self.cfg.tun_iface,
                    addr_cidr,
                    self.cfg.tun_mtu,
                    self.cfg.tun_cidr,
                )
            except WintunError as err:
                self.ui.post(lambda: self.ui.show_error(str(err)))
                return
            except Exception as err:  # pragma: no cover - best effort
                self.ui.post(lambda: self.ui.show_error(f"Wintun ошибка: {err}"))
                return
            self._tun_task = asyncio.create_task(self._pump_tun_to_ws())
            return

        geteuid = getattr(os, "geteuid", None)
        if geteuid is None or geteuid() != 0:
            self.tun = await asyncio.to_thread(self._request_tun_via_helper, ip_addr, prefix)
            if not self.tun:
                return
        else:
            self.tun = await asyncio.to_thread(
                TunDevice,
                self.cfg.tun_iface,
                addr_cidr,
                self.cfg.tun_mtu,
            )
            await asyncio.to_thread(
                subprocess.run,
                [
                    *TunDevice.host_cmd(),
                    "ip",
                    "route",
                    "replace",
                    self.cfg.tun_cidr,
                    "dev",
                    self.tun.name,
                ],
                check=True,
            )
        self._tun_task = asyncio.create_task(self._pump_tun_to_ws())

    async def _pump_tun_to_ws(self) -> None:
        assert self.tun
        try:
            while not self.stop_event or not self.stop_event.is_set():
                data = await asyncio.to_thread(self.tun.read)
                if not data:
                    continue
                payload = base64.b64encode(data).decode()
                await self._send({"type": "tun_data", "data": {"payload": payload}})
        except asyncio.CancelledError:
            return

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
        except binascii.Error:
            return
        await asyncio.to_thread(self.tun.write, packet)

    async def _send(self, payload: dict) -> None:
        assert self.ws
        await self.ws.send(json.dumps(payload))

    async def _teardown_tun(self) -> None:
        if self._tun_task:
            self._tun_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._tun_task
            self._tun_task = None
        if self.tun:
            await asyncio.to_thread(self.tun.close)
            self.tun = None

    def _request_tun_via_helper(self, ip_addr: str, prefix: int) -> Optional[TunDevice]:
        helper = Path(__file__).resolve().parent / "tun_helper.py"
        if not helper.exists():
            self.ui.post(lambda: self.ui.show_error("Не найден tun_helper.py"))
            return None
        sock_path = f"/tmp/botmin-helper-{os.getpid()}-{threading.get_ident()}.sock"
        if os.path.exists(sock_path):
            os.unlink(sock_path)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(sock_path)
        server.listen(1)
        cmd = [
            "pkexec",
            sys.executable or "python3",
            str(helper),
            "--sock-path",
            sock_path,
            "--iface",
            self.cfg.tun_iface,
            "--addr",
            f"{ip_addr}/{prefix}",
            "--mtu",
            str(self.cfg.tun_mtu),
            "--cidr",
            self.cfg.tun_cidr,
        ]
        proc = None
        try:
            proc = subprocess.Popen(cmd)
        except FileNotFoundError:
            self.ui.post(lambda: self.ui.show_error("Не найден pkexec."))
            server.close()
            try:
                os.unlink(sock_path)
            except FileNotFoundError:
                pass
            return None
        except Exception as err:
            self.ui.post(lambda: self.ui.show_error(f"pkexec error: {err}"))
            server.close()
            try:
                os.unlink(sock_path)
            except FileNotFoundError:
                pass
            return None
        try:
            conn, _ = server.accept()
        except Exception as err:
            self.ui.post(lambda: self.ui.show_error(f"TUN helper connect error: {err}"))
            server.close()
            try:
                os.unlink(sock_path)
            except FileNotFoundError:
                pass
            if proc:
                proc.wait()
            return None
        finally:
            server.close()
            try:
                os.unlink(sock_path)
            except FileNotFoundError:
                pass
        try:
            data, ancdata, _, _ = conn.recvmsg(1024, socket.CMSG_LEN(struct.calcsize("i")))
        except Exception as err:
            self.ui.post(lambda: self.ui.show_error(f"TUN helper error: {err}"))
            conn.close()
            if proc:
                proc.wait()
            return None
        finally:
            conn.close()
        if proc:
            proc.wait()
        if not ancdata:
            message = data.decode() or "TUN helper failed"
            self.ui.post(lambda: self.ui.show_error(message))
            return None
        fd_arr = array.array("i")
        fd_arr.frombytes(ancdata[0][2][: fd_arr.itemsize])
        new_fd = fd_arr[0]
        os.set_inheritable(new_fd, False)
        payload = json.loads(data.decode() or "{}")
        name = payload.get("ifname") or self.cfg.tun_iface
        return TunDevice.adopt(new_fd, name)
