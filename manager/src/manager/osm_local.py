# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Local OSM road source (OSM_SOURCE=local).

Reads the road file built by osm_import (meta.json + the roads file it names) from OSM_DATA_DIR and returns
the same geometry dicts as osm_query.query_osm_ways_geometry. The dataset is opened per query, so
refreshed data is picked up without a manager restart. Paths are fixed names under an
administrator-set directory; nothing user-supplied reaches the filesystem.
"""

import json
import logging
import os
from typing import Any, Dict, List, Optional

import pandas as pd
import pyarrow as pa
import pyarrow.dataset as ds
import shapely

from . import osm_query

logger = logging.getLogger(__name__)

DATA_DIR_ENV_VAR = "OSM_DATA_DIR"
DEFAULT_DATA_DIR = "/workspace/osm"
META_FILE = "meta.json"
ROADS_FILE = "roads.parquet"  # legacy name, used when meta.json has no "roads_file"
SUPPORTED_SCHEMA_VERSION = 1
_COLUMNS = ["osm_id", "geom", "tags"]


def data_dir() -> str:
  return os.environ.get(DATA_DIR_ENV_VAR) or DEFAULT_DATA_DIR


def _roads_file(meta: Any) -> str:
  name = meta.get("roads_file", ROADS_FILE) if isinstance(meta, dict) else ROADS_FILE
  return name if isinstance(name, str) and os.path.basename(name) == name else ROADS_FILE


def missing_data_reason() -> Optional[str]:
  """Cheap file check used by the UI gate; None when both data files exist."""
  directory = data_dir()
  try:
    with open(os.path.join(directory, META_FILE), encoding="utf-8") as f:
      meta = json.load(f)
  except (OSError, ValueError):
    meta = None  # reported below or by _load_meta
  missing = [name for name in (META_FILE, _roads_file(meta))
             if not os.path.isfile(os.path.join(directory, name))]
  if not missing:
    return None
  return (f"Local OSM data not found in {directory} (missing {', '.join(missing)}). "
          "Install it with 'make install-osm OSM_EXTRACT=<path>'")


def _load_meta() -> Dict[str, Any]:
  reason = missing_data_reason()
  if reason:
    raise osm_query.OsmConfigError(reason)
  try:
    with open(os.path.join(data_dir(), META_FILE), encoding="utf-8") as f:
      meta = json.load(f)
  except (OSError, ValueError) as exc:
    raise osm_query.OsmConfigError(f"Unreadable local OSM {META_FILE}: {exc}") from exc
  if not isinstance(meta, dict) or meta.get("schema_version") != SUPPORTED_SCHEMA_VERSION:
    raise osm_query.OsmConfigError(
      f"Unsupported local OSM data schema_version (need {SUPPORTED_SCHEMA_VERSION}); "
      "reinstall with 'make install-osm OSM_REFRESH=true'")
  return meta


def _check_coverage(bbox: osm_query.BoundingBox, data_bbox) -> None:
  """Raise OsmCoverageError unless bbox intersects the data bbox [south, west, north, east]."""
  if data_bbox is not None:
    south, west, north, east = data_bbox
    if bbox.west <= east and bbox.east >= west and bbox.south <= north and bbox.north >= south:
      return
  raise osm_query.OsmCoverageError(
    f"Requested bbox {bbox.as_aoi()} is outside the local OSM data (bbox={data_bbox})")


def _bbox_filter(bbox: osm_query.BoundingBox):
  return ((ds.field("maxx") >= bbox.west) & (ds.field("minx") <= bbox.east)
          & (ds.field("maxy") >= bbox.south) & (ds.field("miny") <= bbox.north))


def _clip_row(row: Dict[str, Any], bbox: osm_query.BoundingBox) -> Optional[Dict[str, Any]]:
  """Clip a way to bbox like ohsome's clip=true; None if nothing remains."""
  geom = shapely.clip_by_rect(
    shapely.from_wkb(row["geom"]), bbox.west, bbox.south, bbox.east, bbox.north)
  if geom.is_empty:
    return None
  return {**row, "geom": shapely.to_wkb(geom)}


def query_local_ways(bbox: osm_query.BoundingBox, max_features: int) -> List[Dict[str, Any]]:
  """Return clipped road geometries in bbox, in the same shape as the ohsome path."""
  meta = _load_meta()
  _check_coverage(bbox, meta.get("bbox"))
  roads_path = os.path.join(data_dir(), _roads_file(meta))

  rows: List[Dict[str, Any]] = []
  try:
    dataset = ds.dataset(roads_path, format="parquet")
    scanner = dataset.scanner(columns=_COLUMNS, filter=_bbox_filter(bbox))
    for batch in scanner.to_batches():
      for row in batch.to_pylist():
        clipped = _clip_row(row, bbox)
        if clipped is None:
          continue
        rows.append(clipped)
        # Stop reading as soon as the cap is exceeded.
        if len(rows) > max_features:
          raise osm_query.FeatureLimitError(
            f"Query returned more than {max_features} ways. Please shrink the bounding box.")
  except (pa.ArrowException, OSError) as exc:
    raise osm_query.OsmConfigError(
      f"Unreadable local OSM roads file {roads_path}: {exc}. "
      "Reinstall with 'make install-osm OSM_REFRESH=true'") from exc

  results = osm_query._rows_to_results(pd.DataFrame.from_records(rows))
  logger.info(
    f"Local OSM query succeeded: extract_timestamp={meta.get('extract_timestamp')} "
    f"way_count={len(rows)} geometry_count={len(results)}")
  return results
