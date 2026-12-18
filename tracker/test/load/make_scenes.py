#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""
Write the load test scene file: config/scenes.json plus NUM_CHILD_SOURCES linked children.

The children are added to the first scene as `children` links with the IDs the k6 generator
publishes as (`{CHILD_ID_PREFIX}{n}`, n = 1..N).

Usage: make_scenes.py OUTPUT_PATH NUM_CHILD_SOURCES CHILD_RETRACK(true|false)
"""

import json
import sys
from pathlib import Path

CHILD_ID_PREFIX = "load-child-"
BASE_SCENES = Path(__file__).parent / "config" / "scenes.json"


def build_scenes(num_child_sources, retrack):
  scenes = json.loads(BASE_SCENES.read_text())
  if num_child_sources > 0:
    scenes[0]["children"] = [
        {
            "uid": f"{CHILD_ID_PREFIX}{index}",
            "retrack": retrack,
            "transform": {
                "translation": [100.0 * index, 0.0, 0.0],
                "rotation": [0.0, 0.0, 0.0],
                "scale": [1.0, 1.0, 1.0],
            },
        }
        for index in range(1, num_child_sources + 1)
    ]
  return scenes


def main(argv):
  if len(argv) != 4 or argv[3] not in ("true", "false"):
    sys.exit(__doc__)
  num_child_sources = int(argv[2])
  if num_child_sources < 0:
    sys.exit("NUM_CHILD_SOURCES must be >= 0")
  scenes = build_scenes(num_child_sources, argv[3] == "true")
  Path(argv[1]).write_text(json.dumps(scenes, indent=2) + "\n")


if __name__ == "__main__":
  main(sys.argv)
