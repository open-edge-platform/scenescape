# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The Tripwires-tab "in the selection" rule (JS) must match the server's tripwire_overlaps_bounds."""

import itertools
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from manager import osm_tripwire

REPO_ROOT = Path(__file__).resolve().parents[3]
GEOMETRY_JS = REPO_ROOT / "manager" / "backend" / "manager" / "static" / "js" / "regions" / "polygon-geometry.js"
NODE = shutil.which("node")
REQUIRED = os.environ.get("CI", "").strip().lower() in ("1", "true", "yes")

BOX = {"minX": 0, "minY": 0, "maxX": 10, "maxY": 10}
COORDS = (-5, 0, 5, 10, 15)
# Every segment between two grid points: inside, crossing, touching a corner or edge, outside, parallel
SEGMENTS = [
  (list(a), list(b)) for a, b in itertools.product(itertools.product(COORDS, COORDS), repeat=2)
  if a != b
]


def _js_results():
  script = (
    f"import {{ segmentIntersectsBox }} from {json.dumps(GEOMETRY_JS.as_uri())};"
    f"const box = {json.dumps(BOX)};"
    f"const segments = {json.dumps(SEGMENTS)};"
    "console.log(JSON.stringify(segments.map(([a, b]) => segmentIntersectsBox(a, b, box))));"
  )
  output = subprocess.run(
    [NODE, "--input-type=module", "-e", script], capture_output=True, text=True, check=True)
  return json.loads(output.stdout)


def test_js_selection_rule_matches_server_bounds_rule():
  if NODE is None:
    if REQUIRED:
      pytest.fail("Node.js is required for the tripwire selection JS test in CI")
    pytest.skip("Node.js not found")

  js = _js_results()

  expected = [osm_tripwire.tripwire_overlaps_bounds(segment, BOX) for segment in SEGMENTS]
  mismatches = [s for s, a, b in zip(SEGMENTS, js, expected) if a != b]
  assert mismatches == []
  assert any(expected) and not all(expected)
