#!/usr/bin/env python3
# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Translate Compose Make/profile args into scenescape-upgrade CLI flags."""

from pathlib import Path
import shlex
import sys


def translate(raw):
  """Convert docker compose -f/--profile tokens into upgrade CLI flags."""
  args = shlex.split(raw)
  out = []
  index = 0
  while index < len(args):
    token = args[index]
    if token in ("--profile", "-p") and index + 1 < len(args):
      out.extend(["--profile", args[index + 1]])
      index += 2
    elif token in ("-f", "--file") and index + 1 < len(args):
      out.extend(["--compose-file", args[index + 1]])
      index += 2
    else:
      index += 1
  return out


def main(argv=None):
  argv = list(sys.argv[1:] if argv is None else argv)
  profile_path = Path(argv[0]) if argv else Path(".scenescape-profile")
  fallback = argv[1] if len(argv) > 1 else ""
  raw = profile_path.read_text(encoding="utf-8") if profile_path.is_file() else fallback
  print(" ".join(shlex.quote(item) for item in translate(raw)))
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
