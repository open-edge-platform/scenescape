# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Canonical observation data (tracker/schema/observation-data.schema.json).

Converts observation processor responses, as dicts of
``google.protobuf.json_format.MessageToDict(response, preserving_proto_field_name=True)``,
into the canonical snake_case format: one line per camera frame, enums as short lower-case
names, matrices as rows.  Standard library only: the module also runs inside the
observation processor container, next to ``batch_client.py``.
"""

from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

MEASUREMENT_SIZE = 7

_STATUS_PREFIX = "MEASUREMENT_STATUS_"
_DEPTH_SOURCE_PREFIX = "DEPTH_SOURCE_"
_MODE_PREFIX = "CONDITIONING_MODE_"

# Request modes of the harness config (observation_processor.mode) and their proto names.
REQUEST_MODES = {
  "auto": "CONDITIONING_MODE_AUTO",
  "full": "CONDITIONING_MODE_FULL",
  "frustum_only": "CONDITIONING_MODE_FRUSTUM_ONLY",
}


def _enum_name(value: Any, prefix: str, field: str) -> str:
  """Short lower-case name of a proto enum value given by name, e.g. ``MEASUREMENT_STATUS_OK`` -> ``ok``."""
  name = str(value)
  if not name.startswith(prefix) or name.endswith("UNSPECIFIED"):
    raise ValueError(f"unexpected {field}: {value!r}")
  return name[len(prefix):].lower()


def _rows(values: Sequence[float], size: int, field: str) -> List[List[float]]:
  """Row-major flat list -> list of rows."""
  if len(values) != size * size:
    raise ValueError(f"{field} must have {size * size} values, got {len(values)}")
  return [[float(values[row * size + col]) for col in range(size)] for row in range(size)]


def _vector3(value: Optional[Dict[str, Any]]) -> List[float]:
  """Proto Vector3 dict -> [x, y, z]; omitted components are 0 (proto3 defaults)."""
  value = value or {}
  return [float(value.get(axis, 0.0)) for axis in ("x", "y", "z")]


def _measurement(value: Dict[str, Any]) -> Dict[str, Any]:
  mean = [float(v) for v in value.get("mean", [])]
  if len(mean) != MEASUREMENT_SIZE:
    raise ValueError(f"measurement.mean must have {MEASUREMENT_SIZE} values, got {len(mean)}")
  return {
    "mean": mean,
    "noise_covariance": _rows(value.get("noise_covariance", []), MEASUREMENT_SIZE,
                              "measurement.noise_covariance"),
    "z_measured": bool(value.get("z_measured", False)),
    "has_orientation": bool(value.get("has_orientation", False)),
  }


def _frustum(value: Dict[str, Any]) -> Dict[str, Any]:
  return {
    "ray_origin": _vector3(value.get("ray_origin")),
    "ray": _vector3(value.get("ray")),
    "mean": _vector3(value.get("mean")),
    "covariance": _rows(value.get("covariance", []), 3, "frustum.covariance"),
    "depth_est": float(value.get("depth_est", 0.0)),
    "depth_sigma": float(value.get("depth_sigma", 0.0)),
    "depth_lo": float(value.get("depth_lo", 0.0)),
    "depth_hi": float(value.get("depth_hi", 0.0)),
    "score": float(value.get("score", 0.0)),
    "edge_valid_mask": int(value.get("edge_valid_mask", 0)),
  }


def _amodal(value: Dict[str, Any]) -> Dict[str, Any]:
  return {
    "depth": float(value.get("depth", 0.0)),
    "depth_variance": float(value.get("depth_variance", 0.0)),
  }


def detection_measurement(entry: Dict[str, Any], category: str) -> Dict[str, Any]:
  """One ``DetectionMeasurement`` dict -> canonical measurement entry of *category*."""
  status = _enum_name(entry.get("status"), _STATUS_PREFIX, "status")
  result: Dict[str, Any] = {
    "detection_id": str(entry.get("detection_id", "")),
    "category": category,
    "status": status,
  }
  if status == "ok":
    result["depth_source"] = _enum_name(entry.get("depth_source"), _DEPTH_SOURCE_PREFIX,
                                        "depth_source")
    result["measurement"] = _measurement(entry.get("measurement", {}))
  if "frustum" in entry:
    result["frustum"] = _frustum(entry["frustum"])
  if "amodal" in entry:
    result["amodal"] = _amodal(entry["amodal"])
  return result


def response_measurements(response: Dict[str, Any], category: str,
                          detection_count: int) -> List[Dict[str, Any]]:
  """Canonical measurements of one ``ProcessDetectionsResponse`` dict for *category*.

  Raises:
    ValueError: If the response does not hold one measurement per request detection.
  """
  entries = response.get("measurements", [])
  if len(entries) != detection_count:
    raise ValueError(f"response has {len(entries)} measurements for {detection_count} detections")
  return [detection_measurement(entry, category) for entry in entries]


def response_mode(response: Dict[str, Any]) -> str:
  """Applied conditioning mode of a response dict: ``full`` or ``frustum_only``."""
  mode = _enum_name(response.get("mode"), _MODE_PREFIX, "mode")
  if mode == "auto":
    raise ValueError("response mode must not be auto")
  return mode


def observation_frame(scene_id: str, camera_id: str, timestamp: str, mode: str,
                      measurements: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
  """One canonical observation-data line."""
  return {
    "scene_id": scene_id,
    "camera_id": camera_id,
    "timestamp": timestamp,
    "mode": mode,
    "measurements": list(measurements),
  }


def frame_boxes(frame: Dict[str, Any]) -> Dict[str, List[Tuple[str, Dict[str, float]]]]:
  """(detection_id, pixel box) of a camera-data frame per category, in detection order.

  The detection id is the index in the frame's ``objects[category]`` list, so a measurement
  links back to its input detection.  Detections without ``bounding_box_px`` have no
  measurement and are skipped.
  """
  boxes: Dict[str, List[Tuple[str, Dict[str, float]]]] = {}
  for category, detections in (frame.get("objects") or {}).items():
    boxes[category] = [
      (str(index), {key: float(detection["bounding_box_px"][key])
                    for key in ("x", "y", "width", "height")})
      for index, detection in enumerate(detections)
      if detection.get("bounding_box_px") is not None
    ]
  return boxes
