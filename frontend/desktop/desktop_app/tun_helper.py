#!/usr/bin/env python3
from __future__ import annotations

import argparse
import fcntl
import json
import os
import socket
import struct
import subprocess
import sys

TUN_PATH = "/dev/net/tun"
TUNSETIFF = 0x400454CA
IFF_TUN = 0x0001
IFF_NO_PI = 0x1000


def send_error(sock: socket.socket, message: str) -> None:
    try:
        sock.sendall(json.dumps({"error": message}).encode())
    finally:
        sock.close()


def create_tun(name_hint: str) -> tuple[int, str]:
    fd = os.open(TUN_PATH, os.O_RDWR)
    ifname = name_hint.encode()[:15]
    ifr = struct.pack("16sH", ifname, IFF_TUN | IFF_NO_PI)
    res = fcntl.ioctl(fd, TUNSETIFF, ifr)
    real_name = res[:16].split(b"\x00", 1)[0].decode()
    return fd, real_name


def configure_iface(ifname: str, addr: str, mtu: int, cidr: str) -> None:
    commands = [
        ["ip", "link", "set", ifname, "mtu", str(mtu)],
        ["ip", "addr", "replace", addr, "dev", ifname],
        ["ip", "link", "set", ifname, "up"],
        ["ip", "route", "replace", cidr, "dev", ifname],
    ]
    for cmd in commands:
        subprocess.run(cmd, check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Botmin helper to provision TUN device")
    parser.add_argument("--sock-path", required=True)
    parser.add_argument("--iface", required=True)
    parser.add_argument("--addr", required=True)
    parser.add_argument("--mtu", type=int, required=True)
    parser.add_argument("--cidr", required=True)
    args = parser.parse_args()

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    fd = None
    try:
        sock.connect(args.sock_path)
        fd, name = create_tun(args.iface)
        configure_iface(name, args.addr, args.mtu, args.cidr)
        payload = json.dumps({"ifname": name}).encode()
        sock.sendmsg(
            [payload],
            [
                (
                    socket.SOL_SOCKET,
                    socket.SCM_RIGHTS,
                    struct.pack("i", fd),
                )
            ],
        )
    except Exception as exc:  # pragma: no cover - best effort
        send_error(sock, f"TUN helper error: {exc}")
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except Exception:
                pass
        sock.close()


if __name__ == "__main__":
    main()
