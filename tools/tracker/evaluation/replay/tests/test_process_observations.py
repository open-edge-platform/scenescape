# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests of stage 1 of the observation replay, with the service session mocked."""

import json
from contextlib import contextmanager
from unittest import mock

import pytest

from harnesses.black_box_harness.observation_processor_service import (
  ObservationProcessorSession,
  ObservationProcessorSettings,
)
from replay import process_observations as stage1

SETTINGS = ObservationProcessorSettings(enabled=True, image="op:latest", mode="full")
FRAMES = [{"id": "camera1", "timestamp": "2026-11-17T15:21:09.242Z", "objects": {}},
          {"id": "camera2", "timestamp": "2026-11-17T15:21:09.242Z", "objects": {}}]


def _line(frame):
  return json.dumps({"scene_id": "scene", "camera_id": frame["id"], "timestamp": frame["timestamp"],
                     "mode": "full", "measurements": []})


@pytest.fixture(name="session")
def fixture_session(monkeypatch):
  """Replaces the service session; records the workspace the batch saw."""
  seen = {}

  @contextmanager
  def fake_session(_docker, scene_config, settings, *, broker_image, workspace, object_classes):
    seen.update(scene_config=scene_config, settings=settings, broker_image=broker_image,
                object_classes=object_classes, workspace=workspace,
                inputs=(workspace / stage1.INPUTS_FILE).read_text(encoding="utf-8"),
                client=sorted(path.name for path in (workspace / "client").iterdir()))
    yield ObservationProcessorSession(container="ctr", scene_id="scene", workspace=workspace,
                                      container_workspace="/replay")

  monkeypatch.setattr(stage1, "observation_processor_session", fake_session)
  return seen


def test_runs_the_batch_client_in_the_service_container(tmp_path, session):
  docker_client = mock.Mock()
  docker_client.execute.return_value = "\n".join(_line(frame) for frame in FRAMES) + "\n"

  lines = stage1.process_observations(FRAMES, {"name": "scene"}, SETTINGS, broker_image="broker",
                                      work_dir=tmp_path, docker_client=docker_client)

  assert [line["camera_id"] for line in lines] == ["camera1", "camera2"]
  container, command = docker_client.execute.call_args.args
  assert container == "ctr"
  assert docker_client.execute.call_args.kwargs["envs"] == {"PYTHONPATH": stage1.SERVICE_PYTHONPATH}
  assert command[:2] == ["python3", "/replay/client/batch_client.py"]
  assert command[command.index("--mode") + 1] == "full"
  assert command[command.index("--scene-id") + 1] == "scene"
  assert "--axis-aware-sizing" not in command
  assert [json.loads(line) for line in session["inputs"].splitlines()] == FRAMES
  assert session["client"] == sorted(stage1.CLIENT_FILES)
  assert session["broker_image"] == "broker"
  assert not session["workspace"].exists()


def test_fails_when_frames_are_missing(tmp_path, session):
  docker_client = mock.Mock()
  docker_client.execute.return_value = _line(FRAMES[0])

  with pytest.raises(RuntimeError, match="1 frames for 2"):
    stage1.process_observations(FRAMES, {"name": "scene"}, SETTINGS, broker_image="broker",
                                work_dir=tmp_path, docker_client=docker_client)
  assert not session["workspace"].exists()


def test_reports_a_failed_batch(tmp_path, session):
  docker_client = mock.Mock()
  docker_client.execute.side_effect = OSError("frame 3 (camera1 ...): UNAVAILABLE")

  with pytest.raises(RuntimeError, match="batch failed: frame 3"):
    stage1.process_observations(FRAMES, {"name": "scene"}, SETTINGS, broker_image="broker",
                                work_dir=tmp_path, docker_client=docker_client)
  assert not session["workspace"].exists()


def test_workspace_is_readable_by_the_container_user(tmp_path):
  count = stage1.prepare_workspace(tmp_path / "ws", iter(FRAMES))

  assert count == 2
  assert (tmp_path / "ws").stat().st_mode & 0o755 == 0o755
  assert (tmp_path / "ws" / stage1.INPUTS_FILE).stat().st_mode & 0o644 == 0o644
  for name in stage1.CLIENT_FILES:
    assert (tmp_path / "ws" / "client" / name).stat().st_mode & 0o644 == 0o644


def test_passes_axis_aware_sizing_to_the_batch_client():
  assert stage1.batch_command("/replay", "scene", "full", axis_aware_sizing=True)[-1] == "--axis-aware-sizing"
