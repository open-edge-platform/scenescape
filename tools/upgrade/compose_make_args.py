#!/usr/bin/env python3
# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Translate Compose Make/profile args into scenescape-upgrade CLI flags."""

from pathlib import Path
import shlex
import sys


def translate(raw):
  """Convert docker compose -f/--profile/-p tokens into upgrade CLI flags.

  Docker Compose uses ``-p`` / ``--project-name`` for the project name and
  ``--profile`` for profiles. Do not treat ``-p`` as a profile.
  """
  args = shlex.split(raw)
  out = []
  index = 0
  while index < len(args):
    token = args[index]
    if token == "--profile" and index + 1 < len(args):
      out.extend(["--profile", args[index + 1]])
      index += 2
    elif token in ("-p", "--project-name") and index + 1 < len(args):
      out.extend(["--project-name", args[index + 1]])
      index += 2
    elif token in ("-f", "--file") and index + 1 < len(args):
      out.extend(["--compose-file", args[index + 1]])
      index += 2
    else:
      index += 1
  return out


def combined_compose_raw(profile_path, fallback="", demo_path=None):
  """Merge `.scenescape-profile` and `.scenescape-demo` Compose tokens."""
  profile_path = Path(profile_path)
  demo_path = Path(demo_path) if demo_path is not None else Path(".scenescape-demo")
  parts = []
  if profile_path.is_file():
    parts.append(profile_path.read_text(encoding="utf-8"))
  elif fallback:
    parts.append(fallback)
  if demo_path.is_file():
    demo_raw = demo_path.read_text(encoding="utf-8").strip()
    if demo_raw == "mlops-flow":
      raise ValueError(
        "deployment uses make demo-mlops-flow; stop it with "
        "make demo-mlops-flow-close before upgrading")
    # Demo video sources share the Compose project with core services. Upgrade
    # cutover must recreate them; otherwise `--remove-orphans` drops mediaserver
    # / camera publishers and operators need a manual `make video-source-up`.
    parts.append(demo_raw)
  return " ".join(parts)


def main(argv=None):
  argv = list(sys.argv[1:] if argv is None else argv)
  profile_path = Path(argv[0]) if argv else Path(".scenescape-profile")
  fallback = argv[1] if len(argv) > 1 else ""
  demo_path = Path(argv[2]) if len(argv) > 2 else Path(".scenescape-demo")
  raw = combined_compose_raw(profile_path, fallback, demo_path)
  print(" ".join(shlex.quote(item) for item in translate(raw)))
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
