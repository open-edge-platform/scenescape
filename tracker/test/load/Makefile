# SPDX-FileCopyrightText: 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

# Load test orchestrator: manages compose lifecycle, k6 generates load,
# pytest asserts SLIs against Prometheus metrics.
#
# Override defaults for boundary testing:
#   NUM_CAMERAS=8 FPS=30 NUM_OBJECTS=500 DURATION=5m make test

.PHONY: test test-generator setup clean

# Default test parameters
NUM_CAMERAS ?= 4
FPS ?= 15
NUM_OBJECTS ?= 300
REID_EMBEDDING_DIMENSIONS ?= 0
REID_EMBEDDING_ENCODING ?= float_list
EXTRA_METADATA ?= none
DURATION ?= 1m
LOAD_MODE ?= 2d
MIXED_3D_RATIO ?= 0.5
NUM_CHILD_SOURCES ?= 0
CHILD_OBJECTS ?= 50
CHILD_RETRACK ?= true
SCENES_FILE ?= ./.scenes.generated.json
PROMETHEUS_URL ?= http://localhost:8889/metrics
ACTIVE_TRACKS_PEAK_FILE ?= ./.active_tracks_peak
METRICS_EXPORT_INTERVAL_S ?= 1
export LOAD_MODE MIXED_3D_RATIO NUM_CHILD_SOURCES CHILD_OBJECTS SCENES_FILE ACTIVE_TRACKS_PEAK_FILE
export REID_EMBEDDING_DIMENSIONS REID_EMBEDDING_ENCODING EXTRA_METADATA

# Version for docker image tags (inherited from parent)
VERSION ?= latest

test-generator:
	node --experimental-vm-modules --test simulate-detections.test.mjs

setup:
	@echo "Setting up load test virtual environment..."
	@python3 -m venv .venv 2>/dev/null || true
	@.venv/bin/pip install -q --upgrade pip
	@.venv/bin/pip install -q -r requirements.txt
	@# Export interval of 1 s ensures wait_for_stable_counter sees fresh data
	@# (with 5 s the counter appears stable before the final export).
	@echo "Pre-building k6 image (Go compilation on first run)..."
	docker compose build k6

test: setup
	@echo "Writing scene file ($(NUM_CHILD_SOURCES) child sources)..."
	python3 make_scenes.py $(SCENES_FILE) $(NUM_CHILD_SOURCES) $(CHILD_RETRACK)
	@echo "Starting load test infrastructure..."
	VERSION=$(VERSION) NUM_CAMERAS=$(NUM_CAMERAS) FPS=$(FPS) \
		NUM_OBJECTS=$(NUM_OBJECTS) DURATION=$(DURATION) \
		REID_EMBEDDING_DIMENSIONS=$(REID_EMBEDDING_DIMENSIONS) \
		METRICS_EXPORT_INTERVAL_S=$(METRICS_EXPORT_INTERVAL_S) \
		docker compose up -d broker otel-collector tracker
	@echo "Running k6 load generator..."
	rm -f $(ACTIVE_TRACKS_PEAK_FILE); \
		.venv/bin/python sample_gauge.py $(PROMETHEUS_URL) tracker_tracks_active $(ACTIVE_TRACKS_PEAK_FILE) & \
		SAMPLER=$$!; \
		VERSION=$(VERSION) NUM_CAMERAS=$(NUM_CAMERAS) FPS=$(FPS) \
		NUM_OBJECTS=$(NUM_OBJECTS) DURATION=$(DURATION) \
		REID_EMBEDDING_DIMENSIONS=$(REID_EMBEDDING_DIMENSIONS) \
		METRICS_EXPORT_INTERVAL_S=$(METRICS_EXPORT_INTERVAL_S) \
		docker compose run --rm k6; \
		K6_EXIT=$$?; \
		kill $$SAMPLER 2>/dev/null; \
		FLUSH_WAIT=$$(( $(METRICS_EXPORT_INTERVAL_S) * 3 + 2 )); \
		echo "Waiting $${FLUSH_WAIT}s for metrics pipeline to flush..."; \
		sleep $$FLUSH_WAIT; \
		echo "Asserting SLIs against Prometheus metrics..."; \
		.venv/bin/pytest -v --tb=short; \
		PYTEST_EXIT=$$?; \
		echo "Tearing down load test infrastructure..."; \
		docker compose down -v; \
		if [ $$K6_EXIT -ne 0 ]; then exit $$K6_EXIT; fi; \
		exit $$PYTEST_EXIT

clean:
	-docker compose down -v 2>/dev/null || true
	rm -rf .venv .pytest_cache __pycache__ .scenes.generated.json .active_tracks_peak
