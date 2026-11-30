<!-- SPDX-FileCopyrightText: (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# ADR 17: Selective Yaw Observation for Multi-Sensor Track Fusion

- **Author(s)**: Sarat Poluri
- **Date**: 2026-09-06
- **Status**: `Accepted`
- **Related**: [ADR 7 — Tracker Service](./0007-tracker-service.md) (RobotVision MOT remains the association/filter core)

## TLDR

Treat track kinematics as **(x, y, z, yaw)** with **selective yaw observations**. Orienting sensors (e.g. LiDAR 3D boxes) update Kalman yaw; non-orienting sensors (e.g. monocular cameras) update position/size only and let yaw **predict**. Velocity-inferred heading remains a first-class **published** orientation when no measured yaw exists, but is never injected as a Kalman yaw measurement. Pitch/roll stay out of the filter for now; Phase 1 **passthrough** publishes them with the filtered/velocity yaw when an orienting attitude is available.

## Context

Scene Controller fusion (Intel Labs / RobotVision `MultipleObjectTracker`) associates detections from multiple sensors onto one track and corrects a UKF whose measurement vector already includes yaw. That design assumed **2D camera** detections:

- Association (Mahalanobis) always zeroed the yaw residual (“2D detectors cannot detect orientation”).
- Batched multi-camera fuse took the **last matched sensor’s full state**, including yaw.
- Publish logic keyed only off the **linked** detection’s `has_detection_rotation`, then often called `inferRotationFromVelocity()`.

LiDAR (and other 3D detectors) publish a real object quaternion. Under the old path:

1. A camera “last match” could write **yaw ≈ 0** into the Kalman correct and yank orientation.
2. Measured LiDAR yaw could be discarded on publish in favor of velocity heading for a camera-linked frame.
3. Cam@t then LiDAR@t+1 was not a smooth predict→correct on yaw.

We need camera↔LiDAR co-observation without orientation flicker, without expanding to full SO(3) attitude filtering that current detectors (PointPillars yaw-only, cameras with no attitude) cannot support.

## Decision

### Track state and observation model

- Keep the existing 7D measurement model **(x, y, z, length, width, height, yaw)**.
- Do **not** add pitch/roll Kalman states in this decision (Phase 1 publishes
  pitch/roll by passthrough only; Phase 2 Kalman attitude is tracked in the
  [probabilistic-tracking plan](../../.github/plans/plan-probabilistic-tracking.md)).
- The CTRV motion model turns yaw with the estimated turn rate in predict (new with this decision), so yaw follows a turning target between orienting detections.
- Mark measurements with attribute `has_orientation=true` when the SceneScape detection carried detector `rotation` (`MovingObject.has_detection_rotation`).
- On Kalman **correct**:
  - If `has_orientation`: unwrap and correct yaw as today (`deltaTheta`).
  - Else: leave yaw out of the update (reduced update without the yaw row) so position/size still update and yaw only predicts.

### Multi-sensor fuse in one time chunk

- Keep existing policy for **position and size**.
- For **yaw**: if any matched detection in the chunk has `has_orientation`, prefer that yaw (highest classification confidence; later camera index breaks ties) and set fused `has_orientation`. Yaw is never averaged across detections.
- Sticky track attribute `orientation_observed=true` after any orienting correct (and at track create when the seed detection is orienting).

### Association

- The services associate with `euclidean` or `position_mahalanobis` ([ADR 19](./0019-probabilistic-tracking-association.md)); neither uses yaw.
- The legacy full-measurement `DistanceType::Mahalanobis` cost, which the services do not use, includes the yaw residual **only** when the measurement has `has_orientation`, the track has `orientation_observed` (or current `has_orientation`), and the kinematic yaw gate below keeps the yaw; the residual is wrapped and π-aware. Otherwise it leaves yaw out (inverse of S without the yaw row and column).

### Publish path

| Track condition                                                                                                           | Published orientation                                                                                                                      |
| ------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| Track has `orientation_observed` / orienting link, and \|velocity heading − Kalman yaw\| ≤ ~0.6 rad (or speed &lt; 1 m/s) | Kalman-filtered yaw composed with passthrough pitch/roll from the latest orienting attitude when present (`R_z(Δyaw) * R_att`; Phase 1)    |
| Track has `orientation_observed` / orienting link, and velocity heading disagrees beyond ~0.6 rad while speed ≥ 1 m/s     | **Publish velocity heading** with the same pitch/roll passthrough (does not write back into Kalman)                                        |
| Otherwise                                                                                                                 | Velocity-inferred heading with existing speed hysteresis when the object class enables `rotation_from_velocity`; identity when it does not |

Pitch/roll stay out of the Kalman state until Phase 2 (see `.github/plans/plan-probabilistic-tracking.md`).

**Locked rule for velocity heading:** it is a legitimate published orientation for camera-only periods (hysteresis filters flicker), but it is **derived from the same filter’s velocity**. Feeding it back into `correct()` would double-count. CTRV integrates attitude yaw with yaw-rate in the **process** model; when yaw-rate was never observed (brief orienting sensor then a camera-driven curve), the publish disagreement rule above covers the visual lag.

### Kinematic yaw gate (modality-agnostic)

Detector yaw from **any** orienting modality can be π-ambiguous or temporarily frozen while XY motion is correct. At Kalman **correct**, when track speed ≥ 1 m/s:

1. Choose `yaw` or `yaw+π` closest to velocity heading (front/back disambiguation).
2. If the residual to velocity still exceeds ~0.6 rad, **drop the yaw observation for that frame** (same as a non-orienting sensor: yaw left out of the update). Position/size still update.
3. Do **not** re-fold with box-symmetric `deltaTheta` against a stale `previousYaw` after step 1 — that would undo velocity-aligned π flips.

This lives in RobotVision (`prepareYawMeasurement`), not in modality-specific publishers. Publishers should forward detector rotation as-is.

```mermaid
flowchart LR
  cam[Camera_det] -->|xyz_size_only| fuse[Fused_measurement]
  lidar[Lidar_det] -->|xyz_size_yaw| fuse
  fuse --> correct[Kalman_correct]
  correct --> track[Track_state_xyz_yaw]
  track -->|orientation_observed| pubKalman[Publish_Kalman_yaw]
  track -->|else| pubVel[Publish_velocity_heading]
```

## Alternatives Considered

- **Full xyz + roll/pitch/yaw Kalman** — Deferred to orientation Phase 2 in the
  [probabilistic-tracking plan](../../.github/plans/plan-probabilistic-tracking.md).
  Until then, pitch/roll are publish-time passthrough only. PointPillars and many
  camera pipelines still lack reliable independent pitch/roll; motion models remain
  planar (CV/CA/CTRV).
- **Last-sensor-wins for all kinematics (status quo)** — Rejected. Breaks LiDAR orientation whenever a non-orienting sensor is last in the batch.
- **Always publish velocity heading; ignore detector yaw on output** — Rejected. Sensor-measured orientation is more trustworthy than derived heading when available.
- **Inject velocity heading as a soft yaw measurement (large R)** — Rejected. Circular with the velocity state; hysteresis does not make it an independent observation.
- **Separate tracks for camera vs LiDAR** — Rejected for this goal; fusion of identity and XY motion remains desirable.

## Consequences

### Positive

- Camera updates no longer pull fused-track yaw to identity.
- LiDAR (or any orienting sensor) provides smooth yaw corrects after camera-only predicts.
- Publish path prefers measured/Kalman yaw at track level, not only when the linked MQTT message happened to be LiDAR.
- Fits existing UKF measurement size (no model dimension change).

### Negative / limitations

- Tracks that never see an orienting sensor still rely on velocity heading (and hysteresis thresholds).
- Pitch/roll are passthrough on publish (Phase 1) and remain outside the filter until Phase 2 Kalman attitude.
- Sticky `orientation_observed` does not currently expire; a long camera-only gap after an orienting sensor still prefers Kalman yaw unless velocity heading disagrees while moving (publish fallback).
- Without orienting detections the yaw variance keeps growing (fastest for standing objects, whose CTRV turn rate is unobserved), so the first orienting detection sets yaw almost directly.
- Kinematic gate needs usable track velocity (≥ ~1 m/s); slow or stationary objects still accept detector yaw (including π ambiguity via `deltaTheta`).
- Objects are assumed to move forward: a vehicle reversing at 1 m/s or more is shown facing its direction of travel, the wrong way, because the kinematic gate turns its detector yaw by π toward travel and the publish rule prefers velocity heading when Kalman yaw disagrees.

## Implementation notes

- C++:
  - `OrientationAttributes.hpp` (`prepareYawMeasurement` kinematic gate), selective correct
    in `MultiModelKalmanEstimator`, `fuseGeometry` (position/size only) and `applyOrientingYaw` in `MultipleObjectTracker`,
    conditional Mahalanobis yaw in `ObjectMatching`.
  - `tracker/src/message_handler.cpp::MessageHandler::parseCameraMessage`
    enforces one geometry form per detection (`bounding_box_px` or
    `translation` + `size`) and parses optional `[x, y, z, w]` rotation. A
    zero-norm quaternion leaves rotation unset but keeps the detection.
  - `tracker/src/coordinate_transformer.cpp::CoordinateTransformer::transformDetections`
    projects pixel boxes or transforms sensor-frame XYZ with `pose_matrix_`,
    and copies 3D `size` into the RobotVision measurement. Its
    `applyDetectionRotation` helper normalizes the quaternion, composes
    `camera_rotation_ * detection_rotation`, extracts world Z-yaw, stores sticky
    `attitude_xyzw`, and sets `has_orientation`; zero norm does not discard the
    measurement. `composeYawWithAttitude` rebuilds the published quaternion.
  - `tracker/src/tracking_worker.cpp::select_track_rotation`, called by
    `convert_tracks`, publishes velocity heading when speed ≥ `rv::tracking::orientation::MIN_SPEED_FOR_YAW_GATE` and
    the wrapped residual > `rv::tracking::orientation::MAX_YAW_VELOCITY_RESIDUAL`; otherwise Kalman yaw —
    each composed with sticky pitch/roll when `attitude_xyzw` is present. Tracks without observed
    orientation use the asset-controlled `rotation_from_velocity` fallback
    (with hysteresis), or identity when disabled.
- Python: `IntelLabsTracking.to_rv_object` / `from_tracked_object` in `controller/ilabs_tracking.py`
  (`_compose_yaw_with_attitude`; unified ~0.6 rad publish disagreement for all linked sensors).
- Detector schema: inclusive quaternion component bounds `[-1, 1]` so identity `[0,0,0,1]` validates.
- Tests: `OrientationFusionTests.cpp`, `test_mqtt.py`, `tracking_worker_test.cpp`, `coordinate_transformer_test.cpp`, `tests/sscape_tests/scenescape/test_ilabs_tracking.py`.
- Publishers (LiDAR demo, external sources, etc.) forward detector rotation without modality-specific yaw smoothing.

## References

- RobotVision MOT: `controller/src/robot_vision/`
- LiDAR intersection demo publisher: `sample_data/lidar_intersection/lidar_publisher.py`
- Velocity heading hysteresis: `controller/src/controller/moving_object.py` (`inferRotationFromVelocity`)
