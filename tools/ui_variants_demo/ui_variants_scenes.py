#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Three demo scenes for the UI variants test: seed, reset and print the links.

Scene 1 (`auto`) and scene 3 (`heading`) are small geospatial scenes made from one cached Mapbox
snapshot of Bazylika Mariacka in Gdansk; scene 3 also gets the GLB model of the basilica from
`assets/`. Scene 2 (`calibrate`) is the `Queuing` demo scene from `make demo`; only its cameras,
regions and tripwires are put back. See docs/development/ui-variants-test.md.

Run with scene_common importable, for example:
  PYTHONPATH=scene_common/src python3 tools/ui_variants_demo/ui_variants_scenes.py seed
"""

from __future__ import annotations

import argparse
import importlib
import json
import math
import os
import sys
import zipfile
from http import HTTPStatus
from pathlib import Path
from urllib.parse import urlsplit

from scene_common.rest_client import RESTClient

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
CACHE_DIR = HERE / ".cache"
STATE_FILE = CACHE_DIR / "state.json"
PX4_DEMO_DIR = REPO_ROOT / "tools" / "px4_sih_demo"
QUEUING_ZIP = REPO_ROOT / "sample_data" / "demo_scenes" / "Queuing" / "Queuing.zip"
GLB_FILE = HERE / "assets" / "bazylika_mariacka.glb"

SCENE_OSM = "Variants 1 - OSM"
SCENE_CALIBRATE = "Queuing"
SCENE_GLB = "Variants 3 - GLB heading"

# Old Town streets with mapped sidewalks and crossings, so OSM gives regions and tripwires.
DEFAULT_LOCATION = "Bazylika Mariacka, Gdansk, Poland"
PLACE_KEYWORDS = ("mariacka", "our lady")
# The GLB footprint is 143 x 166 m; zoom 17.5 gives a 315 m wide map (1.9 x the longest side).
DEFAULT_ZOOM = 17.5
# Mapbox puts the place about this far east of the basilica; the map is centered this far west.
DEFAULT_WEST_M = 130.0
# The GLB is moved this far from the map center; unlike the shift above it needs no new snapshot.
GLB_WEST_M = 9.0
GLB_NORTH_M = 21.0
METERS_PER_DEGREE = 40075016.686 / 360.0
GROUND_ALT_M = 10.0
CAMERA_KEYS = ("intrinsics", "transform_type", "transforms")

ROUNDS = (
  ("Round 1", (
    (SCENE_OSM, "auto", "analytics"),
    (SCENE_CALIBRATE, "calibrate", "current"),
    (SCENE_GLB, "heading", "gizmo"))),
  ("Round 2", (
    (SCENE_OSM, "auto", "generate"),
    (SCENE_CALIBRATE, "calibrate", "classic"),
    (SCENE_GLB, "heading", "numeric"))),
  ("Optional", (
    (SCENE_GLB, "heading", "both"),)),
)


def require_result(result, status, what):
  if result.statusCode != status:
    raise SystemExit(f"{what} failed: {result.statusCode} {result.errors}")


def require_reply(reply, what):
  if reply.status_code != HTTPStatus.OK:
    raise SystemExit(f"{what} failed: HTTP {reply.status_code} {reply.text[:200]}")


def mapbox_helpers():
  sys.path.insert(0, str(PX4_DEMO_DIR))
  return importlib.import_module("setup_geospatial_drone_scene")


def fetch_geo(location, zoom, west_m):
  """Geocodes `location`, moves it `west_m` metres west and downloads its map snapshot."""
  token = os.environ.get("MAPBOX_API_KEY")
  if not token:
    raise SystemExit("Set MAPBOX_API_KEY in the environment to fetch the map snapshot")
  px4 = mapbox_helpers()
  lat, lng, place = px4.geocode_mapbox(token, location)
  # Checked before the download so a wrong place never replaces the cached snapshot.
  if not any(word in place.lower() for word in PLACE_KEYWORDS):
    raise SystemExit(
      f"Mapbox geocoded {location!r} to {place!r}, which is not Bazylika Mariacka; "
      "the GLB model would sit in the wrong place. Refine --location.")
  CACHE_DIR.mkdir(parents=True, exist_ok=True)
  lng -= west_m * 360.0 / (px4.EARTH_CIRCUMFERENCE_M * math.cos(math.radians(lat)))
  _, map_path = px4.fetch_mapbox_snapshot(token, lat, lng, zoom, CACHE_DIR / "map.png")
  print(f"Map snapshot for {place!r}: {map_path.name}")
  return {
    "location": location,
    "west_m": west_m,
    "lat": lat,
    "lng": lng,
    "zoom": zoom,
    "scale": round(px4.calculate_scale(lat, zoom), 2),
    "corners": px4.map_view_corners(
      lat, lng, zoom, px4.MAP_WIDTH_PX, px4.MAP_HEIGHT_PX, GROUND_ALT_M),
    "map_file": map_path.name,
  }


def seed_cache(location, zoom, west_m):
  """Fills the cache; the snapshot is fetched only when the location, zoom or shift changed."""
  state = json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.exists() else {}
  geo = state.get("geo", {})
  if (geo.get("location"), geo.get("zoom"), geo.get("west_m")) != (location, zoom, west_m):
    state["geo"] = fetch_geo(location, zoom, west_m)

  CACHE_DIR.mkdir(parents=True, exist_ok=True)
  with zipfile.ZipFile(QUEUING_ZIP) as archive:
    cameras = json.loads(archive.read("Queuing.json"))["cameras"]
  state["cameras"] = {cam["uid"]: {key: cam[key] for key in CAMERA_KEYS} for cam in cameras}

  STATE_FILE.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
  return state


def read_cache():
  if not STATE_FILE.exists():
    raise SystemExit("No cache found; run the seed command first")
  return json.loads(STATE_FILE.read_text(encoding="utf-8"))


def scene_uids(rest, name):
  result = rest.getScenes({"name": name})
  require_result(result, HTTPStatus.OK, f"List scenes named {name!r}")
  return [scene["uid"] for scene in result.get("results", [])]


def require_scene_uid(rest, name):
  uids = scene_uids(rest, name)
  if not uids:
    raise SystemExit(f"Scene {name!r} not found; deploy the demo scenes with make demo first")
  return uids[0]


def create_geo_scene(rest, geo, name):
  map_path = CACHE_DIR / geo["map_file"]
  result = rest.createScene({
    "name": name,
    "map_type": "geospatial_map",
    "map": (map_path.name, map_path.read_bytes()),
    "scale": geo["scale"],
    "output_lla": True,
    "map_corners_lla": json.dumps(geo["corners"]),
    "geospatial_provider": "mapbox",
    "map_center_lat": geo["lat"],
    "map_center_lng": geo["lng"],
    "map_zoom": geo["zoom"],
    "map_bearing": 0,
    "use_tracker": True,
  })
  require_result(result, HTTPStatus.CREATED, f"Create scene {name!r}")
  return result["uid"]


def add_glb_layer(rest, scene_uid, geo):
  base = f"/scene/{scene_uid}"
  with GLB_FILE.open("rb") as glb:
    # A null Content-Type drops the client's JSON default so requests writes the multipart one.
    preview = rest.request(
      "POST", f"{base}/geospatial-glb-preview",
      files={"file": (GLB_FILE.name, glb, "model/gltf-binary")},
      headers={"Content-Type": None})
  require_reply(preview, "GLB preview")
  staged = preview.json()
  anchor_lat = geo["lat"] + GLB_NORTH_M / METERS_PER_DEGREE
  anchor_lng = geo["lng"] - GLB_WEST_M / (METERS_PER_DEGREE * math.cos(math.radians(geo["lat"])))
  layer = rest.request("POST", f"{base}/geospatial-glbs", json={
    "token": staged["token"],
    "anchor": {"lat": anchor_lat, "lng": anchor_lng, "heading_deg": 0.0},
    "enabled": True,
  })
  require_reply(layer, "GLB layer create")


def recreate_geo_scenes(rest, geo):
  for name in (SCENE_OSM, SCENE_GLB):
    for old_uid in scene_uids(rest, name):
      require_result(rest.deleteScene(old_uid), HTTPStatus.OK, f"Delete scene {name!r}")
    uid = create_geo_scene(rest, geo, name)
    print(f"Created scene {name!r}")
    if name == SCENE_GLB:
      add_glb_layer(rest, uid, geo)


def restore_queuing(rest, uid, cameras):
  live = rest.getCameras({"scene": uid})
  require_result(live, HTTPStatus.OK, "List Queuing cameras")
  live_uids = {cam["uid"] for cam in live.get("results", [])}
  for cam_uid, pose in cameras.items():
    if cam_uid not in live_uids:
      raise SystemExit(f"Camera {cam_uid!r} not found in scene {SCENE_CALIBRATE!r}")
    require_result(rest.updateCamera(cam_uid, pose), HTTPStatus.OK, f"Restore camera {cam_uid!r}")

  # The Queuing archive holds no regions or tripwires, so any found were added by a tester.
  for fetch, delete in ((rest.getRegions, rest.deleteRegion),
                        (rest.getTripwires, rest.deleteTripwire)):
    found = fetch({"scene": uid})
    require_result(found, HTTPStatus.OK, "List Queuing regions and tripwires")
    for item in found.get("results", []):
      require_result(delete(item["uid"]), HTTPStatus.OK, f"Delete {item['name']!r}")
  print(f"Restored {len(cameras)} cameras of {SCENE_CALIBRATE!r}")


def restore(rest, state):
  queuing_uid = require_scene_uid(rest, SCENE_CALIBRATE)
  recreate_geo_scenes(rest, state["geo"])
  restore_queuing(rest, queuing_uid, state["cameras"])


def print_links(rest, rest_url):
  parts = urlsplit(rest_url)
  uids = {name: require_scene_uid(rest, name) for name in (SCENE_OSM, SCENE_CALIBRATE, SCENE_GLB)}
  base = f"{parts.scheme}://{parts.netloc}"
  rows = [
    (title, name, switch, f"{base}/{uids[name]}/?variants={switch}:{value}")
    for title, steps in ROUNDS for name, switch, value in steps]
  widths = [max(len(row[col]) for row in rows) for col in range(3)]
  print()
  for title, name, switch, url in rows:
    print(f"{title:<{widths[0]}}  {name:<{widths[1]}}  {switch:<{widths[2]}}  {url}")


def connect(args):
  password = os.environ.get("SUPASS")
  if not password:
    raise SystemExit("Set SUPASS (Scenescape admin password) in the environment")
  rest = RESTClient(
    args.rest_url,
    rootcert=None if args.insecure else args.root_cert,
    verify_ssl=not args.insecure,
    timeout=60)
  if not rest.authenticate(args.user, password):
    raise SystemExit("REST authentication failed")
  return rest


def parse_args(argv=None):
  parser = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
  common = argparse.ArgumentParser(add_help=False)
  common.add_argument(
    "--rest-url", default=os.environ.get(
      "SCENESCAPE_REST_URL", "https://web.scenescape.intel.com/api/v1"),
    help="REST API base URL; its host is also used in the printed links")
  common.add_argument(
    "--root-cert", default=os.environ.get(
      "SCENESCAPE_ROOT_CERT", str(REPO_ROOT / "manager/secrets/certs/scenescape-ca.pem")),
    help="CA certificate used to verify the server")
  common.add_argument(
    "--insecure", action="store_true",
    default=os.environ.get("SCENESCAPE_REST_INSECURE", "").lower() in ("1", "true", "yes"),
    help="Skip TLS verification (use with https://localhost)")
  common.add_argument("--user", default=os.environ.get("SCENESCAPE_REST_USER", "admin"))

  commands = parser.add_subparsers(dest="command", required=True)
  seed = commands.add_parser(
    "seed", parents=[common],
    help="Cache the map data and create scenes 1 and 3 (needs MAPBOX_API_KEY on first run)",
    description="Cache the map data, then do what reset does. Safe to repeat.")
  seed.add_argument(
    "--location", default=DEFAULT_LOCATION,
    help="Address for Mapbox geocoding; a new value fetches a new snapshot "
         "(default: %(default)s)")
  seed.add_argument(
    "--zoom", type=float, default=DEFAULT_ZOOM,
    help="Mapbox zoom level; a new value fetches a new snapshot (default: %(default)s)")
  seed.add_argument(
    "--west-m", type=float, default=DEFAULT_WEST_M,
    help="Metres to move the geocoded point west before centering the map and the GLB on it; "
         "a new value fetches a new snapshot (default: %(default)s)")
  commands.add_parser(
    "reset", parents=[common],
    help="Recreate scenes 1 and 3 and restore the Queuing cameras, regions and tripwires",
    description="Works from the cache, without the network. Prints the new links.")
  commands.add_parser(
    "links", parents=[common], help="Print the test links for both rounds",
    description="Print one link per scene and round.")
  return parser.parse_args(argv)


def main(argv=None):
  args = parse_args(argv)
  rest = connect(args)
  if args.command == "seed":
    restore(rest, seed_cache(args.location, args.zoom, args.west_m))
  elif args.command == "reset":
    restore(rest, read_cache())
  # Recreated scenes get new uids, so the old links stop working after seed and reset.
  print_links(rest, args.rest_url)
  return 0


if __name__ == "__main__":
  sys.exit(main())
