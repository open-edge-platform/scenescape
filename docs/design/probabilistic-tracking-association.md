<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Design Document: Probabilistic Tracking Association

- **Author(s)**: [Sarat Poluri](https://github.com/spoluri)
- **Date**: 2026-06-06
- **Status**: `Accepted` (Phase 1); Phases 2–3 `Partial` — `robot_vision` consumes optional per-detection R; producer (#2149) experimental; default flip / producer-on-by-default still open
- **Related ADRs**: [ADR-0019](../adr/0019-probabilistic-tracking-association.md), [ADR-0009](../adr/0009-tracking-evaluation.md)
- **Implementation plan**: [.github/plans/plan-probabilistic-tracking.md](../../.github/plans/plan-probabilistic-tracking.md)
- **Evaluation baseline**: [Tracker Evaluation Pipeline](./tracker-evaluation-pipeline.md)

---

## 1. Overview

This document specifies how [ADR-0019](../adr/0019-probabilistic-tracking-association.md) is realized in `robot_vision`, the tracker service, and the Scene Controller: association distance types, measurement covariance, configuration, stopgaps, and validation expectations. Task checklists and exit criteria live in the [implementation plan](../../.github/plans/plan-probabilistic-tracking.md).

## 2. Goals

- Gate track↔detection association with covariance-aware Mahalanobis distance instead of fixed meter radii.
- Scale gates with object motion / coast (Phase 1) and with viewpoint / range measurement uncertainty (Phase 2).
- Align UKF correct with association noise (Phase 3).
- Keep controller and tracker service behaviorally aligned via shared `robot_vision` and shared association config.
- Publish the covariance of each track's published state in both services, with the experimental observation processor (§5.7).
- Ship each phase behind a config flag, validated with the evaluation pipeline before the next phase.

## 3. Non-Goals

- Treating Phase 1 Mahalanobis as a multi-camera localization fix (that is Phase 2 `R_meas`).
- TYPE_2 / ad-hoc multi-cam pose heuristics as the long-term disagreement solution.
- Detector-emitted localization covariance (not available from current pipelines).
- Removing the object-library `tracking_radius` DB field in Phase 1 (soft deprecation only).
- Replacing detection↔detection birth clustering with Mahalanobis while detections lack track `S_pred`.

## 4. Background / Context

`MultipleObjectTracker` runs predict → Hungarian associate → correct. The UKF/IMM stack already produces `predictedMeasurementMean` and `predictedMeasurementCov` (`S_pred`). `CoordinateTransformer` projects bbox foot points to world coordinates using per-camera K, distortion, and pose, but historically emitted point estimates only.

### Problem ownership by phase

| Problem                                                                        | Phase           | Notes                                                                         |
| ------------------------------------------------------------------------------ | --------------- | ----------------------------------------------------------------------------- |
| Association should adapt to **object motion / coast** (not a fixed meter disk) | **1**           | `position_mahalanobis` on `S_pred` + χ²; `max_radius_m` = safety ceiling only |
| **Cameras disagree** on world pose; LocA under multi-view projection bias      | **2**           | Geometry-derived **R_meas**; `H P Hᵀ + R`; not Phase 1 gating                 |
| UKF **correct** still uses fixed R while association is probabilistic          | **3**           | Per-measurement R in the filter update (`measurementNoiseCov` when present)   |
| Detector confidence / multi-cam class fusion in probabilistic pipeline         | **3–4** (later) | Fold into R / metadata fusion                                                 |

### Legacy association data flow

```mermaid
flowchart LR
    DET["Detection<br/>bbox_px + confidence"]
    CAM["Camera K, dist, pose"]
    XFORM["CoordinateTransformer<br/>point estimate"]
    PRED["UKF predict<br/>ŷ, S_pred"]
    EUCL["Euclidean gate<br/>tracking_radius m"]
    HUN["Hungarian matcher"]
    CORR["UKF correct<br/>fixed R"]

    DET --> XFORM
    CAM --> XFORM
    XFORM --> EUCL
    PRED --> EUCL
    EUCL --> HUN
    HUN --> CORR
    XFORM --> CORR
```

## 5. Proposed Design

### 5.1 Target association data flow

```mermaid
flowchart LR
    DET["Detection<br/>bbox_px + confidence"]
    CAM["Camera K, dist, pose"]
    XFORM["CoordinateTransformer<br/>z_xy + R_meas"]
    PRED["UKF predict<br/>ŷ, S_pred"]
    GATE["Mahalanobis gate<br/>S_assoc + χ² + max_radius_m"]
    HUN["Hungarian matcher"]
    CORR["UKF correct<br/>R_meas"]

    DET --> XFORM
    CAM --> XFORM
    XFORM --> GATE
    PRED --> GATE
    GATE --> HUN
    HUN --> CORR
    XFORM --> CORR
```

Phase 1 omits `R_meas` (association uses `S_pred` only; correct still uses fixed R). Phase 2 adds `R_meas` to association. Phase 3 threads `R_meas` into correct. There is no separate association method for `R_meas`: a detection that carries R is gated on `H P Hᵀ + R_meas`, `S_pred` with the detection's R in place of the default R, and updates the filter with R, and whether the producer sets R is the switch (§5.3).

### 5.2 Phase 1 — Track-side position Mahalanobis

**Association cost** (track↔detection):

```text
track and detection both have measured z (z_measured):
  d² = (z_xyz − ŷ_xyz)ᵀ S_pred[0:3,0:3]⁻¹ (z_xyz − ŷ_xyz)
  valid if d² ≤ χ²(p, 3) and ||z_xyz − ŷ_xyz|| ≤ max_radius_m
otherwise:
  d² = (z_xy − ŷ_xy)ᵀ S_pred[0:2,0:2]⁻¹ (z_xy − ŷ_xy)
  valid if d² ≤ χ²(p, 2) and ||z_xy − ŷ_xy|| ≤ max_radius_m
```

| Element                | Design choice                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| ---------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Distance type          | `DistanceType::PositionMahalanobis` — 3×3 on (x, y, z) when both sides have measured z, else 2×2 on (x, y); exclude size and yaw                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| Gate                   | `chi2_inv(gate_probability, df)`, df = 3 or 2 per pair; default `gate_probability=0.99` → χ² ≈ 11.345 / 9.210                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| Safety ceiling         | `max_radius_m` (production default **10**); rejects pairs regardless of Mahalanobis; **not** a multi-cam tolerance                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| Process noise shaping  | Velocity-aligned kinematic Q (Δt-scaled along-track ≫ cross-track); no direct position Q                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| Association covariance | Top IMM model `S_pred`; correct UKF/IMM Sxy handling so coast ellipses elongate along velocity                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| Birth clustering       | Detection↔detection remains Euclidean at **`kDefaultBirthClusterRadiusM` ≈ 2 m** (independent of `max_radius_m`); the Controller's `euclidean` rollback without `max_radius_m` uses the frame's average `tracking_radius`, as before Phase 1. Birth clustering, like `euclidean` association, is XYZ when both sides have measured z (`z_measured`; sticky on a track once an update measured it) and XY otherwise; the Controller sets `z_measured` when the detection carries `translation`, which also holds for child-scene and external-source objects whose z is a planar ground point |
| Multi-cam geometry     | Equal-weight average of matched cameras' world geometry when no detection carries R; information-weighted fusion when any matched detection carries R (stopgap until the producer is default)                                                                                                                                                                                                                                                                                                                                                                                                |
| Config                 | `association.method`, `gate_probability`, `max_radius_m`, optional `birth_cluster_radius_m` on tracker + controller                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| UI visualization       | Each published track carries `association_window` ([data formats](../user-guide/microservices/controller/data_formats.md)): the `euclidean` circle or the χ² ellipse of `S_pred` xy, drawn by the Manager 2D/3D views at the corrected `translation`, not the predicted mean the gate is centred on                                                                                                                                                                                                                                                                                          |

**Methods:**

| Method                 | Meaning                                                                                                                         |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------- |
| `euclidean`            | Legacy meter gate (rollback)                                                                                                    |
| `position_mahalanobis` | Phase 1 — track-side `S_pred`; per pair `H P Hᵀ + R_meas` when the detection carries R (default without an `association` block) |

### 5.3 Phase 2 — Geometry-derived measurement covariance

Propagate foot-point pixel uncertainty through camera geometry into a world-frame measurement noise `R_meas`. The **producer** is the observation-processor client (#2149 experimental), not an in-tracker `CoordinateTransformer` `measurement_uncertainty.*` block (that config is not planned). A typical geometric form for calibration remains:

```text
σ_px = max(min_pixel_sigma, α · bbox_height_px · f(confidence))
Σ_pixel = diag(σ_px², σ_px²)

J = ∂(x_world, y_world) / ∂(u, v)   # 2×2
Σ_xy = J · Σ_pixel · Jᵀ

Optional: Σ_xy *= (1 / cos(θ))²   # θ = ray vs ground normal
```

Calibrate **α** (or the producer's equivalent) offline from evaluation datasets (grid search maximizing AssA subject to LocA ≥ baseline).

| Element     | Design choice                                                                                                                                               |
| ----------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Owner       | Observation processor / #2149 attaches 7×7 `measurementNoiseCov` on `TrackedObject` (Python `measurement_noise_covariance`)                                 |
| Validation  | `robot_vision` rejects non-finite / non-PD R at ingest (`validatedMeasurementNoiseCov`); symmetrizes on accept                                              |
| Association | `DistanceType::PositionMahalanobis` with a per-pair `S_assoc = H P Hᵀ + R_meas` whenever the detection carries R; no separate method; `euclidean` ignores R |
| Fallback    | Missing `R_meas` → Phase 1 behavior (bit-identical); association then uses the track's predicted `S` with the filter default R baked into UKF predict       |
| Config      | No `measurement_uncertainty.*` block; producer-side knobs live with #2149                                                                                   |

### 5.4 Phase 3 — Per-measurement UKF update

| Element      | Design choice                                                                                                                                                                                                                           |
| ------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| API          | `MultiModelKalmanEstimator::correct(measurement, ...)` reads R from the measurement's optional `measurementNoiseCov` (Python `measurement_noise_covariance`); the default R (`filter.base_measurement_noise`) applies when it is absent |
| Integration  | The producer (tracker worker or Controller) sets the covariance on `TrackedObject` before `setMeasurement`; association and update both use it, with no association-method switch (§5.3)                                                |
| Filter knobs | Global `filter.process_noise`, `filter.base_measurement_noise`, `filter.init_state_covariance` in tracker config                                                                                                                        |
| Later        | Fuse classification/confidence across multi-cam matches; deprecate `tracking_radius` in manager API/docs                                                                                                                                |

### 5.5 Configuration model (target after Phase 3)

```json
{
  "association": {
    "method": "position_mahalanobis",
    "gate_probability": 0.99,
    "max_radius_m": 10.0
  },
  "measurement_uncertainty": {
    "pixel_sigma_fraction_of_bbox_height": 0.03,
    "scale_by_confidence": true,
    "min_pixel_sigma": 2.0,
    "incidence_angle_scaling": true
  },
  "filter": {
    "process_noise": 1e-4,
    "base_measurement_noise": 0.2,
    "init_state_covariance": 1.0
  }
}
```

`association.birth_cluster_radius_m` (default 2 m, Euclidean) sets the radius that groups new detections of one object seen by different cameras; independent of `method` and `max_radius_m`, and when set it wins over the Controller's `tracking_radius` gate. An invalid Controller value falls back to 2 m (not `tracking_radius`); the Tracker service fails closed on invalid birth/filter config. The `filter` block is global and read at startup in both services (Controller top level, Tracker `tracking.filter`); an absent block runs robot_vision's production constants bit for bit. See [how-to-configure-tracker](../user-guide/microservices/controller/how-to-configure-tracker.md#kalman-filter-settings).

Phase 1 default without an `association` block: `method: position_mahalanobis`, `max_radius_m: 10.0`. The shipped service configs keep `euclidean` until the Phase 1 evaluation; `tracker-config-mahalanobis.json` (Controller) and `tracker-mahalanobis.json` (Tracker service) select Phase 1. Black-box eval keeps euclidean baselines and adds `*_mahalanobis.yaml` companions (`run_black_box_evaluation.py --association mahalanobis|both`) that exercise the covariance gate with filter base R until camera MQTT carries per-detection R. Environment overrides follow tracker service `TRACKER_*` conventions.

### 5.6 Chi-squared gate reference

| gate_probability | χ² threshold (2 DOF) | χ² threshold (3 DOF) |
| ---------------- | -------------------- | -------------------- |
| 0.90             | 4.605                | 6.251                |
| 0.95             | 5.991                | 7.815                |
| 0.99             | 9.210                | 11.345               |
| 0.999            | 13.816               | 16.266               |

Default recommendation: **0.99**.

### 5.7 Track location uncertainty in the output

Both services publish the covariance of the track's published state for external consumers, as `uncertainty`, only when the experimental observation processor is enabled (the legacy output is unchanged); `association_window` (§5.2) stays the UI's gate.

| Element   | Design choice                                                                                                                                                                                                                                 |
| --------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Quantity  | Blocks of the posterior covariance P after the update (IMM-combined), world axes: `translation` [m²], `velocity` [m²/s²], `size` [m²]. Row-major 3×3 blocks (9 numbers); cross-block terms are not published                                  |
| Published | Only the track-state elements that are published already: `translation`, `velocity`, `size` and `rotation`                                                                                                                                    |
| z         | `translation` is the published footprint base z − height / 2, so its z entries are J P Jᵀ of the centre-of-mass filter. `translation` and `velocity` are always 3×3; for a track without measured z (`z_measured`) the z-related values are 0 |
| `size`    | Both services publish the filter's size with the observation processor, so both have a block. Without an observation processor the Scene Controller keeps the detection's or object class's size and publishes no `uncertainty`               |
| Gating    | Only with the experimental observation processor (the same switch as its centre-of-mass z reference); no new configuration. Independent of `association.method`                                                                               |
| Producers | Tracker Service and Scene Controller, same field in the data formats and the scene-data schema; Analytics passes it through                                                                                                                   |

**Deferred — `uncertainty.yaw`:** variance of the filter yaw (rad²), only when the published
`rotation` is the filter yaw (not for the velocity-heading fallback or the identity quaternion).
Tracked in the [implementation plan](../../.github/plans/plan-probabilistic-tracking.md).

**Published `rotation` (orientation Phase 1):** the filter state remains yaw-only under the
floor-plane model ([ADR-0017](../adr/0017-selective-yaw-observation-multisensor-fusion.md)).
Published quaternions use filtered or velocity yaw composed with passthrough pitch/roll from
the latest orienting detection attitude (`attitude_xyzw` / detection `rotation`). Pitch/roll
Kalman states are Phase 2 in the
[implementation plan](../../.github/plans/plan-probabilistic-tracking.md).

### 5.8 Angular velocity in the output

Both services always publish `angular_velocity` `[ωx, ωy, ωz]` in rad/s alongside linear
`velocity`. The filter estimates yaw rate about world Z (`TrackedObject.w` / `StateIndex::YAW_RATE`);
`ωx` and `ωy` are 0 until a non-yaw rate model exists. Not gated on the observation processor.
Covariance of angular velocity is not published yet.

## 6. Alternatives Considered

See [ADR-0019 §Alternatives](../adr/0019-probabilistic-tracking-association.md#alternatives-considered). Design-level notes:

- Full 7D Mahalanobis rejected for association because size/yaw innovation is poorly conditioned for SceneScape projections.
- Widening Euclidean radius to “absorb” multi-cam bias rejected; that conflates motion gating with measurement noise and belongs in Phase 2 `R`.

## 7. Risks and Mitigations

| Risk                                  | Mitigation                                                             |
| ------------------------------------- | ---------------------------------------------------------------------- |
| Misspecified Σ_xy causes wrong merges | `max_radius_m` ceiling; offline α calibration; Phase 1 fallback        |
| Chi-squared gate opaque to operators  | Document `gate_probability`; expose AssA/LocA in evaluation dashboards |
| Controller / tracker divergence       | Shared config schema; same `robot_vision`; cross-service evaluation    |
| Jacobian / covariance cost            | Analytic J; foot-point only; load tests (`make test-load`)             |
| Confidence ≠ calibrated uncertainty   | Monotonic scale via α; do not claim Bayesian calibration in user docs  |

## 8. Rollout / Migration Plan

1. **Phase 1** — ship `position_mahalanobis` as production default after gated eval; `euclidean` remains rollback. Equal-weight multi-cam fusion + ~2 m birth clustering as stopgaps.
2. **Phase 2** — opt-in R producer #2149 (no new association method); without R every detection is Phase 1. `robot_vision` already consumes optional R.
3. **Phase 3** — enable the R producer by default after eval; deprecate `tracking_radius` in object-library docs/API. Per-measurement UKF / fusion paths in `robot_vision` are already in place.

Detailed tasks, dates, and exit checkboxes: [implementation plan](../../.github/plans/plan-probabilistic-tracking.md).

## 9. Testing & Monitoring

### Success criteria (all phases)

| Metric               | Tool                                  | Regression threshold (initial) |
| -------------------- | ------------------------------------- | ------------------------------ |
| HOTA                 | TrackEval                             | ≥ baseline − 2%                |
| AssA                 | TrackEval                             | ≥ baseline − 3%                |
| LocA                 | TrackEval                             | ≥ baseline − 2%                |
| ID switches          | TrackEval                             | ≤ baseline + 5%                |
| RMS jerk / jitter    | DiagnosticEvaluator                   | ≤ baseline + 10%               |
| Unit / service tests | `make test-unit`, `make test-service` | All pass                       |

Capture baseline metrics on `main` (Euclidean) before each phase merge. Prefer metric-test + Wildtrack (multi-cam) suites via the [evaluation pipeline](./tracker-evaluation-pipeline.md), including the mahalanobis black-box companions when signing off the covariance gate.

Phase-specific unit tests and sign-off notes are tracked in the [implementation plan](../../.github/plans/plan-probabilistic-tracking.md).

## 10. Open Questions

- Exact α default and confidence mapping after Phase 2 calibration (producer #2149).
- Whether incidence-angle scaling is required on gated datasets or optional.
- Scope of multi-cam class/confidence fusion vs pure R threading in Phase 3.
- Residual Phase 1 acceptances (Controller-TC jerk budget, Wildtrack IDSW) to revisit with Phase 2 R.
- Whether fusion should treat all-unset R the same as all-explicit-default R (today: equal-weight leave-R-unset vs information-weighted `R/n`).
- Camera / MQTT contract for per-detection R so black-box eval can inject synthetic anisotropic R.

## 11. References

- [ADR-0019: Probabilistic Tracking Association](../adr/0019-probabilistic-tracking-association.md)
- [Implementation plan](../../.github/plans/plan-probabilistic-tracking.md)
- [ADR-0009: Tracking Evaluation](../adr/0009-tracking-evaluation.md)
- [Tracker Evaluation Pipeline](./tracker-evaluation-pipeline.md)
- [Tracker Service Design](./tracker-service.md)
- `controller/src/robot_vision` — `ObjectMatching`, `MultiModelKalmanEstimator`, `TrackedObject`
- `tracker/src/coordinate_transformer.cpp` — pixel-to-world projection
