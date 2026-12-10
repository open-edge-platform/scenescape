# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""AprilTags must be detectable in the calibration frames DLStreamer publishes.

DLStreamer answers a localize command with a base64 camera frame and the camera
intrinsics, the input autocalibration solves a camera pose from. This test plays
that consumer role against a DLStreamer pipeline that loops one still atag-qcam1
frame, so every frame and its AprilTags are known exactly: it decodes the frame
and detects the AprilTags in it with the autocalibration detector settings.

On Docker the DLSTREAMER_STILL_FRAME profile runs that pipeline. On Kubernetes the
test deploys it next to the kubeclient camera pipelines and removes it afterwards.
"""

import base64
import json
import queue
import subprocess
import time
from pathlib import Path

import cv2
import numpy as np
import pytest
from dt_apriltags import Detector

from scene_common.mqtt import PubSub
from tests.utils.log import get_logger
from tests.utils.profiles import DLSTREAMER_STILL_FRAME
from tests.utils.spec import FuncTestSpec, AUTH_CONTROLLER

log = get_logger(__name__)

SCENESCAPE_SPEC = FuncTestSpec(
  profile=DLSTREAMER_STILL_FRAME,
  auth=AUTH_CONTROLLER,
)

# Not atag-qcam1: on Kubernetes the Queuing scene's live atag-qcam1 pipeline would also answer.
CAMERA_ID = "atag-qcam1-still"
# atag-qcam1 intrinsics from the Queuing scene, as a camera matrix.
INTRINSICS = [[905, 0, 640], [0, 905, 360], [0, 0, 1]]
# Tags and size of STILL_FRAME, the frame the pipeline loops.
EXPECTED_TAG_IDS = {100, 101, 102, 103, 104, 105}
RESOLUTION = [1280, 720]
FRAME_TIMEOUT = 120
RETRY_INTERVAL = 1.0

STILL_FRAME = "tests/ui/test_media/atag-qcam1-frame.png"
STILL_FRAME_CONFIG = "tests/compose/dlstreamer/still-frame-config.json"
K8S_NAME = "atag-qcam1-still"
K8S_FRAME_PATH = "/home/pipeline-server/atag-qcam1-frame.png"
K8S_READY_TIMEOUT = 300


def kubectl(env, *args, stdin=None):
  result = subprocess.run(
    ["kubectl", *args, "--namespace", env.namespace, "--kubeconfig", env.kubeconfig],
    input=stdin, capture_output=True, text=True, check=False)
  if result.returncode != 0:
    raise RuntimeError(f"kubectl {' '.join(args)} failed: {result.stderr.strip()}")
  return result.stdout


def k8s_pipeline_config(repo_root):
  """The Docker still-frame pipeline config, adapted to a pod without /workspace."""
  config = json.loads((repo_root / STILL_FRAME_CONFIG).read_text())
  pipeline = config["config"]["pipelines"][0]
  # NTP does not run in KinD; kubeclient pipelines leave ntp-server out too.
  for old, new in ((f"/workspace/{STILL_FRAME}", K8S_FRAME_PATH), (" ntp-server=ntpserv", "")):
    assert old in pipeline["pipeline"], f"{old!r} not in {STILL_FRAME_CONFIG} pipeline"
    pipeline["pipeline"] = pipeline["pipeline"].replace(old, new)
  return json.dumps(config)


def still_frame_deployment(camera_deployment):
  """Copy a kubeclient camera Deployment, mounting the still-frame config and frame instead."""
  labels = {"app": K8S_NAME}
  spec = camera_deployment["spec"]
  spec["selector"] = {"matchLabels": labels}
  pod = spec["template"]
  pod["metadata"] = {"labels": labels}
  for volume in pod["spec"]["volumes"]:
    if volume["name"] == "video-config":
      volume["configMap"] = {"name": K8S_NAME}
  pod["spec"]["containers"][0]["volumeMounts"].append(
    {"name": "video-config", "mountPath": K8S_FRAME_PATH, "subPath": "frame.png"})
  return {"apiVersion": "apps/v1", "kind": "Deployment",
          "metadata": {"name": K8S_NAME, "labels": labels}, "spec": spec}


def deploy_still_frame_pipeline(env, tmp_path):
  repo_root = Path(env.repo_root)
  deployments = json.loads(kubectl(env, "get", "deployments", "-o", "json"))["items"]
  camera = next((d for d in deployments if "-videoppl-" in d["metadata"]["name"]), None)
  assert camera is not None, "no kubeclient camera pipeline Deployment to copy"

  config_file = tmp_path / "config.yaml"
  config_file.write_text(k8s_pipeline_config(repo_root))
  # create, not apply: apply's last-applied annotation cannot hold the frame.
  kubectl(env, "create", "configmap", K8S_NAME, f"--from-file=config.yaml={config_file}",
          f"--from-file=frame.png={repo_root / STILL_FRAME}")
  kubectl(env, "create", "-f", "-", stdin=json.dumps(still_frame_deployment(camera)))
  kubectl(env, "rollout", "status", f"deployment/{K8S_NAME}", f"--timeout={K8S_READY_TIMEOUT}s")


@pytest.fixture(autouse=True)
def still_frame_pipeline(_backend_type, scenescape_env, tmp_path):
  if _backend_type != "kubernetes":
    yield
    return
  remove = ("delete", f"deployment/{K8S_NAME}", f"configmap/{K8S_NAME}", "--ignore-not-found")
  kubectl(scenescape_env, *remove)
  try:
    deploy_still_frame_pipeline(scenescape_env, tmp_path)
    yield
  finally:
    kubectl(scenescape_env, *remove)


def make_detector():
  # Mirrors CameraCalibrationApriltag in autocalibration/src/atag_camera_calibration.py.
  return Detector(families="tag36h11", nthreads=1, quad_decimate=1.0, quad_sigma=0.0,
                  refine_edges=1, decode_sharpening=0.25, debug=0)


def detect_tag_ids(detector, image):
  gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
  return {tag.tag_id for tag in detector.detect(gray)}


def decode_frame(message):
  data = np.frombuffer(base64.b64decode(message["image"], validate=True), np.uint8)
  return cv2.imdecode(data, cv2.IMREAD_COLOR)


def request_frame(client, frames):
  """Ask DLStreamer for a calibration frame, re-asking until one arrives."""
  cmd_topic = PubSub.formatTopic(PubSub.CMD_CAMERA, camera_id=CAMERA_ID)
  # Unlike getcalibrationimage, localize makes DLStreamer return the intrinsics with the frame.
  command = json.dumps({"command": "localize", "payload_intrinsics": INTRINSICS})
  deadline = time.monotonic() + FRAME_TIMEOUT
  while time.monotonic() < deadline:
    client.publish(cmd_topic, command)
    try:
      return frames.get(timeout=RETRY_INTERVAL)
    except queue.Empty:
      continue
  return None


@pytest.mark.test_name("NEX-T17408")
def test_apriltags_detected_in_dlstreamer_calibration_frame(params, result_recorder):
  """! Request a calibration frame from the still-frame DLStreamer camera, check that it
  carries the camera intrinsics, decode its base64 image and check that exactly
  the AprilTags in the frame are detected.
  @param    params           Dict of test parameters.
  @param    result_recorder  Fixture recording the Zephyr result.
  """
  frames = queue.Queue()
  image_topic = PubSub.formatTopic(PubSub.IMAGE_CALIBRATE, camera_id=CAMERA_ID)

  def on_connect(client, _userdata, _flags, _rc):
    client.subscribe(image_topic)

  def on_frame(_client, _userdata, msg):
    frames.put(json.loads(msg.payload))

  client = PubSub(params["auth"], None, params["rootcert"],
                  params["broker_url"], params["broker_port"])
  client.onConnect = on_connect
  client.addCallback(image_topic, on_frame)
  client.connect()
  client.loopStart()

  try:
    message = request_frame(client, frames)
  finally:
    client.loopStop()

  assert message is not None, "no calibration frame received from DLStreamer"
  assert message["id"] == CAMERA_ID
  assert message.get("calibrate") is True
  assert message.get("intrinsics") == INTRINSICS, (
    f"calibration frame carries intrinsics {message.get('intrinsics')}, expected {INTRINSICS}")
  image = decode_frame(message)
  assert image is not None, "calibration frame is not a decodable image"
  assert message["resolution"] == [image.shape[1], image.shape[0]] == RESOLUTION

  found_ids = detect_tag_ids(make_detector(), image)
  log.info(f"Detected AprilTags {sorted(found_ids)}")
  assert found_ids == EXPECTED_TAG_IDS, (
    f"detected AprilTags {sorted(found_ids)}, expected {sorted(EXPECTED_TAG_IDS)}")
  result_recorder.success()
