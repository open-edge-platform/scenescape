# SPDX-FileCopyrightText: (C) 2022 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import math
import json
import uuid
from datetime import datetime

import numpy as np
import robot_vision as rv

from controller.moving_object import (DEFAULT_EDGE_LENGTH,
                                      DEFAULT_TRACKING_RADIUS,
                                      SPEED_THRESHOLD_ON)
from controller.tracking import (MAX_UNRELIABLE_TIME,
                                 NON_MEASUREMENT_TIME_DYNAMIC,
                                 NON_MEASUREMENT_TIME_STATIC,
                                 DEFAULT_SUSPENDED_TRACK_TIMEOUT_SECS,
                                 Tracking)
from scene_common import log
from scene_common.association import (
  ASSOCIATION_METHOD_EUCLIDEAN,
  ASSOCIATION_METHOD_POSITION_MAHALANOBIS,
  DEFAULT_ASSOCIATION_EUCLIDEAN_MAX_RADIUS_M,
  DEFAULT_ASSOCIATION_GATE_PROBABILITY,
  DEFAULT_ASSOCIATION_MAHALANOBIS_MAX_RADIUS_M,
  VALID_ASSOCIATION_METHODS,
)
from scene_common.geometry import Point
from scene_common.timestamp import get_epoch_time


def _default_max_radius_for_method(method):
  """Fallback max_radius_m when the configured value is missing or invalid.

  None for ``euclidean``: it gates on the objects' tracking_radius instead.
  """
  if method == ASSOCIATION_METHOD_POSITION_MAHALANOBIS:
    return DEFAULT_ASSOCIATION_MAHALANOBIS_MAX_RADIUS_M
  return None


def _parse_max_radius_m(value, default_max_radius_m):
  """Return ``value`` as a finite float >= 0, or ``default_max_radius_m`` when it is missing or invalid."""
  if value is None:
    return default_max_radius_m
  default_label = "the objects' tracking_radius" if default_max_radius_m is None else default_max_radius_m
  try:
    max_radius_m = float(value)
  except (TypeError, ValueError):
    log.error(f"Invalid association max_radius_m {value!r}; using {default_label}")
    return default_max_radius_m
  if not math.isfinite(max_radius_m) or max_radius_m < 0.0:
    log.error(f"Association max_radius_m {max_radius_m} must be finite and >= 0; using {default_label}")
    return default_max_radius_m
  return max_radius_m


FILTER_CONFIG_KEYS = ("process_noise", "base_measurement_noise", "init_state_covariance")


def default_filter_config():
  """The filter settings of robot_vision's production constants, shared with the Tracker service."""
  return {
    "process_noise": rv.tracking.PRODUCTION_PROCESS_NOISE,
    "base_measurement_noise": rv.tracking.PRODUCTION_MEASUREMENT_NOISE,
    "init_state_covariance": rv.tracking.PRODUCTION_INIT_STATE_COVARIANCE,
  }


def _parse_number(value, valid):
  """Return ``value`` as a float when it is a JSON number (not a bool) that passes ``valid``, else None."""
  if isinstance(value, bool) or not isinstance(value, (int, float)):
    return None
  try:
    number = float(value)
  except OverflowError:  # an int beyond the float range
    return None
  if not math.isfinite(number) or not valid(number):
    return None
  return number


def normalize_filter_config(filter_config=None):
  """Return a validated ``filter`` config dict: process_noise (q), base_measurement_noise (r) and
  init_state_covariance (P0), each a finite number > 0.

  An absent field takes robot_vision's production constant itself (not a parsed copy), so the defaults are
  bit-identical to the constants. An invalid field is logged and takes its default; a block that is not an object
  takes all defaults; unknown fields are dropped with a warning.
  """
  defaults = default_filter_config()
  if filter_config is None:
    return defaults
  if not isinstance(filter_config, dict):
    log.error(f"Invalid filter config in tracker config file: expected an object, got {filter_config!r}; "
              "using the defaults")
    return defaults
  unknown = sorted(str(key) for key in filter_config if key not in FILTER_CONFIG_KEYS)
  if unknown:
    log.warning(f"Ignoring unknown filter config fields: {', '.join(unknown)}")
  config = {}
  for key in FILTER_CONFIG_KEYS:
    if key not in filter_config:
      config[key] = defaults[key]
      continue
    value = _parse_number(filter_config[key], lambda number: number > 0.0)
    if value is None:
      log.error(f"Invalid filter {key} {filter_config[key]!r}: expected a finite number > 0; using {defaults[key]}")
      value = defaults[key]
    config[key] = value
  return config


def normalize_association_config(association_config=None):
  """Return a validated association config dict with defaults filled in.

  A missing or invalid ``max_radius_m`` defaults per method: the 10 m ceiling
  for ``position_mahalanobis``; None for ``euclidean``, which then gates on the
  frame's average object tracking_radius, as before the association block.

  Raises:
    ValueError: If ``method`` is present and not a supported association method.
  """
  config = dict(association_config or {})

  method = config.get("method", ASSOCIATION_METHOD_POSITION_MAHALANOBIS)
  # A non-string method (a JSON list or object) is unhashable: the frozenset lookup would raise TypeError.
  if not isinstance(method, str) or method not in VALID_ASSOCIATION_METHODS:
    raise ValueError(
      "Invalid association method {!r} (expected {})".format(
        method, ", ".join(sorted(VALID_ASSOCIATION_METHODS)))
    )
  config["method"] = method
  default_max_radius_m = _default_max_radius_for_method(method)

  try:
    gate_probability = float(config.get("gate_probability", DEFAULT_ASSOCIATION_GATE_PROBABILITY))
  except (TypeError, ValueError):
    log.error(f"Invalid association gate_probability {config.get('gate_probability')!r}; "
              f"using {DEFAULT_ASSOCIATION_GATE_PROBABILITY}")
    gate_probability = DEFAULT_ASSOCIATION_GATE_PROBABILITY
  if not 0.0 < gate_probability <= 1.0:
    log.error(f"Association gate_probability {gate_probability} out of range (0, 1]; "
              f"using {DEFAULT_ASSOCIATION_GATE_PROBABILITY}")
    gate_probability = DEFAULT_ASSOCIATION_GATE_PROBABILITY
  config["gate_probability"] = gate_probability

  max_radius_m = _parse_max_radius_m(config.get("max_radius_m"), default_max_radius_m)
  config["max_radius_m"] = max_radius_m

  # Absent: each service keeps its own birth-clustering radius (see IntelLabsTracking._birth_cluster_radius).
  # Invalid: keep the key and use robot_vision's default, so euclidean without max_radius_m does not fall
  # through to the objects' tracking_radius.
  if "birth_cluster_radius_m" in config:
    birth_cluster_radius_m = _parse_number(config["birth_cluster_radius_m"], lambda number: number >= 0.0)
    if birth_cluster_radius_m is None:
      birth_cluster_radius_m = rv.tracking.DEFAULT_BIRTH_CLUSTER_RADIUS_M
      log.error(f"Invalid association birth_cluster_radius_m {config['birth_cluster_radius_m']!r}: "
                f"expected a finite number >= 0; using {birth_cluster_radius_m}")
    config["birth_cluster_radius_m"] = birth_cluster_radius_m
  return config


def warn_association_config(association_config):
  """Warn about a normalized config that works but defeats the gate; once, where the config is loaded."""
  max_radius_m = association_config["max_radius_m"]
  if (association_config["method"] == ASSOCIATION_METHOD_POSITION_MAHALANOBIS
      and max_radius_m <= DEFAULT_ASSOCIATION_EUCLIDEAN_MAX_RADIUS_M + 1e-6):
    log.warning(
      f"association.method is position_mahalanobis with max_radius_m={max_radius_m}; "
      f"ADR-0019 recommends raising max_radius_m (e.g. {DEFAULT_ASSOCIATION_MAHALANOBIS_MAX_RADIUS_M}) "
      "so the chi-squared gate can widen with predicted uncertainty")


def uses_tracking_radius(association_config):
  """Whether a normalized association config gates on the objects' tracking_radius (``euclidean`` without
  ``max_radius_m``)."""
  return (association_config["method"] == ASSOCIATION_METHOD_EUCLIDEAN
          and association_config["max_radius_m"] is None)


def average_tracking_radius(objects):
  """Mean tracking_radius of a frame's objects, DEFAULT_TRACKING_RADIUS without objects."""
  if not objects:
    return DEFAULT_TRACKING_RADIUS
  return sum(obj.tracking_radius for obj in objects) / len(objects)


def association_match_params(association_config=None, tracking_radius_m=DEFAULT_TRACKING_RADIUS):
  """Map association config to robot_vision match() parameters.

  ``euclidean`` without ``max_radius_m`` gates on ``tracking_radius_m``.
  """
  config = normalize_association_config(association_config)
  method = config["method"]
  gate_probability = config["gate_probability"]
  max_radius_m = config["max_radius_m"]

  if method == ASSOCIATION_METHOD_POSITION_MAHALANOBIS:
    # Gate on (x, y, z) innovation — 3 degrees of freedom.
    return (
      rv.tracking.DistanceType.PositionMahalanobis,
      rv.tracking.chi2_threshold(gate_probability, 3),
      max_radius_m,
    )

  radius_m = tracking_radius_m if max_radius_m is None else max_radius_m
  return (
    rv.tracking.DistanceType.Euclidean,
    radius_m,
    radius_m,
  )


def _circle_window(method, max_radius_m):
  return {
    "method": method,
    "shape": "circle",
    "radius_m": max_radius_m,
  }


def build_association_window(association_config, measurement_covariance=None,
                             tracking_radius_m=DEFAULT_TRACKING_RADIUS, z_measured=False):
  """Build MQTT ``association_window`` geometry for UI visualization.

  Euclidean association is a circle of radius ``max_radius_m``, or
  ``tracking_radius_m`` without it. Position Mahalanobis association gates x, y
  and z (χ² df=3) when the track and the detection both measured z, x and y
  (df=2) otherwise; the published window is the XY shadow of the track's gate,
  the ellipse of the 2×2 XY block of ``S_pred`` at df=3 for a track with
  measured z (``z_measured``) and df=2 without, with each semi-axis clipped to
  ``max_radius_m`` so the drawn region stays inside the hard association
  ceiling; without a usable covariance it falls back to the ``max_radius_m``
  circle.
  """
  config = normalize_association_config(association_config)
  method = config["method"]
  max_radius_m = config["max_radius_m"]
  max_radius_m = float(tracking_radius_m if max_radius_m is None else max_radius_m)

  if method == ASSOCIATION_METHOD_EUCLIDEAN or measurement_covariance is None:
    return _circle_window(method, max_radius_m)

  cov = np.asarray(measurement_covariance, dtype=float)
  if cov.ndim != 2 or cov.shape[0] < 2 or cov.shape[1] < 2:
    return _circle_window(method, max_radius_m)

  s00 = float(cov[0, 0])
  s01 = 0.5 * float(cov[0, 1] + cov[1, 0])
  s11 = float(cov[1, 1])
  if not (math.isfinite(s00) and math.isfinite(s01) and math.isfinite(s11)):
    return _circle_window(method, max_radius_m)

  # Closed-form eigendecomposition of the symmetric 2×2 S_xy, run for every
  # published object every frame; numpy.linalg.eigh made this call 5x slower.
  mean = 0.5 * (s00 + s11)
  spread = math.hypot(0.5 * (s00 - s11), s01)
  # The XY shadow of the track's gate: position_chi2 picks df from sticky measured z.
  chi2 = float(rv.tracking.position_chi2(config["gate_probability"], z_measured))

  return {
    "method": method,
    "shape": "ellipse",
    # An ellipse with both semi-axes ≤ R lies inside the disk of radius R used as the hard gate.
    "semi_major_m": min(math.sqrt(chi2 * max(mean + spread, 0.0)), max_radius_m),
    "semi_minor_m": min(math.sqrt(chi2 * max(mean - spread, 0.0)), max_radius_m),
    "angle_rad": 0.5 * math.atan2(2.0 * s01, s00 - s11),
  }


def _normalized_quaternion(rotation):
  """Return a finite unit ``[x, y, z, w]`` quaternion, or ``None`` when invalid."""
  try:
    quaternion = np.asarray(rotation, dtype=float)
  except (TypeError, ValueError):
    return None
  if quaternion.shape != (4,) or not np.all(np.isfinite(quaternion)):
    return None
  norm = np.linalg.norm(quaternion)
  if norm == 0.0:
    return None
  return quaternion / norm


def _quaternion_to_yaw(rotation):
  """Return Z-axis yaw in radians from an ``[x, y, z, w]`` quaternion.

  Implemented manually instead of
  ``scipy.spatial.transform.Rotation.from_quat(...).as_euler(...)`` for
  performance: benchmarking showed this atan2-only path is ~2.2x faster
  per call (~3.5us vs ~8.0us) since it avoids scipy's Cython overhead which
  is amortized only with batch processing.
  """
  quaternion = _normalized_quaternion(rotation)
  if quaternion is None:
    return 0.0

  x, y, z, w = quaternion
  sin_yaw_cos_pitch = 2.0 * (w * z + x * y)
  cos_yaw_cos_pitch = 1.0 - 2.0 * (y * y + z * z)
  return math.atan2(sin_yaw_cos_pitch, cos_yaw_cos_pitch)


def _quaternion_to_zyx_euler(rotation):
  """Return ``(yaw, pitch, roll)`` radians for intrinsic ZYX from ``[x, y, z, w]``."""
  quaternion = _normalized_quaternion(rotation)
  if quaternion is None:
    return 0.0, 0.0, 0.0

  x, y, z, w = quaternion
  sin_roll_cos_pitch = 2.0 * (w * x + y * z)
  cos_roll_cos_pitch = 1.0 - 2.0 * (x * x + y * y)
  roll = math.atan2(sin_roll_cos_pitch, cos_roll_cos_pitch)

  sin_pitch = 2.0 * (w * y - z * x)
  sin_pitch = max(-1.0, min(1.0, sin_pitch))
  pitch = math.asin(sin_pitch)

  yaw = _quaternion_to_yaw(quaternion)
  return yaw, pitch, roll


def _yaw_to_quaternion(yaw):
  """Return an ``[x, y, z, w]`` quaternion for a Z-axis-only ``yaw`` in radians."""
  return [0.0, 0.0, math.sin(yaw / 2.0), math.cos(yaw / 2.0)]


def _multiply_quaternions(left, right):
  """Hamilton product ``left ⊗ right`` for ``[x, y, z, w]`` quaternions."""
  lx, ly, lz, lw = left
  rx, ry, rz, rw = right
  return [
    lw * rx + lx * rw + ly * rz - lz * ry,
    lw * ry - lx * rz + ly * rw + lz * rx,
    lw * rz + lx * ry - ly * rx + lz * rw,
    lw * rw - lx * rx - ly * ry - lz * rz,
  ]


def _compose_yaw_with_attitude(yaw, attitude_rotation):
  """Publish filtered/velocity ``yaw`` with passthrough pitch/roll from ``attitude_rotation``.

  Phase 1 orientation policy: Robot Vision still filters yaw only under the
  floor-plane model. When an orienting detection (or sticky prior publish)
  supplies a full quaternion, keep its pitch and roll by left-multiplying a
  Z-yaw delta (``R_z(yaw - yaw_det) * R_att``). Without a usable attitude,
  fall back to a pure yaw quaternion.
  """
  attitude = _normalized_quaternion(attitude_rotation)
  if attitude is None:
    return _yaw_to_quaternion(yaw)
  yaw_delta = yaw - _quaternion_to_yaw(attitude)
  if yaw_delta == 0.0:
    return attitude.tolist()
  return _multiply_quaternions(_yaw_to_quaternion(yaw_delta), attitude)


# When sticky Kalman yaw lags a smooth camera-driven turn (common under
# intermittent LiDAR), prefer velocity heading for publish. Below this
# absolute yaw error, keep the filtered orienting-sensor yaw.
YAW_VELOCITY_DISAGREE_RAD = 0.6


def _wrap_angle(angle):
  """Wrap an angle in radians to ``(-pi, pi]``."""
  return (angle + math.pi) % (2.0 * math.pi) - math.pi


def _kalman_yaw_disagrees_with_velocity(tracked_object,
                                       min_speed=SPEED_THRESHOLD_ON,
                                       max_agree_rad=YAW_VELOCITY_DISAGREE_RAD):
  """True when motion heading and Kalman yaw diverge while the object is moving."""
  speed = math.hypot(tracked_object.vx, tracked_object.vy)
  if speed < min_speed:
    return False
  velocity_heading = math.atan2(tracked_object.vy, tracked_object.vx)
  return abs(_wrap_angle(velocity_heading - tracked_object.yaw)) > max_agree_rad


# Indices into robot_vision's state vector (rv::tracking::StateIndex):
# [x, y, vx, vy, ax, ay, z, vz, length, width, height, yaw, yaw_rate]
_STATE_X, _STATE_Y, _STATE_VX, _STATE_VY, _STATE_Z, _STATE_VZ = 0, 1, 2, 3, 6, 7
_STATE_LENGTH, _STATE_WIDTH, _STATE_HEIGHT = 8, 9, 10
_STATE_SIZE = 13


def _finite_block(block):
  """Row-major list of a finite covariance block, ``None`` when any value is not finite."""
  if not np.all(np.isfinite(block)):
    return None
  return block.reshape(-1).tolist()


def build_track_uncertainty(error_covariance, z_measured):
  """Covariance of the published track state (MQTT ``uncertainty``), from the filter's P.

  Only for a centre-of-mass track (experimental observation processor). Each value is a row-major
  3x3 block of P as 9 numbers; cross-block terms are not published and a block with a non-finite
  value is absent. With the observation processor the Controller publishes the filter's size, so
  ``size`` is included the same way as on the Tracker service.

  - ``translation`` [m²]: x, y and the published z, the footprint base z - height / 2, so the z
    entries are J P Jᵀ with J(z_pub) = [1 on z, -1/2 on height].
  - ``velocity`` [m²/s²]: vx, vy, vz.
  - ``size`` [m²]: length, width, height.
  - Without measured z the z row and column of translation and velocity are 0.

  Yaw variance is deferred; see the probabilistic-tracking plan.

  Returns ``None`` when no value is finite.
  """
  covariance = np.asarray(error_covariance, dtype=float)
  if covariance.shape != (_STATE_SIZE, _STATE_SIZE):
    return None
  covariance = 0.5 * (covariance + covariance.T)

  # Only the states of a block enter it: a non-finite value elsewhere in P must not leak into it.
  if z_measured:
    position_index = [_STATE_X, _STATE_Y, _STATE_Z, _STATE_HEIGHT]
    to_published = np.array([[1.0, 0.0, 0.0, 0.0],
                             [0.0, 1.0, 0.0, 0.0],
                             [0.0, 0.0, 1.0, -0.5]])
    translation = to_published @ covariance[np.ix_(position_index, position_index)] @ to_published.T
  else:
    # The z row and column are 0, so the unused z and height variances must not enter the block
    # (a non-finite one would spread into x and y through 0 * nan).
    translation = np.zeros((3, 3))
    translation[:2, :2] = covariance[np.ix_([_STATE_X, _STATE_Y], [_STATE_X, _STATE_Y])]
  velocity_index = [_STATE_VX, _STATE_VY, _STATE_VZ]
  size_index = [_STATE_LENGTH, _STATE_WIDTH, _STATE_HEIGHT]
  blocks = {
    "translation": translation,
    "velocity": covariance[np.ix_(velocity_index, velocity_index)].copy(),
    "size": covariance[np.ix_(size_index, size_index)].copy(),
  }

  uncertainty = {}
  for name, block in blocks.items():
    if not z_measured and name in ("translation", "velocity"):
      block[2, :] = 0.0
      block[:, 2] = 0.0
    values = _finite_block(block)
    if values is not None:
      uncertainty[name] = values
  return uncertainty or None


def _uses_kalman_yaw(tracked_object, sscape_object):
  """True when the track's yaw comes from an orienting sensor, so the filter yaw is published
  (unless it disagrees with the velocity heading)."""
  attrs = tracked_object.attributes or {}
  return (
    attrs.get('orientation_observed') == 'true'
    or attrs.get('has_orientation') == 'true'
    or sscape_object.has_detection_rotation
  )


class IntelLabsTracking(Tracking):
  # The last frame's gate when association gates on tracking_radius; also the drawn association window.
  tracking_radius_m = DEFAULT_TRACKING_RADIUS
  # The ignored tracking_radius warning is logged once per tracker and association config, not every frame.
  _ignored_tracking_radius_warned = False

  def __init__(self, max_unreliable_time, non_measurement_time_dynamic, non_measurement_time_static, effective_object_update_rate, suspended_track_timeout_secs=DEFAULT_SUSPENDED_TRACK_TIMEOUT_SECS, reid_config_data=None, name=None, association_config=None, filter_config=None):
    """Initialize the tracker with tracker configuration parameters"""
    super().__init__(reid_config_data=reid_config_data)
    self.name = name if name is not None else "IntelLabsTracking"
    self.association_config = normalize_association_config(association_config)
    # Startup-only: read once here, kept for the category trackers this tracker creates.
    self.filter_config = normalize_filter_config(filter_config)
    # ref_camera_frame_rate is used to determine the frame-based param values
    self.ref_camera_frame_rate = effective_object_update_rate
    tracker_config = rv.tracking.TrackManagerConfig()

    tracker_config.default_process_noise = self.filter_config["process_noise"]
    tracker_config.default_measurement_noise = self.filter_config["base_measurement_noise"]
    tracker_config.init_state_covariance = self.filter_config["init_state_covariance"]
    tracker_config.motion_models = list(rv.tracking.PRODUCTION_MOTION_MODELS)

    if self.check_valid_time_parameters(max_unreliable_time, non_measurement_time_dynamic, non_measurement_time_static):
      tracker_config.max_unreliable_time = max_unreliable_time
      tracker_config.non_measurement_time_dynamic = non_measurement_time_dynamic
      tracker_config.non_measurement_time_static = non_measurement_time_static
    else:
      log.error("The time-based parameters need to be positive and less than 10 seconds. \
                 Initiating the tracker with the default values of the time-based parameters.")
      tracker_config.max_unreliable_time = MAX_UNRELIABLE_TIME
      tracker_config.non_measurement_time_dynamic = NON_MEASUREMENT_TIME_DYNAMIC
      tracker_config.non_measurement_time_static = NON_MEASUREMENT_TIME_STATIC

    tracker_config.suspended_track_timeout_secs = suspended_track_timeout_secs

    self.tracker = rv.tracking.MultipleObjectTracker(tracker_config)
    log.info(f"Multiple Object Tracker {self.__str__()} initialized")
    log.info("Tracker config: {}".format(tracker_config))
    log.info("Association config: {}".format(self.association_config))
    log.info("Filter config: {}".format(self.filter_config))
    self.tracker.update_tracker_params(self.ref_camera_frame_rate)
    return

  def applyAssociationConfig(self, association_config):
    """Update association settings used by subsequent track()/match calls."""
    config = normalize_association_config(association_config)
    # Under the lock, so a category tracker that _createTrackers adds meanwhile reads this config or is updated below.
    with self._lifecycle_lock:
      self.association_config = config
      self._ignored_tracking_radius_warned = False
      trackers = list(getattr(self, 'trackers', {}).values())
    log.info("Association config updated: {}".format(config))
    for tracker in trackers:
      if hasattr(tracker, 'applyAssociationConfig'):
        tracker.applyAssociationConfig(config)
    return

  def check_valid_time_parameters(self, max_unreliable_time, non_measurement_time_dynamic, non_measurement_time_static):
    param_list = [max_unreliable_time, non_measurement_time_dynamic, non_measurement_time_static]
    result = all(value is not None for value in param_list)
    if result:
      if all((value > 0) and (value < 10) for value in param_list):
        return True
    return False

  def rv_classification(self, confidence=None):
    confidence = 1.0 if confidence is None else confidence
    return np.array([confidence, 1.0 - confidence])

  @staticmethod
  def metadata_to_attributes(metadata):
    """Encode metadata fields for RobotVision's per-field fusion."""
    attributes = {}
    for field, value in metadata.items():
      try:
        attributes[f'metadata.{field}'] = json.dumps(value, separators=(',', ':'))
      except (TypeError, ValueError) as error:
        log.warning(f"Unable to serialize metadata field '{field}': {error}")
        continue

      confidence = value.get('confidence') if isinstance(value, dict) else None
      if isinstance(confidence, (int, float)) and not isinstance(confidence, bool):
        attributes[f'metadata_confidence.{field}'] = str(value['confidence'])
    return attributes

  @staticmethod
  def metadata_from_attributes(attributes):
    """Decode metadata fields selected by RobotVision."""
    metadata = {}
    for key in sorted(attributes):
      if not key.startswith('metadata.'):
        continue
      value = attributes[key]
      field = key.removeprefix('metadata.')
      try:
        metadata[field] = json.loads(value)
      except (TypeError, json.JSONDecodeError) as error:
        log.warning(f"Unable to deserialize fused metadata field '{field}': {error}")
    return metadata

  def to_rv_object(self, sscape_object):
    """Convert sscape detected object to robot vision tracking input object format"""
    sscape_object.uuid = str(uuid.uuid4())
    rv_object = rv.tracking.TrackedObject()
    pt = sscape_object.sceneLoc
    rv_object.x = pt.x
    rv_object.y = pt.y
    rv_object.z = pt.z
    # EuclideanBirth: XY unless both detections have measured Z (3D translation).
    rv_object.z_measured = bool(getattr(sscape_object, 'has_measured_z', False))
    # length is mapped to x, width is mapped to y and height is to z if intel labs tracker
    size = sscape_object.size if sscape_object.size else [DEFAULT_EDGE_LENGTH] * 3
    rv_object.length = size[0]
    rv_object.width = size[1]
    rv_object.height = size[2]
    # Only pass detector yaw when the sensor provided an orientation. Camera
    # detections leave yaw unset so Kalman correct can neutralize that axis.
    attributes = {'info': sscape_object.uuid}
    if sscape_object.has_detection_rotation:
      rv_object.yaw = _quaternion_to_yaw(sscape_object.rotation)
      attributes['has_orientation'] = 'true'
    else:
      rv_object.yaw = 0.0
    rv_object.classification = self.rv_classification(sscape_object.confidence)
    attributes.update(self.metadata_to_attributes(sscape_object.metadata))
    rv_object.attributes = attributes
    return rv_object

  def _toTrackerReference(self, objects_per_camera, rv_objects_per_camera):
    """Experimental observation processor: apply valid measurements (position, size, z_measured
    and noise covariance; yaw stays as detected), then raise every input without measured z from
    its footprint base to its centre of mass. Without an observation processor the inputs are
    unchanged.
    """
    processor = getattr(self, 'observation_processor', None)
    if processor is None:
      return
    processor.process(objects_per_camera, rv_objects_per_camera)
    for rv_objects in rv_objects_per_camera:
      for rv_object in rv_objects:
        if not rv_object.z_measured:
          rv_object.z += rv_object.height / 2.0

  def _publishedPoint(self, tracked_object):
    """Track location to publish: the footprint base of the centre-of-mass track with an
    observation processor, the tracked point otherwise.
    """
    z = tracked_object.z
    if getattr(self, 'observation_processor', None) is not None:
      z -= tracked_object.height / 2.0
    return Point(tracked_object.x, tracked_object.y, z)

  def _publishFilterSize(self, sscape_object, tracked_object):
    """With an observation processor, publish the filter's size so it matches ``uncertainty.size``.

    Legacy output keeps the detection's or object-class size.
    """
    if getattr(self, 'observation_processor', None) is None:
      return
    sscape_object.size = [tracked_object.length, tracked_object.width, tracked_object.height]

  def _publishedUncertainty(self, tracked_object):
    """Covariance of the published state with an observation processor, ``None`` otherwise (legacy
    output carries no uncertainty).
    """
    if getattr(self, 'observation_processor', None) is None:
      return None
    return build_track_uncertainty(tracked_object.error_covariance,
                                   bool(getattr(tracked_object, "z_measured", False)))

  def _warn_ignored_tracking_radius(self, objects):
    if self._ignored_tracking_radius_warned:
      return
    for obj in objects:
      radius = getattr(obj, 'tracking_radius', DEFAULT_TRACKING_RADIUS)
      if abs(radius - DEFAULT_TRACKING_RADIUS) > 1e-6:
        log.warning(
          f"Object tracking_radius {radius} is ignored: association.method is "
          f"{self.association_config['method']} with max_radius_m {self.association_config['max_radius_m']}")
        self._ignored_tracking_radius_warned = True
        return

  def _association_kwargs(self, objects):
    """Association keyword arguments of track() for a frame's objects."""
    if uses_tracking_radius(self.association_config):
      self.tracking_radius_m = average_tracking_radius(objects)
    else:
      self._warn_ignored_tracking_radius(objects)
    distance_type, distance_threshold, max_radius_m = association_match_params(
      self.association_config, self.tracking_radius_m)
    return {
      "distance_type": distance_type,
      "distance_threshold": distance_threshold,
      "max_radius_m": max_radius_m,
    }

  def _birth_cluster_radius(self):
    """Radius that groups new detections of different cameras: the configured ``birth_cluster_radius_m`` when set,
    else the tracking_radius gate when association uses it, else the default."""
    configured = self.association_config.get("birth_cluster_radius_m")
    if configured is not None:
      return configured
    if uses_tracking_radius(self.association_config):
      return self.tracking_radius_m
    return rv.tracking.DEFAULT_BIRTH_CLUSTER_RADIUS_M

  def update_tracks(self, objects, timestamp):
    rv_objects = [self.to_rv_object(sscape_object) for sscape_object in objects]
    self._toTrackerReference([objects], [rv_objects])
    self.tracker.track(rv_objects, timestamp, **self._association_kwargs(objects))
    return

  def from_tracked_object(self, tracked_object, objects):
    """Get associated sscape object from reliable tracked object"""
    object_uuid = tracked_object.attributes['info']
    sscape_object = None
    for obj in objects:
      if object_uuid == obj.uuid:
        sscape_object = obj
        break
    if not sscape_object:
      for obj in self.all_tracker_objects:
        if object_uuid == obj.uuid:
          obj.association_window = build_association_window(
            self.association_config,
            getattr(tracked_object, "measurement_covariance", None),
            self.tracking_radius_m,
            z_measured=bool(getattr(tracked_object, "z_measured", False)),
          )
          # The object keeps its previously published rotation, so its yaw provenance is kept too.
          self._publishFilterSize(obj, tracked_object)
          obj.angular_velocity = [0.0, 0.0, float(tracked_object.w)]
          obj.uncertainty = self._publishedUncertainty(tracked_object)
          return obj

    sscape_object.metadata = self.metadata_from_attributes(tracked_object.attributes)

    sscape_object.location[0].point = self._publishedPoint(tracked_object)
    sscape_object.velocity = Point((tracked_object.vx, tracked_object.vy, tracked_object.vz))
    # Filter estimates yaw rate about world Z only; ωx and ωy stay 0.
    sscape_object.angular_velocity = [0.0, 0.0, float(tracked_object.w)]
    self._publishFilterSize(sscape_object, tracked_object)

    # Prefer Kalman yaw whenever the track has received an orienting sensor
    # update (sticky orientation_observed), even if this frame's linked
    # detection is a camera without rotation. Velocity heading is a published
    # fallback only — never fed back as a Kalman yaw measurement. Apply after
    # setPrevious so rotation_from_velocity chain copy cannot overwrite it.
    #
    # If motion heading disagrees with Kalman yaw while moving, publish
    # velocity heading (covers stale/frozen detector yaw on any modality).
    # Phase 1: compose that yaw with passthrough pitch/roll from the current
    # detection quaternion, or the previously published attitude when this
    # frame has no detection rotation.
    use_kalman_yaw = _uses_kalman_yaw(tracked_object, sscape_object)
    detection_attitude = (
      list(sscape_object.rotation) if sscape_object.has_detection_rotation else None)

    sscape_object.rv_id = tracked_object.id
    found = False
    previous_attitude = None
    for obj in self.all_tracker_objects:
      if hasattr(obj, 'rv_id') and sscape_object.rv_id == obj.rv_id:
        found = True
        previous_attitude = list(obj.rotation) if obj.rotation is not None else None
        sscape_object.setPrevious(obj)
        break
    if not found:
      sscape_object.setGID(object_uuid)

    attitude = detection_attitude if detection_attitude is not None else previous_attitude

    sscape_object.filter_yaw_published = False
    if use_kalman_yaw:
      if _kalman_yaw_disagrees_with_velocity(tracked_object):
        heading = math.atan2(tracked_object.vy, tracked_object.vx)
        sscape_object.rotation = _compose_yaw_with_attitude(heading, attitude)
      else:
        sscape_object.rotation = _compose_yaw_with_attitude(tracked_object.yaw, attitude)
        sscape_object.filter_yaw_published = True
    else:
      sscape_object.inferRotationFromVelocity()

    self.uuid_manager.assignID(sscape_object)

    sscape_object.association_window = build_association_window(
      self.association_config,
      getattr(tracked_object, "measurement_covariance", None),
      self.tracking_radius_m,
      z_measured=bool(getattr(tracked_object, "z_measured", False)),
    )
    sscape_object.uncertainty = self._publishedUncertainty(tracked_object)

    return sscape_object

  def mergeAlreadyTrackedObjects(self, tracks):
    """Merge already tracked objects with current objects"""
    now = get_epoch_time()
    result = []
    existing_tracks = {}
    new_tracks = {}
    non_existing_tracks = {}

    for new_obj in tracks:
      found = False
      for existing_obj in self.already_tracked_objects:
        if new_obj.oid == existing_obj.oid:
          found = True
          existing_tracks[new_obj.oid] = (new_obj, existing_obj)
          break
      if not found:
        new_tracks[new_obj.oid] = new_obj
    for existing_obj in self.already_tracked_objects:
      if existing_obj.oid not in existing_tracks:
        non_existing_tracks[existing_obj.oid] = existing_obj

    for new, old in existing_tracks.values():
      new.setPrevious(old)
      new.inferRotationFromVelocity()
      new.last_seen = now
      result.append(new)

    for obj in new_tracks.values():
      obj.setGID(obj.oid)
      obj.last_seen = now
      result.append(obj)

    for obj in non_existing_tracks.values():
      if now - obj.last_seen < MAX_UNRELIABLE_TIME:
        result.append(obj)
    return result

  def trackCategory(self, objects, when, already_tracked_objects):
    """Create reliable tracks for objects detected and tracks detected"""
    when = datetime.fromtimestamp(when)
    self.update_tracks(objects, when)
    tracked_objects = self.tracker.get_reliable_tracks()
    self.uuid_manager.pruneInactiveTracks(tracked_objects)
    tracks_from_detections = [self.from_tracked_object(tracked_object, objects)
                              for tracked_object in tracked_objects]

    # Already tracked objects include moving objects from tracks consumed directly
    self.already_tracked_objects = self.mergeAlreadyTrackedObjects(already_tracked_objects)
    self.all_tracker_objects = tracks_from_detections + self.already_tracked_objects
    return

  def trackCategoryBatched(self, objects_per_camera, when, already_tracked_objects):
    """Create reliable tracks for objects from multiple cameras using batched tracking"""
    when = datetime.fromtimestamp(when)
    self.update_tracks_batched(objects_per_camera, when)
    tracked_objects = self.tracker.get_reliable_tracks()
    self.uuid_manager.pruneInactiveTracks(tracked_objects)

    # Flatten all objects for from_tracked_object lookup
    all_objects = [obj for camera_objects in objects_per_camera for obj in camera_objects]

    tracks_from_detections = [self.from_tracked_object(tracked_object, all_objects)
                              for tracked_object in tracked_objects]

    # Already tracked objects include moving objects from tracks consumed directly
    self.already_tracked_objects = self.mergeAlreadyTrackedObjects(already_tracked_objects)
    self.all_tracker_objects = tracks_from_detections + self.already_tracked_objects
    return

  def update_tracks_batched(self, objects_per_camera, timestamp):
    """Update tracks using batched per-camera object data"""
    rv_objects_per_camera = []
    flat_objects = []

    for camera_objects in objects_per_camera:
      rv_camera_objects = [self.to_rv_object(sscape_object) for sscape_object in camera_objects]
      rv_objects_per_camera.append(rv_camera_objects)
      flat_objects.extend(camera_objects)

    self._toTrackerReference(objects_per_camera, rv_objects_per_camera)
    self.tracker.track(
      rv_objects_per_camera,
      timestamp,
      **self._association_kwargs(flat_objects),
      birth_cluster_radius_m=self._birth_cluster_radius(),
    )
    return
