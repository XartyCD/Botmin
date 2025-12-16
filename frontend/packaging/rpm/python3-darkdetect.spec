%global pypi_name darkdetect

Name:           python3-%{pypi_name}
Version:        0.8.0
Release:        1%{?dist}
Summary:        Detect whether OS is using dark theme
License:        MIT
URL:            https://github.com/albertosottile/darkdetect
Source0:        https://files.pythonhosted.org/packages/source/d/%{pypi_name}/%{pypi_name}-%{version}.tar.gz

BuildArch:      noarch
BuildRequires:  python3-devel
BuildRequires:  python3-wheel
BuildRequires:  python3-build
BuildRequires:  python3dist(hatchling)

%description
Tiny helper module used by CustomTkinter to detect if the OS is using a
dark color scheme on macOS, Windows or Linux desktops.

%prep
%autosetup -n %{pypi_name}-%{version}

%build
%pyproject_wheel

%install
%pyproject_install
%pyproject_save_files %{pypi_name}

%files -f %{pyproject_files}
%license LICENSE
