from __future__ import annotations

import signal
import threading
from pathlib import Path
from typing import Optional

import pystray
from PIL import Image

try:  # pragma: no cover - best effort patching
    from pystray._util import gtk as pystray_gtk
except Exception:
    pystray_gtk = None
else:
    if pystray_gtk is not None and not getattr(pystray_gtk.GtkIcon, "_botmin_patched", False):

        def _patched_run(self):
            self._loop = pystray_gtk.GLib.MainLoop.new(None, False)
            self._notifier = pystray_gtk.notify_dbus.Notifier()
            self._mark_ready()
            if threading.current_thread() is threading.main_thread():
                signal.signal(signal.SIGINT, signal.SIG_DFL)
            try:
                self._loop.run()
            except Exception:
                self._log.error("An error occurred in the main loop", exc_info=True)
            finally:
                self._finalize()

        pystray_gtk.GtkIcon._run = _patched_run
        pystray_gtk.GtkIcon._botmin_patched = True


class TrayController:
    """Handles system tray icon for PresenceApp."""

    def __init__(self, app: "PresenceApp"):
        self.app = app
        self.icon: Optional[pystray.Icon] = None
        self.thread: Optional[threading.Thread] = None
        self.ready = threading.Event()
        self.start_error: Optional[Exception] = None
        assets = Path(__file__).resolve().parent / "assets"
        self.image_path = assets / "botmin_tray.png"
        self.fallback_image = assets / "botmin.png"
        self.menu_connect = pystray.MenuItem(
            "Подключиться",
            self._menu_connect,
            enabled=lambda item: self.app.client is None,
        )
        self.menu_disconnect = pystray.MenuItem(
            "Отключиться",
            self._menu_disconnect,
            enabled=lambda item: self.app.client is not None,
        )

    def start(self) -> bool:
        if self.thread:
            return self.start_error is None
        self.ready.clear()
        self.start_error = None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        self.ready.wait(timeout=2)
        if self.start_error:
            print(f"[tray] failed to start: {self.start_error}")
            self.thread = None
            return False
        return True

    def _run(self) -> None:
        try:
            image = self._load_image()
            menu = pystray.Menu(
                pystray.MenuItem("Открыть окно", self._menu_open),
                self.menu_connect,
                self.menu_disconnect,
                pystray.MenuItem("Выйти", self._menu_exit),
            )
            self.icon = pystray.Icon("botmin-desktop", image, "Botmin VPN", menu)
            self.ready.set()
            self.icon.run()
        except Exception as err:
            self.start_error = err
            self.ready.set()
        finally:
            self.icon = None
            self.thread = None

    def _load_image(self) -> Image.Image:
        try:
            return Image.open(self.image_path)
        except Exception:
            try:
                return Image.open(self.fallback_image)
            except Exception:
                return Image.new("RGBA", (64, 64), (30, 30, 30, 255))

    def stop(self) -> None:
        if self.icon:
            try:
                self.icon.stop()
            except Exception:
                pass
        self.icon = None
        self.thread = None

    def update_state(self) -> None:
        if self.icon:
            self.icon.update_menu()

    def _menu_open(self, icon, item) -> None:  # pragma: no cover - pystray callback
        self.app.post(self.app.restore_from_tray)

    def _menu_connect(self, icon, item) -> None:  # pragma: no cover
        self.app.post(self.app.on_connect)

    def _menu_disconnect(self, icon, item) -> None:  # pragma: no cover
        self.app.post(self.app.on_disconnect)

    def _menu_exit(self, icon, item) -> None:  # pragma: no cover - pystray callback
        self.app.post(self.app.exit_application)
