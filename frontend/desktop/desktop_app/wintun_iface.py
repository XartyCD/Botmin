from __future__ import annotations

import ctypes
import ipaddress
import platform
import subprocess
from ctypes import wintypes
from pathlib import Path
from typing import Optional


class WintunError(RuntimeError):
    pass


class WintunDevice:
    """Minimal Wintun wrapper exposing read/write similar to Unix TUN."""

    CAPACITY = 0x400000

    def __init__(self, name: str, addr_cidr: str, mtu: int, cidr: str):
        self.name = name
        self.addr_cidr = addr_cidr
        self.mtu = mtu
        self.cidr = cidr
        self.dll = self._load_dll()
        self.kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        self.kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.kernel32.WaitForSingleObject.restype = wintypes.DWORD
        self.adapter = self._open_or_create_adapter()
        self.session = self._start_session()
        self._configure_interface()

    def _load_dll(self) -> ctypes.WinDLL:
        arch = platform.machine().lower()
        if arch in ("x86_64", "amd64"):
            subdir = "amd64"
        elif arch in ("arm64", "aarch64"):
            subdir = "arm64"
        elif arch in ("arm", "armv7"):
            subdir = "arm"
        else:
            subdir = "x86"
        base = Path(__file__).resolve().parent / "wintun" / "bin" / subdir
        dll_path = base / "wintun.dll"
        if not dll_path.exists():
            raise WintunError(f"Не найден wintun.dll для архитектуры {arch}")
        dll = ctypes.WinDLL(str(dll_path))
        dll.WintunCreateAdapter.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p]
        dll.WintunCreateAdapter.restype = ctypes.c_void_p
        dll.WintunOpenAdapter.argtypes = [wintypes.LPCWSTR]
        dll.WintunOpenAdapter.restype = ctypes.c_void_p
        dll.WintunCloseAdapter.argtypes = [ctypes.c_void_p]
        dll.WintunCloseAdapter.restype = None
        dll.WintunStartSession.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        dll.WintunStartSession.restype = ctypes.c_void_p
        dll.WintunEndSession.argtypes = [ctypes.c_void_p]
        dll.WintunEndSession.restype = None
        dll.WintunGetReadWaitEvent.argtypes = [ctypes.c_void_p]
        dll.WintunGetReadWaitEvent.restype = wintypes.HANDLE
        dll.WintunReceivePacket.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
        dll.WintunReceivePacket.restype = ctypes.POINTER(ctypes.c_ubyte)
        dll.WintunReleaseReceivePacket.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ubyte)]
        dll.WintunReleaseReceivePacket.restype = None
        dll.WintunAllocateSendPacket.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        dll.WintunAllocateSendPacket.restype = ctypes.POINTER(ctypes.c_ubyte)
        dll.WintunSendPacket.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ubyte)]
        dll.WintunSendPacket.restype = None
        return dll

    def _open_or_create_adapter(self) -> ctypes.c_void_p:
        name_w = ctypes.c_wchar_p(self.name)
        adapter = self.dll.WintunOpenAdapter(name_w)
        if not adapter:
            adapter = self.dll.WintunCreateAdapter(name_w, ctypes.c_wchar_p("BotminVPN"), None)
        if not adapter:
            raise WintunError("Не удалось открыть или создать адаптер Wintun")
        return adapter

    def _start_session(self) -> ctypes.c_void_p:
        session = self.dll.WintunStartSession(self.adapter, self.CAPACITY)
        if not session:
            raise WintunError("Не удалось запустить сессию Wintun")
        return session

    def _configure_interface(self) -> None:
        interface = ipaddress.IPv4Interface(self.addr_cidr)
        address = str(interface.ip)
        netmask = str(interface.network.netmask)
        network = str(interface.network.network_address)
        name_arg = f'name="{self.name}"'

        # Установка IP
        subprocess.run(
            [
                "netsh",
                "interface",
                "ip",
                "set",
                "address",
                name_arg,
                "static",
                address,
                netmask,
                "none",
            ],
            check=True,
        )
        # Настройка MTU
        subprocess.run(
            [
                "netsh",
                "interface",
                "ipv4",
                "set",
                "subinterface",
                self.name,
                f"mtu={self.mtu}",
                "store=persistent",
            ],
            check=False,
        )
        # Добавление маршрута
        subprocess.run(
            [
                "netsh",
                "interface",
                "ip",
                "add",
                "route",
                network,
                netmask,
                name_arg,
                address,
            ],
            check=False,
        )

    def read(self, size: int = 0) -> bytes:
        packet_size = wintypes.DWORD()
        while True:
            packet = self.dll.WintunReceivePacket(self.session, ctypes.byref(packet_size))
            if packet:
                try:
                    return ctypes.string_at(packet, packet_size.value)
                finally:
                    self.dll.WintunReleaseReceivePacket(self.session, packet)
            wait_handle = self.dll.WintunGetReadWaitEvent(self.session)
            if wait_handle:
                self.kernel32.WaitForSingleObject(wait_handle, 0xFFFFFFFF)

    def write(self, data: bytes) -> None:
        buf = self.dll.WintunAllocateSendPacket(self.session, len(data))
        ctypes.memmove(buf, data, len(data))
        self.dll.WintunSendPacket(self.session, buf)

    def close(self) -> None:
        if getattr(self, "session", None):
            self.dll.WintunEndSession(self.session)
            self.session = None
        if getattr(self, "adapter", None):
            self.dll.WintunCloseAdapter(self.adapter)
            self.adapter = None

    def __del__(self) -> None:  # pragma: no cover - best effort
        try:
            self.close()
        except Exception:
            pass
