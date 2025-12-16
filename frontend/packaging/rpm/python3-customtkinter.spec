%global pypi_name customtkinter

Name:           python3-%{pypi_name}
Version:        5.2.2
Release:        1%{?dist}
Summary:        Modern Tkinter GUI components
License:        MIT
URL:            https://github.com/TomSchimansky/CustomTkinter
Source0:        https://files.pythonhosted.org/packages/source/c/%{pypi_name}/%{pypi_name}-%{version}.tar.gz

BuildArch:      noarch
BuildRequires:  python3-devel
BuildRequires:  python3-pip
BuildRequires:  python3-wheel
BuildRequires:  python3-setuptools
BuildRequires:  python3-build
BuildRequires:  python3dist(hatchling)
Requires:       python3-darkdetect

%description
CustomTkinter – набор современных виджетов поверх стандартного Tkinter.

%prep
%autosetup -n %{pypi_name}-%{version}
touch README.md

%build
%pyproject_wheel

%install
%pyproject_install
%pyproject_save_files %{pypi_name}

%files -f %{pyproject_files}
%license LICENSE
