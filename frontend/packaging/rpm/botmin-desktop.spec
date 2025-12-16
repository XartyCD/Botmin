Name:           botmin-desktop
Version:        0.1.0
Release:        1%{?dist}
Summary:        Botmin VPN desktop presence client

License:        Proprietary
URL:            https://example.com/botmin
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch
BuildRequires:  python3
Requires:       python3, python3-websockets, python3-customtkinter, python3-pillow, python3-pystray, dbus-x11, polkit

%description
Simple CustomTkinter GUI that connects to the Botmin signal server, shows
active peers, and manages the TUN bridge.

%prep
%autosetup -n %{name}-%{version}

%build
# no build step required

%install
install -Dm755 frontend/desktop/botmin-desktop %{buildroot}%{_bindir}/botmin-desktop
install -d %{buildroot}%{_datadir}/botmin-desktop
cp -r frontend/desktop/desktop_app %{buildroot}%{_datadir}/botmin-desktop/
install -Dm755 frontend/desktop/desktop_app/tun_helper.py \
    %{buildroot}%{_datadir}/botmin-desktop/desktop_app/tun_helper.py
install -d %{buildroot}%{_sysconfdir}/botmin-desktop
install -Dm644 frontend/desktop/desktop_app/defaults/env \
    %{buildroot}%{_sysconfdir}/botmin-desktop/env
install -Dm644 frontend/desktop/desktop_app/assets/botmin.png \
    %{buildroot}%{_datadir}/icons/hicolor/96x96/apps/botmin-desktop.png
install -Dm644 frontend/desktop/desktop_app/botmin-desktop.desktop \
    %{buildroot}%{_datadir}/applications/botmin-desktop.desktop

%files
%{_bindir}/botmin-desktop
%{_datadir}/botmin-desktop/desktop_app
%config(noreplace) %{_sysconfdir}/botmin-desktop/env
%{_datadir}/icons/hicolor/96x96/apps/botmin-desktop.png
%{_datadir}/applications/botmin-desktop.desktop

%changelog
* Sat Feb 22 2025 Botmin Builder <botmin@example.com> - 0.1.0-1
- Initial package
