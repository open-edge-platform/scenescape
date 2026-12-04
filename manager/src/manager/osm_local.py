# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Local OSM road source (OSM_SOURCE=local).

Reads the road file built by osm_import (roads.parquet + meta.json) from OSM_DATA_DIR and returns
the same geometry dicts as osm_query.query_osm_ways_geometry. The dataset is opened per query, so
refreshed data is picked up without a manager restart. Paths are fixed names under an
administrator-set directory; nothing user-supplied reaches the filesystem.
"""

import json
import logging
import os
from typing import Any, Dict, List, Optional

import pandas as pd
import pyarrow.dataset as ds
import shapely

from . import osm_query

logger = logging.getLogger(__name__)

DATA_DIR_ENV_VAR = "OSM_DATA_DIR"
DEFAULT_DATA_DIR = "/workspace/osm"
META_FILE = "meta.json"
ROADS_FILE = "roads.parquet"
SUPPORTED_SCHEMA_VERSION = 1
_COLUMNS = ["osm_id", "geom", "tags"]


def data_dir() -> str:
  return os.environ.get(DATA_DIR_ENV_VAR) or DEFAULT_DATA_DIR


def missing_data_reason() -> Optional[str]:
  """Cheap file check used by the UI gate; None when both data files exist."""
  directory = data_dir()
  missing = [name for name in (META_FILE, ROADS_FILE)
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
  dataset = ds.dataset(os.path.join(data_dir(), ROADS_FILE), format="parquet")
  scanner = dataset.scanner(columns=_COLUMNS, filter=_bbox_filter(bbox))

  rows: List[Dict[str, Any]] = []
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

  results = osm_query._rows_to_results(pd.DataFrame.from_records(rows))
  logger.info(
    f"Local OSM query succeeded: extract_timestamp={meta.get('extract_timestamp')} "
    f"way_count={len(rows)} geometry_count={len(results)}")
  return results
