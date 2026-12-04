# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

# Opt-in tool: not part of build-core/build-all. Install/refresh targets are added with the
# container wiring; for now only the local conversion helper exists.
PBF ?=
OUT ?=

.PHONY: convert-local
convert-local:
	@test -n "$(PBF)" -a -n "$(OUT)" || { echo "Usage: make convert-local PBF=<file.osm.pbf> OUT=<dir>"; exit 1; }
	python3 src/osm_import.py convert --pbf "$(PBF)" --out "$(OUT)"
