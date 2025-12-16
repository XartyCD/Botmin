from __future__ import annotations

import fcntl
import os
import struct
import subprocess
from typing import ClassVar, List


class TunDevice:
    """Minimal /dev/net/tun wrapper for Linux."""

    TUN_PATH = "/dev/net/tun"
    TUNSETIFF = 0x400454CA
    IFF_TUN = 0x0001
    IFF_NO_PI = 0x1000
    _host_cmd: ClassVar[List[str]] = []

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

    @classmethod
    def configure_host_prefix(cls, prefix: List[str]) -> None:
        cls._host_cmd = prefix

    @classmethod
    def host_cmd(cls) -> List[str]:
        return cls._host_cmd or []

    @classmethod
    def adopt(cls, fd: int, name: str) -> "TunDevice":
        inst = cls.__new__(cls)
        inst.fd = fd
        inst.name = name
        inst.addr = ""
        inst.mtu = 0
        return inst

    def _configure(self) -> None:
        commands = [[*self.host_cmd(), "ip", "link", "set", self.name, "mtu", str(self.mtu)]]
        if self.addr:
            commands.append([*self.host_cmd(), "ip", "addr", "replace", self.addr, "dev", self.name])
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
