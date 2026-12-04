# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for osm_import/src/osm_import.py using synthetic data only."""

import hashlib
import json

import numpy as np
import pytest

osmium = pytest.importorskip("osmium")
pq = pytest.importorskip("pyarrow.parquet")
shapely = pytest.importorskip("shapely")

import osm_import  # noqa: E402


@pytest.mark.parametrize("path,valid", [
  ("europe/monaco-latest.osm.pbf", True),
  ("europe/poland/mazowieckie-latest.osm.pbf", True),
  ("monaco.osm.pbf", True),
  ("europe/../etc/passwd.osm.pbf", False),
  ("Europe/Monaco.osm.pbf", False),
  ("europe/monaco.pbf", False),
  ("europe/monaco.osm.pbf.exe", False),
  ("/europe/monaco.osm.pbf", False),
  ("europe//monaco.osm.pbf", False),
  ("https://evil.example/x.osm.pbf", False),
  ("evil.example/x.osm.pbf", False),
  ("europe/monaco.osm.pbf\n", False),
  ("", False),
])
def test_validate_extract(path, valid):
  if valid:
    assert osm_import.validate_extract(path) == f"https://download.geofabrik.de/{path}"
  else:
    with pytest.raises(ValueError):
      osm_import.validate_extract(path)


def _write_synthetic_pbf(path):
  nodes = {1: (10.00, 50.00), 2: (10.01, 50.00), 3: (10.01, 50.01), 4: (10.00, 50.01),
           5: (11.00, 51.00), 6: (11.02, 51.00)}
  ways = [
    (10, [1, 2, 3], {"highway": "residential", "name": "Main St"}),
    (11, [5, 6], {"footway": "sidewalk"}),
    (12, [1, 2, 3, 4], {"building": "yes"}),
    (13, [1, 2, 3, 4, 1], {"highway": "service"}),
  ]
  with osmium.SimpleWriter(str(path)) as writer:
    for node_id, loc in nodes.items():
      writer.add_node(osmium.osm.mutable.Node(id=node_id, location=loc))
    for way_id, refs, tags in ways:
      writer.add_way(osmium.osm.mutable.Way(id=way_id, nodes=refs, tags=tags))


def test_convert_filters_sorts_and_keeps_old_data_on_failure(tmp_path, monkeypatch):
  pbf = tmp_path / "synthetic.osm.pbf"
  out = tmp_path / "out"
  _write_synthetic_pbf(pbf)

  meta = osm_import.convert(str(pbf), str(out), extract="europe/synthetic.osm.pbf")

  table = pq.read_table(out / "roads.parquet")
  assert table.schema.equals(osm_import.SCHEMA)
  rows = {r["osm_id"]: r for r in table.to_pylist()}
  assert set(rows) == {10, 11, 13}  # building way dropped, footway-only way kept
  assert dict(rows[10]["tags"]) == {"highway": "residential", "name": "Main St"}
  assert shapely.from_wkb(rows[13]["geom"]).is_closed
  for row in rows.values():
    geom = shapely.from_wkb(row["geom"])
    assert geom.geom_type == "LineString"
    assert [row["minx"], row["miny"], row["maxx"], row["maxy"]] == list(geom.bounds)

  cols = {name: np.array(table[name]) for name in ("minx", "miny", "maxx", "maxy")}
  keys = osm_import.morton_keys((cols["minx"] + cols["maxx"]) / 2, (cols["miny"] + cols["maxy"]) / 2)
  assert np.all(np.diff(keys.astype(np.float64)) >= 0)

  saved = json.loads((out / "meta.json").read_text())
  assert saved == meta
  assert saved["schema_version"] == 1
  assert saved["extract"] == "europe/synthetic.osm.pbf"
  assert saved["source_host"] == "download.geofabrik.de"
  assert saved["sha256"] == hashlib.sha256(pbf.read_bytes()).hexdigest()
  assert saved["feature_count"] == 3
  assert saved["bbox"] == [50.0, 10.0, 51.0, 11.02]

  before = {p.name: p.read_bytes() for p in out.iterdir()}

  def boom(_path):
    raise RuntimeError("interrupted")

  monkeypatch.setattr(osm_import, "_sha256", boom)  # fails after roads.parquet.tmp is written
  with pytest.raises(RuntimeError):
    osm_import.convert(str(pbf), str(out))
  assert {p.name: p.read_bytes() for p in out.iterdir()} == before
