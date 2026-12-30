<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# OSM Import

Builds the optional local road file used by "Suggest ROIs with OSM" when the manager runs
with `OSM_SOURCE=local`. The default source stays the ohsome API.

Output (`roads-<id>.parquet` and `meta.json`) uses this schema:

- `osm_id` (int64), `geom` (WKB LineString, lon/lat), `tags` (map of string to string)
- `minx`, `miny`, `maxx`, `maxy` (float64 per-feature bbox)
- rows Z-order sorted by bbox centre, in row groups of 20,000, so bbox queries prune row groups
- roads are ways with a `highway` or `footway` key

Install (once) and deploy:

```bash
make install-osm OSM_EXTRACT=europe/monaco-latest.osm.pbf
make deploy DEPLOY_COMPOSE_ARGS="-f docker-compose.yml -f sample_data/compose/compose.osm-override.yml"
```

`OSM_EXTRACT` is a path on `download.geofabrik.de` (lowercase letters, digits, `-` and `/`, ending in
`.osm.pbf`). The data is a snapshot of that day; it keeps working indefinitely and refreshing is
optional: `make refresh-osm` (or `make install-osm OSM_REFRESH=true`) re-downloads the extract recorded in
`meta.json`; add `OSM_EXTRACT=<path>` to switch extract. A running manager picks up new data without a restart.
When valid data is already installed, `make install-osm` with the same extract does nothing. With a different
`OSM_EXTRACT` (or `OSM_PBF`) it asks `replace it? [y/N]`; answering `n` keeps the installed data. In a non-interactive
shell it exits with an error, so use `OSM_REFRESH=true` to replace the data without a prompt.

Other variables: `OSM_PBF=<file.osm.pbf>` converts a local file instead of downloading,
`OSM_MAX_DOWNLOAD_MB` (default 2048) caps the download size, `COMPOSE_PROJECT_NAME` selects the volume
`<project>_vol-osm`.

How it runs: the importer image `intel/scenescape-osm-import` is built on demand by `install-osm`. It is
not part of `make build-all` and is not published, so OSM data stays opt-in. The download step has
network access (https, fixed host, redirects only to that host, size cap, `HTTP(S)_PROXY` honored); the conversion step runs
with `--network none`, all capabilities dropped and a non-root user. The manager mounts the volume read-only.

Each run writes a new `roads-<id>.parquet`, then replaces `meta.json`, which names that file (`roads_file`); the replace publishes
both as one generation. A failed run leaves existing data untouched, the previous generation is kept for in-flight
queries, and concurrent runs on one volume are serialized.

Limitation: conversion holds all roads of the extract in memory. Use regional extracts, not planet-scale ones.

Map data © OpenStreetMap contributors, ODbL 1.0.
