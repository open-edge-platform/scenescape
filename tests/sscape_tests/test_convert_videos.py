# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Regression tests for the sample video conversion script."""

import json
import os
from pathlib import Path
import re
import subprocess

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / "sample_data/demo_scenes/convert_videos.sh"
IMAGE = "linuxserver/ffmpeg:version-9.0-cli"


@pytest.fixture
def docker_stub(tmp_path, monkeypatch):
  """Record Docker calls without requiring a daemon."""
  docker = tmp_path / "docker"
  docker.write_text(
    "#!/usr/bin/env python3\n"
    "import json, os, sys\n"
    "with open(os.environ['DOCKER_LOG'], 'a', encoding='utf-8') as log:\n"
    "  log.write(json.dumps(sys.argv[1:]) + '\\n')\n"
    "if sys.argv[1] == os.environ.get('DOCKER_FAIL'):\n"
    "  sys.exit(1)\n"
  )
  docker.chmod(0o755)
  log = tmp_path / "docker.log"
  monkeypatch.setenv("DOCKER_LOG", str(log))
  monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
  return log


def test_conversion_uses_pulled_image_and_skips_existing_video(tmp_path, docker_stub):
  """Use the replacement image's entrypoint for both video locations."""
  scene = tmp_path / "sample_data/demo_scenes/Queuing/video"
  pipeline = tmp_path / "tools/pipeline_runner/video"
  scene.mkdir(parents=True)
  pipeline.mkdir(parents=True)
  (scene / "new clip.mp4").touch()
  (scene / "existing.mp4").touch()
  (scene / "existing.ts").touch()
  (pipeline / "car.mp4").touch()

  subprocess.run([str(SCRIPT)], cwd=tmp_path, check=True, capture_output=True, text=True)
  calls = [json.loads(line) for line in docker_stub.read_text().splitlines()]

  assert len(calls[0]) == 2
  assert calls[0][0] == "pull"
  assert re.fullmatch(rf"{re.escape(IMAGE)}@sha256:[0-9a-f]{{64}}", calls[0][1])
  assert len(calls) == 3
  for args in calls[1:]:
    assert args[:4] == ["run", "--rm", "-v", f"{tmp_path}:/app/data"]
    assert args[4] == calls[0][1]
    assert "--entrypoint" not in args
    assert args[args.index("-c:v") + 1] == "libx264"
    assert args[args.index("-pix_fmt") + 1] == "yuv420p"
  assert {args[-1] for args in calls[1:]} == {
    "/app/data/sample_data/demo_scenes/Queuing/video/new clip.ts",
    "/app/data/tools/pipeline_runner/video/car.ts",
  }


@pytest.mark.parametrize("failure", ["pull", "run"])
def test_conversion_propagates_docker_errors(tmp_path, docker_stub, monkeypatch, failure):
  """Stop conversion when image pulling or encoding fails."""
  scene = tmp_path / "sample_data/demo_scenes/Queuing/video"
  scene.mkdir(parents=True)
  (scene / "input.mp4").touch()
  monkeypatch.setenv("DOCKER_FAIL", failure)

  result = subprocess.run([str(SCRIPT)], cwd=tmp_path, capture_output=True, text=True)

  assert result.returncode != 0
  calls = [json.loads(line) for line in docker_stub.read_text().splitlines()]
  assert [call[0] for call in calls] == (["pull"] if failure == "pull" else ["pull", "run"])
