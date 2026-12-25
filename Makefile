.DEFAULT_GOAL := up

PYTHON ?= python3
COMPOSE ?= docker compose

# The router-address service runs on the host: it needs systemd, mDNS and Docker.
# MONITOR=off runs without it. MONITOR_ARGS="--hostname NAME.local" uses another name.
MONITOR ?= on
MONITOR_ARGS ?=
MONITOR_SCRIPT = scripts/install_monitoring.py --auto --trust-mdns
define monitor_start
@if command -v $(PYTHON) >/dev/null; then $(PYTHON) $(MONITOR_SCRIPT) $(MONITOR_ARGS); else echo "Router address monitoring skipped: Python 3 is not installed on this host."; fi
endef
define monitor_stop
@if command -v $(PYTHON) >/dev/null; then $(PYTHON) $(MONITOR_SCRIPT) --disable $(MONITOR_ARGS); fi
endef
# Extra options for camera-setup, or a replacement for camera-discover's own.
ARGS ?=
# Scripts run in the API image as you, so created files stay yours.
TOOLS = $(COMPOSE) $(COMPOSE_FILES) run --rm --build --user "$$(id -u):$$(id -g)" tools
# Preserve host-watcher routing during normal rebuilds/down operations.
COMPOSE_FILES = $(if $(filter off,$(MONITOR)),,$(if $(wildcard .local/router-discovery/compose.json),-f compose.yaml -f .local/router-discovery/compose.json))

.PHONY: up setup camera-setup camera-discover camera-connect camera-apply firewall-check firewall-client reset-password stop down

# Setup is idempotent: existing credentials and .env are preserved.
up: setup
	$(if $(filter off,$(MONITOR)),$(monitor_stop))
	$(COMPOSE) $(COMPOSE_FILES) up --build -d
	$(if $(filter off,$(MONITOR)),,$(monitor_start))

setup:
	$(TOOLS) scripts/setup.py

camera-setup: setup
	$(TOOLS) scripts/configure_camera.py $(ARGS)

# Discovery is read-only and needs neither console setup nor camera credentials.
camera-discover:
	$(TOOLS) scripts/configure_camera.py $(or $(ARGS),--discover-only)

# One command to discover, authorize privately once, and launch the live console.
camera-connect: camera-setup
	$(COMPOSE) $(COMPOSE_FILES) up --build -d
	$(if $(filter off,$(MONITOR)),,$(monitor_start))

# Explicitly apply saved camera settings while retaining any dynamic override.
camera-apply: setup
	$(COMPOSE) $(COMPOSE_FILES) up -d --force-recreate api media

# Read-only unless FIREWALL_ARGS contains an approval: make firewall-check FROM=old TO=new
firewall-check:
	@test -n "$(FROM)" && test -n "$(TO)" || { echo "Usage: make firewall-check FROM=old-router-ip TO=current-router-ip"; exit 2; }
	$(TOOLS) scripts/migrate_firewall.py --from-ip $(FROM) --to-ip $(TO) $(FIREWALL_ARGS)

# Server address changed: make firewall-client FROM=old-server-ip TO=new-server-ip ROUTER=router-ip
firewall-client:
	@test -n "$(FROM)" && test -n "$(TO)" && test -n "$(ROUTER)" || { echo "Usage: make firewall-client FROM=old-server-ip TO=new-server-ip ROUTER=router-ip"; exit 2; }
	$(TOOLS) scripts/migrate_firewall.py --client --router-ip $(ROUTER) --from-ip $(FROM) --to-ip $(TO) $(FIREWALL_ARGS)

reset-password:
	$(TOOLS) scripts/setup.py --reset-password
	$(COMPOSE) $(COMPOSE_FILES) up -d --force-recreate api

# Stop the service first, so it cannot start the containers again. Data is kept.
stop down:
	$(monitor_stop)
	$(COMPOSE) $(COMPOSE_FILES) down
