# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for osm_import/src/osm_import.py using synthetic data only."""

import hashlib
import io
import json
import urllib.error
import urllib.request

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

  table = pq.read_table(out / meta["roads_file"])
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

  monkeypatch.setattr(osm_import, "_sha256", boom)  # fails after the new roads file is written
  with pytest.raises(RuntimeError):
    osm_import.convert(str(pbf), str(out))
  assert {p.name: p.read_bytes() for p in out.iterdir()} == before


def test_convert_publishes_roads_with_meta_and_keeps_one_previous_generation(tmp_path):
  pbf = tmp_path / "synthetic.osm.pbf"
  out = tmp_path / "out"
  _write_synthetic_pbf(pbf)
  generations = [osm_import.convert(str(pbf), str(out))["roads_file"] for _ in range(3)]

  assert len(set(generations)) == 3
  roads = {p.name for p in out.glob("roads*.parquet")}
  assert roads == set(generations[1:])  # current + previous; the oldest is pruned
  assert json.loads((out / "meta.json").read_text())["roads_file"] == generations[2]


class _FakeResponse:
  def __init__(self, body, headers=None, status=200):
    self._body, self.headers, self.status = io.BytesIO(body), headers or {}, status

  def read(self, size=-1):
    return self._body.read(size)

  def __enter__(self):
    return self

  def __exit__(self, *exc):
    return False


REDIRECT_TARGETS = {
  "redirect-same-host": "https://download.geofabrik.de/europe/synthetic-260101.osm.pbf",
  "redirect-other-host": "https://evil.example/europe/synthetic.osm.pbf",
  "redirect-http": "http://download.geofabrik.de/europe/synthetic/synthetic.osm.pbf",  # upgraded to https
  "redirect-userinfo": "https://download.geofabrik.de@evil.example/europe/synthetic.osm.pbf",
}


@pytest.mark.parametrize("extract, kind, max_bytes, error", [
  ("europe/synthetic.osm.pbf", "pbf", None, None),
  ("europe/synthetic.osm.pbf", "redirect-same-host", None, None),
  ("europe/synthetic.osm.pbf", "redirect-other-host", None, "Redirect refused"),
  ("europe/synthetic.osm.pbf", "redirect-http", None, None),
  ("europe/synthetic.osm.pbf", "redirect-userinfo", None, "Redirect refused"),
  ("europe/synthetic.osm.pbf", "declared-too-big", 10, "over the 10 byte limit"),
  ("europe/synthetic.osm.pbf", "streamed-too-big", 10, "exceeded the 10 byte limit"),
  ("europe/synthetic.osm.pbf", "html", None, "not a readable PBF"),
  ("../evil/x.osm.pbf", "pbf", None, "Invalid extract path"),
])
def test_download_guard(tmp_path, extract, kind, max_bytes, error):
  """Only the fixed host is contacted; redirects, oversize and non-PBF bodies leave no file."""
  pbf = tmp_path / "synthetic.osm.pbf"
  _write_synthetic_pbf(pbf)
  calls = []

  def opener(url, timeout):
    calls.append((url, timeout))
    if kind.startswith("redirect") and len(calls) == 1:
      new = osm_import.GuardedRedirect().redirect_request(
        urllib.request.Request(url), None, 301, "Moved", {}, REDIRECT_TARGETS[kind])
      if new is None:
        raise urllib.error.HTTPError(url, 301, "Moved", {}, None)
      return opener(new.full_url, timeout)
    body = b"<html>not a pbf</html>" if kind == "html" else pbf.read_bytes()
    headers = {"Content-Length": str(len(body))} if kind != "streamed-too-big" else {}
    return _FakeResponse(body, headers)

  dest = tmp_path / "work" / "extract.osm.pbf"
  dest.parent.mkdir()
  if error is None:
    osm_import.download(extract, str(dest), opener=opener, max_bytes=max_bytes)
    assert calls[0] == ("https://download.geofabrik.de/europe/synthetic.osm.pbf", 30)
    assert all(url.startswith("https://download.geofabrik.de/") for url, _ in calls)
    assert len(calls) == (2 if kind.startswith("redirect") else 1)
    assert dest.read_bytes() == pbf.read_bytes()
    return
  with pytest.raises((osm_import.DownloadError, ValueError), match=error):
    osm_import.download(extract, str(dest), opener=opener, max_bytes=max_bytes)
  assert list(dest.parent.iterdir()) == []  # no dest and no .part left behind
  if "Invalid" in error:
    assert calls == []  # invalid paths never reach the opener


def test_plan_install_skip_refresh_and_failed_refresh_keeps_data(tmp_path):
  """Valid data is skipped unless refreshed; refresh reuses the recorded extract; failures are safe."""
  out = tmp_path / "out"
  pbf = tmp_path / "synthetic.osm.pbf"
  _write_synthetic_pbf(pbf)
  plan = osm_import.plan_install

  assert plan(str(out), "europe/a.osm.pbf") == ("run", "europe/a.osm.pbf")
  assert plan(str(out), local_pbf=True) == ("run", None)
  with pytest.raises(ValueError, match="OSM_EXTRACT"):
    plan(str(out))

  osm_import.convert(str(pbf), str(out), extract="europe/a.osm.pbf")
  assert plan(str(out), "europe/a.osm.pbf") == ("skip", None)
  assert plan(str(out), "europe/b.osm.pbf") == ("confirm", ("europe/a.osm.pbf", "europe/b.osm.pbf"))
  assert plan(str(out), local_pbf=True) == ("confirm", ("europe/a.osm.pbf", None))
  assert plan(str(out), refresh=True) == ("run", "europe/a.osm.pbf")
  assert plan(str(out), refresh=True, local_pbf=True) == ("run", None)  # recorded source is not reused
  assert plan(str(out), "europe/b.osm.pbf", refresh=True) == ("run", "europe/b.osm.pbf")

  before = {p.name: p.read_bytes() for p in out.iterdir()}
  broken = tmp_path / "broken.osm.pbf"
  broken.write_bytes(b"not a pbf")
  with pytest.raises((RuntimeError, OSError)):
    osm_import.convert(str(broken), str(out), extract="europe/a.osm.pbf")
  assert {p.name: p.read_bytes() for p in out.iterdir()} == before

  (out / "meta.json").write_text(json.dumps({"schema_version": 999}))
  assert plan(str(out), "europe/c.osm.pbf") == ("run", "europe/c.osm.pbf")  # unusable data is not "installed"
