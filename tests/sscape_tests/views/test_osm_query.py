#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests for manager.osm_query tag normalization and feature cap."""

import json
from unittest.mock import MagicMock, patch

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import shapely

from manager import osm_query
from manager.osm_query import _feature_type, _normalize_tags


def test_normalize_tags_converts_list_of_pairs_to_dict():
  """Pandas/pyarrow decode the parquet 'tags' Map column as a list of [key, value] pairs."""
  raw_tags = [["highway", "secondary"], ["lanes", "3"], ["width", "10.5"]]

  result = _normalize_tags(raw_tags)

  assert result == {"highway": "secondary", "lanes": "3", "width": "10.5"}


def test_normalize_tags_passes_through_existing_dict():
  """Already-normalized dicts (e.g. from cached preview data) must be returned unchanged."""
  raw_tags = {"highway": "footway", "footway": "sidewalk"}

  assert _normalize_tags(raw_tags) is raw_tags


def test_normalize_tags_handles_none():
  """Missing tags must not raise; downstream width/type lookups expect a dict."""
  assert _normalize_tags(None) == {}


def test_normalize_tags_handles_unparseable_input():
  """Unexpected shapes (e.g. a flat list of scalars) must degrade to an empty dict, not raise."""
  assert _normalize_tags(["highway", "secondary"]) == {}


def test_feature_type_reads_highway_tag_after_normalization():
  """Regression: before normalization, list-shaped tags made every way report type 'way'."""
  tags = _normalize_tags([["highway", "residential"]])

  assert _feature_type(tags) == "residential"


@pytest.mark.parametrize("raw, expected", [
  (None, osm_query.DEFAULT_MAX_ROI_FEATURES),
  ("", osm_query.DEFAULT_MAX_ROI_FEATURES),
  ("50", 50),
  (str(osm_query.MAX_ROI_FEATURES_LIMIT), osm_query.MAX_ROI_FEATURES_LIMIT),
  ("0", osm_query.DEFAULT_MAX_ROI_FEATURES),
  ("-5", osm_query.DEFAULT_MAX_ROI_FEATURES),
  (str(osm_query.MAX_ROI_FEATURES_LIMIT + 1), osm_query.DEFAULT_MAX_ROI_FEATURES),
  ("abc", osm_query.DEFAULT_MAX_ROI_FEATURES),
])
def test_get_max_roi_features(monkeypatch, raw, expected):
  """Cap defaults to 200 and only accepts integers within [1, MAX_ROI_FEATURES_LIMIT]."""
  if raw is None:
    monkeypatch.delenv(osm_query.MAX_ROI_FEATURES_ENV_VAR, raising=False)
  else:
    monkeypatch.setenv(osm_query.MAX_ROI_FEATURES_ENV_VAR, raw)

  assert osm_query.get_max_roi_features() == expected


def test_query_over_feature_cap_fails_without_retrying(monkeypatch):
  """Exceeding the cap is deterministic, so it must not burn extra upstream requests on retries."""
  monkeypatch.setenv(osm_query.API_KEY_ENV_VAR, "test-key")
  monkeypatch.setenv(osm_query.MAX_ROI_FEATURES_ENV_VAR, "2")
  ways = pd.DataFrame({"osm_type": ["way"] * 3, "tags": [None] * 3, "geom": [None] * 3})

  with patch.object(osm_query, "_throttle"), \
       patch.object(osm_query, "_read_bounded", return_value=b""), \
       patch.object(osm_query.pd, "read_parquet", return_value=ways), \
       patch.object(osm_query.requests, "post", return_value=MagicMock()) as mock_post:
    with pytest.raises(osm_query.FeatureLimitError):
      osm_query.query_osm_ways_geometry(37.0, -122.0, 37.01, -121.99)

  mock_post.assert_called_once()


QUERY_BBOX = (37.0, -122.0, 37.01, -121.99)  # south, west, north, east
CLIPPED_RESULTS = [
  {"type": "residential", "coords": [(37.005, -122.0), (37.005, -121.995)],
   "tags": {"highway": "residential", "lanes": "2"}},
  # The U-shaped way leaves the bbox and re-enters, so it is split into two lines.
  {"type": "service", "coords": [(37.005, -121.998), (37.01, -121.998)], "tags": {"highway": "service"}},
  {"type": "service", "coords": [(37.01, -121.995), (37.005, -121.995)], "tags": {"highway": "service"}},
  {"type": "sidewalk", "coords": [(37.002, -121.996), (37.003, -121.994)], "tags": {"footway": "sidewalk"}},
]


@pytest.fixture
def local_roads(tmp_path, monkeypatch):
  """Synthetic roads.parquet + meta.json covering the QUERY_BBOX area."""
  lines = [  # (osm_id, lon/lat points, tags)
    (1, [(-122.005, 37.005), (-121.995, 37.005)], [("highway", "residential"), ("lanes", "2")]),
    # bbox overlaps the query but the line itself does not: clipped away, must not count.
    (2, [(-122.01, 37.02), (-122.01, 36.99), (-121.999, 36.99)], [("highway", "track")]),
    (3, [(-121.998, 37.005), (-121.998, 37.02), (-121.995, 37.02), (-121.995, 37.005)],
     [("highway", "service")]),
    (4, [(-121.996, 37.002), (-121.994, 37.003)], [("footway", "sidewalk")]),
  ]
  geoms = [shapely.LineString(points) for _, points, _ in lines]
  table = pa.table({
    "osm_id": pa.array([i for i, _, _ in lines], pa.int64()),
    "geom": pa.array([g.wkb for g in geoms], pa.binary()),
    "tags": pa.array([t for _, _, t in lines], pa.map_(pa.string(), pa.string())),
    **{name: [g.bounds[i] for g in geoms] for i, name in enumerate(("minx", "miny", "maxx", "maxy"))},
  })
  pq.write_table(table, tmp_path / "roads.parquet")
  (tmp_path / "meta.json").write_text(json.dumps(
    {"schema_version": 1, "bbox": [36.9, -122.1, 37.1, -121.9], "extract_timestamp": "2026-11-01T00:00:00Z"}))
  monkeypatch.setenv("OSM_DATA_DIR", str(tmp_path))
  monkeypatch.setenv("OSM_SOURCE", "local")
  monkeypatch.delenv(osm_query.API_KEY_ENV_VAR, raising=False)
  monkeypatch.delenv(osm_query.MAX_ROI_FEATURES_ENV_VAR, raising=False)


@pytest.mark.parametrize("env, bbox, expected", [
  ({}, QUERY_BBOX, CLIPPED_RESULTS),
  # cap counts the 3 ways that survive clipping (not the 4 bbox hits, not the 4 split lines)
  ({"OSM_MAX_ROI_FEATURES": "3"}, QUERY_BBOX, CLIPPED_RESULTS),
  ({"OSM_MAX_ROI_FEATURES": "2"}, QUERY_BBOX, (osm_query.FeatureLimitError, "shrink")),
  ({}, (40.0, -122.0, 40.01, -121.99), (osm_query.OsmCoverageError, "outside the local OSM data")),
  ({"OSM_SOURCE": "bogus"}, QUERY_BBOX, (osm_query.OsmConfigError, "OSM_SOURCE")),
  # ohsome stays the path when selected: no API key means the ohsome error, local data is ignored
  ({"OSM_SOURCE": "ohsome"}, QUERY_BBOX, (osm_query.OsmQueryError, "Missing ohsome API key")),
])
def test_query_osm_ways_geometry_by_source(local_roads, monkeypatch, env, bbox, expected):
  """OSM_SOURCE picks the backend; local clips like ohsome, honors the cap and coverage."""
  for key, value in env.items():
    monkeypatch.setenv(key, value)

  if isinstance(expected, tuple):
    with pytest.raises(expected[0], match=expected[1]):
      osm_query.query_osm_ways_geometry(*bbox)
  else:
    assert osm_query.query_osm_ways_geometry(*bbox) == expected


def test_query_local_unreadable_roads_file_is_config_error(local_roads, tmp_path):
  (tmp_path / "roads.parquet").write_bytes(b"not parquet")
  with pytest.raises(osm_query.OsmConfigError, match="Unreadable local OSM roads file"):
    osm_query.query_osm_ways_geometry(*QUERY_BBOX)
