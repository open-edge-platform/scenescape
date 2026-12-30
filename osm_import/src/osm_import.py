#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Download an OpenStreetMap PBF extract and convert it into the local road file read by the manager.

Subcommands: ``plan`` (install/refresh decision), ``download`` (fixed Geofabrik host, https only,
redirects only to that host, size cap) and ``convert`` (PBF to ``roads-<id>.parquet`` + ``meta.json`` in ``out_dir``;
``meta.json`` names its roads file, so replacing it publishes both as one generation).
Rows are Z-order sorted by bbox centre so pyarrow predicate pushdown prunes bbox queries.
"""

import argparse
import fcntl
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone

import numpy as np
import osmium
import pyarrow as pa
import pyarrow.parquet as pq
import shapely

SCHEMA_VERSION = 1
GEOFABRIK_HOST = "download.geofabrik.de"
ROADS_FILE = "roads.parquet"  # legacy fixed name, used when meta.json has no "roads_file"
META_FILE = "meta.json"
LOCK_FILE = ".lock"
# Same meaning as manager osm_query.ROAD_FILTER: ways with a highway or footway key.
ROAD_KEYS = ("highway", "footway")
ROW_GROUP_SIZE = 20_000
DOWNLOAD_TIMEOUT_S = 30
MAX_DOWNLOAD_MB_ENV_VAR = "OSM_MAX_DOWNLOAD_MB"
DEFAULT_MAX_DOWNLOAD_MB = 2048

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


def _prune_roads(out_dir, keep):
  for name in os.listdir(out_dir):
    if name.startswith("roads") and name.endswith(".parquet") and name not in keep:
      os.remove(os.path.join(out_dir, name))


def convert(pbf_path, out_dir, extract=None):
  """Build a roads-<id>.parquet generation and publish it by replacing meta.json.

  Existing data stays intact on failure. The previous generation is kept for readers that already
  loaded the old meta.json. ``extract`` is the validated relative Geofabrik path, recorded for
  provenance and refresh.
  """
  os.makedirs(out_dir, exist_ok=True)
  roads_name = f"roads-{uuid.uuid4().hex}.parquet"
  roads_path = os.path.join(out_dir, roads_name)
  meta_tmp = os.path.join(out_dir, META_FILE + ".tmp")
  published = False
  # Serializes imports into one directory so they cannot overwrite or prune each other's files.
  with open(os.path.join(out_dir, LOCK_FILE), "w") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    try:
      table, boxes = _build_table(pbf_path)
      pq.write_table(table, roads_path, row_group_size=ROW_GROUP_SIZE, compression="zstd")
      has_rows = len(boxes) > 0
      meta = {
        "schema_version": SCHEMA_VERSION,
        "extract": extract,
        "source_host": GEOFABRIK_HOST if extract else None,
        "downloaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sha256": _sha256(pbf_path),
        "extract_timestamp": _extract_timestamp(pbf_path),
        "roads_file": roads_name,
        # [south, west, north, east]
        "bbox": [float(boxes[:, 1].min()), float(boxes[:, 0].min()),
                 float(boxes[:, 3].max()), float(boxes[:, 2].max())] if has_rows else None,
        "feature_count": table.num_rows,
      }
      with open(meta_tmp, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)
      previous = read_valid_meta(out_dir)
      os.replace(meta_tmp, os.path.join(out_dir, META_FILE))
      published = True
    finally:
      if os.path.exists(meta_tmp):
        os.remove(meta_tmp)
      if not published and os.path.exists(roads_path):
        os.remove(roads_path)
    keep = {roads_name}
    if previous:
      keep.add(previous.get("roads_file", ROADS_FILE))
    _prune_roads(out_dir, keep)
  return meta


class DownloadError(Exception):
  """Raised when an extract cannot be downloaded safely."""


class GuardedRedirect(urllib.request.HTTPRedirectHandler):
  """Follow a redirect only to another valid extract URL on the fixed Geofabrik host."""

  max_redirections = 2

  def redirect_request(self, req, fp, code, msg, headers, newurl):
    # Geofabrik redirects to http:// on its own host; upgrade it so every request stays https.
    if newurl.startswith(f"http://{GEOFABRIK_HOST}/"):
      newurl = "https://" + newurl[len("http://"):]
    try:
      # Equality also rejects other schemes, hosts, userinfo, ports, queries and fragments.
      if newurl != validate_extract(urllib.parse.urlsplit(newurl).path.lstrip("/")):
        return None
    except ValueError:
      return None
    return super().redirect_request(req, fp, code, msg, headers, newurl)


def _default_opener(url, timeout):
  # build_opener adds proxy support from HTTP(S)_PROXY/NO_PROXY and verified TLS by default.
  return urllib.request.build_opener(GuardedRedirect()).open(url, timeout=timeout)


def _max_download_bytes():
  raw = os.environ.get(MAX_DOWNLOAD_MB_ENV_VAR, "") or str(DEFAULT_MAX_DOWNLOAD_MB)
  try:
    megabytes = int(raw)
  except ValueError:
    megabytes = 0
  if megabytes < 1:
    raise DownloadError(f"Invalid {MAX_DOWNLOAD_MB_ENV_VAR}={raw!r}; expected a positive integer")
  return megabytes * 1024 * 1024


def _verify_pbf(path):
  try:
    with osmium.io.Reader(osmium.io.File(path, "pbf"), osmium.osm.osm_entity_bits.NOTHING) as reader:
      reader.header()
  except (RuntimeError, OSError) as exc:
    raise DownloadError(f"Downloaded file is not a readable PBF: {exc}") from exc


def download(extract, dest, opener=None, max_bytes=None):
  """Fetch a validated Geofabrik extract to dest; dest is only created if the PBF opens."""
  url = validate_extract(extract)
  opener = opener or _default_opener
  max_bytes = max_bytes or _max_download_bytes()
  part = dest + ".part"
  try:
    try:
      response = opener(url, DOWNLOAD_TIMEOUT_S)
    except urllib.error.HTTPError as exc:
      kind = "Redirect refused" if 300 <= exc.code < 400 else "HTTP error"
      target = exc.headers.get("Location") if exc.headers else None
      raise DownloadError(f"{kind} ({exc.code}) for {url}" + (f" to {target!r}" if target else "")) from exc
    with response:
      if getattr(response, "status", 200) != 200:
        raise DownloadError(f"Unexpected HTTP status {response.status} for {url}")
      declared = response.headers.get("Content-Length")
      if declared and declared.isdigit() and int(declared) > max_bytes:
        raise DownloadError(f"Extract is {declared} bytes, over the {max_bytes} byte limit")
      total = 0
      with open(part, "wb") as out:
        for chunk in iter(lambda: response.read(1 << 20), b""):
          total += len(chunk)
          if total > max_bytes:
            raise DownloadError(f"Download exceeded the {max_bytes} byte limit")
          out.write(chunk)
    _verify_pbf(part)
    os.replace(part, dest)
  finally:
    if os.path.exists(part):
      os.remove(part)


def read_valid_meta(out_dir):
  """meta.json contents if the installed data is usable by the manager, else None."""
  try:
    with open(os.path.join(out_dir, META_FILE), encoding="utf-8") as f:
      meta = json.load(f)
  except (OSError, ValueError):
    return None
  usable = (isinstance(meta, dict) and meta.get("schema_version") == SCHEMA_VERSION
            and os.path.isfile(os.path.join(out_dir, str(meta.get("roads_file", ROADS_FILE)))))
  return meta if usable else None


def plan_install(out_dir, extract=None, refresh=False, local_pbf=False):
  """Return ("skip", None), ("confirm", (recorded, requested)) or ("run", extract-or-None)."""
  meta = read_valid_meta(out_dir)
  if meta and not refresh:
    recorded = meta.get("extract")
    if local_pbf or (extract is not None and extract != recorded):
      return "confirm", (recorded, extract)
    return "skip", None
  if extract is None and meta and refresh and not local_pbf:
    extract = meta.get("extract")
  if extract is not None:
    validate_extract(extract)
  elif not local_pbf:
    raise ValueError("No extract to install: pass OSM_EXTRACT=<path> (e.g. europe/monaco-latest.osm.pbf)")
  return "run", extract


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  sub = parser.add_subparsers(dest="command", required=True)
  plan = sub.add_parser("plan", help="print 'skip', 'confirm <recorded> <requested>' or 'run [extract]'")
  plan.add_argument("--out", required=True)
  plan.add_argument("--extract")
  plan.add_argument("--refresh", action="store_true")
  plan.add_argument("--local-pbf", action="store_true", help="a local PBF is provided, no extract needed")
  dl = sub.add_parser("download", help="download a Geofabrik extract")
  dl.add_argument("--extract", required=True)
  dl.add_argument("--out", required=True)
  conv = sub.add_parser("convert", help="convert a local PBF to roads-<id>.parquet + meta.json")
  conv.add_argument("--pbf", required=True)
  conv.add_argument("--out", required=True)
  conv.add_argument("--extract", help="relative Geofabrik path recorded in meta.json")
  args = parser.parse_args(argv)
  try:
    if args.command == "plan":
      action, detail = plan_install(args.out, args.extract, args.refresh, args.local_pbf)
      if action == "confirm":
        recorded, requested = detail
        print(f"confirm {recorded or 'local-pbf'} {requested or 'local-pbf'}")
      else:
        print(f"{action} {detail}" if detail else action)
    elif args.command == "download":
      download(args.extract, args.out)
      print(f"Downloaded {args.extract}")
    else:
      if args.extract:
        validate_extract(args.extract)
      meta = convert(args.pbf, args.out, extract=args.extract)
      print(f"Wrote {meta['feature_count']} roads to {args.out}")
  except (ValueError, DownloadError) as exc:
    print(f"Error: {exc}", file=sys.stderr)
    return 1
  return 0


if __name__ == "__main__":
  sys.exit(main())
