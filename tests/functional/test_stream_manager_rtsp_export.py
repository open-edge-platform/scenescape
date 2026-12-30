# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Stream Manager must ingest the Scenescape RTSP export as an NTP-synced stream.

A DLStreamer pipeline exports a looped still frame with sscape_rtsp_export; an
unmodified Stream Manager in the same stack is the conformance oracle.
"""

import time

import pytest
import requests

from tests.utils.log import get_logger
from tests.utils.profiles import STREAM_MANAGER_EXPORT
from tests.utils.spec import FuncTestSpec

log = get_logger(__name__)

SCENESCAPE_SPEC = FuncTestSpec(
  profile=STREAM_MANAGER_EXPORT,
  require_password=False,
)

CAMERA_ID = "sm-export-cam"
EXPORT_URI = f"rtsp://export-video:8555/{CAMERA_ID}"
STARTUP_TIMEOUT = 90
# The pre-fix export failed ~3 s into recording slices; stay well beyond that.
STABLE_PERIOD = 20
FAIL_TIMEOUT = 60
POLL_INTERVAL = 1.0
REQUEST_TIMEOUT = 10


@pytest.fixture
def stream_manager(_backend_type, scenescape_env):
  """Base URL of the Stream Manager REST API (v1)."""
  if _backend_type == "kubernetes":
    pytest.skip("stream_manager_export profile is Docker only")
  host, port = scenescape_env.docker.compose.port("stream-manager", 8080)
  assert port, "stream-manager port 8080 is not published"
  return f"http://{host}:{port}/v1"


@pytest.fixture
def attach(stream_manager):
  """Attach RTSP sources to Stream Manager; detach them on teardown."""
  stream_ids = []

  def _attach(source_uri):
    response = requests.post(
      f"{stream_manager}/streams",
      json={"sensor_id": CAMERA_ID, "source_uri": source_uri, "buffer_length": 60},
      timeout=REQUEST_TIMEOUT)
    assert response.status_code == 201, f"attach failed: {response.status_code} {response.text}"
    stream_ids.append(response.json()["stream_id"])
    return stream_ids[-1]

  yield _attach
  for stream_id in stream_ids:
    requests.delete(f"{stream_manager}/streams/{stream_id}", timeout=REQUEST_TIMEOUT)


def get_stream(stream_manager, stream_id):
  # GET /streams/{id} answers 422 once failed; the list always carries the state.
  response = requests.get(f"{stream_manager}/streams", timeout=REQUEST_TIMEOUT)
  response.raise_for_status()
  return next(s for s in response.json()["items"] if s["stream_id"] == stream_id)


def wait_for_state(stream_manager, stream_id, done, timeout):
  """Poll the stream until done(stream) is true or a terminal state; return the last stream."""
  deadline = time.monotonic() + timeout
  while True:
    stream = get_stream(stream_manager, stream_id)
    if done(stream) or stream["state"] == "failed" or time.monotonic() > deadline:
      return stream
    time.sleep(POLL_INTERVAL)


def is_healthy(stream):
  return stream["state"] == "buffering" and stream["sync_confidence"] == "ntp_synced"


@pytest.mark.test_name("NEX-TODO-1")
def test_stream_manager_buffers_rtsp_export(stream_manager, attach, result_recorder):
  """! Attach the exported camera stream and check that Stream Manager reaches and
  keeps state buffering with sync_confidence ntp_synced.
  @param    stream_manager   Stream Manager REST base URL.
  @param    attach           Fixture attaching a source and detaching it on teardown.
  @param    result_recorder  Fixture recording the Zephyr result.
  """
  stream_id = attach(EXPORT_URI)

  stream = wait_for_state(stream_manager, stream_id, is_healthy, STARTUP_TIMEOUT)
  log.info(f"Stream after startup: {stream}")
  assert is_healthy(stream), f"stream not healthy within {STARTUP_TIMEOUT}s: {stream}"

  deadline = time.monotonic() + STABLE_PERIOD
  while time.monotonic() < deadline:
    stream = get_stream(stream_manager, stream_id)
    assert is_healthy(stream), f"stream lost health while buffering: {stream}"
    time.sleep(POLL_INTERVAL)
  assert stream["buffer"]["held_bytes"] > 0, f"no media buffered: {stream}"
  result_recorder.success()


@pytest.mark.test_name("NEX-TODO-2")
def test_stream_manager_fails_unknown_export_mount(stream_manager, attach, result_recorder):
  """! Attach a mount path the export does not serve and check that Stream Manager
  reports state failed without ever buffering.
  @param    stream_manager   Stream Manager REST base URL.
  @param    attach           Fixture attaching a source and detaching it on teardown.
  @param    result_recorder  Fixture recording the Zephyr result.
  """
  stream_id = attach("rtsp://export-video:8555/does-not-exist")

  stream = wait_for_state(stream_manager, stream_id, lambda s: s["state"] == "buffering",
                          FAIL_TIMEOUT)
  log.info(f"Stream for unknown mount: {stream}")
  assert stream["state"] == "failed", f"expected failed stream: {stream}"
  result_recorder.success()
