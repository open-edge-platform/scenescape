# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Stage 1 of the observation replay: camera frames through the observation processor service.

Runs the service alone (``observation_processor_session()``: mock Manager, broker, service),
copies the frames and ``client/`` into its read-only workspace and runs
``client/batch_client.py`` inside the container, which answers with one canonical
observation-data line per frame (tracker/schema/observation-data.schema.json).
"""

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence

from python_on_whales import docker

from harnesses.black_box_harness.observation_processor_service import (
  OBSERVATION_PROCESSOR_PORT,
  ObservationProcessorSettings,
  observation_processor_session,
)

CLIENT_DIR = Path(__file__).parent / "client"
CLIENT_FILES = ("batch_client.py", "observation_data.py")
INPUTS_FILE = "inputs.jsonl"
# Working directory of the service image, which holds its observation_processor package; a script run
# from the workspace has only its own directory on sys.path.
SERVICE_PYTHONPATH = "/app"


def prepare_workspace(workspace: Path, frames: Iterable[Dict[str, Any]]) -> int:
  """Write the frames and the client into *workspace*, readable by the container user.

  Returns:
    Number of frames.
  """
  workspace.mkdir(parents=True, exist_ok=True)
  workspace.chmod(0o755)
  client = workspace / "client"
  client.mkdir(exist_ok=True)
  client.chmod(0o755)
  for name in CLIENT_FILES:
    shutil.copy(CLIENT_DIR / name, client / name)
    (client / name).chmod(0o644)
  count = 0
  inputs = workspace / INPUTS_FILE
  with open(inputs, "w", encoding="utf-8") as stream:
    for frame in frames:
      stream.write(json.dumps(frame, separators=(",", ":")) + "\n")
      count += 1
  inputs.chmod(0o644)
  return count


def batch_command(container_workspace: str, scene_id: str, mode: str,
                  axis_aware_sizing: bool = False) -> List[str]:
  """Command that runs the batch client in the service container."""
  return [
    "python3", f"{container_workspace}/client/batch_client.py",
    "--input", f"{container_workspace}/{INPUTS_FILE}",
    "--scene-id", scene_id,
    "--mode", mode,
    "--target", f"localhost:{OBSERVATION_PROCESSOR_PORT}",
  ] + (["--axis-aware-sizing"] if axis_aware_sizing else [])


def parse_observation_lines(text: str, expected: int) -> List[Dict[str, Any]]:
  """Observation-data lines printed by the batch client.

  Raises:
    RuntimeError: If the client did not answer with one line per frame.
  """
  lines = [json.loads(line) for line in (text or "").splitlines() if line.strip()]
  if len(lines) != expected:
    raise RuntimeError(f"observation processor batch returned {len(lines)} frames for {expected}")
  return lines


def process_observations(
    frames: Iterable[Dict[str, Any]],
    scene_config: Dict[str, Any],
    settings: ObservationProcessorSettings,
    *,
    broker_image: str,
    work_dir: Path,
    object_classes: Sequence[Dict[str, Any]] = (),
    axis_aware_sizing: bool = False,
    docker_client=docker,
) -> List[Dict[str, Any]]:
  """Canonical observation data of *frames* (camera-data dicts), in frame order.

  The service runs in ``settings.mode`` with the diagnostics on; *axis_aware_sizing* sets that
  request field on every detection (the Tracker Service leaves it unset).  *work_dir* must be
  mountable by Docker (e.g. under the home directory for snap Docker); a temporary
  workspace below it is removed afterwards.

  Raises:
    ValueError:   If the observation processor is disabled in *settings*.
    RuntimeError: If the service is not SERVING or the batch fails (the client's error
                  names the frame).
  """
  work_dir = Path(work_dir)
  work_dir.mkdir(parents=True, exist_ok=True)
  workspace = Path(tempfile.mkdtemp(prefix="observation_processor_", dir=work_dir))
  try:
    count = prepare_workspace(workspace, frames)
    with observation_processor_session(
        docker_client, scene_config, settings, broker_image=broker_image,
        workspace=workspace, object_classes=object_classes) as session:
      sizing = ", axis-aware sizing" if axis_aware_sizing else ""
      print(f"[ObservationProcessor] Processing {count} frames ({settings.mode}{sizing})")
      try:
        output = docker_client.execute(
          session.container,
          batch_command(session.container_workspace, session.scene_id, settings.mode, axis_aware_sizing),
          envs={"PYTHONPATH": SERVICE_PYTHONPATH})
      except Exception as exc:
        raise RuntimeError(f"observation processor batch failed: {exc}") from exc
    return parse_observation_lines(output, count)
  finally:
    shutil.rmtree(workspace, ignore_errors=True)
