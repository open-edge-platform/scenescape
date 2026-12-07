# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run Node.js harnesses that read a JSON payload from stdin and print JSON to stdout."""

import json
import subprocess


def _call(argv, payload):
  proc = subprocess.run(
    argv,
    input=json.dumps(payload),
    capture_output=True,
    text=True,
    timeout=30,
  )
  if proc.returncode != 0:
    raise RuntimeError(f"Harness exit {proc.returncode}: {proc.stderr}")
  return json.loads(proc.stdout)


def run_node(harness_path, payload):
  """Run `node <harness_path>` with the payload on stdin; return the parsed stdout."""
  return _call(["node", str(harness_path)], payload)


def run_node_source(source, payload):
  """Run inline JavaScript with `node -e`; return the parsed stdout."""
  return _call(["node", "-e", source], payload)
