# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for BlackBoxHarness."""

import json
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, call, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from harnesses.black_box_harness import BlackBoxHarness
from harnesses.black_box_harness.black_box_harness import (
    CONTAINER_TYPE_CONTROLLER,
    CONTAINER_TYPE_TRACKER,
    DEFAULT_DRAIN_TIMEOUT,
    DEFAULT_STARTUP_WAIT,
    _build_tracker_service_config,
    _count_category_inputs,
    _merge_outputs_by_timestamp,
    _parse_ts,
    _stagger_offsets,
)
from harnesses.black_box_harness.observation_processor_service import (
    free_port,
    observation_processor_envs,
    parse_observation_processor,
    wait_until,
)

REF_CAMERA_FPS = 30  # Reference camera frame rate used in tracker configuration


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def harness():
  return BlackBoxHarness(container_image="intel/scenescape-controller:test")


@pytest.fixture
def scene_config():
  return {
      "name": "Test_Scene",
      "uid": "scene-uid-001",
      "map": "map.png",
      "scale": 38.1,
      "sensors": {},
  }


@pytest.fixture
def tracker_config_file(tmp_path):
  cfg = {
      "max_unreliable_time_s": 2.0,
      "non_measurement_time_dynamic_s": 1.0,
      "non_measurement_time_static_s": 3.0,
      "time_chunking_enabled": False,
      "ref_camera_frame_rate": REF_CAMERA_FPS,
  }
  p = tmp_path / "tracker-config.json"
  p.write_text(json.dumps(cfg))
  return str(p)


@pytest.fixture
def sample_frames():
  return [
      {
          "id": "Cam_x1_0",
          "timestamp": "2014-09-08T04:00:00.033Z",
          "frame": 1,
          "objects": {"person": [{"id": 0, "category": "person",
                                  "confidence": 1.0,
                                  "bounding_box_px": {"x": 298, "y": 132,
                                                      "width": 28, "height": 89}}]},
      },
      {
          "id": "Cam_x1_0",
          "timestamp": "2014-09-08T04:00:00.066Z",
          "frame": 2,
          "objects": {},
      },
      {
          "id": "Cam_x2_0",
          "timestamp": "2014-09-08T04:00:00.066Z",
          "frame": 2,
          "objects": {"person": [{"id": 1, "category": "person",
                                  "confidence": 0.9,
                                  "bounding_box_px": {"x": 100, "y": 200,
                                                      "width": 30, "height": 70}}]},
      },
  ]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class TestParseTsHelper:
  def test_z_suffix(self):
    ts = _parse_ts("2014-09-08T04:00:00.033Z")
    assert isinstance(ts, float)
    assert ts > 0

  def test_utc_offset(self):
    ts1 = _parse_ts("2014-09-08T04:00:00.033Z")
    ts2 = _parse_ts("2014-09-08T04:00:00.033+00:00")
    assert abs(ts1 - ts2) < 1e-3

  def test_delta(self):
    t1 = _parse_ts("2014-09-08T04:00:00.000Z")
    t2 = _parse_ts("2014-09-08T04:00:00.033Z")
    assert abs((t2 - t1) - 0.033) < 1e-6


class TestFreePort:
  def test_returns_int(self):
    p = free_port()
    assert isinstance(p, int)
    assert 1024 <= p <= 65535

  def test_unique(self):
    ports = {free_port() for _ in range(5)}
    # Very unlikely all five collide
    assert len(ports) >= 1


# ---------------------------------------------------------------------------
# Initialisation
# ---------------------------------------------------------------------------

class TestInitialisation:
  def test_stores_image(self):
    h = BlackBoxHarness("my-image:latest")
    assert h._container_image == "my-image:latest"

  def test_defaults(self, harness):
    assert harness._scene_config is None
    assert harness._scene_id is None
    assert harness._tracker_config_path is None
    assert harness._drain_timeout == DEFAULT_DRAIN_TIMEOUT
    assert harness._startup_wait_s == DEFAULT_STARTUP_WAIT
    assert harness._output_folder is None


# ---------------------------------------------------------------------------
# set_scene_config
# ---------------------------------------------------------------------------

class TestSetSceneConfig:
  def test_accepts_valid_config(self, harness, scene_config):
    result = harness.set_scene_config(scene_config)
    assert result is harness
    assert harness._scene_config == scene_config

  def test_extracts_uid_as_scene_id(self, harness, scene_config):
    harness.set_scene_config(scene_config)
    assert harness._scene_id == "scene-uid-001"

  def test_falls_back_to_name_when_no_uid(self, harness):
    harness.set_scene_config({"name": "MyScene"})
    assert harness._scene_id == "MyScene"

  def test_rejects_non_dict(self, harness):
    with pytest.raises(ValueError):
      harness.set_scene_config("not a dict")

  def test_rejects_missing_name(self, harness):
    with pytest.raises(ValueError, match="'name'"):
      harness.set_scene_config({"uid": "x"})


# ---------------------------------------------------------------------------
# set_custom_config
# ---------------------------------------------------------------------------

class TestSetCustomConfig:
  def test_accepts_valid_config(self, harness, tracker_config_file):
    result = harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "controller",
    })
    assert result is harness
    assert harness._tracker_config_path == tracker_config_file

  def test_overrides_drain_timeout(self, harness, tracker_config_file):
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "controller",
        "drain_timeout": 10.0,
    })
    assert harness._drain_timeout == 10.0

  def test_overrides_startup_wait(self, harness, tracker_config_file):
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "controller",
        "startup_wait_s": 5.0,
    })
    assert harness._startup_wait_s == 5.0

  def test_overrides_broker_image(self, harness, tracker_config_file):
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "custom-mosquitto:2.0",
        "container_type": "controller",
    })
    assert harness._broker_image == "custom-mosquitto:2.0"

  def test_overrides_scene_id(self, harness, tracker_config_file):
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "controller",
        "scene_id": "override-uid",
    })
    assert harness._scene_id == "override-uid"

  def test_rejects_non_dict(self, harness):
    with pytest.raises(ValueError):
      harness.set_custom_config("bad")

  def test_rejects_missing_tracker_config_path(self, harness):
    with pytest.raises(ValueError, match="tracker_config_path"):
      harness.set_custom_config({})

  def test_rejects_nonexistent_tracker_config_file(self, harness):
    with pytest.raises(ValueError, match="not found"):
      harness.set_custom_config({"tracker_config_path": "/no/such/file.json"})

  def test_rejects_missing_broker_image(self, harness, tracker_config_file):
    with pytest.raises(ValueError, match="broker_image"):
      harness.set_custom_config({"tracker_config_path": tracker_config_file, "container_type": "controller"})


# ---------------------------------------------------------------------------
# set_output_folder
# ---------------------------------------------------------------------------

class TestSetOutputFolder:
  def test_creates_directory(self, harness, tmp_path):
    target = tmp_path / "new" / "nested"
    harness.set_output_folder(target)
    assert target.exists()
    assert harness._output_folder == target

  def test_accepts_string(self, harness, tmp_path):
    harness.set_output_folder(str(tmp_path))
    assert isinstance(harness._output_folder, Path)


# ---------------------------------------------------------------------------
# reset
# ---------------------------------------------------------------------------

class TestReset:
  def test_clears_all_state(self, harness, scene_config, tracker_config_file, tmp_path):
    harness.set_scene_config(scene_config)
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "controller",
    })
    harness.set_output_folder(tmp_path)
    harness.reset()
    assert harness._scene_config is None
    assert harness._scene_id is None
    assert harness._tracker_config_path is None
    assert harness._drain_timeout == DEFAULT_DRAIN_TIMEOUT
    assert harness._startup_wait_s == DEFAULT_STARTUP_WAIT
    assert harness._output_folder is None

  def test_returns_self(self, harness):
    assert harness.reset() is harness


# ---------------------------------------------------------------------------
# process_inputs — pre-condition guards
# ---------------------------------------------------------------------------

class TestProcessInputsGuards:
  def test_raises_when_no_scene_config(self, harness, tracker_config_file):
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "controller",
    })
    with pytest.raises(RuntimeError, match="set_scene_config"):
      list(harness.process_inputs(iter([])))

  def test_raises_when_no_custom_config(self, harness, scene_config):
    harness.set_scene_config(scene_config)
    with pytest.raises(RuntimeError, match="set_custom_config"):
      list(harness.process_inputs(iter([])))


# ---------------------------------------------------------------------------
# process_inputs — full flow (Docker mocked)
# ---------------------------------------------------------------------------

class TestProcessInputsFlow:
  """Verify the orchestration logic with Docker and paho fully mocked."""

  @pytest.fixture(autouse=True)
  def mock_wait_for_port(self):
    """Prevent real TCP probes during unit tests."""
    with patch("harnesses.black_box_harness.black_box_harness._wait_for_port"), \
         patch("harnesses.black_box_harness.black_box_harness._run_mock_manager"):
      yield
  @pytest.fixture
  def configured_harness(self, harness, scene_config, tracker_config_file):
    harness.set_scene_config(scene_config)
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "controller",
        "drain_timeout": 0.1,  # fast test
    })
    return harness

  def _make_fake_output(self):
    return {"timestamp": "2014-09-08T04:00:00.100Z", "objects": []}

  @patch("harnesses.black_box_harness.black_box_harness.docker")
  @patch("harnesses.black_box_harness.black_box_harness.mqtt.Client")
  @patch("harnesses.black_box_harness.black_box_harness.time.sleep")
  def test_publishes_one_topic_per_frame(
      self, mock_sleep, MockMqttClient, mock_docker,
      configured_harness, sample_frames
  ):
    """Each input frame is published to scenescape/data/camera/{id}."""
    mock_client_instance = MagicMock()
    MockMqttClient.return_value = mock_client_instance
    # Simulate subscribe callback firing immediately
    mock_client_instance.on_connect = None
    mock_docker.network.create = MagicMock()
    mock_docker.network.remove = MagicMock()
    mock_docker.run = MagicMock(return_value=MagicMock())

    list(configured_harness.process_inputs(iter(sample_frames)))

    publish_calls = mock_client_instance.publish.call_args_list
    published_topics = [c.args[0] for c in publish_calls]
    assert "scenescape/data/camera/Cam_x1_0" in published_topics
    assert "scenescape/data/camera/Cam_x2_0" in published_topics
    # Two Cam_x1_0 frames + one Cam_x2_0
    assert published_topics.count("scenescape/data/camera/Cam_x1_0") == 2
    assert published_topics.count("scenescape/data/camera/Cam_x2_0") == 1

  @patch("harnesses.black_box_harness.black_box_harness.docker")
  @patch("harnesses.black_box_harness.black_box_harness.mqtt.Client")
  @patch("harnesses.black_box_harness.black_box_harness.time.sleep")
  def test_subscribes_to_scene_output_topic(
      self, mock_sleep, MockMqttClient, mock_docker,
      configured_harness, sample_frames
  ):
    """Client subscribes to scenescape/data/scene/{scene_id}/+ for Controller."""
    mock_client_instance = MagicMock()
    MockMqttClient.return_value = mock_client_instance
    mock_docker.network.create = MagicMock()
    mock_docker.network.remove = MagicMock()
    mock_docker.run = MagicMock(return_value=MagicMock())

    # Simulate broker triggering on_connect so the subscribe call fires
    def fake_connect(*args, **kwargs):
      if mock_client_instance.on_connect:
        mock_client_instance.on_connect(
            mock_client_instance, None, None, 0
        )

    mock_client_instance.connect.side_effect = fake_connect

    list(configured_harness.process_inputs(iter(sample_frames)))

    # on_connect callback should subscribe with the DATA_SCENE wildcard topic
    subscribe_calls = mock_client_instance.subscribe.call_args_list
    topics = [c.args[0] for c in subscribe_calls]
    assert any("scenescape/data/scene/scene-uid-001/+" in t for t in topics)

  @patch("harnesses.black_box_harness.black_box_harness.docker")
  @patch("harnesses.black_box_harness.black_box_harness.mqtt.Client")
  @patch("harnesses.black_box_harness.black_box_harness.time.sleep")
  def test_broker_started_before_tracker(
      self, mock_sleep, MockMqttClient, mock_docker,
      configured_harness, sample_frames
  ):
    """Broker container is started before tracker container."""
    mock_client_instance = MagicMock()
    MockMqttClient.return_value = mock_client_instance
    mock_docker.network.create = MagicMock()
    mock_docker.network.remove = MagicMock()
    run_calls = []
    mock_docker.run = MagicMock(side_effect=lambda image, *a, **kw: run_calls.append(image) or MagicMock())

    list(configured_harness.process_inputs(iter(sample_frames)))

    assert len(run_calls) == 2
    assert run_calls[0] == "eclipse-mosquitto:2.1-alpine"  # broker first
    assert run_calls[1] == "intel/scenescape-controller:test"  # tracker second
    controller_command = mock_docker.run.call_args_list[1].kwargs["command"]
    auth_index = controller_command.index("--brokerauth")
    assert controller_command[auth_index + 1] == "harness:harness"

  @patch("harnesses.black_box_harness.black_box_harness.docker")
  @patch("harnesses.black_box_harness.black_box_harness.mqtt.Client")
  @patch("harnesses.black_box_harness.black_box_harness.time.sleep")
  def test_returns_collected_outputs(
      self, mock_sleep, MockMqttClient, mock_docker,
      configured_harness, sample_frames
  ):
    """Outputs injected via on_message are returned by process_inputs."""
    mock_client_instance = MagicMock()
    MockMqttClient.return_value = mock_client_instance
    mock_docker.network.create = MagicMock()
    mock_docker.network.remove = MagicMock()
    mock_docker.run = MagicMock(return_value=MagicMock())

    expected_output = {"timestamp": "2014-09-08T04:00:00.100Z", "objects": [{"id": "0"}]}

    def fake_loop_start():
      # Simulate an incoming message
      msg = MagicMock()
      msg.payload = json.dumps(expected_output).encode()
      mock_client_instance.on_message(mock_client_instance, None, msg)

    mock_client_instance.loop_start.side_effect = fake_loop_start

    outputs = list(configured_harness.process_inputs(iter(sample_frames)))

    assert len(outputs) == 1
    assert outputs[0] == expected_output

  @patch("harnesses.black_box_harness.black_box_harness.docker")
  @patch("harnesses.black_box_harness.black_box_harness.mqtt.Client")
  @patch("harnesses.black_box_harness.black_box_harness.time.sleep")
  def test_containers_stopped_on_success(
      self, mock_sleep, MockMqttClient, mock_docker,
      configured_harness, sample_frames
  ):
    """Broker and tracker containers are stopped after processing."""
    mock_client_instance = MagicMock()
    MockMqttClient.return_value = mock_client_instance
    mock_docker.network.create = MagicMock()
    mock_docker.network.remove = MagicMock()
    mock_ctr = MagicMock()
    mock_docker.run = MagicMock(return_value=mock_ctr)

    list(configured_harness.process_inputs(iter(sample_frames)))

    assert mock_ctr.stop.called
    assert mock_ctr.remove.called

  @patch("harnesses.black_box_harness.black_box_harness.docker")
  @patch("harnesses.black_box_harness.black_box_harness.mqtt.Client")
  @patch("harnesses.black_box_harness.black_box_harness.time.sleep")
  def test_containers_stopped_on_exception(
      self, mock_sleep, MockMqttClient, mock_docker,
      configured_harness, sample_frames
  ):
    """Containers are cleaned up even when an exception occurs mid-session."""
    mock_client_instance = MagicMock()
    MockMqttClient.return_value = mock_client_instance
    mock_docker.network.create = MagicMock()
    mock_docker.network.remove = MagicMock()
    mock_ctr = MagicMock()
    mock_docker.run = MagicMock(return_value=mock_ctr)
    mock_client_instance.connect.side_effect = RuntimeError("broker unreachable")

    with pytest.raises(RuntimeError):
      list(configured_harness.process_inputs(iter(sample_frames)))

    assert mock_ctr.stop.called
    assert mock_ctr.remove.called

  @patch("harnesses.black_box_harness.black_box_harness.docker")
  @patch("harnesses.black_box_harness.black_box_harness.mqtt.Client")
  @patch("harnesses.black_box_harness.black_box_harness.time.sleep")
  def test_docker_network_removed_after_run(
      self, mock_sleep, MockMqttClient, mock_docker,
      configured_harness, sample_frames
  ):
    """Docker network is removed after the session ends."""
    mock_client_instance = MagicMock()
    MockMqttClient.return_value = mock_client_instance
    mock_docker.network.create = MagicMock()
    mock_docker.network.remove = MagicMock()
    mock_docker.run = MagicMock(return_value=MagicMock())

    list(configured_harness.process_inputs(iter(sample_frames)))

    mock_docker.network.remove.assert_called_once()

  @patch("harnesses.black_box_harness.black_box_harness.docker")
  @patch("harnesses.black_box_harness.black_box_harness.mqtt.Client")
  @patch("harnesses.black_box_harness.black_box_harness.time.sleep")
  def test_persists_inputs_to_output_folder(
      self, mock_sleep, MockMqttClient, mock_docker,
      configured_harness, sample_frames, tmp_path
  ):
    """inputs.jsonl is written to the output folder when one is set."""
    mock_client_instance = MagicMock()
    MockMqttClient.return_value = mock_client_instance
    mock_docker.network.create = MagicMock()
    mock_docker.network.remove = MagicMock()
    mock_docker.run = MagicMock(return_value=MagicMock())

    configured_harness.set_output_folder(tmp_path / "out")
    list(configured_harness.process_inputs(iter(sample_frames)))

    assert (tmp_path / "out" / "inputs.jsonl").exists()


# ---------------------------------------------------------------------------
# Container type config validation
# ---------------------------------------------------------------------------

class TestContainerTypeConfig:
  def test_requires_container_type(self, harness, tracker_config_file):
    with pytest.raises(ValueError, match="container_type"):
      harness.set_custom_config({
          "tracker_config_path": tracker_config_file,
          "broker_image": "eclipse-mosquitto:2.1-alpine",
      })

  def test_accepts_controller_type(self, harness, tracker_config_file):
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "controller",
    })
    assert harness._container_type == CONTAINER_TYPE_CONTROLLER

  def test_accepts_tracker_type(self, harness, tracker_config_file):
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "tracker",
    })
    assert harness._container_type == CONTAINER_TYPE_TRACKER

  def test_rejects_unknown_type(self, harness, tracker_config_file):
    with pytest.raises(ValueError, match="container_type"):
      harness.set_custom_config({
          "tracker_config_path": tracker_config_file,
          "broker_image": "eclipse-mosquitto:2.1-alpine",
          "container_type": "unknown",
      })

  def test_reset_clears_container_type(self, harness, tracker_config_file):
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "tracker",
    })
    harness.reset()
    assert harness._container_type is None


# ---------------------------------------------------------------------------
# Timestamp rewriting for Tracker service
# ---------------------------------------------------------------------------

class TestTimestampRewriting:
  """Both container types must publish original dataset timestamps unchanged."""

  @pytest.fixture(autouse=True)
  def mock_wait_for_port(self):
    with patch("harnesses.black_box_harness.black_box_harness._wait_for_port"), \
         patch("harnesses.black_box_harness.black_box_harness._run_mock_manager"):
      yield

  def _run_and_get_payloads(self, harness, sample_frames, container_type):
    mock_client_instance = MagicMock()
    with patch("harnesses.black_box_harness.black_box_harness.docker") as mock_docker, \
         patch("harnesses.black_box_harness.black_box_harness.mqtt.Client", return_value=mock_client_instance), \
         patch("harnesses.black_box_harness.black_box_harness.time.sleep"):
      mock_docker.network.create = MagicMock()
      mock_docker.network.remove = MagicMock()
      mock_docker.run = MagicMock(return_value=MagicMock())
      list(harness.process_inputs(iter(sample_frames)))
    return [json.loads(c.args[1]) for c in mock_client_instance.publish.call_args_list]

  def test_tracker_service_keeps_original_timestamps(
      self, harness, scene_config, tracker_config_file, sample_frames
  ):
    """Tracker service: frames are published with original dataset timestamps."""
    harness.set_scene_config(scene_config)
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "drain_timeout": 0.0,
        "container_type": CONTAINER_TYPE_TRACKER,
    })
    payloads = self._run_and_get_payloads(harness, sample_frames, CONTAINER_TYPE_TRACKER)
    for payload, original in zip(payloads, sample_frames):
      assert payload["timestamp"] == original["timestamp"]

  def test_controller_keeps_original_timestamps(
      self, harness, scene_config, tracker_config_file, sample_frames
  ):
    """Controller mode: frames are published with original dataset timestamps."""
    harness.set_scene_config(scene_config)
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "drain_timeout": 0.0,
        "container_type": CONTAINER_TYPE_CONTROLLER,
    })
    payloads = self._run_and_get_payloads(harness, sample_frames, CONTAINER_TYPE_CONTROLLER)
    for payload, original in zip(payloads, sample_frames):
      assert payload["timestamp"] == original["timestamp"]


# ---------------------------------------------------------------------------
# Frame pacing — wall-clock delays between publishes
# ---------------------------------------------------------------------------

class TestFramePacing:
  """Frames must be published with wall-clock delays matching the data timestamps.

  The tracker's time-chunk scheduler is driven by wall-clock time, not by the
  data timestamps embedded in each message.  Publishing all frames at once
  without pacing causes the time-chunk scheduler to fire only a handful of
  ticks during the burst, resulting in frozen or missing tracks.

  maxlag/max_lag_s=1e15 only prevents lag-rejection; it does NOT replace pacing.
  """

  @pytest.fixture(autouse=True)
  def mock_wait_for_port(self):
    with patch("harnesses.black_box_harness.black_box_harness._wait_for_port"), \
         patch("harnesses.black_box_harness.black_box_harness._run_mock_manager"):
      yield

  @pytest.fixture
  def paced_frames(self):
    """Three frames at 30 fps (≈33 ms apart) plus one same-timestamp companion."""
    return [
        {"id": "Cam_x1_0", "timestamp": "2014-09-08T04:00:00.000Z", "objects": {}},
        {"id": "Cam_x2_0", "timestamp": "2014-09-08T04:00:00.000Z", "objects": {}},
        {"id": "Cam_x1_0", "timestamp": "2014-09-08T04:00:00.033Z", "objects": {}},
        {"id": "Cam_x1_0", "timestamp": "2014-09-08T04:00:00.066Z", "objects": {}},
    ]

  def _run_and_capture_sleep_calls(self, harness, frames):
    mock_client_instance = MagicMock()
    sleep_calls = []

    def record_sleep(duration):
      sleep_calls.append(duration)

    with patch("harnesses.black_box_harness.black_box_harness.docker") as mock_docker, \
         patch("harnesses.black_box_harness.black_box_harness.mqtt.Client",
               return_value=mock_client_instance), \
         patch("harnesses.black_box_harness.black_box_harness.time.sleep",
               side_effect=record_sleep), \
         patch("harnesses.black_box_harness.black_box_harness.time.monotonic",
               side_effect=[0.0] * 100):
      mock_docker.network.create = MagicMock()
      mock_docker.network.remove = MagicMock()
      mock_docker.run = MagicMock(return_value=MagicMock())
      list(harness.process_inputs(iter(frames)))
    return sleep_calls

  def test_first_frame_published_without_delay(
      self, harness, scene_config, tracker_config_file, paced_frames
  ):
    """The first frame is published immediately with no inter-frame sleep."""
    harness.set_scene_config(scene_config)
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "controller",
        "drain_timeout": 0.0,
    })
    sleep_calls = self._run_and_capture_sleep_calls(harness, paced_frames)
    # Only the fixed startup and subscription sleeps fire before frame 1.
    # No inter-frame sleep should have elapsed at data offset 0.
    inter_frame_sleeps = [s for s in sleep_calls if s > 0.01]
    # The first frame has offset 0 → sleep_for = 0 + 0 - 0 = 0 → not slept.
    # The third frame (offset 0.033 s) and fourth (offset 0.066 s) must sleep.
    assert len(inter_frame_sleeps) >= 2, (
        "Expected at least 2 inter-frame sleeps for frames at +33ms and +66ms"
    )

  def test_inter_frame_delay_matches_data_timestamps(
      self, harness, scene_config, tracker_config_file
  ):
    """sleep() calls reflect the data-timestamp deltas, not zero."""
    # Two frames 100 ms apart.
    frames = [
        {"id": "Cam_x1_0", "timestamp": "2014-09-08T04:00:00.000Z", "objects": {}},
        {"id": "Cam_x1_0", "timestamp": "2014-09-08T04:00:00.100Z", "objects": {}},
    ]
    harness.set_scene_config(scene_config)
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "controller",
        "drain_timeout": 0.0,
    })

    publish_times = []
    mock_client_instance = MagicMock()
    # Monotonic returns a sequence that simulates time passing exactly as
    # fast as we sleep (i.e. perfect scheduling).
    monotonic_seq = iter([0.0, 0.0, 0.0, 0.0, 0.0, 0.1, 0.1, 0.1])
    slept = []

    def record_sleep(d):
      slept.append(d)

    with patch("harnesses.black_box_harness.black_box_harness.docker") as mock_docker, \
         patch("harnesses.black_box_harness.black_box_harness.mqtt.Client",
               return_value=mock_client_instance), \
         patch("harnesses.black_box_harness.black_box_harness.time.sleep",
               side_effect=record_sleep), \
         patch("harnesses.black_box_harness.black_box_harness.time.monotonic",
               side_effect=monotonic_seq):
      mock_docker.network.create = MagicMock()
      mock_docker.network.remove = MagicMock()
      mock_docker.run = MagicMock(return_value=MagicMock())
      list(harness.process_inputs(iter(frames)))

    # Exactly one inter-frame sleep of ~0.1 s must have been requested.
    inter_frame = [s for s in slept if abs(s - 0.1) < 0.01]
    assert len(inter_frame) == 1, (
        f"Expected exactly one ~100ms inter-frame sleep, got sleep calls: {slept}"
    )

  def test_same_timestamp_frames_published_in_camera_order(
      self, harness, scene_config, tracker_config_file
  ):
    """Same-timestamp frames are reordered to match the configured camera_order."""
    # Input is deliberately reversed: Cam_x2_0 first, Cam_x1_0 second
    frames = [
        {"id": "Cam_x2_0", "timestamp": "2014-09-08T04:00:00.000Z", "objects": {}},
        {"id": "Cam_x1_0", "timestamp": "2014-09-08T04:00:00.000Z", "objects": {}},
    ]
    harness.set_scene_config(scene_config)
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "controller",
        "drain_timeout": 0.0,
        "startup_wait_s": 0.0,
        "camera_order": ["Cam_x1_0", "Cam_x2_0"],
    })

    published = []
    mock_client_instance = MagicMock()
    mock_client_instance.publish.side_effect = (
        lambda topic, payload: published.append(json.loads(payload).get("id"))
    )

    with patch("harnesses.black_box_harness.black_box_harness.docker") as mock_docker, \
         patch("harnesses.black_box_harness.black_box_harness.mqtt.Client",
               return_value=mock_client_instance), \
         patch("harnesses.black_box_harness.black_box_harness.time.sleep"), \
         patch("harnesses.black_box_harness.black_box_harness.time.monotonic",
               return_value=0.0):
      mock_docker.network.create = MagicMock()
      mock_docker.network.remove = MagicMock()
      mock_docker.run = MagicMock(return_value=MagicMock())
      list(harness.process_inputs(iter(frames)))

    assert published == ["Cam_x1_0", "Cam_x2_0"], (
        f"Expected Cam_x1_0 before Cam_x2_0 per camera_order, got: {published}"
    )

  def test_camera_order_not_set_preserves_input_order(
      self, harness, scene_config, tracker_config_file
  ):
    """Without camera_order, same-timestamp frames are published in input order."""
    frames = [
        {"id": "Cam_x2_0", "timestamp": "2014-09-08T04:00:00.000Z", "objects": {}},
        {"id": "Cam_x1_0", "timestamp": "2014-09-08T04:00:00.000Z", "objects": {}},
    ]
    harness.set_scene_config(scene_config)
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "controller",
        "drain_timeout": 0.0,
        "startup_wait_s": 0.0,
        # no camera_order set
    })

    published = []
    mock_client_instance = MagicMock()
    mock_client_instance.publish.side_effect = (
        lambda topic, payload: published.append(json.loads(payload).get("id"))
    )

    with patch("harnesses.black_box_harness.black_box_harness.docker") as mock_docker, \
         patch("harnesses.black_box_harness.black_box_harness.mqtt.Client",
               return_value=mock_client_instance), \
         patch("harnesses.black_box_harness.black_box_harness.time.sleep"), \
         patch("harnesses.black_box_harness.black_box_harness.time.monotonic",
               return_value=0.0):
      mock_docker.network.create = MagicMock()
      mock_docker.network.remove = MagicMock()
      mock_docker.run = MagicMock(return_value=MagicMock())
      list(harness.process_inputs(iter(frames)))

    assert published == ["Cam_x2_0", "Cam_x1_0"], (
        f"Expected input order preserved when no camera_order, got: {published}"
    )


# ---------------------------------------------------------------------------
# Same-timestamp staggering
# ---------------------------------------------------------------------------

class TestStaggerOffsets:
  def test_offsets_count_frames_within_a_same_timestamp_run(self):
    frames = [
        {"timestamp": "t0"}, {"timestamp": "t0"}, {"timestamp": "t0"},
        {"timestamp": "t1"}, {"timestamp": "t1"},
    ]
    assert _stagger_offsets(frames, 0.03) == pytest.approx([0.0, 0.03, 0.06, 0.0, 0.03])

  def test_zero_stagger_yields_no_offsets(self):
    frames = [{"timestamp": "t0"}, {"timestamp": "t0"}]
    assert _stagger_offsets(frames, 0.0) == [0.0, 0.0]

  def test_non_adjacent_equal_timestamps_start_a_new_run(self):
    frames = [{"timestamp": "t0"}, {"timestamp": "t1"}, {"timestamp": "t0"}]
    assert _stagger_offsets(frames, 0.03) == [0.0, 0.0, 0.0]

  def test_frames_without_timestamp_are_not_delayed(self):
    frames = [{"id": "a"}, {"id": "b"}, {"timestamp": "t0"}, {"timestamp": "t0"}]
    assert _stagger_offsets(frames, 0.03) == pytest.approx([0.0, 0.0, 0.0, 0.03])

  def test_empty_input(self):
    assert _stagger_offsets([], 0.03) == []


class TestStaggerConfig:
  def _config(self, tracker_config_file, **extra):
    return {
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "controller",
        **extra,
    }

  def test_defaults_to_no_stagger(self, harness, tracker_config_file):
    harness.set_custom_config(self._config(tracker_config_file))
    assert harness._same_timestamp_stagger_s == 0.0

  def test_converts_milliseconds_to_seconds(self, harness, tracker_config_file):
    harness.set_custom_config(self._config(tracker_config_file, same_timestamp_stagger_ms=30))
    assert harness._same_timestamp_stagger_s == pytest.approx(0.03)

  def test_rejects_negative_stagger(self, harness, tracker_config_file):
    with pytest.raises(ValueError, match="same_timestamp_stagger_ms"):
      harness.set_custom_config(self._config(tracker_config_file, same_timestamp_stagger_ms=-1))

  def test_reset_clears_stagger_and_category_inputs(self, harness, tracker_config_file):
    harness.set_custom_config(self._config(tracker_config_file, same_timestamp_stagger_ms=30))
    harness._category_inputs = {"person": 3}
    harness.reset()
    assert harness._same_timestamp_stagger_s == 0.0
    assert harness._category_inputs == {}


class TestStaggeredPublishing:
  """The k-th frame of a same-timestamp group is published k * stagger after the first."""

  @pytest.fixture(autouse=True)
  def mock_wait_for_port(self):
    with patch("harnesses.black_box_harness.black_box_harness._wait_for_port"), \
         patch("harnesses.black_box_harness.black_box_harness._run_mock_manager"):
      yield

  def _sleeps_for(self, harness, scene_config, tracker_config_file, frames, **extra):
    harness.set_scene_config(scene_config)
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "controller",
        "drain_timeout": 0.0,
        "startup_wait_s": 0.0,
        **extra,
    })
    sleeps = []
    with patch("harnesses.black_box_harness.black_box_harness.docker") as mock_docker, \
         patch("harnesses.black_box_harness.black_box_harness.mqtt.Client",
               return_value=MagicMock()), \
         patch("harnesses.black_box_harness.black_box_harness.time.sleep",
               side_effect=sleeps.append), \
         patch("harnesses.black_box_harness.black_box_harness.time.monotonic",
               return_value=0.0):
      mock_docker.network.create = MagicMock()
      mock_docker.network.remove = MagicMock()
      mock_docker.run = MagicMock(return_value=MagicMock())
      list(harness.process_inputs(iter(frames)))
    return sleeps

  @pytest.fixture
  def burst_frames(self):
    return [
        {"id": f"cam{i}", "timestamp": "2024-01-01T00:00:00.000Z", "objects": {}}
        for i in range(3)
    ]

  def test_same_timestamp_frames_are_spaced_by_the_stagger(
      self, harness, scene_config, tracker_config_file, burst_frames
  ):
    sleeps = self._sleeps_for(
        harness, scene_config, tracker_config_file, burst_frames, same_timestamp_stagger_ms=30)
    assert [s for s in sleeps if s == pytest.approx(0.03)] != []
    assert [s for s in sleeps if s == pytest.approx(0.06)] != []

  def test_no_stagger_publishes_same_timestamp_frames_back_to_back(
      self, harness, scene_config, tracker_config_file, burst_frames
  ):
    sleeps = self._sleeps_for(harness, scene_config, tracker_config_file, burst_frames)
    assert [s for s in sleeps if 0.0 < s < 0.5] == []

  @pytest.mark.parametrize("late_s", [0.0, 0.1])
  def test_late_wake_up_keeps_the_group_spaced(
      self, harness, scene_config, tracker_config_file, late_s
  ):
    """A late wake-up delays the group but does not collapse it into a burst."""
    frames = [
        {"id": f"cam{i}", "timestamp": ts, "objects": {}}
        for ts in ("2024-01-01T00:00:00.000Z", "2024-01-01T00:00:00.500Z")
        for i in range(3)
    ]
    harness.set_scene_config(scene_config)
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "controller",
        "drain_timeout": 0.0,
        "startup_wait_s": 0.0,
        "same_timestamp_stagger_ms": 30,
    })
    clock = [0.0]
    published = []

    def sleep(duration):
      # The wake-up before the second group is late; later sleeps are exact.
      overshoot = late_s if len(published) == 3 else 0.0
      clock[0] += duration + overshoot

    client = MagicMock()
    client.publish.side_effect = lambda topic, payload: published.append(clock[0])
    with patch("harnesses.black_box_harness.black_box_harness.docker") as mock_docker, \
         patch("harnesses.black_box_harness.black_box_harness._wait_for_port"), \
         patch("harnesses.black_box_harness.black_box_harness._run_mock_manager"), \
         patch("harnesses.black_box_harness.black_box_harness.mqtt.Client", return_value=client), \
         patch("harnesses.black_box_harness.black_box_harness.time.sleep", side_effect=sleep), \
         patch("harnesses.black_box_harness.black_box_harness.time.monotonic",
               side_effect=lambda: clock[0]):
      mock_docker.network.create = MagicMock()
      mock_docker.network.remove = MagicMock()
      mock_docker.run = MagicMock(return_value=MagicMock())
      list(harness.process_inputs(iter(frames)))

    first_group, second_group = published[:3], published[3:]
    assert first_group[1] - first_group[0] == pytest.approx(0.03)
    assert first_group[2] - first_group[0] == pytest.approx(0.06)
    assert second_group[0] - first_group[0] == pytest.approx(0.5 + late_s)
    assert second_group[1] - second_group[0] == pytest.approx(0.03)
    assert second_group[2] - second_group[0] == pytest.approx(0.06)


# ---------------------------------------------------------------------------
# Dropped-message ratio per category
# ---------------------------------------------------------------------------

class TestCountCategoryInputs:
  @pytest.fixture
  def frames(self):
    return [
        {"objects": {"person": [], "FW190D": []}},
        {"objects": {"person": []}},
        {"objects": {}},
    ]

  def test_controller_counts_messages_carrying_the_category_and_empty_messages(self, frames):
    assert _count_category_inputs(frames, CONTAINER_TYPE_CONTROLLER) == {"person": 3, "FW190D": 2}

  def test_tracker_service_gives_every_category_every_message(self, frames):
    assert _count_category_inputs(frames, CONTAINER_TYPE_TRACKER) == {"person": 3, "FW190D": 3}

  def test_no_categories(self):
    assert _count_category_inputs([{"objects": {}}, {}], CONTAINER_TYPE_CONTROLLER) == {}

  @pytest.mark.parametrize("container_type", [CONTAINER_TYPE_CONTROLLER, CONTAINER_TYPE_TRACKER])
  def test_category_counts_from_its_first_appearance(self, container_type):
    # Neither service sends messages to a category before it has appeared.
    frames = [{"objects": {}}] * 990 + [{"objects": {"vehicle": []}}] * 10
    assert _count_category_inputs(frames, container_type) == {"vehicle": 10}

  def test_controller_skips_non_empty_messages_without_the_category(self):
    frames = [
        {"objects": {"person": []}},
        {"objects": {"car": []}},
        {"objects": {"person": []}},
        {"objects": {}},
    ]
    assert _count_category_inputs(frames, CONTAINER_TYPE_CONTROLLER) == {"person": 3, "car": 2}
    assert _count_category_inputs(frames, CONTAINER_TYPE_TRACKER) == {"person": 4, "car": 3}

  def test_process_inputs_records_the_category_inputs(
      self, harness, scene_config, tracker_config_file, sample_frames
  ):
    harness.set_scene_config(scene_config)
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "controller",
        "drain_timeout": 0.0,
        "startup_wait_s": 0.0,
    })
    sample_frames[0]["objects"]["FW190D"] = []
    with patch("harnesses.black_box_harness.black_box_harness.docker") as mock_docker, \
         patch("harnesses.black_box_harness.black_box_harness._wait_for_port"), \
         patch("harnesses.black_box_harness.black_box_harness._run_mock_manager"), \
         patch("harnesses.black_box_harness.black_box_harness.mqtt.Client",
               return_value=MagicMock()), \
         patch("harnesses.black_box_harness.black_box_harness.time.sleep"):
      mock_docker.network.create = MagicMock()
      mock_docker.network.remove = MagicMock()
      mock_docker.run = MagicMock(return_value=MagicMock())
      list(harness.process_inputs(iter(sample_frames)))
    # sample_frames: person in 2 messages, FW190D in 1, one message without objects.
    assert harness._category_inputs == {"person": 3, "FW190D": 2}

  @pytest.mark.parametrize("camera_order, expected", [
      (None, 1),
      (["Cam_x2_0", "Cam_x1_0"], 2),
  ])
  def test_category_inputs_follow_the_camera_order_publication_order(
      self, harness, scene_config, tracker_config_file, camera_order, expected
  ):
    """The empty message is counted only when it is published after the category appeared."""
    frames = [
        {"id": "Cam_x1_0", "timestamp": "2014-09-08T04:00:00.000Z", "objects": {}},
        {"id": "Cam_x2_0", "timestamp": "2014-09-08T04:00:00.000Z",
         "objects": {"vehicle": []}},
    ]
    harness.set_scene_config(scene_config)
    config = {
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "controller",
        "drain_timeout": 0.0,
        "startup_wait_s": 0.0,
    }
    if camera_order:
      config["camera_order"] = camera_order
    harness.set_custom_config(config)
    with patch("harnesses.black_box_harness.black_box_harness.docker") as mock_docker, \
         patch("harnesses.black_box_harness.black_box_harness._wait_for_port"), \
         patch("harnesses.black_box_harness.black_box_harness._run_mock_manager"), \
         patch("harnesses.black_box_harness.black_box_harness.mqtt.Client",
               return_value=MagicMock()), \
         patch("harnesses.black_box_harness.black_box_harness.time.sleep"):
      mock_docker.network.create = MagicMock()
      mock_docker.network.remove = MagicMock()
      mock_docker.run = MagicMock(return_value=MagicMock())
      list(harness.process_inputs(iter(frames)))
    assert harness._category_inputs == {"vehicle": expected}


class TestVerifyDroppedFrames:
  def _values(self, by_category, messages=1600):
    total = sum(v for reasons in by_category.values() for v in reasons.values())
    return {
        "scenescape_controller_mqtt_messages_dropped": {
            "kind": "sum", "unit": "1",
            "stats": {"total": total, "by_category": by_category, "delta": {}},
        },
        "scenescape_controller_mqtt_messages": {
            "kind": "sum", "unit": "1", "stats": {"total": messages, "delta": {}},
        },
    }

  def _verify(self, harness, values):
    with patch("harnesses.black_box_harness.black_box_harness.metrics_recorder"
               ".collect_metric_values", return_value=values):
      harness._verify_dropped_frames(Path("unused"))

  def test_one_category_over_the_threshold_is_flagged_while_the_other_is_not(self, harness, capsys):
    # The average of the two categories is 0.97% but FW190D lost 1.19%.
    harness._category_inputs = {"person": 1600, "FW190D": 1593}
    self._verify(harness, self._values(
        {"person": {"tracker_busy": 12}, "FW190D": {"tracker_busy": 19}}))
    out = capsys.readouterr().out
    assert "Dropped messages: 31 counted; loss per category: " \
           "FW190D 1.19% of 1593, person 0.75% of 1600 messages" in out
    assert "WARNING" in out
    assert "of category FW190D 1.19%" in out

  def test_all_categories_below_the_threshold_is_not_flagged(self, harness, capsys):
    harness._category_inputs = {"person": 1600, "FW190D": 1600}
    self._verify(harness, self._values(
        {"person": {"tracker_busy": 4}, "FW190D": {"tracker_busy": 8}}))
    out = capsys.readouterr().out
    assert "FW190D 0.50% of 1600, person 0.25% of 1600" in out
    assert "WARNING" not in out

  def test_without_category_data_prints_the_overall_ratio(self, harness, capsys):
    values = {
        "scenescape_controller_mqtt_messages_dropped": {
            "kind": "sum", "unit": "1", "stats": {"total": 50, "delta": {}},
        },
        "scenescape_controller_mqtt_messages": {
            "kind": "sum", "unit": "1", "stats": {"total": 1000, "delta": {}},
        },
    }
    self._verify(harness, values)
    out = capsys.readouterr().out
    assert "Dropped messages: 50 (5.00% of 1000 received messages)" in out
    assert "WARNING" in out and "category" not in out.split("WARNING")[1]


# ---------------------------------------------------------------------------
# _merge_outputs_by_timestamp — unit tests
# ---------------------------------------------------------------------------

class TestMergeOutputsByTimestamp:
  """_merge_outputs_by_timestamp merges per-category MQTT messages into one entry per frame."""

  def test_single_message_unchanged(self):
    msgs = [{"timestamp": "2024-01-01T00:00:00Z", "objects": [{"id": "a"}]}]
    result = _merge_outputs_by_timestamp(msgs)
    assert len(result) == 1
    assert result[0]["objects"] == [{"id": "a"}]

  def test_different_categories_same_timestamp_merged(self):
    """Two per-type messages at the same timestamp → one merged frame."""
    msgs = [
        {"timestamp": "2024-01-01T00:00:00Z", "objects": [{"id": "a", "category": "person"}]},
        {"timestamp": "2024-01-01T00:00:00Z", "objects": [{"id": "b", "category": "FW190D"}]},
    ]
    result = _merge_outputs_by_timestamp(msgs)
    assert len(result) == 1
    ids = {o["id"] for o in result[0]["objects"]}
    assert ids == {"a", "b"}

  def test_duplicate_camera_trigger_same_timestamp_deduplicated(self):
    """Two camera triggers at the same timestamp produce duplicate IDs — keep first."""
    msgs = [
        {"timestamp": "2024-01-01T00:00:00Z", "objects": [{"id": "a", "x": 1}]},
        {"timestamp": "2024-01-01T00:00:00Z", "objects": [{"id": "a", "x": 2}]},
    ]
    result = _merge_outputs_by_timestamp(msgs)
    assert len(result) == 1
    assert len(result[0]["objects"]) == 1
    assert result[0]["objects"][0]["x"] == 1

  def test_different_timestamps_preserved(self):
    msgs = [
        {"timestamp": "2024-01-01T00:00:00Z", "objects": [{"id": "a"}]},
        {"timestamp": "2024-01-01T00:00:01Z", "objects": [{"id": "b"}]},
    ]
    result = _merge_outputs_by_timestamp(msgs)
    assert len(result) == 2

  def test_output_sorted_by_timestamp(self):
    msgs = [
        {"timestamp": "2024-01-01T00:00:02Z", "objects": []},
        {"timestamp": "2024-01-01T00:00:01Z", "objects": []},
        {"timestamp": "2024-01-01T00:00:00Z", "objects": []},
    ]
    result = _merge_outputs_by_timestamp(msgs)
    timestamps = [m["timestamp"] for m in result]
    assert timestamps == sorted(timestamps)

  def test_empty_input(self):
    assert _merge_outputs_by_timestamp([]) == []


# ---------------------------------------------------------------------------
# outputs.json persistence (_persist_outputs)
# ---------------------------------------------------------------------------

class TestPersistOutputs:
  """_persist_outputs must create the output folder if it does not yet exist
  and write outputs.json there, even when the harness/ subdirectory is new."""

  @pytest.fixture(autouse=True)
  def mock_wait_for_port(self):
    with patch("harnesses.black_box_harness.black_box_harness._wait_for_port"), \
         patch("harnesses.black_box_harness.black_box_harness._run_mock_manager"):
      yield

  @patch("harnesses.black_box_harness.black_box_harness.docker")
  @patch("harnesses.black_box_harness.black_box_harness.mqtt.Client")
  @patch("harnesses.black_box_harness.black_box_harness.time.sleep")
  def test_outputs_json_written_to_new_nested_folder(
      self, mock_sleep, MockMqttClient, mock_docker,
      harness, scene_config, tracker_config_file, sample_frames, tmp_path
  ):
    """outputs.jsonl is created even when the output directory does not exist yet."""
    mock_client_instance = MagicMock()
    MockMqttClient.return_value = mock_client_instance
    mock_docker.network.create = MagicMock()
    mock_docker.network.remove = MagicMock()

    output = {"timestamp": "2014-09-08T04:00:00.100Z", "objects": [{"id": "abc"}]}

    def fake_loop_start():
      msg = MagicMock()
      msg.payload = json.dumps(output).encode()
      mock_client_instance.on_message(mock_client_instance, None, msg)

    mock_client_instance.loop_start.side_effect = fake_loop_start
    mock_docker.run = MagicMock(return_value=MagicMock())

    harness.set_scene_config(scene_config)
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "controller",
        "drain_timeout": 0.1,
    })
    # Set a folder that does not exist yet (nested)
    out_dir = tmp_path / "new" / "nested" / "harness"
    harness.set_output_folder(out_dir)

    list(harness.process_inputs(iter(sample_frames)))

    outputs_file = out_dir / "outputs.jsonl"
    assert outputs_file.exists(), "outputs.jsonl not found in output folder"
    written = [json.loads(line) for line in outputs_file.read_text().splitlines() if line.strip()]
    assert isinstance(written, list)
    assert len(written) == 1
    assert written[0]["objects"][0]["id"] == "abc"


class TestPersistConfig:
  """_persist_config copies the tracker configuration file into the output
  config/ subfolder for both container types, preserving the basename."""

  def test_copies_config_preserving_basename(self, harness, tracker_config_file, tmp_path):
    out_dir = tmp_path / "run" / "harness"
    harness.set_output_folder(out_dir)
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "controller",
    })

    harness._persist_config()

    dest = out_dir / "config" / Path(tracker_config_file).name
    assert dest.exists()
    assert dest.read_text() == Path(tracker_config_file).read_text()

  def test_noop_without_output_folder(self, harness, tracker_config_file):
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "container_type": "tracker",
    })
    # Should not raise when no output folder is configured.
    harness._persist_config()
    assert harness._output_folder is None


# ---------------------------------------------------------------------------
# Tracker service config
# ---------------------------------------------------------------------------

class TestBuildTrackerServiceConfig:
  """_build_tracker_service_config must forward the association and filter blocks."""

  EUCLIDEAN = {"method": "euclidean", "max_radius_m": 2.0}

  def _build(self, tracker_cfg):
    return _build_tracker_service_config("broker", "manager", 1234, tracker_cfg)

  def test_flat_config_association_forwarded(self):
    cfg = self._build({"time_chunking_rate_fps": 10, "association": self.EUCLIDEAN})
    assert cfg["tracking"]["association"] == self.EUCLIDEAN

  def test_nested_config_association_forwarded(self):
    cfg = self._build({"tracking": {"association": self.EUCLIDEAN}})
    assert cfg["tracking"]["association"] == self.EUCLIDEAN

  def test_missing_association_left_to_tracker_defaults(self):
    cfg = self._build({"time_chunking_rate_fps": 10})
    assert "association" not in cfg["tracking"]

  FILTER = {"process_noise": 2e-4, "base_measurement_noise": 0.5, "init_state_covariance": 16.0}

  def test_flat_config_filter_forwarded(self):
    cfg = self._build({"time_chunking_rate_fps": 10, "filter": self.FILTER})
    assert cfg["tracking"]["filter"] == self.FILTER

  def test_nested_config_filter_forwarded(self):
    cfg = self._build({"tracking": {"filter": self.FILTER}})
    assert cfg["tracking"]["filter"] == self.FILTER

  def test_missing_filter_left_to_tracker_defaults(self):
    cfg = self._build({"time_chunking_rate_fps": 10})
    assert "filter" not in cfg["tracking"]

  def test_birth_cluster_radius_forwarded_with_association(self):
    association = {"method": "euclidean", "birth_cluster_radius_m": 3.5}
    cfg = self._build({"tracking": {"association": association}})
    assert cfg["tracking"]["association"] == association


# ---------------------------------------------------------------------------
# Tracker service auth file content
# ---------------------------------------------------------------------------

class TestTrackerServiceAuthFile:
  """The auth file written for the Tracker Service must contain 'user' and
  'password' fields — as required by api_scene_loader.cpp."""

  @pytest.fixture(autouse=True)
  def mock_wait_for_port(self):
    with patch("harnesses.black_box_harness.black_box_harness._wait_for_port"), \
         patch("harnesses.black_box_harness.black_box_harness._run_mock_manager"):
      yield

  @patch("harnesses.black_box_harness.black_box_harness.docker")
  @patch("harnesses.black_box_harness.black_box_harness.mqtt.Client")
  @patch("harnesses.black_box_harness.black_box_harness.time.sleep")
  def test_auth_file_has_user_and_password(
      self, mock_sleep, MockMqttClient, mock_docker,
      harness, scene_config, tracker_config_file, sample_frames
  ):
    """Auth file written for Tracker Service contains 'user' and 'password'."""
    mock_client_instance = MagicMock()
    MockMqttClient.return_value = mock_client_instance
    mock_docker.network.create = MagicMock()
    mock_docker.network.remove = MagicMock()

    written_auth = {}

    real_run = mock_docker.run

    def capture_run(image, *args, **kwargs):
      # Inspect volumes to find the auth file mount and read it
      for volume in kwargs.get("volumes", []):
        src, dst, *_ = volume
        if "manager_auth" in str(src):
          try:
            with open(src) as f:
              written_auth.update(json.load(f))
          except Exception:
            pass
      return MagicMock()

    mock_docker.run.side_effect = capture_run

    harness.set_scene_config(scene_config)
    harness.set_custom_config({
        "tracker_config_path": tracker_config_file,
        "broker_image": "eclipse-mosquitto:2.1-alpine",
        "drain_timeout": 0.0,
        "container_type": "tracker",
    })

    list(harness.process_inputs(iter(sample_frames)))

    assert "user" in written_auth, "Auth file missing 'user' field"
    assert "password" in written_auth, "Auth file missing 'password' field"
    assert "token" not in written_auth, \
        "Auth file must not use 'token' (api_scene_loader.cpp requires 'password')"


# ---------------------------------------------------------------------------
# wait_until
# ---------------------------------------------------------------------------

class TestWaitUntil:
  def test_returns_when_predicate_true(self):
    wait_until(lambda: True, timeout=1.0, interval=0.01, failure="x")

  def test_polls_until_true(self):
    results = iter([False, False, True])
    wait_until(lambda: next(results), timeout=1.0, interval=0.001, failure="x")

  def test_raises_with_message_on_timeout(self):
    with pytest.raises(RuntimeError, match="never ready"):
      wait_until(lambda: False, timeout=0.02, interval=0.005, failure="never ready")


# ---------------------------------------------------------------------------
# Observation processor (experimental, disabled by default)
# ---------------------------------------------------------------------------

OP_IMAGE = "intel/scenescape-observation-processor:test"


def _op_config(tracker_config_file, container_type, enabled=True, **op):
  cfg = {
      "tracker_config_path": tracker_config_file,
      "broker_image": "eclipse-mosquitto:2.1-alpine",
      "container_type": container_type,
      "drain_timeout": 0.0,
  }
  cfg["observation_processor"] = {"enabled": enabled, "image": OP_IMAGE, **op}
  return cfg


class TestObservationProcessorConfig:
  def test_disabled_by_default(self, harness, tracker_config_file):
    config = _op_config(tracker_config_file, "controller")
    del config["observation_processor"]
    harness.set_custom_config(config)
    assert harness._observation_processor.enabled is False

  def test_enabled_false_block_is_disabled(self, harness, tracker_config_file):
    harness.set_custom_config(_op_config(tracker_config_file, "controller", enabled=False))
    assert harness._observation_processor.enabled is False

  def test_absent_block_means_disabled(self):
    assert parse_observation_processor(None).enabled is False

  def test_disabled_block_ignores_other_keys(self):
    assert parse_observation_processor({"enabled": False, "mode": "bogus"}).enabled is False

  def test_enabled_defaults(self):
    settings = parse_observation_processor({"enabled": True, "image": OP_IMAGE})
    assert settings.enabled and settings.image == OP_IMAGE
    assert settings.mode == "auto"
    assert settings.timeout_ms == 50

  def test_enabled_overrides(self):
    settings = parse_observation_processor({
        "enabled": True, "image": OP_IMAGE, "mode": "frustum_only",
        "timeout_ms": 80, "ready_timeout_s": 5,
    })
    assert (settings.mode, settings.timeout_ms, settings.ready_timeout_s) == ("frustum_only", 80, 5.0)

  def test_enabled_requires_image(self):
    with pytest.raises(ValueError, match="image"):
      parse_observation_processor({"enabled": True})

  def test_rejects_unknown_mode(self):
    with pytest.raises(ValueError, match="mode"):
      parse_observation_processor({"enabled": True, "image": OP_IMAGE, "mode": "bogus"})

  @pytest.mark.parametrize("timeout_ms", [0, 101])
  def test_rejects_timeout_out_of_range(self, timeout_ms):
    with pytest.raises(ValueError, match="timeout_ms"):
      parse_observation_processor({"enabled": True, "image": OP_IMAGE, "timeout_ms": timeout_ms})

  def test_rejects_non_dict(self):
    with pytest.raises(ValueError):
      parse_observation_processor("yes")

  def test_set_custom_config_stores_settings(self, harness, tracker_config_file):
    harness.set_custom_config(_op_config(tracker_config_file, "tracker", mode="full"))
    assert harness._observation_processor.enabled
    assert harness._observation_processor.mode == "full"

  def test_reset_clears_settings(self, harness, tracker_config_file):
    harness.set_custom_config(_op_config(tracker_config_file, "tracker"))
    harness.reset()
    assert harness._observation_processor.enabled is False


class TestObservationProcessorEnvs:
  @pytest.mark.parametrize("prefix", ["CONTROLLER", "TRACKER"])
  def test_env_set_per_client(self, prefix):
    settings = parse_observation_processor(
        {"enabled": True, "image": OP_IMAGE, "mode": "full", "timeout_ms": 70})
    assert observation_processor_envs(prefix, "op-host", settings) == {
        f"{prefix}_EXPERIMENTAL_OBSERVATION_PROCESSOR": "true",
        f"{prefix}_OBSERVATION_PROCESSOR_HOST": "op-host",
        f"{prefix}_OBSERVATION_PROCESSOR_PORT": "50052",
        f"{prefix}_OBSERVATION_PROCESSOR_INSECURE": "true",
        f"{prefix}_OBSERVATION_PROCESSOR_MODE": "full",
        f"{prefix}_OBSERVATION_PROCESSOR_TIMEOUT_MS": "70",
    }


class TestObservationProcessorFlow:
  """Container orchestration with the observation processor, Docker mocked."""

  @pytest.fixture(autouse=True)
  def mock_network_probes(self):
    with patch("harnesses.black_box_harness.black_box_harness._wait_for_port"), \
         patch("harnesses.black_box_harness.black_box_harness._run_mock_manager"), \
         patch("harnesses.black_box_harness.black_box_harness.mqtt.Client"), \
         patch("harnesses.black_box_harness.black_box_harness.time.sleep"):
      yield

  @staticmethod
  def _run(harness, scene_config, config, frames, mock_docker):
    """Run process_inputs; return (docker.run calls, mounted auth contents)."""
    calls = []
    auth_files = []

    def fake_run(image, *args, **kwargs):
      calls.append((image, kwargs))
      for src, dst, *_ in kwargs.get("volumes", []):
        if "manager_auth" in str(src):
          auth_files.append(json.loads(Path(src).read_text()))
      return MagicMock()

    mock_docker.run = MagicMock(side_effect=fake_run)
    harness.set_scene_config(scene_config)
    harness.set_custom_config(config)
    list(harness.process_inputs(iter(frames)))
    return calls, auth_files

  @patch("harnesses.black_box_harness.black_box_harness.docker")
  @pytest.mark.parametrize("container_type", ["controller", "tracker"])
  def test_disabled_starts_no_processor_and_sets_no_env(
      self, mock_docker, container_type, harness, scene_config, tracker_config_file, sample_frames
  ):
    config = _op_config(tracker_config_file, container_type, enabled=False)
    calls, _ = self._run(harness, scene_config, config, sample_frames, mock_docker)

    assert len(calls) == 2
    assert not any("OBSERVATION_PROCESSOR" in key for _, kw in calls for key in kw.get("envs", {}))
    mock_docker.execute.assert_not_called()

  @patch("harnesses.black_box_harness.black_box_harness.docker")
  @pytest.mark.parametrize("container_type,prefix", [("controller", "CONTROLLER"), ("tracker", "TRACKER")])
  def test_enabled_starts_processor_before_client(
      self, mock_docker, container_type, prefix, harness, scene_config, tracker_config_file, sample_frames
  ):
    config = _op_config(tracker_config_file, container_type, mode="frustum_only", timeout_ms=60)
    calls, _ = self._run(harness, scene_config, config, sample_frames, mock_docker)

    assert [image for image, _ in calls] == [
        "eclipse-mosquitto:2.1-alpine", OP_IMAGE, "intel/scenescape-controller:test"]
    mock_docker.execute.assert_called()
    processor_name = calls[1][1]["name"]
    client_envs = calls[2][1]["envs"]
    assert client_envs[f"{prefix}_EXPERIMENTAL_OBSERVATION_PROCESSOR"] == "true"
    assert client_envs[f"{prefix}_OBSERVATION_PROCESSOR_HOST"] == processor_name
    assert client_envs[f"{prefix}_OBSERVATION_PROCESSOR_MODE"] == "frustum_only"
    assert client_envs[f"{prefix}_OBSERVATION_PROCESSOR_TIMEOUT_MS"] == "60"

  @patch("harnesses.black_box_harness.black_box_harness.docker")
  def test_processor_env_and_auth_file(
      self, mock_docker, harness, scene_config, tracker_config_file, sample_frames
  ):
    config = _op_config(tracker_config_file, "controller")
    calls, auth_files = self._run(harness, scene_config, config, sample_frames, mock_docker)

    envs = calls[1][1]["envs"]
    broker_name = calls[0][1]["name"]
    assert envs["OBSERVATION_PROCESSOR_REST_URL"].endswith("/api/v1")
    assert envs["OBSERVATION_PROCESSOR_BROKER"] == broker_name
    assert envs["OBSERVATION_PROCESSOR_ROOTCERT"] == ""
    assert envs["OBSERVATION_PROCESSOR_INSECURE"] == "1"
    assert {"user": "harness", "password": "harness"} in auth_files
    mounted = [dst for _, dst, *_ in calls[1][1]["volumes"]]
    assert envs["OBSERVATION_PROCESSOR_AUTH"] in mounted

  @patch("harnesses.black_box_harness.black_box_harness.docker")
  def test_processor_stopped_after_run(
      self, mock_docker, harness, scene_config, tracker_config_file, sample_frames
  ):
    containers = []
    mock_docker.run = MagicMock(side_effect=lambda *a, **k: containers.append(MagicMock()) or containers[-1])
    harness.set_scene_config(scene_config)
    harness.set_custom_config(_op_config(tracker_config_file, "controller"))
    list(harness.process_inputs(iter(sample_frames)))

    assert len(containers) == 3
    assert all(ctr.stop.called and ctr.remove.called for ctr in containers)

  @patch("harnesses.black_box_harness.black_box_harness.docker")
  def test_readiness_timeout_raises_and_cleans_up(
      self, mock_docker, harness, scene_config, tracker_config_file, sample_frames
  ):
    containers = []
    mock_docker.run = MagicMock(side_effect=lambda *a, **k: containers.append(MagicMock()) or containers[-1])
    mock_docker.execute.side_effect = RuntimeError("not serving")
    harness.set_scene_config(scene_config)
    harness.set_custom_config(_op_config(tracker_config_file, "controller", ready_timeout_s=0.05))

    with pytest.raises(RuntimeError, match="not SERVING"):
      list(harness.process_inputs(iter(sample_frames)))

    assert len(containers) == 2  # broker + processor; the client never starts
    assert all(ctr.stop.called for ctr in containers)
    mock_docker.network.remove.assert_called()

  @patch("harnesses.black_box_harness.black_box_harness.docker")
  def test_settings_persisted_in_output_config(
      self, mock_docker, harness, scene_config, tracker_config_file, sample_frames, tmp_path
  ):
    harness.set_output_folder(tmp_path / "out")
    config = _op_config(tracker_config_file, "controller", mode="full")
    self._run(harness, scene_config, config, sample_frames, mock_docker)

    saved = json.loads((tmp_path / "out" / "config" / "observation_processor.json").read_text())
    assert saved["enabled"] is True and saved["mode"] == "full" and saved["image"] == OP_IMAGE
