# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Test-only hook that makes ReID controllers overlap their first schema create call.

Mounted by tests/compose/compose.scene-reid-schema-race.yml and inert unless
REID_SCHEMA_RACE_DIR is set. Each controller records its timeline as
<REID_SCHEMA_RACE_NAME>.json in that shared directory:

  Barrier A: wait for every peer to arrive, then call AddDescriptorSet together.
  Barrier B: after the call returns, wait for every peer's call to return before
             the caller goes on to read or write the schema marker.
"""

import functools
import glob
import json
import os
import sys
import time
import traceback

BARRIER_A_TIMEOUT_S = 30
BARRIER_B_TIMEOUT_S = 10
POLL_INTERVAL_S = 0.002


def _read_timelines(race_dir):
  timelines = []
  for path in glob.glob(os.path.join(race_dir, "*.json")):
    try:
      with open(path) as handle:
        timelines.append(json.load(handle))
    except (OSError, ValueError):
      continue
  return timelines


def _install(race_dir):
  from reid.vdms_adapter import VDMSDatabase

  name = os.environ["REID_SCHEMA_RACE_NAME"]
  peers = int(os.environ.get("REID_SCHEMA_RACE_PEERS", "3"))
  original = VDMSDatabase._tryCreateSchema
  timeline = {"name": name}
  fired = []

  def write():
    tmp = os.path.join(race_dir, f".{name}.tmp")
    with open(tmp, "w") as handle:
      json.dump(timeline, handle)
    os.replace(tmp, os.path.join(race_dir, f"{name}.json"))

  def barrier(key, timeout):
    deadline = time.monotonic() + timeout
    while True:
      if sum(1 for t in _read_timelines(race_dir) if key in t) >= peers:
        return True
      if time.monotonic() >= deadline:
        return False
      time.sleep(POLL_INTERVAL_S)

  @functools.wraps(original)
  def wrapped(self, dimensions, metric):
    # Only the first attempt races; later retries must not wait on peers again.
    if fired:
      return original(self, dimensions, metric)
    fired.append(True)

    timeline["arrived"] = time.monotonic()
    write()
    timeline["barrier_a_released"] = barrier("arrived", BARRIER_A_TIMEOUT_S)
    timeline["started"] = time.monotonic()
    write()
    outcome = "error"
    try:
      created = original(self, dimensions, metric)
      outcome = "created" if created else "already exists"
      return created
    finally:
      timeline["ended"] = time.monotonic()
      timeline["outcome"] = outcome
      write()
      timeline["barrier_b_released"] = barrier("ended", BARRIER_B_TIMEOUT_S)
      write()
      print(f"reid-schema-race {json.dumps(timeline)}", flush=True)

  VDMSDatabase._tryCreateSchema = wrapped


_RACE_DIR = os.environ.get("REID_SCHEMA_RACE_DIR")
if _RACE_DIR:
  try:
    _install(_RACE_DIR)
  except Exception:
    traceback.print_exc(file=sys.stderr)
