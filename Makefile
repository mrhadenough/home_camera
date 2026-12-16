.DEFAULT_GOAL := up

PYTHON ?= python3
COMPOSE ?= docker compose

.PHONY: up setup camera-setup camera-discover camera-connect down

# Setup is idempotent: existing credentials and .env are preserved.
up: setup
	$(COMPOSE) up --build -d

setup:
	$(PYTHON) scripts/setup.py

camera-setup: setup
	$(PYTHON) scripts/configure_camera.py

# Discovery is read-only and needs neither console setup nor camera credentials.
camera-discover:
	$(PYTHON) scripts/configure_camera.py --discover-only

# One command to discover, authorize privately once, and launch the live console.
camera-connect: camera-setup
	$(COMPOSE) up --build -d

down:
	$(COMPOSE) down
