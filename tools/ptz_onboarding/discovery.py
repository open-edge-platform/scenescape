# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Find a sampled tag-visible rectangle without exceeding operator-approved limits."""

import copy
import math
from itertools import product

import numpy as np

from config import load_config, write_json
from devices import CalibrationRejected, Camera, Manager, Tags, TagCoverageError


def grid(motion, steps):
  """Include the exact home and backlash approach coordinates in the probe grid."""
  result = []
  for i, axis in enumerate(("pan", "tilt")):
    home = motion["home"][i]
    sign = 1 if motion["approach"][i] == "decreasing" else -1
    before = home + sign * motion["approach_offset"][i]
    values = np.linspace(*motion[f"{axis}_range"], steps).tolist()
    result.append(sorted(set([*values, home, before])))
  return result


def select_rectangle(pans, tilts, observations, motion):
  """Choose the largest fully sampled rectangle including home."""
  usable = {(s["requested_pan"], s["requested_tilt"]) for s in observations if s["usable"]}
  # The approach point is only passed through, so it needs no tag visibility.
  required = [[values.index(motion["home"][i])] * 2 for i, values in enumerate((pans, tilts))]
  candidates = []
  for xs, ys in product(_intervals(pans, required[0]), _intervals(tilts, required[1])):
    if all((x, y) in usable for x in xs for y in ys):
      area = (xs[-1] - xs[0]) * (ys[-1] - ys[0])
      candidates.append((area, len(xs) * len(ys), xs, ys))
  if not candidates:
    raise ValueError("No sampled 3x3 tag-visible rectangle includes home. Add tags around "
                     "the home view, check they are in the scene map, or choose another home.")
  _, _, xs, ys = max(candidates)
  return xs, ys


def report(observations, xs, ys):
  """Tell the operator which parts of their limits could not be measured, and why."""
  rejected = [s for s in observations if not s["usable"]]
  print(f"Measurement area: pan {xs[0]:.4f}..{xs[-1]:.4f}, tilt {ys[0]:.4f}..{ys[-1]:.4f} "
        f"({len(observations) - len(rejected)} of {len(observations)} positions had enough tags).")
  if not rejected:
    return
  pans = sorted({s["requested_pan"] for s in rejected})
  tilts = sorted({s["requested_tilt"] for s in rejected})
  print(f"WARNING: {len(rejected)} positions inside your limits had too few usable tags "
        f"(pan {pans[0]:.4f}..{pans[-1]:.4f}, tilt {tilts[0]:.4f}..{tilts[-1]:.4f}); see "
        "coverage.json. Your limits are unchanged, but accuracy there is not measured.\n"
        "  To measure there: place more tags visible from those directions, make sure every "
        "visible tag is in the scene map, improve lighting, then run discover again.")


def _intervals(values, required):
  return [values[left:right + 1]
          for left in range(required[0] + 1)
          for right in range(max(left + 2, required[1]), len(values))]


def discover(config, output_dir, steps):
  """Probe a bounded grid, report rejected views and write a separate proposed config."""
  directory = output_dir
  if directory.exists():
    raise FileExistsError(f"{directory} already exists; choose a new --output-dir")
  Manager(config).camera(config["camera_uid"])
  camera, tags = Camera(config), Tags(config)
  directory.mkdir(mode=0o700)
  motion = config["motion"]
  pans, tilts = grid(motion, steps)
  observations = []
  resolution = None
  try:
    camera.home()
    # Fail before exploring if the starting reference has no usable tags.
    initial = tags.collect()
    resolution = initial["resolution"]
    for tilt in tilts:
      for pan in pans:
        actual = camera.move(pan, tilt)
        observation = {"requested_pan": pan, "requested_tilt": tilt, "actual": actual}
        try:
          stop = tags.collect()
        except (TagCoverageError, CalibrationRejected) as error:
          observation.update(usable=False, reason=str(error))
          print(f"pan={pan:.6f} tilt={tilt:.6f}: REJECTED: {error}", flush=True)
        else:
          if stop["resolution"] != resolution:
            raise ValueError("Calibration stream resolution changed during coverage discovery")
          observation.update(usable=True, points=len(stop["points_2d"]))
          print(f"pan={pan:.6f} tilt={tilt:.6f}: {observation['points']} matched points", flush=True)
        observations.append(observation)
  finally:
    try:
      camera.home()
    finally:
      write_json(directory / "coverage.json", {
        "camera_uid": config["camera_uid"], "pans": pans, "tilts": tilts,
        "home": motion["home"], "observations": observations})
  xs, ys = select_rectangle(pans, tilts, observations, motion)
  report(observations, xs, ys)
  proposed = copy.deepcopy(config)
  selected = proposed["motion"]
  for i, (axis, values) in enumerate((("pan", xs), ("tilt", ys))):
    home = motion["home"][i]
    selected[f"lens_{axis}"] = values
    low, high = motion[f"{axis}_range"]
    offsets = []
    for value in values:
      offset = value - home
      if not low <= home + offset <= high:
        # Subtraction followed by addition can round an endpoint outside its limit.
        offset = math.nextafter(offset, 0.0)
      offsets.append(offset)
    selected[f"{axis}_path"] = [0, *offsets, *reversed(offsets), 0]
  path = directory / "camera.discovered.json"
  write_json(path, proposed)
  load_config(path)
  print(f"Review {path} before onboarding. Safe limits are unchanged; "
        "only sampled grid points are proven tag-visible, not the area between them.")
