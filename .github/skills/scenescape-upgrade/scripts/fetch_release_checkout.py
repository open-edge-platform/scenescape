#!/usr/bin/env python3
# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Fetch a SceneScape release checkout that contains upgrade tooling.

The published skill does not vendor tools/upgrade. For each adjacent hop, fetch
that hop's *target* release so the CLI and compatibility.json match the release
being applied. Reuse cached checkouts when present and valid.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys


DEFAULT_REPO = "https://github.com/open-edge-platform/scenescape.git"
REQUIRED_RELATIVE = Path("tools/upgrade/scenescape-upgrade")


def default_cache_root() -> Path:
  xdg = os.environ.get("XDG_CACHE_HOME")
  if xdg:
    return Path(xdg) / "scenescape-upgrade" / "releases"
  return Path.home() / ".cache" / "scenescape-upgrade" / "releases"


def resolve_git_ref(version: str) -> str:
  """Map a SceneScape version string to a git ref to fetch.

  Prefer an exact release tag. Development targets that are not tagged use main.
  """
  if version.endswith("-dev") or version in {"main", "origin/main"}:
    return "main"
  return version


def checkout_is_valid(root: Path) -> bool:
  return (root / REQUIRED_RELATIVE).is_file()


def run(command: list[str], **kwargs) -> None:
  subprocess.run(command, check=True, **kwargs)


def fetch_release(version: str, output_dir: Path, repo: str, force: bool) -> Path:
  output_dir = output_dir.resolve()
  marker = output_dir / ".scenescape-upgrade-ref"
  git_ref = resolve_git_ref(version)

  if output_dir.exists() and checkout_is_valid(output_dir) and not force:
    if marker.is_file() and marker.read_text(encoding="utf-8").strip() == git_ref:
      print(str(output_dir))
      return output_dir
    # Valid tooling present but ref unknown/mismatched — reuse only on exact match.
    if marker.is_file():
      force = True

  if output_dir.exists() and force:
    shutil.rmtree(output_dir)

  if output_dir.exists() and not checkout_is_valid(output_dir):
    shutil.rmtree(output_dir)

  output_dir.parent.mkdir(parents=True, exist_ok=True)
  tmp = output_dir.parent / f".tmp-{output_dir.name}"
  if tmp.exists():
    shutil.rmtree(tmp)

  try:
    run([
      "git", "clone", "--filter=blob:none", "--depth", "1",
      "--branch", git_ref, repo, str(tmp),
    ])
    if not checkout_is_valid(tmp):
      raise SystemExit(
        f"Fetched ref {git_ref!r} is missing {REQUIRED_RELATIVE.as_posix()}")
    tmp.rename(output_dir)
    marker.write_text(git_ref + "\n", encoding="utf-8")
  except Exception:
    if tmp.exists():
      shutil.rmtree(tmp, ignore_errors=True)
    raise

  print(str(output_dir))
  return output_dir


def build_parser() -> argparse.ArgumentParser:
  parser = argparse.ArgumentParser(
    description="Fetch a SceneScape release checkout for upgrade tooling")
  parser.add_argument(
    "--version", required=True,
    help="Target release version for this hop (e.g. 2026.3.0 or 2027.0.0-dev)")
  parser.add_argument(
    "--output-dir", type=Path,
    help="Checkout directory (default: cache root / <version>)")
  parser.add_argument(
    "--cache-root", type=Path, default=None,
    help="Parent cache directory for default output paths")
  parser.add_argument(
    "--repo", default=DEFAULT_REPO,
    help="Git remote URL for SceneScape")
  parser.add_argument(
    "--force", action="store_true",
    help="Delete and re-fetch even when a valid cache exists")
  return parser


def main(argv: list[str] | None = None) -> int:
  args = build_parser().parse_args(argv)
  cache_root = args.cache_root or default_cache_root()
  output_dir = args.output_dir or (cache_root / args.version)
  fetch_release(args.version, output_dir, args.repo, args.force)
  return 0


if __name__ == "__main__":
  sys.exit(main())
