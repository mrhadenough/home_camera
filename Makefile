.DEFAULT_GOAL := up

PYTHON ?= python3
COMPOSE ?= docker compose

# Explicit opt-in: MONITOR_ARGS=--trust-mdns (optionally --hostname NAME.local).
MONITOR_ARGS ?=
# Preserve host-watcher routing during normal rebuilds/down operations.
COMPOSE_FILES = $(if $(wildcard .local/router-discovery/compose.json),-f compose.yaml -f .local/router-discovery/compose.json)

.PHONY: up setup camera-setup camera-discover camera-connect camera-apply camera-monitor-enable camera-monitor-disable down

# Setup is idempotent: existing credentials and .env are preserved.
up: setup
	$(COMPOSE) $(COMPOSE_FILES) up --build -d

setup:
	$(PYTHON) scripts/setup.py

camera-setup: setup
	$(PYTHON) scripts/configure_camera.py

# Discovery is read-only and needs neither console setup nor camera credentials.
camera-discover:
	$(PYTHON) scripts/configure_camera.py --discover-only

# One command to discover, authorize privately once, and launch the live console.
camera-connect: camera-setup
	$(COMPOSE) $(COMPOSE_FILES) up --build -d

# Explicitly apply saved camera settings while retaining any dynamic override.
camera-apply: setup
	$(COMPOSE) $(COMPOSE_FILES) up -d --force-recreate api media

# Install a restarting user service; never silently grant mDNS trust or change ACLs.
camera-monitor-enable:
	$(PYTHON) scripts/install_monitoring.py $(MONITOR_ARGS)

# Review outstanding restoration plans before deliberately stopping named routing.
camera-monitor-disable:
	$(PYTHON) scripts/install_monitoring.py --disable $(MONITOR_ARGS)

down:
	$(COMPOSE) $(COMPOSE_FILES) down
