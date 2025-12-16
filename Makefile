SHELL := /bin/bash

RPMBUILD ?= $(HOME)/rpmbuild
SPEC_DIR := $(RPMBUILD)/SPECS
SRC_DIR := $(RPMBUILD)/SOURCES
RPM_DIR := $(RPMBUILD)/RPMS/noarch

DESKTOP_VERSION := 0.1.0
DARK_VERSION := 0.8.0
CTK_VERSION := 5.2.2

DESKTOP_ROOT := frontend/desktop
PACKAGING_DIR := frontend/packaging/rpm
TARBALL := botmin-desktop-$(DESKTOP_VERSION).tar.gz

.PHONY: run build install build-install prep-sources build-win

run:
	@cd $(DESKTOP_ROOT) && \
		python -m pip install --quiet --upgrade pip && \
		python -m pip install --quiet websockets customtkinter pillow pystray darkdetect && \
		./botmin-desktop

prep-sources:
	@mkdir -p $(SPEC_DIR) $(SRC_DIR)
	cp $(PACKAGING_DIR)/python3-darkdetect.spec $(SPEC_DIR)/
	cp $(PACKAGING_DIR)/python3-customtkinter.spec $(SPEC_DIR)/
	cp $(PACKAGING_DIR)/botmin-desktop.spec $(SPEC_DIR)/
	tar -czf $(SRC_DIR)/$(TARBALL) --transform='s,^,botmin-desktop-$(DESKTOP_VERSION)/,' frontend
	curl -L https://files.pythonhosted.org/packages/source/d/darkdetect/darkdetect-$(DARK_VERSION).tar.gz \
		-o $(SRC_DIR)/darkdetect-$(DARK_VERSION).tar.gz
	curl -L https://files.pythonhosted.org/packages/source/c/customtkinter/customtkinter-$(CTK_VERSION).tar.gz \
		-o $(SRC_DIR)/customtkinter-$(CTK_VERSION).tar.gz

build: prep-sources
	rpmbuild -bb $(SPEC_DIR)/python3-darkdetect.spec
	rpmbuild -bb $(SPEC_DIR)/python3-customtkinter.spec
	rpmbuild -bb $(SPEC_DIR)/botmin-desktop.spec

install:
	sudo dnf install \
		$(RPM_DIR)/python3-darkdetect-$(DARK_VERSION)-1*.rpm \
		$(RPM_DIR)/python3-customtkinter-$(CTK_VERSION)-1*.rpm \
		$(RPM_DIR)/botmin-desktop-$(DESKTOP_VERSION)-1*.rpm

build-install: build install

ifeq ($(OS),Windows_NT)
build-win:
	@cd $(DESKTOP_ROOT) && \
		python -m pip install --quiet --upgrade pip && \
		python -m pip install --quiet pyinstaller websockets customtkinter pillow pystray darkdetect && \
		pyinstaller --noconsole --windowed botmin-desktop \
			--name BotminClient \
			--icon "desktop_app/assets/botmin.ico" \
			--add-data "desktop_app;desktop_app"
else
build-win:
	@echo "build-win доступен только на Windows. Выполни на Windows:"
	@echo "  cd $(DESKTOP_ROOT)"
	@echo "  python -m pip install --upgrade pip pyinstaller websockets customtkinter pillow pystray darkdetect"
	@echo "  pyinstaller --noconsole --windowed botmin-desktop --name BotminClient --icon desktop_app/assets/botmin.ico --add-data \"desktop_app;desktop_app\""
endif
