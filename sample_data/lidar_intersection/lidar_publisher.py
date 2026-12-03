#!/usr/bin/env python3
# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""LiDAR + camera dual-stream publisher for the LiDAR-intersection demo.

LiDAR/PointPillars and camera/person-vehicle-bike processes each write to a
FIFO; detections are read here and published
to MQTT (scenescape/data/camera/<sensor_id>). Fusion happens downstream in
the Scene Controller.
"""

import atexit
import base64
import json
import math
import os
import struct
import shlex
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone

import paho.mqtt.client as mqtt

# ── MQTT ──────────────────────────────────────────────────────────────────────
BROKER  = os.environ.get("MQTT_HOST", "broker.scenescape.intel.com")
PORT    = int(os.environ.get("MQTT_PORT", "1883"))
ROOT_CA = "/run/secrets/certs/scenescape-ca.pem"

# ── LiDAR pipeline config ──────────────────────────────────────────────────────
LIDAR_SENSOR_ID   = os.environ.get("LIDAR_SENSOR_ID", "intersection-lidar1")
LIDAR_DATA_PATH   = os.environ.get("LIDAR_DATA_PATH", "/home/pipeline-server/videos/lidar_intersection/velodyne_bin/%06d.bin")
LIDAR_START_INDEX = int(os.environ.get("LIDAR_START_INDEX", "010699"))
_LIDAR_STOP_RAW   = os.environ.get("LIDAR_STOP_INDEX")
# Default matches the shipped frame range (010699-010949).
LIDAR_STOP_INDEX  = int(_LIDAR_STOP_RAW.strip()) if _LIDAR_STOP_RAW and _LIDAR_STOP_RAW.strip() else 10949
LIDAR_LOOP        = os.environ.get("LIDAR_LOOP", "true").lower() not in ("0", "false", "no")
LIDAR_FRAME_RATE  = int(os.environ.get("LIDAR_FRAME_RATE", "10"))
LIDAR_SCORE_THRESHOLD = float(os.environ.get("LIDAR_SCORE_THRESHOLD", "0.7"))
POINTPILLARS_MODEL_DIR = os.environ.get(
  "POINTPILLARS_MODEL_DIR",
  "/home/pipeline-server/models/public/pointpillars/embedded",
)

_LIDAR_DEVICE_RAW = os.environ.get("LIDAR_DEVICE", "GPU").strip().upper()
_ALLOWED_DEVICES = {"CPU", "GPU"}
if _LIDAR_DEVICE_RAW not in _ALLOWED_DEVICES:
  raise ValueError(f"LIDAR_DEVICE={_LIDAR_DEVICE_RAW!r} not in allowed set {sorted(_ALLOWED_DEVICES)}")
LIDAR_DEVICE = _LIDAR_DEVICE_RAW

LIDAR_TOPIC       = f"scenescape/data/camera/{LIDAR_SENSOR_ID}"
LIDAR_FIFO        = "/tmp/lidar_detections.fifo"
LIDAR_PUBLISH_RAW = os.environ.get("LIDAR_PUBLISH_RAW", "false").lower() not in ("0", "false", "no")
LIDAR_RAW_TOPIC   = os.environ.get("LIDAR_RAW_TOPIC", f"scenescape/data/camera/{LIDAR_SENSOR_ID}-raw")
# Cap points sent to the 3D UI per getpointcloud request (MQTT payload size).
LIDAR_VIZ_MAX_POINTS = max(1000, int(os.environ.get("LIDAR_VIZ_MAX_POINTS", "40000")))

# KITTI class index -> label name (person omitted, camera branch covers it).
LIDAR_KITTI_LABELS: dict[int, str] = {1: "cyclist", 2: "vehicle"}

# ── Camera pipeline config ─────────────────────────────────────────────────────
CAM_SENSOR_ID   = os.environ.get("CAM_SENSOR_ID", "intersection-cam1")
CAM_DATA_PATH   = os.environ.get("CAM_DATA_PATH", "/home/pipeline-server/videos/lidar_intersection/images/%06d.jpg")
CAM_START_INDEX = int(os.environ.get("CAM_START_INDEX", str(LIDAR_START_INDEX)))
_CAM_STOP_RAW   = os.environ.get("CAM_STOP_INDEX")
CAM_STOP_INDEX  = int(_CAM_STOP_RAW.strip()) if _CAM_STOP_RAW and _CAM_STOP_RAW.strip() else LIDAR_STOP_INDEX
CAM_LOOP        = os.environ.get("CAM_LOOP", "true" if LIDAR_LOOP else "false").lower() not in ("0", "false", "no")
CAM_FRAME_RATE  = int(os.environ.get("CAM_FRAME_RATE", str(LIDAR_FRAME_RATE)))
CAM_DEVICE      = os.environ.get("CAM_DEVICE", "GPU").strip().upper()
CAM_SCORE_THRESHOLD = float(os.environ.get("CAM_SCORE_THRESHOLD", "0.8"))
CAM_MODEL = os.environ.get(
  "CAM_MODEL",
  "/home/pipeline-server/models/omz/person-vehicle-bike-detection-crossroad-1016"
  "/FP32/person-vehicle-bike-detection-crossroad-1016.xml",
)
CAM_MODEL_PROC = os.environ.get(
  "CAM_MODEL_PROC",
  "/home/pipeline-server/videos/lidar_intersection/model-proc"
  "/person-vehicle-bike-detection-crossroad-1016.json",
)
_CAM_LABELS_RAW      = os.environ.get("CAM_DETECTION_LABELS", "vehicle,cyclist")
CAM_DETECTION_LABELS = [label.strip() for label in _CAM_LABELS_RAW.split(",") if label.strip()]

CAM_TOPIC       = f"scenescape/data/camera/{CAM_SENSOR_ID}"
CAM_FIFO        = "/tmp/camera_detections.fifo"
CAM_PUBLISH_RAW = os.environ.get("CAM_PUBLISH_RAW", "false").lower() not in ("0", "false", "no")
CAM_RAW_TOPIC   = os.environ.get("CAM_RAW_TOPIC", f"scenescape/data/camera/{CAM_SENSOR_ID}-raw")


# GStreamer clock -> wall clock, anchored independently per stream.
def make_gst_to_wall():
  offset: "list[float | None]" = [None]

  def _gst_to_wall(gst_ns: int) -> float:
    gst_s = gst_ns / 1e9
    if offset[0] is None:
      offset[0] = time.time() - gst_s
    return gst_s + offset[0]

  return _gst_to_wall


# Hold MQTT publish until both streams have detections for the same
# pace-gated frame index, then stamp them with one wall time. Without this,
# PointPillars lag (~1-2s) makes cam/lidar land in different scene time-chunks
# so the batched Hungarian association never sees them together.
_PUBLISH_PAIR = ("camera-publisher", "lidar-publisher")
_rendezvous_lock = threading.Lock()
_rendezvous_cond = threading.Condition(_rendezvous_lock)
_rendezvous_ready: "dict[int, dict[str, dict]]" = {}
_RENDEZVOUS_TIMEOUT = float(os.environ.get("LIDAR_PUBLISH_SYNC_TIMEOUT", "5.0"))


def rendezvous_stamp_message(name: str, frame_index: int, msg: dict) -> dict:
  """Block until the sibling stream is ready for ``frame_index``, then share one timestamp.

  Both sides must leave on the same shared stamp. The previous "first ready
  pops and returns" path left the late waiter with an empty slot, so it fell
  through to the full timeout every frame (~5s MQTT cadence).
  """
  with _rendezvous_cond:
    slot = _rendezvous_ready.setdefault(frame_index, {})
    slot[name] = msg
    _rendezvous_cond.notify_all()
    deadline = time.time() + _RENDEZVOUS_TIMEOUT
    while True:
      if "_shared_ts" in slot:
        break
      siblings = [n for n in _PUBLISH_PAIR if n != name]
      sibling_ready = all(s in slot for s in siblings)
      sibling_gone = any(_stream_finished.get(s, False) for s in siblings)
      if sibling_ready or sibling_gone or name not in _PUBLISH_PAIR:
        break
      remaining = deadline - time.time()
      if remaining <= 0:
        break
      _rendezvous_cond.wait(timeout=remaining)

    # Stamp once per frame index so early/late leavers publish the same time.
    if "_shared_ts" not in slot:
      slot["_shared_ts"] = _make_timestamp(time.time())
      for key in _PUBLISH_PAIR:
        pending = slot.get(key)
        if isinstance(pending, dict):
          pending["timestamp"] = slot["_shared_ts"]
      _rendezvous_cond.notify_all()

    out = slot.pop(name, msg)
    if isinstance(out, dict):
      out["timestamp"] = slot.get("_shared_ts", out.get("timestamp")) or _make_timestamp(time.time())
    if not any(k in _PUBLISH_PAIR for k in slot):
      _rendezvous_ready.pop(frame_index, None)
    for idx in [i for i in _rendezvous_ready if i < frame_index - 50]:
      del _rendezvous_ready[idx]
    return out


# ── Coordinate transform (LiDAR only) ──────────────────────────────────────────
# SceneScape sensor poses (CameraPose / 3D UI) use an OpenCV-like frame:
#   X right, Y down, Z forward.
# Velodyne/KITTI / PointPillars use:
#   X forward, Y left, Z up.
# Convert with: x_s=-y_v, y_s=-z_v, z_s=x_v.
# Lidar scene pose is T_cam @ T_virtuallidar_to_camera @ T_sensor_to_velo so
# these OpenCV-like points map to world the same way as camera rays.


def velodyne_to_scenescape(x_v: float, y_v: float, z_v: float) -> "tuple[float, float, float]":
  """Velodyne/KITTI XYZ -> SceneScape OpenCV-like sensor XYZ."""
  return -y_v, -z_v, x_v


def lidar_to_scene_offset(x_l: float, y_l: float, z_l: float) -> "tuple[float, float, float]":
  """Flatten recorded-demo detections onto the sensor-local Y=0 plane.

  This intentionally discards the worker's geometric-center Z, including its
  half-height correction; it does not affect raw FIFO boxes or point clouds.
  Real sensor integrations should use velodyne_to_scenescape with a calibrated
  sensor pose to preserve height, rather than reuse this demo-only flattening.
  """
  x_s, _y_s, z_s = velodyne_to_scenescape(x_l, y_l, z_l)
  return x_s, 0.0, z_s


def bbox3d_to_quaternion(yaw: float) -> "list[float]":
  """PointPillars/Velodyne Z-yaw -> SceneScape sensor-frame quaternion ``[x, y, z, w]``.

  PointPillars yaw is about Velodyne Z-up. The same axis remapping used for
  points (``x_s=-y_v``, ``y_s=-z_v``, ``z_s=x_v``) conjugates that rotation into
  a turn about SceneScape Y (down):

    q = [0, -sin(yaw/2), 0, cos(yaw/2)]

  Schema / scipy / Three.js / the controller all expect ``[x, y, z, w]``. The
  previous packing ``[qw, -qz, 0, 0]`` was not valid xyzw, so
  ``_quaternion_to_yaw`` (and the UI) saw the wrong heading.

  Roof-up for meshes is left to the asset / scene pose: after tracking, the
  controller republishes a pure world Z-yaw quaternion anyway. Composing an
  extra Rx(pi) here would be discarded on that path and would also confuse
  Z-yaw extraction when the sensor pose is nearly identity.
  """
  half = yaw / 2.0
  s = math.sin(half)
  c = math.cos(half)
  # Clamp away from +/-1 for schema exclusiveMaximum/Minimum on some contracts.
  _C = 1.0 - 1e-7
  qx, qy, qz, qw = 0.0, max(-_C, min(_C, -s)), 0.0, max(-_C, min(_C, c))
  if qw < 0.0:
    qx, qy, qz, qw = -qx, -qy, -qz, -qw
  return [qx, qy, qz, qw]


# ── Message builders ────────────────────────────────────────────────────────────

def _make_timestamp(ts: float) -> str:
  dt = datetime.fromtimestamp(ts, tz=timezone.utc)
  ms = dt.microsecond // 1000
  return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms:03d}Z"


def _resolve_lidar_label(obj: dict) -> "str | None":
  label = obj.get("label")
  if label and isinstance(label, str) and label.strip():
    label = label.strip()
    return label if label in ("vehicle", "cyclist") else None
  lid = obj.get("label_id")
  if lid is not None:
    try:
      return LIDAR_KITTI_LABELS.get(int(lid))
    except (ValueError, TypeError):
      return None
  return None


def build_lidar_message(
  raw: dict,
  gst_to_wall,
  fps: float,
  timestamp: "float | None" = None,
) -> dict:
  """Wrap PointPillars 3-D detections in SceneScape camera-detection format.

  Prefer ``timestamp`` from the publish rendezvous so cam/lidar stay
  temporally aligned for scene time-chunking. Fall back to wall clock. Do not
  use raw GStreamer media time alone: on CPU, PointPillars lags enough that
  those stamps trip the scene controller's max_lag check
  ("FELL BEHIND ... SKIPPING").

  Detector yaw is published as-is; π-ambiguity and kinematic consistency are
  handled in Scene Controller tracking (modality-agnostic).
  """
  # gst_to_wall kept in signature for call-site symmetry with other builders.
  del gst_to_wall
  ts = _make_timestamp(time.time() if timestamp is None else timestamp)

  objects: dict = {}
  for i, obj in enumerate(raw.get("objects", [])):
    bbox = obj.get("bbox_3d")
    if not isinstance(bbox, dict) or "yaw" not in bbox:
      continue
    label = _resolve_lidar_label(obj)
    if label is None:
      continue
    try:
      sx, sy, sz = lidar_to_scene_offset(
        bbox.get("x", 0.0), bbox.get("y", 0.0), bbox.get("z", 0.0)
      )
      yaw = float(bbox["yaw"])
      objects.setdefault(label, []).append({
        "id":          i + 1,
        "category":    label,
        "confidence":  obj.get("confidence", 0.0),
        "translation": [sx, sy, sz],
        "size":        [bbox.get("l", 0.0), bbox.get("w", 0.0), bbox.get("h", 0.0)],
        "rotation":    bbox3d_to_quaternion(yaw),
        # Lets the UI show which sensor produced this detection.
        "source":      "lidar",
      })
    except (TypeError, ValueError):
      continue

  return {"id": LIDAR_SENSOR_ID, "timestamp": ts, "rate": round(fps, 2), "objects": objects}


def build_camera_message(raw: dict, gst_to_wall, fps: float, timestamp: "float | None" = None) -> dict:
  """Wrap gvametaconvert 2-D detections in SceneScape camera-detection format."""
  ts = _make_timestamp(time.time() if timestamp is None else timestamp)

  objects: dict = {}
  for i, item in enumerate(raw.get("objects", [])):
    detection = item.get("detection")
    if not isinstance(detection, dict) or "confidence" not in detection:
      continue
    label = detection.get("label") or str(detection.get("label_id", ""))
    label = label.strip()
    if CAM_DETECTION_LABELS and label not in CAM_DETECTION_LABELS:
      continue
    try:
      objects.setdefault(label, []).append({
        "id":              i + 1,
        "category":        label,
        "confidence":      detection["confidence"],
        "bounding_box_px": {
          "x":      item["x"],
          "y":      item["y"],
          "width":  item["w"],
          "height": item["h"],
        },
        "source":          "camera",
      })
    except (KeyError, TypeError):
      continue

  return {"id": CAM_SENSOR_ID, "timestamp": ts, "rate": round(fps, 2), "objects": objects}


# ── MQTT helpers ───────────────────────────────────────────────────────────────

class _MqttState:
  """Tracks active clients so atexit always disconnects every stream's client."""

  def __init__(self) -> None:
    self.clients: "list[mqtt.Client]" = []

  def add(self, client: mqtt.Client) -> None:
    self.clients.append(client)

  def shutdown(self) -> None:
    for client in self.clients:
      try:
        client.loop_stop()
        client.disconnect()
      except Exception:
        pass
    self.clients = []


_mqtt_state = _MqttState()


def connect_mqtt(client_prefix: str, on_connect_setup=None) -> mqtt.Client:
  """Connect and, on every (re)connect, re-run on_connect_setup (subscriptions/on_message)."""
  client = mqtt.Client(client_id=f"{client_prefix}-{uuid.uuid4().hex[:8]}")
  if os.path.exists(ROOT_CA):
    client.tls_set(ca_certs=ROOT_CA)
  for attempt in range(10):
    try:
      client.connect(BROKER, PORT, keepalive=60)
      client.loop_start()
      print(f"[{client_prefix}] Connected to {BROKER}:{PORT}", flush=True)
      if on_connect_setup is not None:
        on_connect_setup(client)
      _mqtt_state.add(client)
      return client
    except Exception as exc:
      print(f"[{client_prefix}] Connect attempt {attempt + 1}/10 failed: {exc}", flush=True)
      time.sleep(2)
  raise RuntimeError(f"[{client_prefix}] Could not connect to MQTT broker after 10 attempts")


def safe_publish(
  client: mqtt.Client, client_prefix: str, topic: str, payload: str, on_connect_setup=None,
) -> mqtt.Client:
  result = client.publish(topic, payload, qos=0)
  if result.rc != mqtt.MQTT_ERR_SUCCESS:
    print(f"[{client_prefix}] Publish failed rc={result.rc}, reconnecting...", flush=True)
    try:
      client.loop_stop()
      client.disconnect()
    except Exception:
      pass
    # New client on reconnect loses prior subscriptions/on_message, so replay them.
    client = connect_mqtt(client_prefix, on_connect_setup=on_connect_setup)
    client.publish(topic, payload, qos=0)
  return client


def _read_frame_as_jpeg_b64(path: str) -> "str | None":
  """Read a frame file and base64 it as-is (already JPEG, no re-encode)."""
  try:
    with open(path, "rb") as f:
      return base64.b64encode(f.read()).decode("ascii")
  except Exception as exc:
    print(f"[camera-publisher] Failed to read preview frame {path}: {exc}", flush=True)
    return None


def _read_pointcloud_payload(path: str, max_points: int) -> "dict | None":
  """Load an N×4 float32 .bin frame and return a UI-ready point-cloud payload.

  Points are converted Velodyne -> SceneScape OpenCV-like sensor frame so the
  3D UI can apply the same (x,-y,-z) OpenCV->OpenGL step used for cameras.
  Format is little-endian float32 xyz[+intensity].
  """
  try:
    with open(path, "rb") as f:
      raw = f.read()
  except Exception as exc:
    print(f"[lidar-publisher] Failed to read point cloud {path}: {exc}", flush=True)
    return None

  if len(raw) < 16 or len(raw) % 16 != 0:
    print(f"[lidar-publisher] Unexpected point cloud size {len(raw)} for {path}", flush=True)
    return None

  count = len(raw) // 16
  stride = 4  # x,y,z,intensity
  # Uniform stride downsample when over budget
  step = max(1, (count + max_points - 1) // max_points)
  out = bytearray()
  kept = 0
  for i in range(0, count, step):
    off = i * 16
    x_v, y_v, z_v, intensity = struct.unpack_from("<ffff", raw, off)
    x, y, z = velodyne_to_scenescape(x_v, y_v, z_v)
    out.extend(struct.pack("<ffff", x, y, z, intensity))
    kept += 1
    if kept >= max_points:
      break

  return {
    "format": "xyz_intensity_f32",
    "frame": "sensor",
    "count": kept,
    "stride": stride,
    "points": base64.b64encode(bytes(out)).decode("ascii"),
  }


def setup_sensor_cmd_responder(
  client: mqtt.Client,
  sensor_id: str,
  frame_index_cell: list,
  *,
  image_preview: "dict | None" = None,
  pointcloud_preview: "dict | None" = None,
) -> None:
  """Answer Manager UI cmd/camera requests (getimage / getcalibrationimage / getpointcloud)."""
  image_topic = f"scenescape/image/camera/{sensor_id}"
  calibration_topic = f"scenescape/image/calibration/camera/{sensor_id}"
  pointcloud_topic = f"scenescape/pointcloud/camera/{sensor_id}"

  def _jpeg_b64_for_preview() -> "str | None":
    if image_preview is None:
      return None
    data_path = image_preview["data_path"]
    start_index = image_preview["start_index"]
    idx = frame_index_cell[0]
    if idx is None:
      idx = start_index
    return _read_frame_as_jpeg_b64(data_path % idx) or _read_frame_as_jpeg_b64(
      data_path % start_index
    )

  def _on_message(msg_client, _userdata, message):
    cmd = message.payload.decode("utf-8", errors="replace").strip()

    if cmd in ("getimage", "getcalibrationimage") and image_preview is not None:
      b64 = _jpeg_b64_for_preview()
      if b64 is not None:
        topic = calibration_topic if cmd == "getcalibrationimage" else image_topic
        msg_client.publish(topic, json.dumps({"image": b64}), qos=0)
      return

    if cmd == "getpointcloud" and pointcloud_preview is not None:
      idx = frame_index_cell[0]
      data_path = pointcloud_preview["data_path"]
      start_index = pointcloud_preview["start_index"]
      if idx is None:
        idx = start_index
      max_points = int(pointcloud_preview.get("max_points", LIDAR_VIZ_MAX_POINTS))
      path = data_path % idx
      payload = _read_pointcloud_payload(path, max_points)
      if payload is None:
        payload = _read_pointcloud_payload(data_path % start_index, max_points)
      if payload is not None:
        msg_client.publish(pointcloud_topic, json.dumps(payload), qos=0)

  client.subscribe(f"scenescape/cmd/camera/{sensor_id}")
  client.on_message = _on_message


def setup_getimage_responder(
  client: mqtt.Client, sensor_id: str, data_path: str, frame_index_cell: list, start_index: int,
) -> None:
  """Backward-compatible wrapper for camera image preview."""
  setup_sensor_cmd_responder(
    client,
    sensor_id,
    frame_index_cell,
    image_preview={"data_path": data_path, "start_index": start_index},
  )


# ── FIFO helpers ───────────────────────────────────────────────────────────────

def _make_fifo(path: str) -> None:
  if os.path.exists(path):
    os.remove(path)
  os.mkfifo(path)


def _open_fifo_background(path: str, result: list) -> threading.Thread:
  def _worker():
    result[0] = open(path, "r")
  t = threading.Thread(target=_worker, daemon=True, name=f"fifo-opener-{os.path.basename(path)}")
  t.start()
  return t


# ── Stream runner (shared by both LiDAR and camera branches) ──────────────────

# Both branches replay the same recorded clip but are paced independently (the
# camera by gvafpsthrottle, the LiDAR by inference throughput), so without
# coupling they drift apart without bound. These shared counters plus a
# Condition let each reader back-pressure its own FIFO whenever it gets more
# than LAG_TOLERANCE frames ahead of the sibling, keeping the two aligned in
# either direction (and holding the camera back until LiDAR's first frame).
_lidar_ready = threading.Event()
_stream_frame_counts: "dict[str, int]" = {"lidar-publisher": 0, "camera-publisher": 0}
_stream_finished: "dict[str, bool]" = {"lidar-publisher": False, "camera-publisher": False}
_stream_counts_cond = threading.Condition()

# Max frames one branch may run ahead of the other before it is paced back.
# Must stay at 1 while publish rendezvous keys on the in-flight frame index:
# tolerance 2 lets the fast side enter rendezvous(N+1) while the slow side is
# still blocked in rendezvous(N), so they never meet and both hit the 5s timeout.
LAG_TOLERANCE = max(1, int(os.environ.get("LIDAR_CAM_LAG_TOLERANCE", "1")))


def _sibling(name: str) -> str:
  return "camera-publisher" if name == "lidar-publisher" else "lidar-publisher"


def _mark_stream_finished(name: str) -> None:
  """Release a sibling that may be waiting on this (now-stopped) stream."""
  with _stream_counts_cond:
    _stream_finished[name] = True
    _stream_counts_cond.notify_all()
  # Also wake any rendezvous waiter blocked on this stream.
  with _rendezvous_cond:
    _rendezvous_cond.notify_all()


def _record_frame(name: str, published: int) -> None:
  with _stream_counts_cond:
    _stream_frame_counts[name] = published
    _stream_counts_cond.notify_all()


def _wait_for_pace(name: str, published: int, proc: subprocess.Popen) -> bool:
  """Block while this stream is >=LAG_TOLERANCE frames ahead of its sibling.

  Not reading the FIFO fills the pipe, back-pressuring this branch's GStreamer
  chain so it physically slows to the sibling's rate. Returns False if the
  pipeline exited while waiting so the caller stops.
  """
  other = _sibling(name)
  with _stream_counts_cond:
    while True:
      # Camera also holds until LiDAR's first frame (GPU model-load skew).
      startup_hold = (name == "camera-publisher") and not _lidar_ready.is_set()
      if _stream_finished.get(other, False):
        return True  # sibling gone: don't stall waiting for it to advance
      ahead = published - _stream_frame_counts.get(other, 0)
      if not startup_hold and ahead < LAG_TOLERANCE:
        return True
      if proc.poll() is not None:
        return False
      _stream_counts_cond.wait(timeout=0.5)


def run_stream(
  name: str,
  proc: subprocess.Popen,
  fifo_path: str,
  topic: str,
  publish_raw: bool,
  raw_topic: str,
  frame_rate: float,
  build_message,
  image_preview: "dict | None" = None,
  pointcloud_preview: "dict | None" = None,
  is_lidar: bool = False,
) -> None:
  """Read `proc`'s FIFO and publish detections to MQTT until it exits."""
  fifo_result: list = [None]
  fifo_thread = _open_fifo_background(fifo_path, fifo_result)

  gst_to_wall = make_gst_to_wall()

  frame_index_cell = [None]
  preview = image_preview or pointcloud_preview
  # Allow getpointcloud/getimage before the first detection line arrives.
  if preview is not None:
    frame_index_cell[0] = preview["start_index"]
  resubscribe = None
  if preview is not None:
    def resubscribe(c: mqtt.Client) -> None:
      setup_sensor_cmd_responder(
        c,
        preview["sensor_id"],
        frame_index_cell,
        image_preview=image_preview,
        pointcloud_preview=pointcloud_preview,
      )

  client = connect_mqtt(name, on_connect_setup=resubscribe)

  fifo_thread.join(timeout=30.0)
  if fifo_result[0] is None:
    raise RuntimeError(f"[{name}] FIFO not opened within 30s - pipeline likely failed to start")

  published = 0
  fps = float(frame_rate)
  last_ts: "float | None" = None

  with fifo_result[0] as fifo:
    for line in fifo:
      rc = proc.poll()
      if rc is not None and rc != 0:
        raise RuntimeError(f"[{name}] GStreamer pipeline exited with code {rc}")

      line = line.strip()
      if not line:
        continue

      # Back-pressure this FIFO if we are running ahead of the sibling stream.
      if not _wait_for_pace(name, published, proc):
        break

      try:
        raw = json.loads(line)
      except json.JSONDecodeError as exc:
        print(f"[{name}] JSON error frame={published}: {exc}", flush=True)
        continue

      if is_lidar and not _lidar_ready.is_set():
        _lidar_ready.set()
        with _stream_counts_cond:
          _stream_counts_cond.notify_all()
        print(f"[{name}] first LiDAR frame processed - releasing camera stream", flush=True)

      gst_ns = raw.get("lidar_frame", {}).get("exit_source_timestamp")
      now = gst_to_wall(int(gst_ns)) if gst_ns is not None else time.time()
      if last_ts is not None:
        fps = 0.9 * fps + 0.1 * (1.0 / max(now - last_ts, 0.001))
      last_ts = now

      # Build first, then rendezvous so cam+lidar MQTT arrive together for fusion.
      msg = build_message(raw, gst_to_wall, fps)
      msg = rendezvous_stamp_message(name, published, msg)

      if sum(len(v) for v in msg["objects"].values()) > 0:
        client = safe_publish(client, name, topic, json.dumps(msg), on_connect_setup=resubscribe)
      if publish_raw:
        client = safe_publish(client, name, raw_topic, line, on_connect_setup=resubscribe)

      if preview is not None:
        start = preview["start_index"]
        stop = preview["stop_index"]
        span = (stop - start + 1) if (stop is not None and preview["loop"]) else None
        frame_index_cell[0] = start + (published % span if span else published)

      published += 1
      _record_frame(name, published)

      if published % 100 == 0:
        counts = {k: len(v) for k, v in msg["objects"].items()}
        if is_lidar:
          # With the pace gate the lag stays bounded (|lag| <= LAG_TOLERANCE).
          with _stream_counts_cond:
            cam_count = _stream_frame_counts.get("camera-publisher", 0)
          lag = published - cam_count
          print(
            f"[{name}] frames={published} fps={fps:.1f} objects={counts}"
            f" cam={cam_count} (lag={lag})",
            flush=True,
          )
        else:
          print(f"[{name}] frames={published} fps={fps:.1f} objects={counts}", flush=True)

  if proc.wait(timeout=10) != 0:
    raise RuntimeError(f"[{name}] inference process exited with code {proc.returncode}")
  print(f"[{name}] Done - published {published} frames", flush=True)


# ── Pipeline builders ──────────────────────────────────────────────────────────

def _camera_chain_parts() -> list:
  parts = [
    f"multifilesrc location={shlex.quote(CAM_DATA_PATH)} start-index={CAM_START_INDEX}",
  ]
  if CAM_STOP_INDEX is not None:
    parts.append(f"stop-index={CAM_STOP_INDEX}")
  if CAM_LOOP:
    parts.append("loop=true")
  parts += [
    "caps=image/jpeg",
    "! jpegdec",
    "! videoconvert",
    "! video/x-raw,format=BGR",
    f"! gvafpsthrottle target-fps={CAM_FRAME_RATE}",
    f"! gvadetect model={shlex.quote(CAM_MODEL)}"
    f" model-proc={shlex.quote(CAM_MODEL_PROC)}"
    f" device={shlex.quote(CAM_DEVICE)}"
    f" threshold={CAM_SCORE_THRESHOLD}",
    "! gvametaconvert add-tensor-data=false format=json",
    f"! gvametapublish method=file file-format=json-lines file-path={shlex.quote(CAM_FIFO)}",
    "! fakesink sync=false",
  ]
  return parts


def _build_lidar_command() -> list:
  command = [
    os.path.join(POINTPILLARS_MODEL_DIR, "venv", "bin", "python"), "-u",
    "/home/pipeline-server/user_scripts/pointpillars_worker.py",
    "--data-path", LIDAR_DATA_PATH,
    "--start-index", str(LIDAR_START_INDEX),
    "--stop-index", str(LIDAR_STOP_INDEX),
    "--device", LIDAR_DEVICE,
    "--threshold", str(LIDAR_SCORE_THRESHOLD),
    "--frame-rate", str(LIDAR_FRAME_RATE),
    "--output", LIDAR_FIFO,
  ]
  if LIDAR_LOOP:
    command.append("--loop")
  return command


# ── Main ───────────────────────────────────────────────────────────────────────

def main() -> None:
  print(
    f"[lidar-publisher] lidar_sensor={LIDAR_SENSOR_ID} cam_sensor={CAM_SENSOR_ID} "
    f"broker={BROKER}:{PORT} lidar_topic={LIDAR_TOPIC} cam_topic={CAM_TOPIC} "
    f"lidar_device={LIDAR_DEVICE} cam_device={CAM_DEVICE}",
    flush=True,
  )

  _make_fifo(CAM_FIFO)
  _make_fifo(LIDAR_FIFO)

  pipeline_cmd = " ".join(["gst-launch-1.0"] + _camera_chain_parts())
  print(f"[lidar-publisher] Starting camera pipeline: {pipeline_cmd}", flush=True)
  camera_proc = subprocess.Popen(shlex.split(pipeline_cmd), stderr=sys.stderr)
  worker_env = os.environ.copy()
  worker_env["PYTHONPATH"] = os.path.join(POINTPILLARS_MODEL_DIR, "source")
  lidar_proc = subprocess.Popen(_build_lidar_command(), env=worker_env, stderr=sys.stderr)
  print(f"[lidar-publisher] Camera pid={camera_proc.pid}, LiDAR pid={lidar_proc.pid}", flush=True)

  @atexit.register
  def _cleanup():
    for proc in (camera_proc, lidar_proc):
      if proc.poll() is None:
        proc.terminate()
        try:
          proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
          proc.kill()
    for path in (CAM_FIFO, LIDAR_FIFO):
      try:
        os.remove(path)
      except FileNotFoundError:
        pass

  errors: list = []

  def _run_and_capture(
    name, proc, fifo_path, topic, publish_raw, raw_topic, frame_rate, build_message,
    image_preview=None, pointcloud_preview=None, is_lidar=False,
  ):
    try:
      run_stream(
        name, proc, fifo_path, topic, publish_raw, raw_topic, frame_rate, build_message,
        image_preview=image_preview, pointcloud_preview=pointcloud_preview, is_lidar=is_lidar,
      )
    except Exception as exc:  # noqa: BLE001 - propagate stream failures to the parent process
      print(f"[{name}] FATAL: {exc}", flush=True)
      errors.append(exc)
      for process in (camera_proc, lidar_proc):
        if process.poll() is None:
          process.terminate()
    finally:
      # Unblock a sibling that may be waiting on this stream's pace gate.
      _mark_stream_finished(name)

  camera_thread = threading.Thread(
    target=_run_and_capture,
    args=("camera-publisher", camera_proc, CAM_FIFO, CAM_TOPIC, CAM_PUBLISH_RAW, CAM_RAW_TOPIC, CAM_FRAME_RATE, build_camera_message),
    kwargs={
      "image_preview": {
        "sensor_id": CAM_SENSOR_ID,
        "data_path": CAM_DATA_PATH,
        "start_index": CAM_START_INDEX,
        "stop_index": CAM_STOP_INDEX,
        "loop": CAM_LOOP,
      },
    },
    daemon=True,
  )
  camera_thread.start()

  _run_and_capture(
    "lidar-publisher", lidar_proc, LIDAR_FIFO, LIDAR_TOPIC, LIDAR_PUBLISH_RAW, LIDAR_RAW_TOPIC, LIDAR_FRAME_RATE, build_lidar_message,
    # No image_preview: LiDAR is not a video sensor. Scene-detail thumbnails
    # and calibrate use getimage/getcalibrationimage only for the camera.
    pointcloud_preview={
      "sensor_id": LIDAR_SENSOR_ID,
      "data_path": LIDAR_DATA_PATH,
      "start_index": LIDAR_START_INDEX,
      "stop_index": LIDAR_STOP_INDEX,
      "loop": LIDAR_LOOP,
      "max_points": LIDAR_VIZ_MAX_POINTS,
    },
    is_lidar=True,
  )

  camera_thread.join()
  _mqtt_state.shutdown()

  if errors:
    sys.exit(1)


if __name__ == "__main__":
  main()
