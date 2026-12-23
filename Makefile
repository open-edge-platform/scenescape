# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

# ================ Makefile for Scenescape ====================

# =========================== Variables ==============================
SHELL := /bin/bash

# Build folders
COMMON_FOLDER := scene_common
CORE_IMAGE_FOLDERS := autocalibration controller manager analytics positioning
IMAGE_FOLDERS := $(CORE_IMAGE_FOLDERS) mapping cluster_analytics tracker reid observation_processor

# Image variables
IMAGE_PREFIX := scenescape
SOURCES_IMAGE := $(IMAGE_PREFIX)-sources
VERSION := $(shell cat ./version.txt)

# User configurable variables
COMPOSE_PROJECT_NAME ?= scenescape
# - User can adjust build output folder (defaults to $PWD/build)
BUILD_DIR ?= $(CURDIR)/build
# - User can adjust folders being built (defaults to all)
FOLDERS ?= $(CORE_IMAGE_FOLDERS)
# - User can adjust number of parallel jobs (defaults to CPU count)
JOBS ?= $(shell nproc)
# - User can adjust the target branch
TARGET_BRANCH ?= $(if $(CHANGE_TARGET),$(CHANGE_TARGET),$(BRANCH_NAME))
# Ensure BUILD_DIR path is absolute, so that it works correctly in recursive make calls
ifeq ($(filter /%,$(BUILD_DIR)),)
override BUILD_DIR := $(CURDIR)/$(BUILD_DIR)
endif

# Secrets building variables
SECRETSDIR ?= $(CURDIR)/manager/secrets
CERTDOMAIN ?= scenescape.intel.com

# Demo variables
SAMPLE_COMPOSE_DIR := sample_data/compose
VIDEO_SOURCE_DIR := sample_data/demo_scenes
# Each demo scene owns its own private mediamtx (same "mediaserver" service
# name in both files); Compose merges them into one shared instance when both
# -f flags are combined, matching pre-split behavior.
RETAIL_VIDEO_COMPOSE_FILE := $(VIDEO_SOURCE_DIR)/Retail/compose.retail-video.yml
QUEUING_VIDEO_COMPOSE_FILE := $(VIDEO_SOURCE_DIR)/Queuing/compose.queuing-video.yml
VIDEO_SOURCE_COMPOSE_FILES := -f $(RETAIL_VIDEO_COMPOSE_FILE) -f $(QUEUING_VIDEO_COMPOSE_FILE)
DLSTREAMER_SAMPLE_VIDEOS := $(addprefix $(VIDEO_SOURCE_DIR)/Retail/video/,apriltag-cam1.ts apriltag-cam2.ts apriltag-cam3.ts) \
	$(addprefix $(VIDEO_SOURCE_DIR)/Queuing/video/,qcam1.ts qcam2.ts) \
	tools/pipeline_runner/video/car-detection.ts
DLSTREAMER_DOCKER_COMPOSE_FILE := ./$(SAMPLE_COMPOSE_DIR)/compose.dl-streamer-example.yml
VIDEO_SOURCE_VIDEOS = $(DLSTREAMER_SAMPLE_VIDEOS)
# SPP demo: Rolling-terrain scene, Tracker service with the experimental observation processor.
# The scene replays recorded detections with its mp4 videos (tools/detection_replay), so no videos
# have to be converted to ts.
SPP_DEMO_DIR := sample_data/spp_demo
SPP_DEMO_COMPOSE_ARGS = -f docker-compose.yml -f $(SPP_DEMO_DIR)/compose.spp-demo.yml
SPP_DEMO_VIDEO_COMPOSE_FILES := -f $(SPP_DEMO_DIR)/compose.rolling-terrain-video.yml
DEMO_WAIT_SECONDS ?= "0"
DEPLOY_WAIT_SECONDS ?= $(DEMO_WAIT_SECONDS)
DEPLOY_PROFILES ?= controller
DEPLOY_PROFILE_ARGS = $(strip $(foreach profile,$(DEPLOY_PROFILES),--profile $(profile)))
DEPLOY_COMPOSE_ARGS ?=
# Host directory with one subdirectory per demo scene (each holding a <name>.zip)
DEMO_SCENES_DIR ?= sample_data/demo_scenes
DEMO_SCENES_URL ?= https://localhost:$(if $(HTTPS_PORT),$(HTTPS_PORT),443)/api/v1
# The demo certificate is issued for web.scenescape.intel.com, not for localhost.
# Override with --rootcert <ca.pem> when uploading to a properly named host.
DEMO_SCENES_TLS ?= --insecure
# Seconds the scene upload waits for the database to come up
DEMO_SCENES_WAIT ?= 300
UPLOAD_SCENES := tools/upload_scenes/upload-scenes
# ReID vector backend used by the ReID demo targets: vdms (default) or qdrant
REID_BACKEND ?= vdms
REID_OVERRIDE_FILE = $(SAMPLE_COMPOSE_DIR)/compose.$(strip $(REID_BACKEND))-override.yml
# retail-config/queuing-config now live in VIDEO_SOURCE_COMPOSE_FILE, not docker-compose.yml.
REID_PIPELINE_OVERRIDE_FILE = $(SAMPLE_COMPOSE_DIR)/compose.reid-pipeline-override.yml
REID_COMPOSE_ARGS = -f docker-compose.yml -f $(REID_OVERRIDE_FILE)
DEMO_REBUILD_IMAGES ?= true
# Skip build-* prereqs when DEMO_REBUILD_IMAGES is falsy
DEMO_BUILD := $(if $(filter-out false 0 no,$(shell echo $(DEMO_REBUILD_IMAGES) | tr '[:upper:]' '[:lower:]')),build,)
LIDAR_OVERRIDE_FILE = sample_data/lidar_intersection/docker-compose.lidar-override.yml
LIDAR_COMPOSE_ARGS = -f docker-compose.yml -f $(LIDAR_OVERRIDE_FILE)
# MLOps Flow demo: ViPPET (its own make run) runs externally on VIPPET_NETWORK; the demo starts DLSPS 2.0
MLOPS_FLOW_DIR := sample_data/mlops_flow
VIPPET_NETWORK ?= visual-pipeline-and-platform-evaluation-tool_default
# ViPPET's /models bind directory or named volume, shared read-only with demo DLSPS.
# VIPPET_MODELS_DIR can override or provide a bind source when ViPPET is unavailable.
VIPPET_MODELS_DIR ?= $(shell docker inspect vippet \
	--format '{{range .Mounts}}{{if and (eq .Destination "/models") (eq .Type "bind")}}{{.Source}}{{end}}{{end}}' 2>/dev/null)
VIPPET_MODELS_VOLUME ?= $(shell docker inspect vippet \
	--format '{{range .Mounts}}{{if and (eq .Destination "/models") (eq .Type "volume")}}{{.Name}}{{end}}{{end}}' 2>/dev/null)
MLOPS_FLOW_DLSPS_MODELS_COMPOSE = $(if $(strip $(VIPPET_MODELS_DIR)),$(MLOPS_FLOW_DIR)/compose.dlsps2-models-bind.yml,$(MLOPS_FLOW_DIR)/compose.dlsps2-models-volume.yml)
MLOPS_FLOW_COMPOSE_ARGS = -f docker-compose.yml -f $(MLOPS_FLOW_DIR)/compose.scenescape-override.yml
# Queuing camera streams and the DLSPS 2.0 that runs the camera pipelines
MLOPS_FLOW_SERVICES_COMPOSE = SCENESCAPE_NETWORK=$(COMPOSE_PROJECT_NAME)_scenescape VIPPET_NETWORK=$(VIPPET_NETWORK) \
	VIDEOSOURCE_PORT=$(MLOPS_FLOW_RTSP_PORT) VIPPET_MODELS_DIR="$(VIPPET_MODELS_DIR)" \
	VIPPET_MODELS_VOLUME=$(VIPPET_MODELS_VOLUME) \
	docker compose --project-directory . -f $(QUEUING_VIDEO_COMPOSE_FILE) -f $(MLOPS_FLOW_DIR)/compose.queuing-cams-override.yml \
	-f $(MLOPS_FLOW_DIR)/compose.dlsps2.yml -f $(MLOPS_FLOW_DLSPS_MODELS_COMPOSE)
# Host port of the demo RTSP server; ViPPET's own mediamtx already publishes 8554
MLOPS_FLOW_RTSP_PORT ?= 18554
MLOPS_FLOW_SCENES_DIR := $(BUILD_DIR)/mlops_flow_scenes
# Run in the web container before shutdown so camera pipelines don't keep running in DLSPS
MLOPS_FLOW_STOP_INSTANCES = from manager.pipeline_runtime import stop_all_camera_instances; stop_all_camera_instances()
# Content of .scenescape-demo for this demo, so demo-close knows to stop its extra services
MLOPS_FLOW_DEMO_MARKER := mlops-flow

# Test variables
TESTS_FOLDER := tests
TEST_DATA_FOLDER := test_data
TEST_IMAGE_FOLDERS := autocalibration controller manager mapping analytics cluster_analytics positioning
TEST_IMAGES := $(addsuffix -test, autocalibration controller manager mapping analytics cluster_analytics positioning)
DEPLOYMENT_TEST ?= 0

# First-party application trees; this list is the complexity scope of record.
COMPLEXITY_SOURCES := analytics/src/analytics autocalibration/src cluster_analytics/src \
	controller/src/controller controller/src/robot_vision/python/src/robot_vision \
	manager/src/manager mapping/src observation_processor/src/observation_processor  reid/src/reid \
	scene_common/src/scene_common model_download/src \
	spatial_performance_primitives/frustum_gaussian/python/frustum_gaussian \
	spatial_performance_primitives/observation_conditioning/python/observation_conditioning
COMPLEXITY_SERVICES := $(sort $(foreach tree,$(COMPLEXITY_SOURCES),$(firstword $(subst /, ,$(tree)))))
COMPLEXITY_REPORT_DIR ?= $(BUILD_DIR)/complexity
COMPLEXITY_TOP ?= 20

# Observability variables
CONTROLLER_ENABLE_METRICS ?= false
CONTROLLER_METRICS_ENDPOINT ?= otel-collector.scenescape.intel.com:4317
CONTROLLER_METRICS_EXPORT_INTERVAL_S ?= 60
CONTROLLER_ENABLE_TRACING ?= false
CONTROLLER_TRACING_ENDPOINT ?= otel-collector.scenescape.intel.com:4317
CONTROLLER_TRACING_SAMPLE_RATIO ?= 1.0

# ========================= Default Target ===========================

default: build-core

.PHONY: build-core
build-core: init-secrets build-core-images install-models

.PHONY: build-all
build-all: init-secrets build-all-images install-models

.PHONY: build-core-lidar
# Source labels / default Asset3D objects are in-tree; same as build-core.
build-core-lidar: build-core

# ============================== Help ================================

.PHONY: help
help:
	@echo ""
	@echo "Scenescape version $(VERSION)"
	@echo ""
	@echo "Available targets:"
	@echo "  build-core        (default) Build secrets, core images (excluding mapping, cluster_analytics, and tracker), and install models"
	@echo "  build-all                   Build secrets, all images, and install models"
	@echo "  build-core-images           Build core microservice images (excluding mapping, cluster_analytics, and tracker) in parallel"
	@echo "  build-all-images            Build all microservice images in parallel"
	@echo "  build-core-lidar            Alias of build-core (LiDAR demo source labels are in-tree)"
	@echo "  init-secrets                Generate secrets and certificates"
	@echo "  <image folder>              Build a specific microservice image (autocalibration, controller, positioning, etc.)"
	@echo ""
	@echo "  demo                        (default) Start the Scenescape demo with core services (tracking, no ReID)"
	@echo "  demo-reid                   Start the core demo plus the ReID vector database"
	@echo "  demo-all                    Start demo-reid plus cluster analytics and mapping services"
	@echo "  demo-cluster-analytics      Start the Scenescape demo with cluster analytics service using Docker Compose"
	@echo "                              (the demo targets require the SUPASS environment variable to be set"
	@echo "                              as the super user password for logging into Scenescape)"
	@echo "  demo-tracker                Start the Scenescape demo with Tracker + Analytics services (no Scene Controller) using Docker Compose"
	@echo "  deploy                      Start Scenescape with Docker Compose (DEPLOY_PROFILES defaults to controller)"
	@echo "  deploy-close                Stop a deployment without removing its volumes"
	@echo "  demo-lidar                  Start the basic Scenescape demo plus the LiDAR-intersection (LiDAR/Camera) fusion demo"
	@echo "  demo-spp                    Start the Rolling-terrain demo with the Tracker service and the experimental Observation Processor"
	@echo "                              (which integrates Spatial Performance Primitives libraries) for non-planar tracking"
	@echo "  demo-mlops-flow             Start Scenescape + DLSPS 2.0 + the Queuing camera streams,"
	@echo "                              connected to a running ViPPET"
	@echo "  demo-mlops-flow-close       Stop the MLOps Flow demo and remove its volumes (ViPPET keeps running)"
	@echo "  demo-scenes                 Upload the demo scenes in DEMO_SCENES_DIR to a running deployment via the REST API"
	@echo "  demo-close                  Stop the running Scenescape demo and remove all volumes"
	@echo "  demo-k8s                    Start the Scenescape demo using Kubernetes (DEPLOY_PROFILES selects controller|tracker|mapping|cluster-analytics|reid, default: controller)"
	@echo ""
	@echo "  sample-app-up               Start the Node-RED based sample application on top of Scenescape"
	@echo "  sample-app-down             Stop the Node-RED based sample application"
	@echo ""
	@echo "  list-dependencies           List all apt/pip dependencies for all microservices"
	@echo "  build-sources-image         Build the image with 3rd party sources"
	@echo "  install-models              Install custom OpenVINO Zoo models to models volume"
	@echo "  check-db-upgrade            Check if the database needs to be upgraded"
	@echo "  upgrade-database            Backup and upgrade database to a newer PostgreSQL version"
	@echo "                              (automatically transfers data to Docker volumes)"
	@echo "  backup                      Back up all persistent deployment data and secrets"
	@echo "  backup-verify               Verify backup artifact checksums (BACKUP_DIR=<path>)"
	@echo "  restore                     Restore backup volumes (BACKUP_DIR=<path>)"
	@echo "  database-check              Check an adjacent-version schema migration"
	@echo "  database-migrate            Apply an adjacent-version schema migration"
	@echo "  certificate-check           Check deployment certificate lifetime"
	@echo "  certificate-renew           Renew TLS certificates without rotating credentials"
	@echo "  upgrade-plan                Plan an adjacent release upgrade"
	@echo "  upgrade-apply               Back up the source release before target cutover"
	@echo "  upgrade-resume              Confirm cutover and resume the upgrade"
	@echo "  upgrade-verify              Reverify an applied release upgrade"
	@echo "  upgrade-rollback            Restore the verified pre-upgrade backup"
	@echo "  kubernetes-upgrade-report   Inspect Kubernetes upgrade readiness (read-only)"
	@echo ""
	@echo "  rebuild-core                Clean and build core images and create secrets and volumes"
	@echo "  rebuild-core-images         Clean and build core images"
	@echo "  rebuild-all                 Clean and build everything including secrets and volumes"
	@echo "  rebuild-all-images          Clean and build all images"
	@echo ""
	@echo "  clean-core                  Clean core images and remove secrets, volumes and models"
	@echo "  clean-core-images           Clean core images"
	@echo "  clean-all                   Clean everything including volumes, secrets and models"
	@echo "  clean-images                Clean all images"
	@echo "  clean-volumes               Remove all project Docker volumes"
	@echo "  clean-secrets               Remove all generated secrets"
	@echo "  clean-models                Remove all installed models"
	@echo "  clean-tests                 Clean test images and test artifacts (logs etc.)"
	@echo ""
	@echo "  run_tests                   Run all tests"
	@echo "  run_basic_acceptance_tests  Run basic acceptance tests"
	@echo "  run_functional_tests        Run functional tests"
	@echo "  run_ui_tests                Run UI tests"
	@echo "  run_unit_tests              Run unit tests"
	@echo "  run_unit_tests_coverage     Run unit tests and enforce per-service coverage"
	@echo "  check-unit-coverage         Enforce per-service coverage on existing .coverage data"
	@echo "  run_upgrade_tests           Run focused upgrade tooling tests"
	@echo "  complexity-check            Enforce cognitive complexity <=12 against the legacy baseline (SERVICE=<name> for one service)"
	@echo "  complexity-check-report     Report per-service and per-function complexity scores (SERVICE=<name> for one service)"
	@echo "  dependabot-coverage-check   Check .github/dependabot.yml tracks every dependency manifest and compose file"
	@echo "  run_stability_tests         Run stability tests"
	@echo "  run_performance_tests       Run performance tests"
	@echo "  run_performance_degradation_test  Run long-run performance degradation test"
	@echo "  run_metric_tests            Run metric tests"
	@echo "  setup-pytest                Create tests/.venv and install dependencies"
	@echo ""
	@echo "  check-zephyr-ids            Check every non-unit test declares a Zephyr test ID"
	@echo ""
	@echo "  check-manager-contract          Check manager behavior vs. its committed OpenAPI spec"
	@echo "  check-autocalibration-contract  Check autocalibration behavior vs. its committed OpenAPI spec"
	@echo "  check-mapping-contract          Check mapping behavior vs. its committed OpenAPI spec"
	@echo ""
	@echo "  lint-all                    Lint entire code base"
	@echo "  lint-python                 Lint python files"
	@echo "  lint-python-pylint          Lint python files using pylint"
	@echo "  lint-python-flake8          Lint python files using flake8"
	@echo "  lint-javascript             Lint javascript files"
	@echo "  lint-cpp                    Lint C++ files"
	@echo "  lint-html                   Lint HTML files"
	@echo "  lint-dockerfiles            Lint Dockerfiles"
	@echo "  lint-shell                  Lint shell files"
	@echo "  prettier-check              Run prettier check on all supported files"
	@echo ""
	@echo "  format-python               Format python files using autopep8"
	@echo "  prettier-write              Format code using prettier"
	@echo ""
	@echo "  add-licensing FILE=<file>   Add licensing headers to a file"
	@echo ""
	@echo "  generate-positioning-proto  Regenerate Positioning protobuf/gRPC Python stubs"
	@echo ""
	@echo "Usage:"
	@echo "  - Use 'SUPASS=<password> make build-all demo' to build Scenescape and run demo using Docker Compose."
	@echo "  - Use 'SUPASS=<password> make build-core deploy' a clean deployment (without demo cameras or scenes)."
	@echo "  - Use 'make build-all demo-k8s DEPLOY_PROFILES=\"controller mapping cluster-analytics reid\"' to build Scenescape and run demo using Kubernetes with all services."
	@echo ""
	@echo "Tips:"
	@echo "  - Use 'make BUILD_DIR=<path>' to change build output folder (default is './build')."
	@echo "  - Use 'make JOBS=N' to build Scenescape images using N parallel processes."
	@echo "  - Use 'make FOLDERS=\"<list of image folders>\"' to build specific image folders."
	@echo "  - Image folders can be: $(IMAGE_FOLDERS)"
	@echo "  - ReID demo targets (demo-reid, demo-all, demo-k8s with DEPLOY_PROFILES containing reid)"
	@echo "    default to REID_BACKEND=vdms. Set REID_BACKEND=qdrant to use Qdrant instead."
	@echo "  - Use 'make demo-lidar' to run the basic LiDAR-intersection (LIDAR/Camera) fusion demo."
	@echo "    See docs/user-guide/how-to-guides/run-lidar-intersection-demo.md for prerequisites and setup steps."
	@echo "  - Use 'make demo-mlops-flow' to demo the MLOps Flow (experimental; ViPPET + DL Streamer Pipeline Server 2.0)."
	@echo "    See sample_data/mlops_flow/README.md for prerequisites and setup steps."
	@echo ""

# ========================= Build Images =============================

$(BUILD_DIR):
	mkdir -p $@

# Build common base image
.PHONY: build-common
build-common:
	@echo "==> Building common base image..."
	@$(MAKE) -C $(COMMON_FOLDER) http_proxy=$(http_proxy)
	@echo "DONE ==> Building common base image"

# Build targets for each service folder
.PHONY: $(IMAGE_FOLDERS)
$(IMAGE_FOLDERS):
	@echo "====> Building folder $@..."
	@$(MAKE) -C $@ BUILD_DIR=$(BUILD_DIR) http_proxy=$(http_proxy) https_proxy=$(https_proxy) no_proxy=$(no_proxy)
	@echo "DONE ====> Building folder $@"

# Dependency on the common base image
autocalibration controller manager analytics mapping cluster_analytics reid positioning \
	observation_processor: build-common

# Helper function to build images in parallel
define parallel-build
	@echo "==> Running parallel builds of folders: $(1)"
	@set -e; trap 'grep --color=auto -i -r --include="*.log" "^error" $(BUILD_DIR) || true' EXIT; \
	$(MAKE) -j$(JOBS) $(1)
	@echo "DONE ==> Parallel builds of folders: $(1)"
endef

# Parallel wrapper handles parallel builds of folders specified in FOLDERS variable
.PHONY: build-all-images
build-all-images: $(BUILD_DIR)
	$(call parallel-build, $(IMAGE_FOLDERS))

# Parallel wrapper for core images (excluding mapping and cluster_analytics)
.PHONY: build-core-images
build-core-images: $(BUILD_DIR)
	@echo "==> Running parallel builds of core folders: $(CORE_IMAGE_FOLDERS)"
# Use a trap to catch errors and print logs if any error occurs in parallel build
	@set -e; trap 'grep --color=auto -i -r --include="*.log" "^error" $(BUILD_DIR) || true' EXIT; \
	$(MAKE) -j$(JOBS) $(CORE_IMAGE_FOLDERS)
	@echo "DONE ==> Parallel builds of core folders: $(CORE_IMAGE_FOLDERS)"

# ===================== Cleaning and Rebuilding =======================
.PHONY: rebuild-core-images
rebuild-core-images: clean-core-images build-core-images

.PHONY: rebuild-core
rebuild-core: clean-core build-core

.PHONY: rebuild-all-images
rebuild-all-images: clean-images build-all-images

.PHONY: rebuild-all
rebuild-all: clean-all build-all

define clean-image-folders
	@echo "==> Cleaning up all build artifacts..."
	@for dir in $(1); do \
		$(MAKE) -C $$dir clean 2>/dev/null; \
	done
	@echo "Cleaning common folder..."
	@$(MAKE) -C $(COMMON_FOLDER) clean 2>/dev/null
	@-rm -rf $(BUILD_DIR)
	@echo "DONE ==> Cleaning up all build artifacts"
endef

.PHONY: clean-core-images
clean-core-images:
	$(call clean-image-folders,$(CORE_IMAGE_FOLDERS))

.PHONY: clean-images
clean-images:
	$(call clean-image-folders,$(IMAGE_FOLDERS))

.PHONY: clean-core
clean-core: clean-core-images clean-secrets clean-volumes clean-models clean-tests
	$(call clean-artifacts)

.PHONY: clean-all
clean-all: clean-images clean-secrets clean-volumes clean-models clean-tests
	$(call clean-artifacts)

define clean-artifacts
	@echo "==> Cleaning build artifacts..."
	@-rm -f $(DLSTREAMER_SAMPLE_VIDEOS)
	@-rm -f docker-compose.yml .env
	@echo "DONE ==> Cleaning build artifacts"
endef

.PHONY: clean-models
clean-models:
	@echo "==> Cleaning up all models..."
	@-docker volume rm -f $${COMPOSE_PROJECT_NAME:-scenescape}_vol-models
	@echo "DONE ==> Cleaning up all models"

.PHONY: clean-volumes
clean-volumes: remove-stopped-containers
	@echo "==> Cleaning up all volumes..."
	@if [ -f ./docker-compose.yml ]; then \
		docker compose down -v 2>/dev/null; \
	else \
		VOLS=$$(docker volume ls -q --filter "name=$(COMPOSE_PROJECT_NAME)_"); \
		if [ -n "$$VOLS" ]; then \
			docker volume rm -f $$VOLS 2>/dev/null; \
		fi; \
	fi
	@echo "DONE ==> Cleaning up all volumes"

.PHONY: remove-stopped-containers
remove-stopped-containers:
	@echo "==> Removing stopped containers..."
	@docker container ls -q --filter "status=exited" | xargs -r docker container rm
	@echo "DONE ==> Removing stopped containers"

.PHONY: clean-secrets
clean-secrets:
	@echo "==> Cleaning secrets..."
	@-rm -rf $(SECRETSDIR)
	@echo "DONE ==> Cleaning secrets"

.PHONY: clean-tests
clean-tests:
	@echo "==> Cleaning test artifacts..."
	@-rm -rf test_data/
	@-rm -rf tests/.test_logs tests/.venv
	@echo "Cleaning fast_geometry build artifacts..."
	@-rm -f scene_common/src/fast_geometry/*.oxx scene_common/src/fast_geometry/*.so
	@-rm -rf scene_common/src/scene_common.egg-info
	@echo "Cleaning test images..."
	@for image in $(TEST_IMAGES); do \
		docker rmi $(IMAGE_PREFIX)-$$image:$(VERSION) $(IMAGE_PREFIX)-$$image:latest 2>/dev/null || true; \
	done
	@echo "DONE ==> Cleaning test artifacts"

# ===================== 3rd Party Dependencies =======================
.PHONY: list-dependencies
list-dependencies: $(BUILD_DIR)
	@echo "==> Listing dependencies for all microservices..."
	@set -e; \
	$(MAKE) -C $(COMMON_FOLDER) BUILD_DIR=$(BUILD_DIR) list-dependencies; \
	for dir in $(IMAGE_FOLDERS); do \
		$(MAKE) -C $$dir BUILD_DIR=$(BUILD_DIR) list-dependencies; \
	done
	@echo "The following dependency lists have been generated:"
	@find $(BUILD_DIR) -name '*-deps.txt' -print
	@echo "DONE ==> Listing dependencies for all microservices"

BUILDKIT_BUILDER_NAME := scenescape-buildkit-container

# Generate SPDX SBOMs for all microservices using Docker BuildKit.
# A temporary BuildKit container builder is created automatically and removed on completion.
# Docs: https://www.docker.com/blog/generate-sboms-with-buildkit/
.PHONY: generate-sboms
generate-sboms: $(BUILD_DIR)
	@echo "==> Generating SPDX SBOMs for all microservices..."
	@echo "Creating BuildKit container builder..."
	@docker buildx create --use --name=$(BUILDKIT_BUILDER_NAME) --driver=docker-container \
		--driver-opt=env.http_proxy=$(http_proxy),env.https_proxy=$(https_proxy),env.HTTP_PROXY=$(HTTP_PROXY),env.HTTPS_PROXY=$(HTTPS_PROXY),default-load=true
	@set -e; trap 'docker buildx rm $(BUILDKIT_BUILDER_NAME) 2>/dev/null || true' EXIT; \
	for dir in $(IMAGE_FOLDERS); do \
		$(MAKE) -C $$dir BUILD_DIR=$(BUILD_DIR) generate-sbom; \
	done
	@echo "The following SBOMs have been generated in $(BUILD_DIR)/sboms:"
	@echo "$$(ls $(BUILD_DIR)/sboms)"
	@echo "DONE ==> Generating SPDX SBOMs for all microservices"

.PHONY: build-sources-image
build-sources-image: sources.Dockerfile
	@echo "==> Building the image with 3rd party sources..."
	env BUILDKIT_PROGRESS=plain \
	  docker build $(REBUILDFLAGS) -f $< \
		--build-arg http_proxy=$(http_proxy) \
		--build-arg https_proxy=$(https_proxy) \
		--build-arg no_proxy=$(no_proxy) \
		--rm -t intel/$(SOURCES_IMAGE):$(VERSION) . \
	&& docker tag intel/$(SOURCES_IMAGE):$(VERSION) intel/$(SOURCES_IMAGE):latest
	@echo "DONE ==> Building the image with 3rd party sources"

# ======================= Model Installer ============================

.PHONY: install-models
install-models:
	@$(MAKE) -C model_download install-models

# =========================== Run Tests ==============================

NPROCS ?= $(shell echo $$(nproc) / 3 | bc)
PYTEST := $(CURDIR)/tests/.venv/bin/pytest
PYTEST_FLAGS := --rootdir=$(CURDIR)/tests -v --tb=short
TESTS_DIR := $(CURDIR)/tests
UNIT_COV_CONFIG := $(TESTS_DIR)/config.coveragerc
UNIT_COV_FAIL_UNDER ?= 70
SPATIAL_PERFORMANCE_UNIT_TESTS := \
	$(CURDIR)/spatial_performance_primitives/frustum_gaussian/tests \
	$(CURDIR)/spatial_performance_primitives/observation_conditioning/tests
SPATIAL_PERFORMANCE_PYTHONPATH := \
	$(CURDIR)/spatial_performance_primitives/frustum_gaussian/python:$(CURDIR)/spatial_performance_primitives/observation_conditioning/python
UNIT_COV_SOURCES_CMD := $(CURDIR)/tests/.venv/bin/python -c 'import configparser, sys; \
	c = configparser.ConfigParser(); c.read(sys.argv[1]); print(c["run"]["source"])' $(UNIT_COV_CONFIG)
UNIT_TEST_EXTRA_ARGS ?=
RV_DIR := $(CURDIR)/controller/src/robot_vision
RV_BUILD_STAMP := $(CURDIR)/tests/.venv/.robot_vision.built
RV_BUILD_INPUTS := $(RV_DIR)/include $(RV_DIR)/src $(RV_DIR)/python $(RV_DIR)/cmake \
	$(RV_DIR)/CMakeLists.txt $(RV_DIR)/pyproject.toml
# observation_conditioning's C++ extension, built next to the package sources for the venv
# interpreter (the unit suite imports the package from its sources), so both backends are tested.
OC_DIR := $(CURDIR)/spatial_performance_primitives/observation_conditioning
OC_BUILD_STAMP := $(CURDIR)/tests/.venv/.observation_conditioning.built
OC_BUILD_INPUTS := $(OC_DIR)/cpp $(OC_DIR)/pyproject.toml
# Run again with the Python reference conditioning backend (the main run uses the native one),
# without UNIT_TEST_EXTRA_ARGS: the JUnit report and coverage data are the main run's.
OC_REFERENCE_UNIT_TESTS := $(TESTS_DIR)/sscape_tests/observation_processor $(OC_DIR)/tests

.PHONY: setup-tests
setup-tests: init-secrets .env setup-pytest build-common
	@echo "Setting up test environment..."
	for dir in $(TEST_IMAGE_FOLDERS); do \
		$(MAKE) -C $$dir test-build; \
	done
	mkdir -p $(TEST_DATA_FOLDER)/netvlad_models
	@echo "DONE ==> Setting up test environment"

.PHONY: setup-pytest
setup-pytest:
	@if [ ! -d "$(CURDIR)/tests/.venv" ]; then \
		python3 -m venv $(CURDIR)/tests/.venv; \
	fi
	@echo "Installing venv dependencies..."; \
	$(CURDIR)/tests/.venv/bin/pip install --progress-bar on --upgrade pip; \
	cd $(CURDIR)/tests && $(CURDIR)/tests/.venv/bin/pip install --progress-bar on -r requirements.txt; \
	cd $(CURDIR)/tests && $(CURDIR)/tests/.venv/bin/pip install --progress-bar on pycocotools tabulate; \
	cd $(CURDIR)/tests && ( $(CURDIR)/tests/.venv/bin/pip install --no-deps -r requirements-no-deps.txt 2>&1 \
		| sed '/trackeval 1.0.1 requires numpy>=2.3.2; python_version >= "3.11", but you have numpy 2.2.6 which is incompatible\./d' ); \
	test $${PIPESTATUS[0]} -eq 0;
	@if ! $(CURDIR)/tests/.venv/bin/python3 -c "from fast_geometry import Point" 2>/dev/null; then \
		echo "Building fast_geometry C++ extension..."; \
		PATH="$(CURDIR)/tests/.venv/bin:$$PATH" \
			$(MAKE) -C $(CURDIR)/scene_common/src/fast_geometry all install; \
	fi
	@if [ ! -f "$(RV_BUILD_STAMP)" ] \
		|| [ -n "$$(find $(RV_BUILD_INPUTS) -type d -name __pycache__ -prune -o -newer "$(RV_BUILD_STAMP)" -print -quit)" ] \
		|| ! $(CURDIR)/tests/.venv/bin/python3 -c "import robot_vision; assert hasattr(robot_vision, 'tracking')" 2>/dev/null; then \
		echo "Building robot_vision C++ extension..."; \
		for pkg in libopencv-dev libeigen3-dev; do \
			dpkg -s $$pkg > /dev/null 2>&1 || { echo "ERROR: $$pkg is required to build robot_vision. See tests/README.md for installation instructions."; exit 1; }; \
		done; \
		$(CURDIR)/tests/.venv/bin/pip install --no-cache-dir scikit-build-core cmake; \
		OpenCV_DIR="/usr/lib/x86_64-linux-gnu/cmake/opencv4" \
			$(CURDIR)/tests/.venv/bin/pip install --no-cache-dir --no-build-isolation $(RV_DIR) \
			&& touch $(RV_BUILD_STAMP); \
	fi
	@if [ ! -f "$(OC_BUILD_STAMP)" ] \
		|| [ -n "$$(find $(OC_BUILD_INPUTS) -newer "$(OC_BUILD_STAMP)" -print -quit)" ] \
		|| ! PYTHONPATH="$(OC_DIR)/python" $(CURDIR)/tests/.venv/bin/python3 -c "import observation_conditioning._native" 2>/dev/null; then \
		echo "Building observation_conditioning C++ extension (the first build includes Embree)..."; \
		dpkg -s libtbb-dev > /dev/null 2>&1 || { echo "ERROR: libtbb-dev is required to build observation_conditioning. See tests/README.md for installation instructions."; exit 1; }; \
		$(CURDIR)/tests/.venv/bin/pip install --no-cache-dir cmake \
			&& $(MAKE) -C $(OC_DIR) build-extension PYTHON=$(CURDIR)/tests/.venv/bin/python \
				CMAKE=$(CURDIR)/tests/.venv/bin/cmake \
			&& touch $(OC_BUILD_STAMP); \
	fi
	@FF_LOCATIONS="$$(which -a firefox 2>/dev/null || true)"; \
	if [ -z "$$FF_LOCATIONS" ]; then \
			echo "ERROR: Firefox is not installed. UI/Selenium tests will fail. See tests/README.md for installation instructions."; \
			exit 1; \
	fi; \
	FF_NON_SNAP="$$(echo "$$FF_LOCATIONS" | grep -v '/snap/' || true)"; \
	if [ -z "$$FF_NON_SNAP" ]; then \
			echo "ERROR: All firefox binaries are Snap-based:"; \
			echo "$$FF_LOCATIONS" | sed 's/^/  /'; \
			echo "Snap Firefox is incompatible with Selenium. See tests/README.md for installation instructions."; \
			exit 1; \
	fi
	@if [ ! -f "$(CURDIR)/tests/.venv/bin/geckodriver" ]; then \
		echo "geckodriver not found — downloading v0.36.0 into tests/.venv/bin/..."; \
		set -e; \
		BASE_URL=https://github.com/mozilla/geckodriver/releases; \
		GVERSION=v0.36.0; \
		curl -fSL "$${BASE_URL}/download/$${GVERSION}/geckodriver-$${GVERSION}-linux64.tar.gz" \
			| tar xz -C $(CURDIR)/tests/.venv/bin/ geckodriver; \
		echo "geckodriver installed to tests/.venv/bin/geckodriver"; \
	fi
	@if ! command -v Xvfb > /dev/null 2>&1; then \
		echo "WARNING: Xvfb is not installed. UI/Selenium tests will fail. See tests/README.md for installation instructions."; \
	fi

# ============================== Zephyr traceability ==============================

ZEPHYR_CHECK := $(CURDIR)/tests/.venv/bin/python $(CURDIR)/tests/scripts/check_zephyr_mapping.py

.PHONY: check-zephyr-ids
check-zephyr-ids:
	@$(ZEPHYR_CHECK) || (echo "Zephyr ID check failed" && exit 1)

# ============================== OpenAPI schema drift checks ==============================
# Contract checks fail on drift, the Manager PR review reminder is advisory.
# None of these targets rewrites a spec file.

.PHONY: check-manager-contract
check-manager-contract: setup-pytest
	$(PYTEST) $(TESTS_DIR)/sscape_tests/api/manager_api/ $(PYTEST_FLAGS) || \
		(echo "Manager OpenAPI contract check failed" && exit 1)
		
.PHONY: check-autocalibration-contract
check-autocalibration-contract: setup-pytest
	$(PYTEST) $(TESTS_DIR)/sscape_tests/api/autocalibration_api/ $(PYTEST_FLAGS) || \
		(echo "Autocalibration OpenAPI contract check failed" && exit 1)

.PHONY: check-mapping-contract
check-mapping-contract: setup-pytest
	$(PYTEST) $(TESTS_DIR)/sscape_tests/api/mapping_api/ $(PYTEST_FLAGS) || \
		(echo "Mapping OpenAPI contract check failed" && exit 1)

.PHONY: run_tests
run_tests: setup-tests
	$(MAKE) $(DLSTREAMER_SAMPLE_VIDEOS);
	@echo "Running tests..."
	SECRETSDIR=$(CURDIR)/manager/secrets SUPASS=$(SUPASS) \
		$(PYTEST) $(TESTS_DIR)/functional/ $(TESTS_DIR)/ui/ \
		$(TESTS_DIR)/security/system/ $(TESTS_DIR)/system/stability/ \
		$(TESTS_DIR)/sscape_tests/ $(PYTEST_FLAGS) || (echo "Tests failed" && exit 1)
	@echo "DONE ==> Running tests"

.PHONY: run_standard_tests
run_standard_tests: setup-tests
	$(MAKE) $(DLSTREAMER_SAMPLE_VIDEOS);
	@echo "Running standard tests..."
	SECRETSDIR=$(CURDIR)/manager/secrets SUPASS=$(SUPASS) \
		$(PYTEST) $(TESTS_DIR)/functional/ $(TESTS_DIR)/ui/ \
		$(TESTS_DIR)/security/system/ $(TESTS_DIR)/system/stability/ $(PYTEST_FLAGS) || (echo "Standard tests failed" && exit 1)
	@echo "DONE ==> Running standard tests"

.PHONY: run_functional_tests
run_functional_tests: setup-tests build-core-images
	$(MAKE) $(DLSTREAMER_SAMPLE_VIDEOS);
	@echo "Running functional tests..."
	SECRETSDIR=$(CURDIR)/manager/secrets SUPASS=$(SUPASS) \
		$(PYTEST) $(TESTS_DIR)/functional/ $(PYTEST_FLAGS) || (echo "Functional tests failed" && exit 1)
	@echo "DONE ==> Running functional tests"

.PHONY: run_non_functional_tests
run_non_functional_tests: init-secrets .env
	@echo "Running non-functional tests..."
	cd docs/user-guide/api-docs && npm install --save-dev swagger-cli@2.0.0 && npx swagger-cli validate api.yaml
	@echo "DONE ==> Running non-functional tests"

.PHONY: run_ui_tests
run_ui_tests: setup-tests
	$(MAKE) $(DLSTREAMER_SAMPLE_VIDEOS);
	@echo "Running UI tests..."
	SECRETSDIR=$(CURDIR)/manager/secrets SUPASS=$(SUPASS) \
		$(PYTEST) $(TESTS_DIR)/ui/ $(PYTEST_FLAGS) || (echo "UI tests failed" && exit 1)
	@echo "DONE ==> Running UI tests"

.PHONY: run_unit_tests
run_unit_tests: init-secrets setup-pytest
	$(MAKE) $(DLSTREAMER_SAMPLE_VIDEOS);
	@echo "Running unit tests..."
	$(MAKE) run_sscape_unit_suite
	@echo "DONE ==> Running unit tests"

.PHONY: run_unit_tests_coverage
run_unit_tests_coverage: init-secrets setup-pytest
	$(MAKE) $(DLSTREAMER_SAMPLE_VIDEOS);
	@echo "Running unit tests with coverage..."
	$(MAKE) run_sscape_unit_suite UNIT_TEST_EXTRA_ARGS="--cov --cov-config=$(UNIT_COV_CONFIG) --cov-report="
	$(MAKE) check-unit-coverage
	@echo "DONE ==> Running unit tests with coverage"

.PHONY: run_sscape_unit_suite
run_sscape_unit_suite:
	PYTHONDONTWRITEBYTECODE=1 \
	PYTHONPATH="$(SPATIAL_PERFORMANCE_PYTHONPATH)$${PYTHONPATH:+:$${PYTHONPATH}}" \
	$(PYTEST) $(TESTS_DIR)/sscape_tests/ $(SPATIAL_PERFORMANCE_UNIT_TESTS) \
	$(PYTEST_FLAGS) $(UNIT_TEST_EXTRA_ARGS) \
		|| { echo "Unit tests failed"; exit 1; }
	OBSERVATION_CONDITIONING_BACKEND=python PYTHONDONTWRITEBYTECODE=1 \
	PYTHONPATH="$(SPATIAL_PERFORMANCE_PYTHONPATH)$${PYTHONPATH:+:$${PYTHONPATH}}" \
	$(PYTEST) $(OC_REFERENCE_UNIT_TESTS) $(PYTEST_FLAGS) -p no:cacheprovider \
		|| { echo "Unit tests with the Python conditioning backend failed"; exit 1; }

.PHONY: check-unit-coverage
check-unit-coverage:
	@services=$$($(UNIT_COV_SOURCES_CMD)) || exit 1; \
	[ -n "$$services" ] || { echo "No [run] source in $(UNIT_COV_CONFIG)"; exit 1; }; \
	rc=0; for svc in $$services; do \
		echo "==> $$svc"; \
		$(CURDIR)/tests/.venv/bin/coverage report --rcfile=$(UNIT_COV_CONFIG) \
			--include="$(CURDIR)/$$svc/*" --fail-under=$(UNIT_COV_FAIL_UNDER) || rc=1; \
	done; exit $$rc

.PHONY: run_upgrade_tests
run_upgrade_tests: init-secrets setup-pytest
	@echo "Running upgrade tooling tests..."
	$(PYTEST) $(CURDIR)/tools/upgrade/tests/ $(PYTEST_FLAGS) || (echo "Upgrade tooling tests failed" && exit 1)
	@echo "DONE ==> Running upgrade tooling tests"

.PHONY: run_basic_acceptance_tests
run_basic_acceptance_tests: setup-tests
	$(MAKE) $(DLSTREAMER_SAMPLE_VIDEOS);
	@echo "Running basic acceptance tests..."
	SECRETSDIR=$(CURDIR)/manager/secrets SUPASS=$(SUPASS) \
		$(PYTEST) $(TESTS_DIR) -m basic_acceptance $(PYTEST_FLAGS) || (echo "Basic acceptance tests failed" && exit 1)
	@echo "DONE ==> Running basic acceptance tests"

.PHONY: run_stability_tests
run_stability_tests: setup-tests
	$(MAKE) $(DLSTREAMER_SAMPLE_VIDEOS);
	$(eval HOURS ?= 24)
	@echo "Running stability tests..."
	SECRETSDIR=$(CURDIR)/manager/secrets SUPASS=$(SUPASS) \
		STABILITY_HOURS=$(HOURS) \
		$(PYTEST) $(TESTS_DIR)/system/stability/ $(PYTEST_FLAGS) || (echo "Stability tests failed" && exit 1)
	@echo "DONE ==> Running stability tests"

.PHONY: run_performance_degradation_test
run_performance_degradation_test: setup-tests
	$(MAKE) $(DLSTREAMER_SAMPLE_VIDEOS);
	$(eval HOURS ?= 2)
	@echo "Running performance degradation test..."
	SECRETSDIR=$(CURDIR)/manager/secrets SUPASS=$(SUPASS) \
		PERFORMANCE_HOURS=$(HOURS) \
		$(PYTEST) $(TESTS_DIR)/system/performance/ $(PYTEST_FLAGS) || (echo "Performance degradation test failed" && exit 1)
	@echo "DONE ==> Running performance degradation test"

# --- Performance and metric tests ---

TEST_DATA ?= test_data
.PHONY: run_performance_tests
run_performance_tests: setup-tests
	$(MAKE) $(DLSTREAMER_SAMPLE_VIDEOS);
	@echo "Running performance tests..."
	$(MAKE) _run_performance_tests SUPASS=$(SUPASS) || (echo "Performance tests failed" && exit 1)
	@echo "DONE ==> Running performance tests"

.PHONY: _run_performance_tests
_run_performance_tests: inference-performance geometry-conformance

.PHONY: inference-performance
inference-performance: # NEX-T10412
	@echo "Running inference performance test..."
	SECRETSDIR=$(CURDIR)/manager/secrets SUPASS=$(SUPASS) \
		$(PYTEST) $(TESTS_DIR)/perf_tests/test_inference_performance.py $(PYTEST_FLAGS) \
		|| (echo "Inference performance test failed" && exit 1)

.PHONY: geometry-conformance
geometry-conformance:
	@echo "Running geometry conformance tests..."
	$(PYTEST) $(TESTS_DIR)/perf_tests/test_geometry_point.py \
		$(TESTS_DIR)/perf_tests/test_geometry_line.py $(PYTEST_FLAGS) \
		|| (echo "Geometry conformance tests failed" && exit 1)

GENERATE_JUNITXML = -o junit_logging=all --junitxml tests/reports/test_reports/$@.xml

.PHONY: run_metric_tests
run_metric_tests: setup-tests
	@echo "Running metric tests (black-box evaluation suite)..."
	@mkdir -p $(TEST_DATA)/smoke tests/reports/test_reports
	@LOGFILE=$(TEST_DATA)/smoke/black-box-metric-$(shell date -u +"%F-%T").log ; \
	SECRETSDIR=$(CURDIR)/manager/secrets SUPASS=$(SUPASS) \
		$(PYTEST) -s $(GENERATE_JUNITXML) \
		tests/system/metric/test_black_box_evaluation.py \
		-o junit_suite_name=black-box-metric | tee -i $$LOGFILE \
	|| (echo "Metric tests failed" && exit 1)
	@echo "DONE ==> Running metric tests"

# ============================= Lint ==================================

.PHONY: complexity-check
complexity-check:
	@case "$(SERVICE)" in \
		"") services="$(COMPLEXITY_SERVICES)" ;; \
		*) services="$(filter $(SERVICE),$(COMPLEXITY_SERVICES))"; \
			[ "$$services" = "$(SERVICE)" ] || { echo "Unknown complexity SERVICE: $(SERVICE)"; exit 1; } ;; \
	esac; \
	rc=0; for svc in $$services; do \
		echo "==> Cognitive complexity: $$svc"; \
		python3 .github/scripts/check_cognitive_complexity.py \
			--service "$$svc" --trees $(COMPLEXITY_SOURCES) || rc=1; \
	done; exit $$rc

.PHONY: complexity-check-report
complexity-check-report:
	@python3 .github/scripts/check_cognitive_complexity.py \
		--report "$(COMPLEXITY_REPORT_DIR)" --top $(COMPLEXITY_TOP) \
		$(if $(SERVICE),--service "$(SERVICE)") --trees $(COMPLEXITY_SOURCES)

.PHONY: dependabot-coverage-check
dependabot-coverage-check:
	@python3 .github/scripts/check_dependabot_coverage.py

.PHONY: lint-all
lint-all: lint-python lint-javascript lint-cpp lint-shell lint-dockerfiles prettier-check
	@echo "==> Linting entire code base..."
	$(MAKE) lint-python
	@echo "DONE ==> Linting entire code base":

.PHONY: lint-python
lint-python: lint-python-pylint lint-python-flake8

.PHONY: lint-python-pylint
lint-python-pylint:
	@echo "==> Linting Python files - pylint..."
	@pylint ./*/src tests/* tools/* || (echo "Python linting failed" && exit 1)
	@echo "DONE ==> Linting Python files - pylint"

.PHONY: lint-python-flake8
lint-python-flake8:
	@echo "==> Linting Python files - flake8..."
	@flake8 || (echo "Python linting failed" && exit 1)
	@echo "DONE ==> Linting Python files - flake8"

.PHONY: lint-javascript
lint-javascript:
	@echo "==> Linting JavaScript files..."
	@find . -name '*.js'  | xargs npx eslint -c .github/resources/eslint.config.js --no-warn-ignored || (echo "Javascript linting failed" && exit 1)
	@echo "DONE ==> Linting JavaScript files"

.PHONY: lint-cpp
lint-cpp:
	@echo "==> Linting C++ files..."
	@find . -name '*.c' -o -name '*.cpp' -o -name '*.h'  | xargs cpplint || (echo "C++ linting failed" && exit 1)
	@echo "DONE ==> Linting C++ files"

.PHONY: lint-shell
SH_FILES := $(shell find . -type f \( -name '*.sh' \) -print )
lint-shell:
	@echo "==> Linting Shell files..."
	@shellcheck -x -S style $(SH_FILES) || (echo "Shell linting failed" && exit 1)
	@echo "DONE ==> Linting Shell files"

.PHONY: lint-dockerfiles
lint-dockerfiles:
	@echo "==> Linting Dockerfiles..."
	@find . -name '*Dockerfile*' | xargs hadolint || (echo "Dockerfile linting failed" && exit 1)
	@echo "DONE ==> Linting Dockerfiles"

.PHONY: prettier-dependency
prettier-dependency:
	@if npx --no-install prettier --version >/dev/null 2>&1 && node -e "require.resolve('prettier-plugin-jinja-template')" >/dev/null 2>&1; then \
		echo "==> prettier dependencies already available, skipping install"; \
	else \
		echo "==> Installing prettier dependencies from .github/resources/package.json..."; \
		DEPS=$$(node -p "Object.entries(require('./.github/resources/package.json').devDependencies).map(([k,v]) => k+'@'+v).join(' ')"); \
		npm install --no-save $$DEPS || (echo "Installing prettier dependencies failed" && exit 1); \
		echo "DONE ==> Installing prettier dependencies"; \
	fi


.PHONY: prettier-check
prettier-check: prettier-dependency
	@echo "==> Checking style with prettier..."
	@npx prettier --check . --ignore-path .gitignore --ignore-path .github/resources/.prettierignore --config .github/resources/.prettierrc.json  || (echo "Prettier check failed - run 'make prettier-write' to fix" && exit 1)
	@echo "DONE ==> Checking style with prettier"

.PHONY: indent-check
indent-check:
	@echo "==> Checking Python indentation..."
	@python3 -m pytest tests/non_functional/test_check_indent.py --confcutdir=tests/non_functional -p no:cacheprovider -q -o addopts= -o log_cli=false || (echo "Python indentation check failed" && exit 1)
	@echo "DONE ==> Checking Python indentation"

# ===================== Format Code ================================

.PHONY: format-python
format-python:
	@echo "==> Formatting Python files..."
	@find . -name "*.py" -not -path "./venv/*" | xargs autopep8 --in-place --aggressive --aggressive || (echo "Python formatting failed" && exit 1)
	@echo "DONE ==> Formatting Python files"

.PHONY: prettier-write
prettier-write: prettier-dependency
	@echo "==> Formatting code with prettier..."
	@npx prettier --write . --ignore-path .gitignore --ignore-path .github/resources/.prettierignore --config .github/resources/.prettierrc.json || (echo "Prettier formatting failed" && exit 1)
	@echo "DONE ==> Formatting code with prettier"

# ===================== Licensing Management ========================

.PHONY: add-licensing
add-licensing:
	@reuse annotate --template template $(ADDITIONAL_LICENSING_ARGS) --merge-copyrights --copyright-prefix="spdx-c" --copyright="Intel Corporation" --license="Apache-2.0" $(FILE) || (echo "Adding license failed" && exit 1)

# ===================== Code Generation =============================

.PHONY: generate-positioning-proto
generate-positioning-proto:
	@echo "==> Generating Positioning protobuf stubs..."
	@docs/user-guide/api-docs/positioning/v1/generate.sh || (echo "Positioning protobuf generation failed" && exit 1)
	@echo "DONE ==> Generating Positioning protobuf stubs"

# ===================== Docker Compose Demo ==========================

.PHONY: convert-dls-videos
convert-dls-videos:
	$(MAKE) $(DLSTREAMER_SAMPLE_VIDEOS);

# tools/pipeline_runner mounts a "vol-videos" named volume (unlike the
# standalone video-source compose stack, which bind-mounts the files
# directly); populate it from the source directories required by the demos.
.PHONY: init-pipeline-runner-videos
init-pipeline-runner-videos: convert-dls-videos
	@docker volume create $(COMPOSE_PROJECT_NAME)_vol-videos 2>/dev/null || true
	@docker run --rm -v $(CURDIR)/$(VIDEO_SOURCE_DIR)/Queuing/video:/source:ro -v $(COMPOSE_PROJECT_NAME)_vol-videos:/dest alpine:3.23@sha256:469c9ea410b9215eaee7976ba6c0639039b444be8e5d638f7abbada189971eb2 sh -c "cp -n /source/*.ts /dest/ 2>/dev/null || true"
	@docker run --rm -v $(CURDIR)/$(VIDEO_SOURCE_DIR)/Retail/video:/source:ro -v $(COMPOSE_PROJECT_NAME)_vol-videos:/dest alpine:3.23@sha256:469c9ea410b9215eaee7976ba6c0639039b444be8e5d638f7abbada189971eb2 sh -c "cp -n /source/*.ts /dest/ 2>/dev/null || true"
	@docker run --rm -v $(CURDIR)/tools/pipeline_runner/video:/source:ro -v $(COMPOSE_PROJECT_NAME)_vol-videos:/dest alpine:3.23@sha256:469c9ea410b9215eaee7976ba6c0639039b444be8e5d638f7abbada189971eb2 sh -c "cp -n /source/*.ts /dest/ 2>/dev/null || true"

# Helper to start demo with compose
# $(1): Compose profiles to enable
# $(2): extra `docker compose` args for the main stack (e.g. ReID backend override)
# $(3): extra `docker compose` args for the video-source stack (e.g. ReID pipeline override)
define start_demo
	@$(MAKE) deploy DEPLOY_PROFILES="$(1)" DEPLOY_COMPOSE_ARGS="$(2)" DEPLOY_FROM_DEMO=true
	@echo "$(VIDEO_SOURCE_COMPOSE_FILES)" > .scenescape-demo
	@$(MAKE) video-source-up VIDEO_SOURCE_ARGS="$(3)" VIDEO_SOURCE_COMPOSE_FILES="$(VIDEO_SOURCE_COMPOSE_FILES)" \
		VIDEO_SOURCE_VIDEOS="$(VIDEO_SOURCE_VIDEOS)"
	@$(MAKE) demo-scenes DEMO_SCENES_DIR="$(DEMO_SCENES_DIR)"
	@echo ""
	@echo "To stop the demo, run: make demo-close"
endef

.PHONY: check-reid-backend
check-reid-backend:
	@case "$(strip $(REID_BACKEND))" in \
		vdms|qdrant) ;; \
		*) echo "REID_BACKEND must be 'vdms' (default) or 'qdrant'"; exit 1 ;; \
	esac

.PHONY: demo-scenes
demo-scenes:
	@VENV="tools/upload_scenes/.venv"; \
	if [ ! -x "$$VENV/bin/pip" ]; then \
		rm -rf "$$VENV"; \
		python3 -m venv "$$VENV"; \
		"$$VENV/bin/pip" install -q -r tools/upload_scenes/requirements.txt; \
	fi
	@echo "Uploading demo scenes from $(DEMO_SCENES_DIR) to $(DEMO_SCENES_URL)..."
	@VENV="tools/upload_scenes/.venv"; \
	"$$VENV/bin/python3" $(UPLOAD_SCENES) --restauth $(SECRETSDIR)/controller.auth \
		$(DEMO_SCENES_TLS) --wait $(DEMO_SCENES_WAIT) \
		$(DEMO_SCENES_URL) $(DEMO_SCENES_DIR)

.PHONY: deploy
deploy: docker-compose.yml .env
	@if [ -z "$$SUPASS" ]; then \
		echo "Please set the SUPASS environment variable before deployment."; \
		echo "The SUPASS environment variable is the super user password for logging into Scenescape."; \
		exit 1; \
	fi
	@if [ "$$BROKER_PORT" != "" ] && [ "$$BROKER_PORT" != "1883" ]; then \
		echo "Updating docker-compose.yml with custom MQTT broker port: $$BROKER_PORT"; \
		sed -i -E "s/[0-9]+:1883/$$BROKER_PORT:1883/g" docker-compose.yml; \
	fi
	@if [ "$$HTTPS_PORT" != "" ] && [ "$$HTTPS_PORT" != "443" ]; then \
		echo "Updating docker-compose.yml with custom HTTPS port: $$HTTPS_PORT"; \
		sed -i -E "s/[0-9]+:443/$$HTTPS_PORT:443/g" docker-compose.yml; \
	fi
	@echo "$(DEPLOY_PROFILE_ARGS) $(DEPLOY_COMPOSE_ARGS)" > .scenescape-profile
	@if [ "$(DEPLOY_WAIT_SECONDS)" != "0" ]; then \
		echo "Waiting for Scenescape services to be ready..."; \
		docker compose $(DEPLOY_PROFILE_ARGS) $(DEPLOY_COMPOSE_ARGS) up -d --wait --wait-timeout $(DEPLOY_WAIT_SECONDS); \
	else \
		echo "Starting Scenescape services in detached mode..."; \
		docker compose $(DEPLOY_PROFILE_ARGS) $(DEPLOY_COMPOSE_ARGS) up -d; \
	fi
	@if [ "$(DEPLOY_FROM_DEMO)" != "true" ]; then \
		echo ""; \
		echo "To stop Scenescape:"; \
		echo "  make deploy-close"; \
		echo "  or stop Compose directly:"; \
		echo "    docker compose $(DEPLOY_PROFILE_ARGS) $(DEPLOY_COMPOSE_ARGS) down"; \
	fi

.PHONY: deploy-close
deploy-close:
	@if [ -f .scenescape-demo ]; then \
		echo "Error: this deployment is a demo; use 'make demo-close' to stop both Compose stacks."; \
		exit 1; \
	fi
	@if [ ! -f .scenescape-profile ]; then \
		echo "Error: .scenescape-profile not found. Was the deployment started with 'make deploy'?"; \
		exit 1; \
	fi
	docker compose $(shell cat .scenescape-profile 2>/dev/null) down
	@rm -f .scenescape-profile

.PHONY: demo
demo: $(DEMO_BUILD:build=build-core)
	$(call start_demo,controller)

.PHONY: demo-reid
demo-reid: check-reid-backend $(DEMO_BUILD:build=build-core)
	$(call start_demo,controller,$(REID_COMPOSE_ARGS),-f $(REID_PIPELINE_OVERRIDE_FILE))

.PHONY: demo-all
demo-all: check-reid-backend $(DEMO_BUILD:build=build-all)
	$(call start_demo,controller cluster-analytics mapping,$(REID_COMPOSE_ARGS),-f $(REID_PIPELINE_OVERRIDE_FILE))

.PHONY: demo-cluster-analytics
demo-cluster-analytics: $(DEMO_BUILD:build=build-all)
	$(call start_demo,controller cluster-analytics)

.PHONY: demo-tracker
demo-tracker: $(DEMO_BUILD:build=build-all)
	$(call start_demo,tracker)

# Basic LiDAR-intersection (LIDAR/Camera) fusion demo only
.PHONY: demo-lidar
demo-lidar: $(DEMO_BUILD:build=build-core-lidar)
	$(call start_demo,controller,$(LIDAR_COMPOSE_ARGS))

.PHONY: demo-spp
demo-spp: VIDEO_SOURCE_COMPOSE_FILES := $(SPP_DEMO_VIDEO_COMPOSE_FILES)
demo-spp: VIDEO_SOURCE_VIDEOS :=
demo-spp: DEMO_SCENES_DIR := $(SPP_DEMO_DIR)
demo-spp: $(DEMO_BUILD:build=build-core tracker reid observation_processor)
	$(call start_demo,tracker observation-processor,$(SPP_DEMO_COMPOSE_ARGS))

# ViPPET + DL Streamer Pipeline Server 2.0 demo (see sample_data/mlops_flow/README.md)
.PHONY: check-mlops-flow
check-mlops-flow:
	@CONTAINERS=$$(docker network inspect -f '{{range .Containers}}{{.Name}} {{end}}' $(VIPPET_NETWORK) 2>/dev/null) || { \
		echo "Error: Docker network '$(VIPPET_NETWORK)' not found."; \
		echo "Start ViPPET first (in the ViPPET directory: make build run),"; \
		echo "or set VIPPET_NETWORK to the network ViPPET runs on."; \
		exit 1; \
	}; \
	case " $$CONTAINERS " in *" vippet "*) ;; *) \
		echo "Warning: container 'vippet' is not running on network '$(VIPPET_NETWORK)';"; \
		echo "         Sync with ViPPET works once it runs." ;; \
	esac; \
	if [ -n "$(VIPPET_MODELS_DIR)" ]; then \
		case "$(VIPPET_MODELS_DIR)" in /*) ;; *) \
			echo "Error: VIPPET_MODELS_DIR must be an absolute host directory."; exit 1 ;; \
		esac; \
		if [ ! -d "$(VIPPET_MODELS_DIR)" ]; then \
			echo "Error: ViPPET models directory '$(VIPPET_MODELS_DIR)' does not exist."; \
			exit 1; \
		fi; \
	elif [ -n "$(VIPPET_MODELS_VOLUME)" ]; then \
		if ! docker volume inspect "$(VIPPET_MODELS_VOLUME)" >/dev/null 2>&1; then \
			echo "Error: ViPPET models volume '$(VIPPET_MODELS_VOLUME)' does not exist."; \
			exit 1; \
		fi; \
	else \
		echo "Error: could not detect ViPPET's /models bind directory or named volume."; \
		echo "Start ViPPET or set VIPPET_MODELS_DIR or VIPPET_MODELS_VOLUME."; \
		exit 1; \
	fi

.PHONY: configure-mlops-vippet
configure-mlops-vippet: check-mlops-flow
	@set -e -o pipefail; \
	for SERVICE in vippet dlstreamer-pipeline-server; do \
		if ! RUNNING=$$(docker inspect -f '{{.State.Running}}' "$$SERVICE"); then \
			echo "Error: ViPPET container '$$SERVICE' not found; start the ViPPET stack first."; \
			exit 1; \
		fi; \
		if [ "$$RUNNING" != true ]; then \
			echo "Error: ViPPET container '$$SERVICE' is not running; start it with 'docker start $$SERVICE'."; \
			exit 1; \
		fi; \
	done; \
	DIR=$$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' vippet); \
	PROJECT=$$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' vippet); \
	FILES=$$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.config_files"}}' vippet); \
	if [ ! -d "$$DIR" ] || [ -z "$$PROJECT" ] || [ -z "$$FILES" ]; then \
		echo "Error: cannot locate ViPPET's existing Docker Compose project."; \
		exit 1; \
	fi; \
	VIPPET_NO_PROXY=$$(docker exec vippet sh -c 'printf "%s,%s" "$${no_proxy:-}" "$${NO_PROXY:-}"' \
		| tr ',' '\n' | sed '/^mediaserver$$/d; /^$$/d' | sort -u | paste -sd,); \
	VIPPET_DLSPS_NO_PROXY=$$(docker exec dlstreamer-pipeline-server sh -c 'printf "%s,%s" "$${no_proxy:-}" "$${NO_PROXY:-}"' \
		| tr ',' '\n' | sed '/^mediaserver$$/d; /^$$/d' | sort -u | paste -sd,); \
	VIPPET_IMAGE=$$(docker inspect -f '{{.Config.Image}}' vippet); \
	DLSPS_IMAGE=$$(docker inspect -f '{{.Config.Image}}' dlstreamer-pipeline-server); \
	VIPPET_HTTP_PROXY=$$(docker exec vippet printenv http_proxy || true); \
	VIPPET_HTTPS_PROXY=$$(docker exec vippet printenv https_proxy || true); \
	OVERRIDE="$(CURDIR)/$(MLOPS_FLOW_DIR)/compose.vippet-proxy-override.yml"; \
	IFS=, read -ra COMPOSE_FILES <<< "$$FILES"; \
	ARGS=(); \
	for FILE in "$${COMPOSE_FILES[@]}"; do \
		if [ "$$FILE" != "$$OVERRIDE" ]; then ARGS+=(-f "$$FILE"); fi; \
	done; \
	echo "Configuring ViPPET and its DLSPS to bypass the proxy for the demo RTSP server..."; \
	cd "$$DIR"; \
	set -a; \
	if [ -f .env ]; then . ./.env; fi; \
	set +a; \
	export http_proxy="$$VIPPET_HTTP_PROXY" https_proxy="$$VIPPET_HTTPS_PROXY"; \
	export DLSPS2_IMAGE="$$DLSPS_IMAGE"; \
	case "$${VIPPET_IMAGE##*/}" in *:*) export DOCKER_TAG="$${VIPPET_IMAGE##*:}" ;; esac; \
	export VIPPET_NO_PROXY VIPPET_DLSPS_NO_PROXY; \
	docker compose -p "$$PROJECT" "$${ARGS[@]}" -f "$$OVERRIDE" \
		up -d --no-deps --no-build --pull never --wait --wait-timeout 120 vippet dlstreamer-pipeline-server; \
	UI=$$(docker ps --filter "label=com.docker.compose.project=$$PROJECT" \
		--filter "label=com.docker.compose.service=vippet-ui" --format '{{.ID}}'); \
	if [ -n "$$UI" ]; then \
		echo "Reloading ViPPET's UI proxy to resolve the current backend address..."; \
		docker exec "$$UI" nginx -s reload; \
	else \
		echo "Warning: ViPPET's UI container is not running; start it to use the UI."; \
	fi

.PHONY: demo-mlops-flow
demo-mlops-flow: configure-mlops-vippet $(DEMO_BUILD:build=build-core)
	@$(MAKE) deploy DEPLOY_PROFILES=controller DEPLOY_COMPOSE_ARGS="$(MLOPS_FLOW_COMPOSE_ARGS)" DEPLOY_FROM_DEMO=true \
		VIPPET_NETWORK=$(VIPPET_NETWORK)
	@echo $(MLOPS_FLOW_DEMO_MARKER) > .scenescape-demo
	@$(MAKE) convert-dls-videos
	$(MLOPS_FLOW_SERVICES_COMPOSE) up -d
	@rm -rf $(MLOPS_FLOW_SCENES_DIR) && mkdir -p $(MLOPS_FLOW_SCENES_DIR)/Queuing
	@cp $(VIDEO_SOURCE_DIR)/Queuing/Queuing.zip $(MLOPS_FLOW_SCENES_DIR)/Queuing/
	@$(MAKE) demo-scenes DEMO_SCENES_DIR=$(MLOPS_FLOW_SCENES_DIR)
	@echo ""
	@echo "Scenescape is connected to ViPPET (http://vippet:7860) and runs camera pipelines on DLSPS 2.0"
	@echo "  (container dlsps2-pipeline-server, http://dlsps.scenescape.intel.com:8080; models from $(if $(VIPPET_MODELS_DIR),directory $(VIPPET_MODELS_DIR),Docker volume $(VIPPET_MODELS_VOLUME)))."
	@echo "Queuing camera streams: rtsp://mediaserver:8554/queuing-cam1 and rtsp://mediaserver:8554/queuing-cam2"
	@echo "  (from the host: rtsp://localhost:$(MLOPS_FLOW_RTSP_PORT)/queuing-cam1)"
	@echo "Next steps: sample_data/mlops_flow/README.md"
	@echo "To stop the demo, run: make demo-mlops-flow-close"

.PHONY: demo-mlops-flow-close
demo-mlops-flow-close:
	-@if [ -f .scenescape-profile ]; then \
		echo "Stopping camera pipelines started on DLSPS 2.0..."; \
		VIPPET_NETWORK=$(VIPPET_NETWORK) docker compose $$(cat .scenescape-profile) exec -T -w /home/scenescape/Scenescape web \
			./manage.py shell -c "$(MLOPS_FLOW_STOP_INSTANCES)" >/dev/null; \
	fi
	-$(MLOPS_FLOW_SERVICES_COMPOSE) down
	@if [ -f .scenescape-profile ]; then \
		VIPPET_NETWORK=$(VIPPET_NETWORK) docker compose $$(cat .scenescape-profile) down -v; \
	fi
	@rm -f .scenescape-profile .scenescape-demo
	@rm -rf $(MLOPS_FLOW_SCENES_DIR)

.PHONY: demo-close
demo-close:
	@if [ ! -f .scenescape-demo ]; then \
		echo "Error: .scenescape-demo not found. Was the demo started with 'make demo'?"; \
		echo "If you deployed without demo media via 'make deploy', stop it instead with:"; \
		echo "    docker compose \$$(cat .scenescape-profile 2>/dev/null) down"; \
		exit 1; \
	fi
	@if [ "$$(cat .scenescape-demo)" = "$(MLOPS_FLOW_DEMO_MARKER)" ]; then \
		$(MAKE) demo-mlops-flow-close; \
	else \
		files="$$(cat .scenescape-demo)" && \
		$(MAKE) video-source-down $${files:+VIDEO_SOURCE_COMPOSE_FILES="$$files"} && \
		docker compose $(shell cat .scenescape-profile 2>/dev/null) down -v && \
		rm -f .scenescape-profile .scenescape-demo; \
	fi

.PHONY: demo-k8s
demo-k8s: check-reid-backend
	$(MAKE) -C kubernetes DEPLOYMENT_TEST=$(DEPLOYMENT_TEST) DEPLOY_PROFILES="$(DEPLOY_PROFILES)" REID_BACKEND=$(strip $(REID_BACKEND))

.PHONY: docker-compose.yml
docker-compose.yml:
	cp $(DLSTREAMER_DOCKER_COMPOSE_FILE) $@;

$(DLSTREAMER_SAMPLE_VIDEOS): $(VIDEO_SOURCE_DIR)/convert_videos.sh
	@echo "==> Converting sample videos for DLStreamer..."
	@$(VIDEO_SOURCE_DIR)/convert_videos.sh
	@echo "DONE ==> Converting sample videos for DLStreamer..."

# Demo video sources are not a part of the core Scenescape stack; it joins the same "scenescape" Docker network so it
# can reach the broker/ntpserv aliases and dlsps pipelines can be reached at
# rtsp://mediaserver:8554/<camera-id>.
.PHONY: video-source-up
video-source-up: $(VIDEO_SOURCE_VIDEOS)
	SCENESCAPE_NETWORK=$(COMPOSE_PROJECT_NAME)_scenescape docker compose --project-directory . $(VIDEO_SOURCE_COMPOSE_FILES) $(VIDEO_SOURCE_ARGS) up -d

.PHONY: video-source-down
video-source-down:
	-SCENESCAPE_NETWORK=$(COMPOSE_PROJECT_NAME)_scenescape docker compose --project-directory . $(VIDEO_SOURCE_COMPOSE_FILES) down

.PHONY: .env
.env:
	@echo "SECRETSDIR=$(SECRETSDIR)" > $@
	@echo "VERSION=$(VERSION)" >> $@
	@echo "GID=$$(id -g)" >> $@
	@echo "UID=$$(id -u)" >> $@
	@echo "DOCKER_CONTENT_TRUST=1" >> $@
	@echo "CONTROLLER_AUTH=$$(cat $(SECRETSDIR)/controller.auth)" >> $@
	@echo DATABASE_PASSWORD=$$(sed -nr "/DATABASE_PASSWORD=/s/.*'([^']+)'/\\1/p" ${SECRETSDIR}/django/secrets.py) >> $@
	@echo "CONTROLLER_ENABLE_METRICS=$(CONTROLLER_ENABLE_METRICS)" >> $@
	@echo "CONTROLLER_METRICS_ENDPOINT=$(CONTROLLER_METRICS_ENDPOINT)" >> $@
	@echo "CONTROLLER_METRICS_EXPORT_INTERVAL_S=$(CONTROLLER_METRICS_EXPORT_INTERVAL_S)" >> $@
	@echo "CONTROLLER_ENABLE_TRACING=$(CONTROLLER_ENABLE_TRACING)" >> $@
	@echo "CONTROLLER_TRACING_ENDPOINT=$(CONTROLLER_TRACING_ENDPOINT)" >> $@
	@echo "CONTROLLER_TRACING_SAMPLE_RATIO=$(CONTROLLER_TRACING_SAMPLE_RATIO)" >> $@
	@echo "SCENESCAPE_ALLOWED_HOSTS=*" >> $@

# =========================== Sample App =============================

.PHONY: sample-app-up sample-app-down

sample-app-up:
	$(MAKE) -C sample_data/sample_app up

sample-app-down:
	$(MAKE) -C sample_data/sample_app down

# ======================= Secrets Management =========================

.PHONY: init-secrets
init-secrets: $(SECRETSDIR) certificates auth-secrets

$(SECRETSDIR):
	mkdir -p $@
	@if ! chmod go-rwx $(SECRETSDIR); then \
		if [ "$${CI}" = "true" ] || [ "$${CI}" = "1" ]; then \
			echo "Warning: could not set restrictive permissions on $(SECRETSDIR) in CI; secrets may be more exposed on this filesystem. Ensure runner isolation controls are in place."; \
		else \
			exit 1; \
		fi; \
	fi

.PHONY: $(SECRETSDIR) certificates
# Hierarchy functional tests need SANs for parent-/child*-web/broker and reid-*.
# Override with empty values for minimal production-like certs, e.g.
#   make certificates BROKER_EXTRA_HOSTS= WEB_EXTRA_HOSTS= REID_S_EXTRA_HOSTS=
BROKER_EXTRA_HOSTS ?= parent-broker child1-broker child2-broker
WEB_EXTRA_HOSTS ?= parent-web child1-web child2-web
REID_S_EXTRA_HOSTS ?= reid-shared reid-a reid-b
certificates:
	@make -C ./tools/certificates CERTPASS=$$(openssl rand -base64 12) \
		SECRETSDIR=$(SECRETSDIR) CERTDOMAIN=$(CERTDOMAIN) \
		BROKER_EXTRA_HOSTS="$(BROKER_EXTRA_HOSTS)" \
		WEB_EXTRA_HOSTS="$(WEB_EXTRA_HOSTS)" \
		REID_S_EXTRA_HOSTS="$(REID_S_EXTRA_HOSTS)"

.PHONY: auth-secrets
auth-secrets:
	$(MAKE) -C ./tools/authsecrets SECRETSDIR=$(SECRETSDIR)

# Database upgrade target
.PHONY: check-db-upgrade upgrade-database

check-db-upgrade:
	@if manager/tools/upgrade-database --check >/dev/null 2>&1; then \
		echo "Database upgrade is required."; \
		exit 0; \
	else \
		echo "No database upgrade needed."; \
		exit 1; \
	fi

upgrade-database:
	@echo "Starting database upgrade process..."
	@if ! manager/tools/upgrade-database --check >/dev/null 2>&1; then \
		echo "No database upgrade needed."; \
		exit 0; \
	fi
	@UPGRADE_LOG=/tmp/upgrade.$(shell date +%s).log; \
	echo "Upgrading database (log at $$UPGRADE_LOG)..."; \
	manager/tools/upgrade-database 2>&1 | tee $$UPGRADE_LOG; \
	NEW_DB=$$(grep -E 'Upgraded database .* has been created in Docker volumes' $$UPGRADE_LOG | sed -e 's/.*created in Docker volumes.*//'); \
	if [ $$? -ne 0 ]; then \
		echo ""; \
		echo "ABORTING"; \
		echo "Automatic upgrade of database failed"; \
		exit 1; \
	fi; \
	echo ""; \
	echo "Database upgrade completed successfully."; \
	echo "Database is now stored in Docker volumes:"; \
	echo "  - Database: scenescape_vol-db"; \
	echo "  - Migrations: scenescape_vol-migrations"

# Translate `.scenescape-profile` (written by `make deploy`) and `.scenescape-demo`
# (written by `make demo` / video-source-up) into CLI flags so backup/upgrade Make
# targets recreate the same Compose files and profiles, including demo cameras.
UPGRADE_STACK_ARGS = $(shell python3 $(CURDIR)/tools/upgrade/compose_make_args.py \
	.scenescape-profile "$(DEPLOY_PROFILE_ARGS) $(DEPLOY_COMPOSE_ARGS)" \
	.scenescape-demo)

.PHONY: backup backupdb backup-verify restore
backup:
	@tools/upgrade/scenescape-upgrade backup \
		--project-name $(COMPOSE_PROJECT_NAME) \
		--secrets-dir $(SECRETSDIR) \
		--output-dir $(or $(BACKUP_DIR),$(CURDIR)) \
		$(UPGRADE_STACK_ARGS)

# Compatibility alias; use `make backup` for new automation.
backupdb: backup

backup-verify:
	@test -n "$(BACKUP_DIR)" || (echo "BACKUP_DIR is required"; exit 2)
	@tools/upgrade/scenescape-upgrade backup-verify $(BACKUP_DIR)

restore:
	@test -n "$(BACKUP_DIR)" || (echo "BACKUP_DIR is required"; exit 2)
	@tools/upgrade/scenescape-upgrade restore $(BACKUP_DIR) \
		$(if $(filter true 1 yes,$(OVERWRITE)),--overwrite,) \
		$(UPGRADE_STACK_ARGS)

.PHONY: database-check database-migrate
database-check database-migrate:
	@test -n "$(SOURCE_VERSION)" || (echo "SOURCE_VERSION is required"; exit 2)
	@test -n "$(TARGET_VERSION)" || (echo "TARGET_VERSION is required"; exit 2)
	@tools/upgrade/scenescape-upgrade $@ \
		--source-version $(SOURCE_VERSION) --target-version $(TARGET_VERSION) \
		--project-name $(COMPOSE_PROJECT_NAME) \
		--operation-dir $(or $(UPGRADE_STATE_DIR),$(CURDIR)/upgrade-state) \
		$(UPGRADE_STACK_ARGS)

.PHONY: certificate-check certificate-renew
certificate-check certificate-renew:
	@tools/upgrade/scenescape-upgrade $@ \
		--project-name $(COMPOSE_PROJECT_NAME) \
		--secrets-dir $(SECRETSDIR) \
		--minimum-valid-days $(or $(MINIMUM_VALID_DAYS),30) \
		--output-dir $(or $(UPGRADE_STATE_DIR),$(CURDIR)/upgrade-state) \
		--certdomain $(CERTDOMAIN) \
		--broker-extra-hosts "$(BROKER_EXTRA_HOSTS)" \
		--web-extra-hosts "$(WEB_EXTRA_HOSTS)" \
		--reid-s-extra-hosts "$(REID_S_EXTRA_HOSTS)" \
		$(UPGRADE_STACK_ARGS)

.PHONY: upgrade-plan upgrade-apply
upgrade-plan upgrade-apply:
	@test -n "$(SOURCE_VERSION)" || (echo "SOURCE_VERSION is required"; exit 2)
	@tools/upgrade/scenescape-upgrade release-$(patsubst upgrade-%,%,$@) \
		--source-version $(SOURCE_VERSION) \
		$(if $(TARGET_VERSION),--target-version $(TARGET_VERSION),) \
		$(if $(SOURCE_DEPLOYMENT_ROOT),--source-deployment-root $(SOURCE_DEPLOYMENT_ROOT),) \
		--project-name $(COMPOSE_PROJECT_NAME) \
		--secrets-dir $(SECRETSDIR) \
		--operation-dir $(or $(UPGRADE_STATE_DIR),$(CURDIR)/upgrade-state) \
		--output-dir $(or $(BACKUP_DIR),$(CURDIR)) \
		$(if $(filter true 1 yes,$(ALLOW_DIRTY)),--allow-dirty,) \
		$(UPGRADE_STACK_ARGS)

.PHONY: upgrade-resume upgrade-verify upgrade-rollback
upgrade-resume upgrade-verify upgrade-rollback:
	@tools/upgrade/scenescape-upgrade release-$(patsubst upgrade-%,%,$@) \
		--operation-dir $(or $(UPGRADE_STATE_DIR),$(CURDIR)/upgrade-state) \
		$(if $(filter upgrade-resume,$@),--confirm-database-cutover \
		--image-action $(or $(IMAGE_ACTION),pull),) \
		$(if $(filter upgrade-rollback,$@),--confirm-destructive-restore --overwrite,)

.PHONY: kubernetes-upgrade-report
kubernetes-upgrade-report:
	@tools/upgrade/scenescape-upgrade kubernetes-report \
		--release $(or $(RELEASE),scenescape) \
		--namespace $(or $(NAMESPACE),scenescape)

.PHONY: clean-backup
clean-backup:
	@echo "==> Cleaning backup directory and backup volumes..."
	@if [ -d "$(CURDIR)/scenescape_vol-backup" ]; then \
		echo " - Removing directory: $(CURDIR)/scenescape_vol-backup"; \
		rm -rf "$(CURDIR)/scenescape_vol-backup"; \
	else \
		echo " - Backup directory not found"; \
	fi
	@for vol in scenescape_vol-migrations-backup scenescape_vol-media-backup scenescape_vol-db-backup; do \
		if docker volume ls -q | grep -q "^$$vol$$"; then \
			echo " - Removing volume: $$vol"; \
			docker volume rm $$vol >/dev/null; \
		else \
			echo " - Volume '$$vol' not found"; \
		fi; \
	done
	@echo "==> Cleanup complete."
