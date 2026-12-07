# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

# Opt-in tool: intentionally not part of build-core/build-all or release publishing.
# The image is built on demand by install-osm.

COMPOSE_PROJECT_NAME ?= scenescape
OSM_VOLUME := $(COMPOSE_PROJECT_NAME)_vol-osm
VERSION ?= $(shell cat ../version.txt)
OSM_IMPORT_IMAGE ?= intel/scenescape-osm-import:$(VERSION)

# OSM_EXTRACT: path on download.geofabrik.de, e.g. europe/monaco-latest.osm.pbf
# OSM_PBF: use this local .osm.pbf instead of downloading (OSM_EXTRACT is then optional)
# OSM_REFRESH=true: rebuild even if valid data exists; reuses the recorded extract if OSM_EXTRACT is omitted
OSM_EXTRACT ?=
OSM_PBF ?=
OSM_REFRESH ?= false
OSM_MAX_DOWNLOAD_MB ?= 2048
# Exported so the recipe reads them from the environment instead of re-parsing them as shell text.
export OSM_EXTRACT OSM_PBF OSM_REFRESH OSM_MAX_DOWNLOAD_MB

# UID/GID of the non-root user baked into the importer image; the volume must be writable by it.
OSM_IMPORT_UID ?= 1000
OSM_IMPORT_GID ?= 1000

OSM_RUN := docker run --rm --user $(OSM_IMPORT_UID):$(OSM_IMPORT_GID) --cap-drop ALL \
	--security-opt no-new-privileges --read-only --tmpfs /tmp

.PHONY: install-osm
install-osm: build-image create-osm-volume
	@set -e; \
	if [ -n "$$OSM_PBF" ] && [ ! -f "$$OSM_PBF" ]; then echo "OSM_PBF not found: $$OSM_PBF"; exit 1; fi; \
	plan_args=""; \
	if [ "$$OSM_REFRESH" = "true" ]; then plan_args="$$plan_args --refresh"; fi; \
	if [ -n "$$OSM_PBF" ]; then plan_args="$$plan_args --local-pbf"; fi; \
	plan=$$($(OSM_RUN) --network none -v "$(OSM_VOLUME)":/osm:ro $(OSM_IMPORT_IMAGE) \
		plan --out /osm $$plan_args $${OSM_EXTRACT:+--extract "$$OSM_EXTRACT"}); \
	if [ "$${plan%% *}" = "confirm" ]; then \
		set -- $$plan; \
		if [ ! -t 0 ]; then echo "Installed OSM data ($$2) differs from the requested data ($$3). Rerun with OSM_REFRESH=true to replace it." >&2; exit 1; fi; \
		printf "Installed OSM data is %s; replace it with %s? [y/N] " "$$2" "$$3"; \
		read -r answer || answer=; \
		case "$$answer" in \
			y|Y|yes|YES) if [ "$$3" = "local-pbf" ]; then plan=run; else plan="run $$3"; fi ;; \
			*) echo "Kept the installed OSM data."; exit 0 ;; \
		esac; \
	fi; \
	if [ "$$plan" = "skip" ]; then \
		echo "OSM data is already installed in $(OSM_VOLUME); nothing to do."; \
		echo "Refreshing is optional: make install-osm OSM_REFRESH=true."; \
		exit 0; \
	fi; \
	extract=$${plan#run}; extract=$${extract# }; \
	trap 'docker run --rm -v "$(OSM_VOLUME)":/osm alpine:3.23 rm -rf /osm/.work' EXIT; \
	if [ -n "$$OSM_PBF" ]; then \
		input_mount="-v $$(realpath "$$OSM_PBF"):/input/extract.osm.pbf:ro"; pbf=/input/extract.osm.pbf; \
	else \
		echo "Downloading $$extract ..."; \
		$(OSM_RUN) -v "$(OSM_VOLUME)":/osm -e OSM_MAX_DOWNLOAD_MB \
			-e HTTP_PROXY -e HTTPS_PROXY -e NO_PROXY -e http_proxy -e https_proxy -e no_proxy \
			$(OSM_IMPORT_IMAGE) download --extract "$$extract" --out /osm/.work/extract.osm.pbf; \
		input_mount=""; pbf=/osm/.work/extract.osm.pbf; \
	fi; \
	echo "Converting to $(OSM_VOLUME) ..."; \
	$(OSM_RUN) --network none -v "$(OSM_VOLUME)":/osm $$input_mount $(OSM_IMPORT_IMAGE) \
		convert --pbf "$$pbf" --out /osm $${extract:+--extract "$$extract"}

.PHONY: build-image
# Always build: the layer cache keeps this cheap, and a stale image runs old source.
build-image:
	docker build --build-arg USER_ID=$(OSM_IMPORT_UID) --build-arg GROUP_ID=$(OSM_IMPORT_GID) \
		--build-arg http_proxy --build-arg https_proxy --build-arg no_proxy \
		-t "$(OSM_IMPORT_IMAGE)" .

.PHONY: create-osm-volume
create-osm-volume:
	@if ! docker volume inspect "$(OSM_VOLUME)" >/dev/null 2>&1; then \
		echo "Creating volume $(OSM_VOLUME)..."; \
		docker volume create "$(OSM_VOLUME)" >/dev/null; \
	fi
	@docker run --rm -v "$(OSM_VOLUME)":/dest alpine:3.23 sh -c \
		'mkdir -p /dest/.work && chown $(OSM_IMPORT_UID):$(OSM_IMPORT_GID) /dest /dest/.work && chmod 755 /dest'
