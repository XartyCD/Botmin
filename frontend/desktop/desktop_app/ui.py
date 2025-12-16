from __future__ import annotations

import ctypes
import os
import shutil
import sys
import tkinter as tk
from pathlib import Path
from typing import List, Optional

import customtkinter as ctk
from tkinter import messagebox

from .config import (
    AUTO_CONNECT,
    AUTO_CONNECT_NAME,
    RuntimeConfig,
    load_runtime_config,
)
from .signal_client import ClientConfig, SignalClient
from .tray import TrayController
if sys.platform != "win32":
    from .tun import TunDevice  # type: ignore
else:  # pragma: no cover - windows
    TunDevice = None  # type: ignore


class PresenceApp(ctk.CTk):
    def __init__(self):
        self.runtime: RuntimeConfig = load_runtime_config()
        if TunDevice:
            TunDevice.configure_host_prefix(self.runtime.host_cmd)

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")
        super().__init__(className="botmin-desktop")
        self.title("Botmin Presence")
        self.geometry("480x600")
        self.resizable(False, False)
        self.bg_color = "#050914"
        self.surface = "#0f172a"
        self.card_color = "#111c31"
        self.card_alt = "#152036"
        self.accent = "#7c5dff"
        self.good = "#34d399"
        self.bad = "#f87171"
        self.configure(fg_color=self.bg_color)

        self._load_icon()

        self.ws_url = self.runtime.ws_url
        self.token = self.runtime.token
        self.tun_enabled = self.runtime.tun_enabled
        self.tun_iface = self.runtime.tun_iface
        self.tun_mtu = self.runtime.tun_mtu
        self.tun_cidr = self.runtime.tun_cidr
        self.is_windows = sys.platform == "win32"

        default_name = AUTO_CONNECT_NAME or self.runtime.default_name
        self.name_var = ctk.StringVar(value=default_name)
        self.display_name = default_name.strip()

        self.status_var = ctk.StringVar(value="Offline")
        self.ip_var = ctk.StringVar(value="LAN IP: -")
        self.toast_var = ctk.StringVar(value="")

        self.client: Optional[SignalClient] = None
        self.peers: dict[str, tuple[str, str, str]] = {}
        self.self_info: Optional[dict] = None
        self.toast_job: Optional[str] = None
        self.disconnecting: bool = False

        self._build_ui()
        self.tray = TrayController(self)
        self.tray_available = self.tray.start()
        self.hidden_to_tray = False

        if self.tray_available:
            self.protocol("WM_DELETE_WINDOW", self.minimize_to_tray)
        else:
            self.protocol("WM_DELETE_WINDOW", self.exit_application)
            self._set_toast("Системный трей недоступен, окно будет закрываться")
        if AUTO_CONNECT:
            self.after(300, self.on_connect)

    def _load_icon(self) -> None:
        icon_path = Path(__file__).resolve().parent / "assets" / "botmin.png"
        if icon_path.exists():
            try:
                self._icon = tk.PhotoImage(file=str(icon_path))
                self.iconphoto(False, self._icon)
            except tk.TclError:
                pass

    # UI construction -----------------------------------------------------
    def _build_ui(self) -> None:
        shell = ctk.CTkFrame(self, fg_color=self.surface, corner_radius=24)
        shell.pack(fill="both", expand=True, padx=14, pady=14)

        header = ctk.CTkFrame(shell, fg_color="transparent")
        header.pack(fill="x", padx=24, pady=(18, 4))
        ctk.CTkLabel(
            header,
            text="Botmin Mesh",
            font=("Inter Bold", 22),
            text_color="#f8fafc",
        ).pack(anchor="w")

        control_card = ctk.CTkFrame(shell, fg_color=self.card_color, corner_radius=18)
        control_card.pack(fill="x", padx=20, pady=(6, 8))

        entry_row = ctk.CTkFrame(control_card, fg_color="transparent")
        entry_row.pack(fill="x", padx=18, pady=(20, 12))
        self.name_entry = ctk.CTkEntry(
            entry_row,
            textvariable=self.name_var,
            placeholder_text="Ваш никнейм",
            font=("Inter", 14),
            fg_color=self.card_alt,
            border_color="#1f2a44",
            border_width=2,
        )
        self.name_entry.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(entry_row, text="↻", font=("Inter", 16), text_color="#475569").pack(side="left", padx=(12, 0))

        btn_row = ctk.CTkFrame(control_card, fg_color="transparent")
        btn_row.pack(fill="x", padx=18, pady=(0, 16))
        self.connect_btn = ctk.CTkButton(
            btn_row,
            text="Подключиться",
            command=self.on_connect,
            fg_color=self.accent,
            hover_color="#6348d3",
            height=42,
            font=("Inter SemiBold", 14),
        )
        self.connect_btn.pack(side="left", fill="x", expand=True)
        self.disconnect_btn = ctk.CTkButton(
            btn_row,
            text="Отключиться",
            command=self.on_disconnect,
            state=ctk.DISABLED,
            fg_color="#1e293b",
            hover_color="#334155",
            height=42,
            font=("Inter SemiBold", 14),
        )
        self.disconnect_btn.pack(side="left", fill="x", expand=True, padx=(12, 0))

        status_card = ctk.CTkFrame(shell, fg_color=self.card_color, corner_radius=18)
        status_card.pack(fill="x", padx=20, pady=(0, 10))
        self.status_badge = ctk.CTkLabel(
            status_card,
            text="● Offline",
            text_color=self.bad,
            font=("Inter SemiBold", 14),
        )
        self.status_badge.pack(anchor="w", padx=20, pady=(16, 4))
        self.status_label = ctk.CTkLabel(
            status_card,
            textvariable=self.status_var,
            font=("Inter SemiBold", 24),
            text_color="#e2e8f0",
        )
        self.status_label.pack(anchor="w", padx=20)
        self.ip_label = ctk.CTkLabel(
            status_card,
            textvariable=self.ip_var,
            font=("Inter", 14),
            text_color="#a5b4fc",
        )
        self.ip_label.pack(anchor="w", padx=20, pady=(4, 12))
        peers_block = ctk.CTkFrame(shell, fg_color="transparent")
        peers_block.pack(fill="both", expand=True, padx=20, pady=(4, 6))
        header_row = ctk.CTkFrame(peers_block, fg_color="transparent")
        header_row.pack(fill="x")
        ctk.CTkLabel(
            header_row,
            text="Активные участники",
            font=("Inter SemiBold", 18),
            text_color="#f8fafc",
        ).pack(side="left")
        self.peers_count_label = ctk.CTkLabel(
            header_row,
            text="0 online",
            font=("Inter", 13),
            text_color="#94a3b8",
        )
        self.peers_count_label.pack(side="right")

        self.cards = ctk.CTkScrollableFrame(
            peers_block,
            width=420,
            fg_color=self.card_color,
            corner_radius=18,
        )
        self.cards.pack(fill="both", expand=True, pady=(10, 0))
        self.empty_label = ctk.CTkLabel(
            self.cards,
            text="Пока никого нет",
            font=("Inter", 14),
            text_color="#94a3b8",
        )
        self.empty_label.pack(pady=60)

        self.toast_label = ctk.CTkLabel(
            shell,
            textvariable=self.toast_var,
            font=("Inter", 12),
            text_color=self.accent,
        )
        self.toast_label.pack(pady=(0, 10))

    # UI helpers ----------------------------------------------------------
    def post(self, func):
        self.after(0, func)

    def set_status(self, text: str, online: bool) -> None:
        self.status_var.set(text)
        self.status_label.configure(text_color=self.good if online else self.bad)
        self.status_badge.configure(
            text=f"● {'Online' if online else 'Offline'}",
            text_color=self.good if online else self.bad,
        )
        if not online:
            self.ip_var.set("LAN IP: -")

    def update_self(self, info: dict) -> None:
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

    def update_peers(self, peers: List[dict]) -> None:
        self.peers = {
            p.get("peer_id"): (
                p.get("name") or "Unnamed",
                p.get("ip") or "",
                p.get("lan") or "",
            )
            for p in peers
        }
        self._refresh_presence()

    def add_peer(self, data: Optional[dict]) -> None:
        if not data:
            return
        pid = data.get("peer_id")
        if not pid:
            return
        self.peers[pid] = (data.get("name") or "Unnamed", data.get("ip") or "", data.get("lan") or "")
        self._refresh_presence()

    def remove_peer(self, peer_id: Optional[str]) -> None:
        if not peer_id:
            return
        self.peers.pop(peer_id, None)
        self._refresh_presence()

    def _refresh_presence(self) -> None:
        entries: List[dict] = []
        if self.self_info:
            entries.append(self.self_info.copy())
        for name, ip, lan in self.peers.values():
            entries.append({"name": name, "ip": ip, "lan": lan, "active": True})
        self._render_presence(entries)

    def _render_presence(self, members: List[dict]) -> None:
        container = getattr(self.cards, "scrollable_frame", self.cards)
        for child in container.winfo_children():
            child.destroy()
        if not members:
            self.peers_count_label.configure(text="0 online")
            self.empty_label = ctk.CTkLabel(
                container,
                text="Пока никого нет",
                font=("Inter", 13),
                text_color="#94a3b8",
            )
            self.empty_label.pack(pady=40)
            return
        others = len(members) - (1 if self.self_info else 0)
        self.peers_count_label.configure(text=f"{max(others, 0)} online")
        for idx, member in enumerate(members):
            name = member.get("name") or "Unnamed"
            ip = member.get("ip") or "-"
            lan = member.get("lan") or ""
            card = ctk.CTkFrame(
                container,
                corner_radius=16,
                fg_color=self.card_alt if idx % 2 == 0 else self.card_color,
            )
            card.pack(fill="x", expand=True, padx=18, pady=8)
            pill = ctk.CTkLabel(
                card,
                text=("You" if member is self.self_info else "Peer"),
                font=("Inter", 11),
                text_color="#94a3b8",
            )
            pill.pack(anchor="w", padx=16, pady=(8, 0))
            title = ctk.CTkLabel(
                card,
                text=name,
                font=("Inter SemiBold", 16),
                text_color="#e2e8f0",
            )
            title.pack(anchor="w", padx=16, pady=(4, 2))
            subtitle = ctk.CTkLabel(
                card,
                text=f"LAN {lan or '—'}   •   Ext {ip}",
                font=("Inter", 13),
                text_color="#94a3b8",
            )
            subtitle.pack(anchor="w", padx=16, pady=(0, 12))
            for widget in (card, title, subtitle):
                widget.bind("<Button-1>", lambda _e, addr=lan: self.copy_ip(addr))

    def copy_ip(self, ip: str) -> None:
        if not ip:
            self._set_toast("LAN адрес недоступен")
            return
        self.clipboard_clear()
        self.clipboard_append(ip)
        self._set_toast(f"Скопировано: {ip}")

    def _set_toast(self, text: str) -> None:
        self.toast_var.set(text)
        if self.toast_job:
            self.after_cancel(self.toast_job)
        self.toast_job = self.after(1800, lambda: self.toast_var.set(""))

    def show_error(self, message: str) -> None:
        if not message:
            return
        messagebox.showerror("Botmin VPN", message)
        self.focus_force()

    def on_client_stopped(self) -> None:
        self.client = None
        self.disconnecting = False
        self.set_status("Offline", online=False)
        self.self_info = None
        self.update_peers([])
        self.connect_btn.configure(state=ctk.NORMAL)
        self.disconnect_btn.configure(state=ctk.DISABLED)
        self.name_entry.configure(state=ctk.NORMAL)
        if self.tray_available:
            self.tray.update_state()

    def on_connect(self) -> None:
        if self.client or self.disconnecting:
            return
        name = self.name_var.get().strip()
        if not name:
            self._set_toast("Введите ник")
            self.name_entry.focus_set()
            return
        self.display_name = name
        if not self._ensure_privileges():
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
        if self.tray_available:
            self.tray.update_state()

    def on_disconnect(self) -> None:
        if not self.client or self.disconnecting:
            return
        self.disconnecting = True
        self.connect_btn.configure(state=ctk.DISABLED)
        self.disconnect_btn.configure(state=ctk.DISABLED)
        self.name_entry.configure(state=ctk.NORMAL)
        self.set_status("Offline", online=False)
        self.self_info = None
        self.update_peers([])
        # Stop client in background; on_client_stopped will re-enable controls.
        self.client.stop()
        if self.tray_available:
            self.tray.update_state()

    def minimize_to_tray(self) -> None:
        if not self.tray_available:
            self.exit_application()
            return
        if self.hidden_to_tray:
            return
        self.withdraw()
        self.hidden_to_tray = True
        self._set_toast("Приложение свернуто в трей")

    def restore_from_tray(self) -> None:
        if not self.hidden_to_tray:
            return
        self.hidden_to_tray = False
        self.deiconify()
        self.lift()
        self.focus_force()
        try:
            self.attributes("-topmost", True)
            self.after(200, lambda: self.attributes("-topmost", False))
        except tk.TclError:
            pass

    def exit_application(self) -> None:
        if getattr(self, "_shutting_down", False):
            return
        self._shutting_down = True
        if self.client:
            self.client.stop()
            self.client = None
        if self.tray_available and self.tray:
            self.tray.stop()
        self.destroy()

    def _ensure_privileges(self) -> bool:
        if not self.tun_enabled:
            return True
        if self.is_windows:
            if not self._is_windows_admin():
                self.show_error("Для TUN режима запусти приложение от имени администратора.")
                return False
            return True
        geteuid = getattr(os, "geteuid", None)
        if geteuid is not None and geteuid() == 0:
            return True
        if shutil.which("pkexec"):
            return True
        self.show_error("Не найден pkexec. Установи polkit-агент или запусти через sudo.")
        return False

    def _is_windows_admin(self) -> bool:
        if not self.is_windows:
            return False
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
        except Exception:
            return False


def main() -> None:
    app = PresenceApp()
    app.mainloop()
