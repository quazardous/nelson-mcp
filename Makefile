# Makefile — Nelson MCP extension build & dev tools.
#
# Cross-platform: detects Windows vs Linux/macOS and calls .ps1 or .sh scripts.
#
# Build:
#   make build                     Build .oxt (all modules auto-discovered)
#   make xcu                       Generate XCS/XCU from Python config schemas
#   make clean                     Remove build artifacts
#
# Dev workflow:
#   make deploy                    Build + reinstall + restart LO + show log
#   make install                   Build + install via unopkg
#   make install-force             Build + install (no prompts, kills LO)
#   make cache                     Hot-deploy to LO cache (fast iteration)
#   make dev-deploy                Symlink project into LO extensions
#   make dev-deploy-remove         Remove the dev symlink
#
# LibreOffice:
#   make lo-start                  Launch LO with debug logging
#   make lo-start-full             Launch LO with verbose logging
#   make lo-kill                   Kill all LO processes
#
# Cache:
#   make clean-cache               Repair extension cache
#   make nuke-cache                Wipe entire extension cache
#   make unbundle                  Remove bundled dev symlink
#
# Info:
#   make help                      Show this help

EXTENSION_NAME = nelson

# Python minor version matching LibreOffice's bundled Python (for pysqlite3 wheel)
LO_PYTHON_VERSION ?= 3.12

# ── Local overrides (gitignored) ────────────────────────────────────────────
# Create Makefile.local with e.g. USE_DOCKER = 1
-include Makefile.local

# Build always runs inside the dev Docker container.
# Use `make _build` to run locally (requires Python, PyYAML, ImageMagick).

# ── OS detection ─────────────────────────────────────────────────────────────

ifeq ($(OS),Windows_NT)
    # Use Git Bash as shell so Unix commands (sleep, rm, cat, tail...) work everywhere.
    # Run install.ps1 to ensure Git for Windows is installed.
    BASH_PATH := $(firstword $(wildcard C:/Program\ Files/Git/usr/bin/bash.exe) $(wildcard C:/Program\ Files/Git/bin/bash.exe))
    ifeq ($(BASH_PATH),)
        # Fallback: try common paths directly
        ifneq (,$(wildcard C:/Program\ Files/Git/bin/bash.exe))
            BASH_PATH := C:/Program Files/Git/bin/bash.exe
        endif
    endif
    ifneq ($(BASH_PATH),)
        SHELL   := $(BASH_PATH)
    endif
    .SHELLFLAGS := -c
    MAKE    := "$(MAKE)"
    export SHELL
    SCRIPTS = scripts
    RUN_SH  = powershell -ExecutionPolicy Bypass -File
    EXT     = .ps1
    PYTHON  = python
    RM_RF   = rm -rf
    MKDIR   = mkdir -p
    HOME_DIR = $(subst \,/,$(USERPROFILE))
    LO_CONF = $(HOME_DIR)/AppData/Roaming/LibreOffice/4
else
    SCRIPTS = scripts
    RUN_SH  = bash
    EXT     = .sh
    PYTHON  = python3
    RM_RF   = rm -rf
    MKDIR   = mkdir -p
    LO_CONF = $(HOME)/.config/libreoffice/4
    HOME_DIR = $(HOME)
endif

EXTENSION_VERSION := $(shell $(PYTHON) -c "from nelson_mcp.version import EXTENSION_VERSION; print(EXTENSION_VERSION)" 2>/dev/null || echo "0.0.0")
BUILD_TAG := $(shell $(PYTHON) -c "from nelson_mcp.version import BUILD_TAG; print(BUILD_TAG)" 2>/dev/null || echo "")
OXT_NAME = $(EXTENSION_NAME)-$(EXTENSION_VERSION)$(BUILD_TAG)

# ── Phony targets ────────────────────────────────────────────────────────────

.PHONY: coldstart-wbox help build rebuild repack repack-deploy xcu clean dev-up dev-down smoke \
        smoke-wbox smoke-wbox-kde wbox-up wbox-down wbox-deploy wbox-shot wbox-click wbox-key wbox-log \
        install install-force uninstall cache \
        dev-deploy dev-deploy-remove \
        lo-start lo-start-full lo-kill lo-restart \
        clean-cache nuke-cache nuke-cache-force unbundle \
        log log-tail lo-log test check-ext check-setup deploy \
        set-config vendor docker-build rdb icons sqlite3 \
        release release-dry smoke

# ── Help ─────────────────────────────────────────────────────────────────────

help:
	@echo ""
	@echo "Nelson MCP — build & dev targets"
	@echo "================================"
	@echo ""
	@echo "Build:"
	@echo "  make build                  Build .oxt (all modules)"
	@echo "  make xcu                    Generate XCS/XCU from config schemas"
	@echo "  make clean                  Remove build artifacts"
	@echo ""
	@echo "Checks:"
	@echo "  make test                   Unit tests (fast, never starts LibreOffice)"
	@echo "  make smoke                  Live check: headless LO + real MCP calls"
	@echo "  make smoke-wbox             Same checks, LO's real GUI in a wbox compositor"
	@echo "  make smoke-wbox-kde         Same, with the KDE interface (VCL=kf6)"
	@echo ""
	@echo "wbox (LibreOffice GUI in a nested compositor, offscreen by default):"
	@echo "  make wbox-deploy            Stop, build + install into the dev profile, start"
	@echo "  make wbox-up / wbox-down    Start / stop the dev instance (port 8767)"
	@echo "  make wbox-shot              Screenshot into dev/lo-wbox/screenshots/"
	@echo "  make wbox-click X=.. Y=..   Click at a position (1280x800 screen)"
	@echo "  make wbox-key K=alt+F12     Send a shortcut"
	@echo "  make wbox-log               Last lines of the live Nelson log"
	@echo "  WBOX_VISIBLE=1 make ...     Show the window instead of rendering offscreen"
	@echo ""
	@echo "Release:"
	@echo "  make release                Tag + build + publish GitHub release (gated)"
	@echo "  make release-dry            Dry run: build + verify, no tag/publish"
	@echo ""
	@echo "Install:"
	@echo "  make deploy                 Build + reinstall + restart LO + show log"
	@echo "  make install                Build + install via unopkg"
	@echo "  make install-force          Build + install (no prompts)"
	@echo "  make uninstall              Remove extension via unopkg"
	@echo "  make cache                  Hot-deploy to LO cache"
	@echo ""
	@echo "Dev deploy:"
	@echo "  make dev-deploy             Symlink project into LO extensions"
	@echo "  make dev-deploy-remove      Remove the dev symlink"
	@echo ""
	@echo "LibreOffice:"
	@echo "  make lo-start               Launch with debug logging"
	@echo "  make lo-start-full          Launch with verbose logging"
	@echo "  make lo-kill                Kill all LO processes"
	@echo ""
	@echo "Cache:"
	@echo "  make clean-cache            Repair extension cache"
	@echo "  make nuke-cache             Wipe entire extension cache"
	@echo "  make unbundle               Remove bundled dev symlink"
	@echo ""
	@echo "Docker:"
	@echo "  make docker-build           Build .oxt in Docker (no local deps needed)"
	@echo "  USE_DOCKER=1                Use Docker for all build targets (deploy, install, ...)"
	@echo "                              Persistent: echo 'USE_DOCKER = 1' > Makefile.local"
	@echo ""
	@echo "Info:"
	@echo "  make check-setup            Verify dev stack (Python, LO, make, ...)"
	@echo "  make check-ext              Verify extension is registered"
	@echo "  make set-config             List all config keys"
	@echo ""

# ── Build ────────────────────────────────────────────────────────────────────

# Vendor: only reinstall if requirements changed
vendor: vendor/.installed
vendor/.installed: requirements-vendor.txt
	$(DOCKER_EXEC) pip install --target vendor -r requirements-vendor.txt
	$(DOCKER_EXEC) touch vendor/.installed

ifeq ($(OS),Windows_NT)
DOCKER_UID ?= 1000
DOCKER_GID ?= 1000
else
DOCKER_UID ?= $(shell id -u)
DOCKER_GID ?= $(shell id -g)
endif
export DOCKER_UID DOCKER_GID

DOCKER_EXEC  = docker exec nelson-dev
DOCKER_COMPOSE = docker compose -f dev/docker/docker-compose.yml
DOCKER_CI   = docker compose -f builder/docker-compose.yml up --build

# Start dev container if not running
dev-up:
	@docker start nelson-dev 2>NUL || $(DOCKER_COMPOSE) up -d

dev-build-image:
	$(DOCKER_COMPOSE) build

dev-down:
	$(DOCKER_COMPOSE) down

# Legacy Docker build (CI/release — ephemeral container)
docker-build:
	$(DOCKER_CI)
	@echo "Done: build/nelson.oxt"

# ── RDB (UNO type library) ────────────────────────────────────────────────
# Requires LibreOffice SDK (unoidl-write).

LO_PROGRAM  ?= /usr/lib64/libreoffice/program
UNOIDL_WRITE ?= /usr/lib64/libreoffice/sdk/bin/unoidl-write
RDB_SOURCE   = idl/XPromptFunction.idl
RDB_TARGET   = extension/XPromptFunction.rdb

rdb: $(RDB_TARGET)

$(RDB_TARGET): $(RDB_SOURCE)
	$(UNOIDL_WRITE) $(LO_PROGRAM)/types.rdb $(LO_PROGRAM)/types/offapi.rdb $< $@
	@echo "Generated $@"

# ── Icons (SVG → PNG) ────────────────────────────────────────────────────
ICON_SVG    = extension/assets/icon.svg
ICON_DIR    = build/generated/assets
ICON_PNGS   = $(ICON_DIR)/icon_16.png $(ICON_DIR)/icon_24.png $(ICON_DIR)/logo.png
MAGICK      ?= magick

icons: $(ICON_PNGS)

$(ICON_DIR)/icon_16.png: $(ICON_SVG) | $(ICON_DIR)
	$(DOCKER_EXEC) magick -background none -density 256 $< -resize 16x16 $@

$(ICON_DIR)/icon_24.png: $(ICON_SVG) | $(ICON_DIR)
	$(DOCKER_EXEC) magick -background none -density 256 $< -resize 24x24 $@

$(ICON_DIR)/logo.png: $(ICON_SVG) | $(ICON_DIR)
	$(DOCKER_EXEC) magick -background none -density 256 $< -resize 42x42 $@

$(ICON_DIR):
	$(DOCKER_EXEC) mkdir -p $(ICON_DIR)

sqlite3:
ifeq ($(OS),Windows_NT)
	@$(PYTHON) $(SCRIPTS)/fetch_sqlite3.py --python-version $(LO_PYTHON_VERSION)
else
	@echo "sqlite3 bundling is Windows-only, skipping"
endif

# Build: always via dev Docker container (tools + make inside container)
# The container runs `make _build` which uses local targets with deps.
# Use `make _build` directly if running inside the container or locally.
build: dev-up vendor manifest rdb icons sqlite3 docs
	$(DOCKER_EXEC) python3 scripts/build_oxt.py --output build/$(EXTENSION_NAME).oxt --check

build-force: dev-up vendor manifest rdb icons sqlite3
	$(DOCKER_EXEC) python3 scripts/build_oxt.py --output build/$(EXTENSION_NAME).oxt

rebuild: clean build

# ── Release ────────────────────────────────────────────────────────────────
# Disciplined, one-command release: pre-flight gates, Windows-complete build,
# tag, push, and GitHub release with the .oxt asset. Bump nelson_mcp/version.py and
# update CHANGELOG.md first. See scripts/release.sh for the full gate list.
release:
	bash $(SCRIPTS)/release.sh

release-dry:
	bash $(SCRIPTS)/release.sh --dry-run

# Internal targets (called inside container or locally)
_build: vendor manifest rdb icons sqlite3
ifneq ($(BUILD_TAG),)
	@echo ""
	@echo "  *** WARNING: BUILD_TAG = '$(BUILD_TAG)' — reset to '' in nelson_mcp/version.py for a clean release ***"
	@echo ""
endif
	@echo "Building $(OXT_NAME).oxt..."
	$(PYTHON) $(SCRIPTS)/build_oxt.py --output build/$(OXT_NAME).oxt
	@cp build/$(OXT_NAME).oxt build/$(EXTENSION_NAME).oxt
	@echo "Done: build/$(OXT_NAME).oxt  (bundle in build/bundle/)"

_rebuild: clean _build

repack:
	@echo "Re-packing from build/bundle/..."
	$(PYTHON) $(SCRIPTS)/build_oxt.py --repack --output build/$(EXTENSION_NAME).oxt
	@echo "Done: build/$(EXTENSION_NAME).oxt"

repack-deploy: repack
	$(MAKE) lo-kill
	@sleep 3
	@rm -f $(LO_CONF)/.lock $(LO_CONF)/user/.lock
	-unopkg remove org.extension.nelson 2>/dev/null; sleep 1
	unopkg add build/$(EXTENSION_NAME).oxt
	@rm -f $(HOME_DIR)/nelson.log
	@sleep 1
	$(MAKE) lo-start
	@echo "Waiting for LO to load..."
	@sleep 12
	@$(MAKE) log

# Manifest sources: all module.yaml + plugin.yaml + version.py
# description.xml.tpl belongs here: generate_manifest.py renders it into
# extension/description.xml, so leaving it out means an edit to the extension's
# publisher, minimum version or description silently does not ship — the build
# reports success and bundles the previous file. Version bumps touch
# version.py, which is why releases picked it up anyway and hid this.
MANIFEST_SOURCES = $(wildcard nelson_mcp/modules/*/module.yaml) \
                   $(wildcard nelson_mcp/modules/*/*/module.yaml) \
                   nelson_mcp/plugin.yaml nelson_mcp/version.py \
                   extension/description.xml.tpl

manifest: build/generated/Addons.xcu
build/generated/Addons.xcu: $(MANIFEST_SOURCES) $(SCRIPTS)/generate_manifest.py
	@echo "Generating manifest and XCS/XCU..."
	$(DOCKER_EXEC) python3 $(SCRIPTS)/generate_manifest.py

docs:
	@echo "Generating help documentation..."
	$(DOCKER_EXEC) python3 $(SCRIPTS)/generate_help.py --html

xcu: manifest

clean:
	$(DOCKER_EXEC) rm -rf build vendor/.installed
	-$(DOCKER_EXEC) find . -name "__pycache__" -type d -exec rm -rf {} +
	-$(DOCKER_EXEC) find . -name "*.pyc" -delete

# ── Install ──────────────────────────────────────────────────────────────────

install: build
	$(RUN_SH) $(SCRIPTS)/install-plugin$(EXT) --build-only=false

install-force: build
ifeq ($(OS),Windows_NT)
	$(RUN_SH) $(SCRIPTS)/install-plugin$(EXT) -Force
else
	$(RUN_SH) $(SCRIPTS)/install-plugin$(EXT) --force
endif

uninstall:
ifeq ($(OS),Windows_NT)
	$(RUN_SH) $(SCRIPTS)/install-plugin$(EXT) -Uninstall -Force
else
	$(RUN_SH) $(SCRIPTS)/install-plugin$(EXT) --uninstall --force
endif

cache:
ifeq ($(OS),Windows_NT)
	$(RUN_SH) $(SCRIPTS)/install-plugin$(EXT) -Cache
else
	$(RUN_SH) $(SCRIPTS)/install-plugin$(EXT) --cache
endif

# ── Dev deploy ───────────────────────────────────────────────────────────────

dev-deploy:
	$(RUN_SH) $(SCRIPTS)/dev-deploy$(EXT)

dev-deploy-remove:
ifeq ($(OS),Windows_NT)
	$(RUN_SH) $(SCRIPTS)/dev-deploy$(EXT) -Remove
else
	$(RUN_SH) $(SCRIPTS)/dev-deploy$(EXT) --remove
endif

# ── LibreOffice ──────────────────────────────────────────────────────────────

lo-start:
	$(RUN_SH) $(SCRIPTS)/launch-lo-debug$(EXT)

lo-start-full:
ifeq ($(OS),Windows_NT)
	$(RUN_SH) $(SCRIPTS)/launch-lo-debug$(EXT) -Full
else
	$(RUN_SH) $(SCRIPTS)/launch-lo-debug$(EXT) --full
endif

lo-kill:
	$(RUN_SH) $(SCRIPTS)/kill-libreoffice$(EXT)

# ── Cache management ─────────────────────────────────────────────────────────

clean-cache:
	$(RUN_SH) $(SCRIPTS)/clean-cache$(EXT)

nuke-cache:
ifeq ($(OS),Windows_NT)
	$(RUN_SH) $(SCRIPTS)/clean-cache$(EXT) -Nuke
else
	$(RUN_SH) $(SCRIPTS)/clean-cache$(EXT) --nuke
endif

unbundle:
ifeq ($(OS),Windows_NT)
	$(RUN_SH) $(SCRIPTS)/clean-cache$(EXT) -Unbundle
else
	$(RUN_SH) $(SCRIPTS)/clean-cache$(EXT) --unbundle
endif

nuke-cache-force:
	$(RM_RF) "$(LO_CONF)/user/uno_packages/cache"
	rm -f "$(LO_CONF)/.lock"

# ── Shortcuts ───────────────────────────────────────────────────────────────

lo-restart:
	$(MAKE) lo-kill
	sleep 3
	rm -f $(LO_CONF)/.lock $(LO_CONF)/user/.lock
	$(MAKE) lo-start

deploy:
	$(MAKE) lo-kill
	powershell -c "Start-Sleep 3"
	-powershell -c "Remove-Item '$(LO_CONF)/.lock','$(LO_CONF)/user/.lock' -ErrorAction SilentlyContinue"
	$(MAKE) build-force
	-unopkg remove org.extension.nelson
	powershell -c "Start-Sleep 1"
	unopkg add build/$(EXTENSION_NAME).oxt
	-powershell -c "Remove-Item '$(HOME_DIR)/nelson.log' -ErrorAction SilentlyContinue"
	powershell -c "Start-Sleep 1"
	$(MAKE) lo-start
	@echo "Deploy done. LO is starting..."

log:
	@cat $(HOME_DIR)/nelson.log 2>/dev/null || echo "No nelson.log found"

log-tail:
	@tail -f $(HOME_DIR)/nelson.log

lo-log:
	@cat $(HOME_DIR)/soffice-debug.log 2>/dev/null || echo "No soffice-debug.log found"

check-setup:
	$(RUN_SH) $(SCRIPTS)/check-setup$(EXT)

check-ext:
	@unopkg list 2>&1 | head -10
	@echo "---"
	@$(PYTHON) -c "from nelson_mcp._manifest import MODULES; print('Manifest OK: %d modules, %d with config' % (len(MODULES), len([m for m in MODULES if m.get('config')])))"

test:
	uv run --extra dev pytest

# Live check: installs the built .oxt into a throwaway profile, runs
# LibreOffice headless and drives it over MCP. Unlike `test`, this can see
# UNO behaviour — which is where the bugs that reached releases all were.
# SOFFICE=/opt/libreoffice26.8/program/soffice runs either smoke against
# another LibreOffice installed next to the system one.
SOFFICE ?=

smoke: build
	SOFFICE="$(SOFFICE)" python3 $(SCRIPTS)/smoke_test.py

# ── wbox ─────────────────────────────────────────────────────────────────────
# LibreOffice with its real GUI inside a nested wbox compositor, driven from
# make instead of through the lo-wbox MCP tools. `soffice --headless` never
# starts the VCL event loop, so it cannot see what depends on it (the cold-start
# deadlock of #35/#37, the first-document race of #34); this can.
#
# Offscreen by default. WBOX_VISIBLE=1 gives a window, for when the assertion
# is something you have to look at. wbox lives in its own venv, on a different
# Python than the system one pyuno needs, hence WBOX_PYTHON.
WBOX_PYTHON ?= $(shell head -1 "$$(command -v wbox-mcp 2>/dev/null)" 2>/dev/null | sed -n 's/^\#!//p')
WBOX_CONFIG := dev/lo-wbox/config.yaml
WBOX_CTL    = $(WBOX_PYTHON) $(SCRIPTS)/wbox_ctl.py

# VCL=kf6 (or qt6) runs the GUI smoke with LibreOffice's KDE/Qt interface
# instead of GTK3; smoke-wbox-kde is the shorthand. GitHub #41 only showed
# there, so a change to document activation deserves both runs.
VCL ?= gtk3

smoke-wbox: build
	SOFFICE="$(SOFFICE)" VCL="$(VCL)" WBOX_PYTHON="$(WBOX_PYTHON)" python3 $(SCRIPTS)/smoke_test.py --wbox

smoke-wbox-kde:
	$(MAKE) smoke-wbox VCL=kf6

# Cold starts with a document on the command line (GitHub #35/#37): runs the
# dev instance, so deploy the code under test first (make wbox-deploy).
# RUNS=20 make coldstart-wbox ; a hang saves a gdb backtrace per thread.
RUNS ?= 10
coldstart-wbox:
	WBOX_PYTHON="$(WBOX_PYTHON)" python3 $(SCRIPTS)/coldstart_test.py $(RUNS)

# The dev instance is the one the lo-wbox MCP tools drive (same config, same
# instance name), so both can be mixed: start it here, screenshot it there.
wbox-up:
	$(WBOX_CTL) up $(WBOX_CONFIG)

# wbox kills the compositor and the launcher it started (oosplash), but a hung
# soffice.bin outlives both and keeps ports 8767/2002. Reap it by its profile,
# which only ever matches the dev instance.
wbox-down:
	$(WBOX_CTL) down $(WBOX_CONFIG)
	@# [U] keeps the pattern from matching this shell's own command line.
	@pkill -9 -f '[U]serInstallation=file:///tmp/lo_dev_profile' 2>/dev/null || true

# Never install while soffice runs — see AGENTS.md on unopkg keeping the old code.
wbox-deploy: wbox-down
	bash dev/lo-wbox/scripts/deploy.sh
	$(MAKE) wbox-up

wbox-shot:
	$(WBOX_CTL) shot $(WBOX_CONFIG)

wbox-click:
	$(WBOX_CTL) click $(WBOX_CONFIG) $(X) $(Y)

wbox-key:
	$(WBOX_CTL) key $(WBOX_CONFIG) $(K)

wbox-log:
	@tail -n 50 dev/lo-wbox/log/nelson.log

# ── POC extension ───────────────────────────────────────────────────────────

set-config:
	@echo "Usage: make deploy NELSON_SET_CONFIG=\"mcp.port=9000,mcp.host=0.0.0.0\""
	@echo ""
	@echo "Available config keys (module.key = default):"
	@$(PYTHON) -c "from nelson_mcp._manifest import MODULES; \
	[print('  %s.%s = %s' % (m['name'], k, v.get('default',''))) \
	 for m in MODULES for k,v in m.get('config',{}).items()]"

poc-build:
	@$(MKDIR) build
	cd poc-ext && zip -r ../build/poc-ext.oxt . -x '*.pyc' '__pycache__/*'
	@echo "Built build/poc-ext.oxt"

poc-install: poc-build
	-unopkg remove org.extension.poc 2>/dev/null
	sleep 2
	unopkg add build/poc-ext.oxt
	@echo "POC installed"

poc-uninstall:
	-unopkg remove org.extension.poc 2>/dev/null
	@echo "POC removed"

poc-log:
	@cat $(HOME_DIR)/poc-ext.log 2>/dev/null || echo "No poc-ext.log"

poc-log-tail:
	@tail -f $(HOME_DIR)/poc-ext.log

poc-deploy: poc-install
	$(MAKE) lo-kill
	@sleep 3
	@rm -f $(LO_CONF)/.lock $(LO_CONF)/user/.lock
	@rm -f $(HOME_DIR)/poc-ext.log
	$(MAKE) lo-start
	@echo "Waiting for LO..."
	@sleep 10
	@$(MAKE) poc-log
