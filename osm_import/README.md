<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# OSM Import

Builds the optional local road file used by "Suggest ROIs with OSM" when the manager runs
with `OSM_SOURCE=local`. The default source stays the ohsome API.

Output (`roads.parquet` and `meta.json`) uses this schema:

- `osm_id` (int64), `geom` (WKB LineString, lon/lat), `tags` (map of string to string)
- `minx`, `miny`, `maxx`, `maxy` (float64 per-feature bbox)
- rows Z-order sorted by bbox centre, in row groups of 20,000, so bbox queries prune row groups
- roads are ways with a `highway` or `footway` key

Convert a local PBF:

```bash
make -C osm_import convert-local PBF=/path/to/extract.osm.pbf OUT=/path/to/out
```

Existing output is replaced only after the new files are fully written.

Limitation: conversion holds all roads of the extract in memory. Use regional extracts, not planet-scale ones.

Map data © OpenStreetMap contributors, ODbL 1.0.
