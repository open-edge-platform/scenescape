#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Convert an OpenStreetMap PBF extract into the local road file read by the manager.

Output (in ``out_dir``): ``roads.parquet`` (one row per road way) and ``meta.json``.
Rows are Z-order sorted by bbox centre so pyarrow predicate pushdown prunes bbox queries.
"""

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone

import numpy as np
import osmium
import pyarrow as pa
import pyarrow.parquet as pq
import shapely

SCHEMA_VERSION = 1
GEOFABRIK_HOST = "download.geofabrik.de"
ROADS_FILE = "roads.parquet"
META_FILE = "meta.json"
# Same meaning as manager osm_query.ROAD_FILTER: ways with a highway or footway key.
ROAD_KEYS = ("highway", "footway")
ROW_GROUP_SIZE = 20_000

_EXTRACT_RE = re.compile(r"[a-z0-9-]+(/[a-z0-9-]+)*\.osm\.pbf")

SCHEMA = pa.schema([
  ("osm_id", pa.int64()),
  ("geom", pa.binary()),
  ("tags", pa.map_(pa.string(), pa.string())),
  ("minx", pa.float64()),
  ("miny", pa.float64()),
  ("maxx", pa.float64()),
  ("maxy", pa.float64()),
])


def validate_extract(path):
  """Return the Geofabrik URL for a relative extract path, or raise ValueError."""
  if not isinstance(path, str) or not _EXTRACT_RE.fullmatch(path):
    raise ValueError(
      f"Invalid extract path {path!r}: use lowercase letters, digits, '-' and '/' "
      "and end with '.osm.pbf' (e.g. europe/monaco-latest.osm.pbf)")
  return f"https://{GEOFABRIK_HOST}/{path}"


def _spread_bits(v):
  """Spread the low 32 bits of each uint64 so they occupy the even bit positions."""
  masks = ((16, 0x0000FFFF0000FFFF), (8, 0x00FF00FF00FF00FF), (4, 0x0F0F0F0F0F0F0F0F),
           (2, 0x3333333333333333), (1, 0x5555555555555555))
  for shift, mask in masks:
    v = (v | (v << np.uint64(shift))) & np.uint64(mask)
  return v


def morton_keys(lon, lat):
  """64-bit Z-order keys for arrays of lon/lat."""
  x = np.floor(np.clip((lon + 180.0) / 360.0, 0.0, 1.0) * 0xFFFFFFFF).astype(np.uint64)
  y = np.floor(np.clip((lat + 90.0) / 180.0, 0.0, 1.0) * 0xFFFFFFFF).astype(np.uint64)
  return _spread_bits(x) | (_spread_bits(y) << np.uint64(1))


def _read_roads(pbf_path):
  """Yield (osm_id, coords, tags) for road ways that have at least two located nodes."""
  road_filter = osmium.filter.KeyFilter(*ROAD_KEYS).enable_for(osmium.osm.WAY)
  processor = osmium.FileProcessor(pbf_path).with_locations().with_filter(road_filter)
  for obj in processor:
    if not obj.is_way():
      continue
    coords = [(n.lon, n.lat) for n in obj.nodes if n.location.valid()]
    if len(coords) >= 2:
      yield obj.id, coords, [(t.k, t.v) for t in obj.tags]


def _build_table(pbf_path):
  ids, wkbs, tags, boxes = [], [], [], []
  for osm_id, coords, way_tags in _read_roads(pbf_path):
    arr = np.asarray(coords, dtype=np.float64)
    ids.append(osm_id)
    wkbs.append(shapely.to_wkb(shapely.linestrings(arr)))
    tags.append(way_tags)
    boxes.append((*arr.min(axis=0), *arr.max(axis=0)))
  boxes = np.asarray(boxes, dtype=np.float64).reshape(-1, 4)
  order = np.argsort(
    morton_keys((boxes[:, 0] + boxes[:, 2]) / 2, (boxes[:, 1] + boxes[:, 3]) / 2), kind="stable")
  columns = [
    pa.array(np.asarray(ids, dtype=np.int64)[order], pa.int64()),
    pa.array([wkbs[i] for i in order], pa.binary()),
    pa.array([tags[i] for i in order], SCHEMA.field("tags").type),
  ] + [pa.array(boxes[order, i], pa.float64()) for i in range(4)]
  return pa.Table.from_arrays(columns, schema=SCHEMA), boxes


def _sha256(path):
  digest = hashlib.sha256()
  with open(path, "rb") as f:
    for chunk in iter(lambda: f.read(1 << 20), b""):
      digest.update(chunk)
  return digest.hexdigest()


def _extract_timestamp(pbf_path):
  with osmium.io.Reader(pbf_path, osmium.osm.osm_entity_bits.NOTHING) as reader:
    return reader.header().get("osmosis_replication_timestamp") or None


def convert(pbf_path, out_dir, extract=None):
  """Build roads.parquet and meta.json in out_dir; existing files stay intact on failure.

  ``extract`` is the validated relative Geofabrik path, recorded for provenance and refresh.
  """
  os.makedirs(out_dir, exist_ok=True)
  roads_tmp = os.path.join(out_dir, ROADS_FILE + ".tmp")
  meta_tmp = os.path.join(out_dir, META_FILE + ".tmp")
  try:
    table, boxes = _build_table(pbf_path)
    pq.write_table(table, roads_tmp, row_group_size=ROW_GROUP_SIZE, compression="zstd")
    has_rows = len(boxes) > 0
    meta = {
      "schema_version": SCHEMA_VERSION,
      "extract": extract,
      "source_host": GEOFABRIK_HOST if extract else None,
      "downloaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
      "sha256": _sha256(pbf_path),
      "extract_timestamp": _extract_timestamp(pbf_path),
      # [south, west, north, east]
      "bbox": [float(boxes[:, 1].min()), float(boxes[:, 0].min()),
               float(boxes[:, 3].max()), float(boxes[:, 2].max())] if has_rows else None,
      "feature_count": table.num_rows,
    }
    with open(meta_tmp, "w", encoding="utf-8") as f:
      json.dump(meta, f, indent=2)
    # Not jointly atomic: a crash between the two replaces leaves new roads with old meta.
    os.replace(roads_tmp, os.path.join(out_dir, ROADS_FILE))
    os.replace(meta_tmp, os.path.join(out_dir, META_FILE))
  finally:
    for tmp in (roads_tmp, meta_tmp):
      if os.path.exists(tmp):
        os.remove(tmp)
  return meta


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  sub = parser.add_subparsers(dest="command", required=True)
  conv = sub.add_parser("convert", help="convert a local PBF to roads.parquet + meta.json")
  conv.add_argument("--pbf", required=True)
  conv.add_argument("--out", required=True)
  conv.add_argument("--extract", help="relative Geofabrik path recorded in meta.json")
  args = parser.parse_args(argv)
  if args.extract:
    validate_extract(args.extract)
  meta = convert(args.pbf, args.out, extract=args.extract)
  print(f"Wrote {meta['feature_count']} roads to {args.out}")
  return 0


if __name__ == "__main__":
  sys.exit(main())
