<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Implementation Plan: Probabilistic Tracking Association

- **Author(s)**: [Sarat Poluri](https://github.com/spoluri)
- **Date**: 2026-11-11
- **Status**: Phase 1 implemented, opt-in (shipped configs use `euclidean`); default flip pending the Wildtrack regression; Phases 2–3: R consumed in `robot_vision` (#2129) with C++ ingest validation, producer #2149 (experimental); black-box mahalanobis companion jobs available (`--association mahalanobis|both`); non-planar Z/`vz` on `release-2026.3.0` (#2109)
- **ADR**: [ADR-0019](../../docs/adr/0019-probabilistic-tracking-association.md)
- **Design**: [Probabilistic Tracking Association](../../docs/design/probabilistic-tracking-association.md)
- **Evaluation**: [ADR-0009](../../docs/adr/0009-tracking-evaluation.md), [Tracker Evaluation Pipeline](../../docs/design/tracker-evaluation-pipeline.md)

This plan tracks **tasks, validation, and exit criteria**. Architecture and design detail live in the ADR and design doc above.

---

## Phase 1 — Track-side position Mahalanobis

**Status:** Implemented and validated as an alternative. The services default to `position_mahalanobis` (0.99, `max_radius_m: 10`) without an `association` block, but the shipped configs select `euclidean` until the Wildtrack regression below is resolved; `controller/config/tracker-config-mahalanobis.json` and `tracker/config/tracker-mahalanobis.json` select Phase 1.

### 1.1 robot_vision

| Task                                     | Location                                | Notes                                              |
| ---------------------------------------- | --------------------------------------- | -------------------------------------------------- |
| Add `DistanceType::PositionMahalanobis`  | `ObjectMatching.hpp/.cpp`               | 2×2 block on (x,y); 3×3 on (x,y,z) with Z tracking |
| Chi-squared gate helper                  | `ObjectMatching.cpp` / `Utils.hpp`      | `df=2`; `df=3` with Z tracking                     |
| Keep `max_radius_m` as hard ceiling      | `ObjectMatching.cpp`                    | Independent of χ²                                  |
| Velocity-aligned kinematic process noise | `MultiModelKalmanEstimator.cpp`         | Along-track ≫ cross-track Q                        |
| UKF / IMM association covariance fixes   | UKF + IMM                               | Top-model S; Sxy sigma points; yaw-rate init       |
| Unit tests                               | `TrackingTests.cpp`, `tracking_test.py` | Along-track vs lateral preference                  |
| Python binding                           | `tracking.cpp`                          | Expose enum                                        |

### 1.2 Tracker service

| Task                                         | Location                                                                                            |
| -------------------------------------------- | --------------------------------------------------------------------------------------------------- |
| `AssociationConfig` on `TrackingConfig`      | `inc/config_loader.hpp`                                                                             |
| Schema + defaults                            | `schema/config.schema.json`, `config/tracker.json` (`euclidean`), `config/tracker-mahalanobis.json` |
| Env var overrides                            | `inc/env_vars.hpp`, `src/config_loader.cpp`                                                         |
| Wire method + gate                           | `src/tracking_worker.cpp`                                                                           |
| Remove hardcoded 2.0 m association threshold | `src/tracking_worker.cpp`                                                                           |

Follow [Tracker Agents.md](../../tracker/Agents.md) config checklist.

### 1.3 Controller

| Task                                                                                                                                                                                            | Location                                                                                              |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------- |
| Read association config                                                                                                                                                                         | `ilabs_tracking.py`                                                                                   |
| Stop averaging `tracking_radius` for `position_mahalanobis` and for `euclidean` with `max_radius_m`; without it `euclidean` keeps the average, as before                                        | `ilabs_tracking.py`                                                                                   |
| Feature-flag parity with tracker service                                                                                                                                                        | controller tracker config JSON (`tracker-config.json` `euclidean`, `tracker-config-mahalanobis.json`) |
| Birth clustering Euclidean ~2 m (`kDefaultBirthClusterRadiusM` / `birth_cluster_radius_m`); invalid Controller value falls back to 2 m (not `tracking_radius`); equal-weight multi-cam geometry | `MultipleObjectTracker` / fuse path; `ilabs_tracking.normalize_association_config`                    |

### 1.4 Soft deprecation

| Task                                                                                                                             | Status                                                                     |
| -------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------- |
| Warn once per tracker when `tracking_radius` differs and is ignored (`position_mahalanobis`, or `euclidean` with `max_radius_m`) | Done                                                                       |
| Document in object library / user guide                                                                                          | Done (`how-to-define-object-properties.md`, `how-to-configure-tracker.md`) |
| Do **not** remove `tracking_radius` DB field in Phase 1                                                                          | Held                                                                       |

### Phase 1 exit criteria

- [x] Feature flag ships; `position_mahalanobis` validated vs Euclidean
- [ ] Evaluation metrics within thresholds on gated datasets: Unity yes; Wildtrack no (Controller-TC and Tracker-Service HOTA −0.02, jerk up), see the validation notes
- [x] CI unit coverage for association wiring
- [x] ADR-0019 → `Accepted` for Phase 1 scope
- [ ] Default flip → `position_mahalanobis` (shipped configs; services already default to it without a block) after the Wildtrack regression is resolved and Controller-TC + Wildtrack re-signoff

### Phase 1 validation notes

Supersedes the earlier sign-off notes, whose artefacts (`/tmp/phase1-*`) are gone and whose Wildtrack gains the current results do not reproduce. Details are in the PR 4 description.

**Accuracy** (Tracker Evaluation black-box harness; `feature/prob-tracking-extracted-association` @ `057d04cf7` vs `main` @ `5ac534ed1`; 3 runs per dataset and side; Controller-Immediate, Controller-Time-Chunking, Tracker-Service). A delta counts only when |Δ| exceeds the min-to-max range of the runs (noise); Wildtrack Tracker-Service is deterministic, so its deltas are exact.

- **Euclidean** (branch, 2 m) matches `main` everywhere: no delta above noise on Unity or Wildtrack, Wildtrack Tracker-Service bit-identical.
- **Unity**: Mahalanobis matches `main` on HOTA, MOTA, IDF1 and location errors; marginal Controller-TC jitter (`rms_jerk` +10–15 %, `acceleration_variance_ratio` +18 %).
- **Wildtrack with Mahalanobis is worse than `main`** on Controller-TC and Tracker-Service, and the regression comes entirely from `position_mahalanobis`:

| Wildtrack                   | `main` | Mahalanobis | Euclidean |
| --------------------------- | ------ | ----------- | --------- |
| HOTA, Controller-TC         | 0.6473 | **0.6271**  | 0.6474    |
| HOTA, Tracker-Service       | 0.7643 | **0.7431**  | 0.7643    |
| `rms_jerk`, Controller-TC   | 2.456  | **2.828**   | 2.398     |
| `rms_jerk`, Tracker-Service | 1.814  | **2.671**   | 1.814     |

IDF1 −0.024 / −0.021, Tracker-Service MOTA −0.026, location errors +0.03–0.09 m.

- Controller-Immediate drops 3–7 % of messages on Unity and 35–48 % on Wildtrack on every side; Controller-TC and Tracker-Service drop none.

**Performance** (`main` @ `9aa829b12` vs PR 4 @ `51506dc51`; Euclidean / Mahalanobis):

- robot_vision benchmark (one pinned core, median of 7, 2 passes): Euclidean −0.7 to −1.7 % in all 12 cases with 50 / 200 people; Mahalanobis −0.7 to +2.9 %, and +8.1 % (single-threaded) / +13.0 % (8 cores) with 300 people and 4 overlapping cameras.
- Tracker Service `make test-load` (4 cameras × 15 fps × 300 objects, 1 min): 0 % dropped and 300 tracks on every side; Tracker CPU per run 133.7 s on `main`, −0.3 % Euclidean, +1.3 % Mahalanobis; Track-stage p50 / p99 25.7 / 35.6 ms on `main`, unchanged Euclidean, +4.5 % / +7.4 % Mahalanobis; end-to-end latency within noise. A 10 m Euclidean gate costs +3 % CPU and +12 % Track p50.

**Kept from the earlier notes** (implemented and covered by unit tests, not re-measured): covariance shaping (velocity-aligned coast ellipses) and the cross-camera fixes (Euclidean ~2 m birth clustering, equal-weight geometry average).

---

## Phase 2 — Geometry-derived measurement covariance

**Goal:** See [design §5.3](../../docs/design/probabilistic-tracking-association.md#53-phase-2--geometry-derived-measurement-covariance).

### 2.1 Tasks

| Task                                                                                                                                | Location                                                            |
| ----------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------- |
| R producer — **replaced** by the observation processor client (#2149), not `CoordinateTransformer`                                  | Tracker Service, Controller                                         |
| Optional `measurementCovariance` on `TrackedObject` — **done** as 7×7 `measurementNoiseCov` (Python `measurement_noise_covariance`) | `robot_vision`                                                      |
| Reject invalid per-detection R at ingest — **done** (finite, symmetrized, PD); `track()` / Python setter throw                      | `TrackedObject.cpp` (`validatedMeasurementNoiseCov`)                |
| Per-pair `H P Hᵀ + R` in `PositionMahalanobis` — **done**, no separate method; R present or not is the switch                       | `ObjectMatching.cpp`                                                |
| `measurement_uncertainty.*` config — **not planned** with #2149 as the producer                                                     | schema, loader, controller                                          |
| Calibrate R and the gate probability on evaluation data                                                                             | eval harness                                                        |
| Black-box mahalanobis companion jobs (Unity / Wildtrack) — **done** as eval configs; per-detection R still needs MQTT ingest        | `tools/tracker/evaluation/` (`*_mahalanobis.yaml`, `--association`) |

### Phase 2 validation

```bash
cd tracker && make test-unit-coverage
```

- Matching: gate with R wider at long range — **done**
- Scenario: paired runs with and without R (`MeasurementNoiseScenarioTest`) — **done**
- Eval: metric test + Wildtrack; AssA up, ID switches down, LocA hold/improve

### Phase 2 exit criteria

- [ ] R and the gate probability calibrated on the producer's data
- [ ] `position_mahalanobis` with R from the producer passes evaluation thresholds
- [ ] Per-object `tracking_radius` unused in association paths
- [ ] Optional debug emit of Σ_xy for sampled detections

---

## Phase 3 — Per-measurement UKF update

**Goal:** See [design §5.4](../../docs/design/probabilistic-tracking-association.md#54-phase-3--per-measurement-ukf-update).

### 3.1 Tasks

| Task                                                                                                  | Location                                                 |
| ----------------------------------------------------------------------------------------------------- | -------------------------------------------------------- |
| `correct(measurement, R_optional)` — **done**: R is read from the measurement's `measurementNoiseCov` | `MultiModelKalmanEstimator.*`, `UnscentedKalmanFilter.*` |
| Thread R onto `TrackedObject` before correct — in #2149                                               | Tracker Service, `ilabs_tracking.py`                     |
| Global filter noise knobs in config — **done** (both services)                                        | schema, loader, `ilabs_tracking.py`                      |
| Deprecate `tracking_radius` in manager + user guide                                                   | `manager/`, `docs/user-guide/`                           |
| (Later) multi-cam class/confidence fusion                                                             | `fuseMetadata`                                           |

**Status (robot_vision, `feature/prob-tracking-extracted-3d-R`):** a detection that carries R gets information-weighted multi-camera fusion (`fuseGeometry`; z from measured detections only), association with S = H P Hᵀ + R in `PositionMahalanobis` (z gated per pair by `position_gate`, as without R) and `Mahalanobis`, the UKF / IMM update (gain and model likelihood) with its R on the same observed rows (z left out for a planar detection on a track with `z_measured`), and a birth P seeded from it. Invalid R is rejected at ingest (finite SPD). Without R every path is unchanged. R comes from #2149 (experimental); without it production behaviour is unchanged. The gate becomes R-aware whenever R is present, not through a separate `position_mahalanobis_combined` method (decided): whether the producer sets R is the switch. Open: end-to-end eval with producer R; black-box `--association mahalanobis` covers the covariance gate with filter base R until MQTT carries per-detection R. Deferred: omitted-R vs all-explicit-default-R fusion asymmetry (equal-weight leave-R-unset when no detection carries R).

### Phase 3 validation

- Unit: low R pulls strongly; high R weakly; jerk improves vs Phase 2 on noisy detections
- Eval: LocA/jitter gain; AssA holds vs Phase 2
- Load: `cd tracker && make test-load` — transform+track overhead ≤ 10% vs Phase 1

### Phase 3 exit criteria

- [ ] End-to-end: predict → associate(H P Hᵀ + R) → correct(R)
- [ ] `tracking_radius` deprecated in object-library docs
- [ ] R producer enabled by default
- [ ] Metrics meet or exceed Phase 2 on gated datasets

---

## Track location uncertainty in the output (controller + tracker)

**Goal:** See [design §5.7](../../docs/design/probabilistic-tracking-association.md#57-track-location-uncertainty-in-the-output). **Status:** implemented; published as `uncertainty` with the experimental observation processor only. Without it both services publish only `association_window`.

| Task                   | Location                                                                                      |
| ---------------------- | --------------------------------------------------------------------------------------------- |
| Field definition       | `data_formats.md`, `tracker/schema/scene-data.schema.json`                                    |
| Tracker Service output | `track_uncertainty.hpp`, `tracking_types.hpp`, `tracking_worker.cpp`, `track_publisher.cpp`   |
| Controller output      | `ilabs_tracking.py`, `scene_common` (`association.py`, `detections_builder.py`)               |
| Analytics pass-through | `scene_common/ingestion.py`, `analytics/analytics_models.py`, `analytics/event_serializer.py` |

Published for the track state that is published already: `translation` (the footprint base), `velocity`, and `size` (filter size with the observation processor).

### Exit criteria

- [x] Both services publish the field with the experimental observation processor; unit tests check it against the filter's P
- [x] Legacy output unchanged (no field)

### Deferred — `uncertainty.yaw`

Publish the variance of the filter yaw (rad²) only when the published `rotation` is the filter yaw
(not for the velocity-heading fallback or the identity quaternion). Keep `filter_yaw_published` for
rotation selection; do not invent `uncertainty.angular_velocity` until a consumer needs it.

| Task                   | Location                                                   |
| ---------------------- | ---------------------------------------------------------- |
| Field definition       | `data_formats.md`, `tracker/schema/scene-data.schema.json` |
| Tracker Service output | `track_uncertainty.hpp`, `track_publisher.cpp`             |
| Controller output      | `ilabs_tracking.py`                                        |

#### Exit criteria

- [ ] Both services publish `uncertainty.yaw` only when `rotation` is the filter yaw
- [ ] Unit tests cover publish vs withhold against `filter_yaw_published`

---

## Full orientation (pitch / roll) — phased

Robot Vision keeps a floor-plane motion model and filters **yaw only** (ADR-0017).
3D detectors (overhead depth, LiDAR boxes) can still supply a full quaternion.

### Phase 1 — Passthrough pitch/roll (publish path)

**Status:** Implemented. Kalman / `rotation_from_velocity` still own yaw. When an
orienting detection (or sticky prior attitude) is available, publish
`R_z(yaw_pub - yaw_det) * R_att` so pitch/roll pass through. Detector schema
quaternion bounds are inclusive `[-1, 1]` (identity `[0,0,0,1]` accepted).

| Task                                        | Location                                                                 |
| ------------------------------------------- | ------------------------------------------------------------------------ |
| Inclusive detector `rotation` bounds + test | `metadata.schema.json`, `tests/sscape_tests/schema/test_schema.py`       |
| Compose filtered/velocity yaw with attitude | `ilabs_tracking.py`, `coordinate_transformer.cpp`, `tracking_worker.cpp` |
| Sticky `attitude_xyzw` on tracks            | `OrientationAttributes.hpp`, fuse + Kalman attribute merge               |
| Unit tests (lying-patient pitch, sticky)    | `test_ilabs_tracking.py`, `coordinate_transformer_test.cpp`              |

### Phase 2 — Kalman filter pitch and roll

**Status:** Not started. Expand track state / measurement model beyond yaw when
sensors provide observable pitch/roll (healthcare 3D boxes, etc.). Keep Phase 1
passthrough as rollback until eval sign-off.

| Task                                                                      | Location                                                                 |
| ------------------------------------------------------------------------- | ------------------------------------------------------------------------ |
| ADR / design: SO(3) or Euler pitch/roll states, observability, Q/R        | new ADR or ADR-0017 follow-on; `docs/design/probabilistic-tracking-*.md` |
| Extend `StateIndex` / measurement rows for pitch, roll (and rates?)       | `robot_vision` UKF / IMM / CTRV-family models                            |
| Selective correct: update pitch/roll only when the detection carries them | `OrientationAttributes`, `MultiModelKalmanEstimator`                     |
| Publish filter attitude (retire passthrough compose when trusted)         | Controller `ilabs_tracking.py`, Tracker `select_track_rotation`          |
| Evaluation on non-planar orientation datasets                             | `tools/tracker/evaluation/`                                              |

#### Exit criteria

- [ ] Pitch/roll in filter state with selective observation (cameras without attitude leave them out of the update)
- [ ] Controller and Tracker publish filtered full orientation with parity tests
- [ ] Phase 1 passthrough remains available or is clearly superseded in docs

---

## Publish `angular_velocity` (controller + tracker)

**Goal:** See [design §5.8](../../docs/design/probabilistic-tracking-association.md#58-angular-velocity-in-the-output). **Status:** implemented. Always-on `angular_velocity` `[ωx, ωy, ωz]` rad/s from filter yaw rate (`TrackedObject.w`); only `ωz` is estimated.

| Task                   | Location                                                           |
| ---------------------- | ------------------------------------------------------------------ |
| Field definition       | `data_formats.md`, `tracker/schema/scene-data.schema.json`         |
| Tracker Service output | `tracking_types.hpp`, `tracking_worker.cpp`, `track_publisher.cpp` |
| Controller output      | `ilabs_tracking.py`, `moving_object.py`, `detections_builder.py`   |
| Analytics pass-through | `ingestion.py`, `analytics_models.py`, `event_serializer.py`       |

### Exit criteria

- [x] Both services publish `angular_velocity` with every track; Analytics passes it through
- [x] Docs and schema describe ωz-only estimation

---

## Non-planar Z / `vz` tracking (controller + tracker)

**Status:** Controller + tracker Z/`vz` tracking merged to `release-2026.3.0` (#2109). Tracker 3D detection input (`translation` / `size` / `rotation`) came through main (#2050) and is merged.  
**Out of scope here:** mesh/DEM foot-ray for plain 2D cameras (separate PR). Issue 1 from the `vz` review (ground-plane pixel path) stays deferred.

### Shared (`robot_vision`) — done with controller

Tracker builds `controller/src/robot_vision` in-tree (`tracker/CMakeLists.txt`), so these apply on tracker rebuild:

| Item                    | Detail                                                                                                                                                                                                      | Commit / notes |
| ----------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------- |
| State `vz`              | Layout `[… z, vz, length, width, height, yaw, yaw_rate]`; CV/CA/CTRV integrate `z += vz·dt`; CP zeros `vz`                                                                                                  |                |
| Process noise           | `Q[vz,vz]` scales with `                                                                                                                                                                                    | vz             | ` like planar along-track with speed (`qVel·(1+\|vz\|)·Δt`); independent of planar heading |     |
| Sticky `z_measured`     | Track keeps measured-z once any update measured it (like `orientation_observed`)                                                                                                                            |                |
| `position_gate` helpers | `PositionGate.hpp`: `gatesZ` / `positionDof` / `positionChi2` / `appendPositionMeasurementRows` / `xyCostScaleForChi2Threshold3` — single XY-vs-XYZ policy for association, birth, UKF rows, and UI windows |                |
| Planar UKF update       | `observedMeasurementRows` includes z when the detection measured it **or** the track has never measured z (floor lock); omits z only to protect sticky measured height from later planar ground points      |                |
| 3D association          | Euclidean + `PositionMahalanobis` via `position_gate::gatesZ`; birth clustering by the same rule                                                                                                            |                |
| χ² gate                 | `positionChi2(p, includeZ)` — df=3 (~11.34 @ p=0.99) or df=2 (~9.21); UI ellipse uses `trackCanGateZ`                                                                                                       |                |
| Named indices           | `StateIndex` / `MeasurementIndex`                                                                                                                                                                           |                |
| `isDynamic`             | `vx²+vy²+vz² > 1` (vertical counts toward coast aging)                                                                                                                                                      |                |
| Unit tests              | Climb, coast, `                                                                                                                                                                                             | vz             | ≈0`, stacked-floor association; sticky planar correct / planar handover keep height; `     | vz  | `alone uses the dynamic coast timeout;`position_gate`helpers; birth fusion ORs`z_measured` |     |

### Controller-only — done (skip for tracker)

| Item                                                                                            | Location                                                                                                       |
| ----------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| Association params use `chi2_threshold(p, 3)`                                                   | `ilabs_tracking.association_match_params`                                                                      |
| Association window viz uses `chi2_threshold(p, 3)` for tracks with measured z, `(p, 2)` without | `ilabs_tracking.build_association_window`                                                                      |
| Publish `velocity[2]` from UKF `vz`                                                             | `ilabs_tracking` (unit: `test_from_tracked_object_publishes_vertical_velocity`)                                |
| `has_measured_z` from detection `translation` key                                               | `moving_object` (pixel/`distance` alone stay false; child-scene/external world `translation` marks true today) |
| Prefer detection `translation` / 3D bbox Z when present                                         | `moving_object.mapObjectDetectionToWorld` (already)                                                            |
| Functional climb via external-source MQTT                                                       | `tests/functional/test_z_tracking.py`                                                                          |

### Tracker service

**Do not re-implement** shared filter/association math; rebuild against updated `robot_vision`.

| #   | Task                                                                                                                    | Location                                                      | Status |
| --- | ----------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------- | ------ |
| T1  | χ² `df=3` match threshold (XY pairs scaled to `df=2`); association-window ellipse at the track's df                     | `association_config.hpp`, `association_window.hpp`            | Done   |
| T2  | Detection `translation` / `size` / `rotation` input, translation path preserves Z                                       | #2050 (through main)                                          | Done   |
| T3  | Set `z_measured = true` on the translation path                                                                         | `coordinate_transformer.cpp`                                  | Done   |
| T5  | Assert published `velocity[2]` / `translation[2]`                                                                       | `track_publisher_test.cpp`                                    | Done   |
| T6  | End-to-end: stacked-floor 3D detections stay separate; climbing 3D detection publishes `translation[2]` / `velocity[2]` | `tracking_worker_test.cpp`, `coordinate_transformer_test.cpp` | Done   |

**Still deferred / follow-ups from Z review:**

| #   | Item                                                                           | Notes                                                                                                                                                                                                                                                                                                      |
| --- | ------------------------------------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| F1  | 3D detection input (`translation` / `size` / `rotation`, bbox-less detections) | **Done:** #2050.                                                                                                                                                                                                                                                                                           |
| F2  | Wildtrack (planar) eval after Z tracking                                       | Planar pairs keep the `df=2` gate (9.21 at p=0.99). **Run Wildtrack eval.**                                                                                                                                                                                                                                |
| F3  | Ingest 3D detection `rotation` into tracker / UKF yaw                          | **Done:** #2050.                                                                                                                                                                                                                                                                                           |
| F4  | Size for 3D detections                                                         | **Done:** #2050 requires `size` with `translation`.                                                                                                                                                                                                                                                        |
| F5  | Mesh / DEM foot-ray for bbox-only cameras                                      | Separate PR.                                                                                                                                                                                                                                                                                               |
| F6  | Schema `distance` alone without `translation`                                  | Deferred.                                                                                                                                                                                                                                                                                                  |
| F8  | One z reference for pixel (ground point) and 3D (box centre) detections        | **Open:** association gates z only when both sides measured it, and planar UKF corrects omit z after sticky `z_measured`, so handovers keep one track and no longer drag height to the floor. A mixed track can still average differing z references while both measure z; unify foot vs box-centre later. |
| F7  | Hybrid birth: `EuclideanBirth` + `z_measured`                                  | **Done:** XY if either planar; XYZ when both measured (`position_gate`). Tracker sets `z_measured` on translation detections (T3). Birth-cluster re-fuse ORs `z_measured` like track↔detection fusion.                                                                                                     |

**Birth clustering note (not association default):** Unmatched detection→detection fusion uses `DistanceType::EuclideanBirth` ~`kDefaultBirthClusterRadiusM` (2 m), even when track→detection association is `position_mahalanobis`. Raw detections lack `predictedMeasurementCov`, so Mahalanobis cannot birth-cluster. `EuclideanBirth` is XY when either side lacks `z_measured` (planar + 3D OD still fuse); XYZ when both have measured Z (stacked floors stay separate). Explicit `association.birth_cluster_radius_m` wins when set; an invalid Controller value falls back to 2 m (not the `tracking_radius` gate). Tracker service fails closed on invalid birth/filter config. Revisit after metrics / multi-floor datasets.

### Position subspace maintainability

**Done:** Call sites go through `rv::tracking::position_gate` (and Python `gates_z` / `position_chi2`) instead of open-coding `z_measured ? 3 : 2` / dual Euclidean formulas. Mahalanobis still keeps a dual XY/XYZ inverse cache for speed, but the gate decision is one `gatesZ` check plus `xyCostScaleForChi2Threshold3`.

**Do not do yet (deferred):**

| Approach                                                                   | Why wait                                                                                                             |
| -------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------- |
| Always-3D association with huge `R_zz` for planar detections               | One math path, but needs Phase 2 `R_meas` and changes coast / gate semantics                                         |
| Template / `if constexpr` forests per df                                   | Still two mental models; worse to read than `position_gate`                                                          |
| Leaving `z_measured` branches without routing them through `position_gate` | Re-scatters XY/XYZ policy; new axes (size in the gate, Phase 2) would multiply `if`s again                           |
| Per-edge matcher thresholds (drop `xy_scale`)                              | Cleaner than scaling df=2 costs to chi2(p,3), but needs bipartite matcher API changes                                |
| Normalized gate cost `d² / chi2(p, df)` with threshold 1                   | Nice long-term ranking across subspaces; changes assignment costs vs today’s scaled d² — validate on Wildtrack first |

### Tracker validation

```bash
cd tracker && make test-unit test-robot-vision
```

---

## Rollout checklist

1. [ ] Phase 1 default flip (`position_mahalanobis`): shipped configs stay `euclidean`, with Mahalanobis alternative configs, until the Wildtrack regression is resolved
2. [ ] Phase 2 opt-in: R from #2149; detections without R stay Phase 1
3. [ ] Phase 3: R producer enabled by default after evaluation
4. [x] Controller non-planar Z/`vz` + 3D association
5. [x] Tracker χ² df=3 parity + `vz` publish tests
6. [ ] F2: Wildtrack eval post–χ² df=3; mitigate from results (also run `--association mahalanobis` black-box jobs)
7. [x] F1: Tracker 3D detection input (#2050) + `z_measured` (T3)
8. [x] F7: Hybrid birth (`EuclideanBirth` / `z_measured`) + birth-cluster `z_measured` OR
9. [ ] F8: One z reference for pixel and 3D detections (mitigated: gated association + planar UKF omits z)
10. [x] Planar UKF updates omit z only when the track already has sticky measured height and the detection does not
11. [x] `position_gate` helpers centralize XY vs XYZ (association, UKF rows, UI); deferred alternatives listed above
12. [x] Track location uncertainty in the output (experimental observation processor only)
13. [x] Invalid per-detection R rejected at C++ ingest; invalid Controller `birth_cluster_radius_m` → 2 m
14. [x] Black-box mahalanobis companion configs (`*_mahalanobis.yaml`, `--association`)
15. [x] Publish `angular_velocity` (filter yaw rate as `[0,0,ωz]`) on Controller + Tracker + Analytics
16. [ ] Deferred: `uncertainty.yaw` when published rotation is the filter yaw
17. [x] Orientation Phase 1: passthrough pitch/roll with filtered/velocity yaw; inclusive detector quat bounds
18. [ ] Orientation Phase 2: Kalman pitch/roll (see Full orientation section)

```mermaid
gantt
    title Probabilistic Tracking Rollout
    dateFormat YYYY-MM-DD
    section Phase1
    robot_vision PositionMahalanobis     :done, p1a, 2026-06-09, 7d
    tracker config + feature flag        :done, p1b, after p1a, 5d
    evaluation baseline + validation     :done, p1c, after p1b, 5d
    section Phase2
    observation processor R producer     :p2a, after p1c, 10d
    calibrate R + gate on eval data      :p2b, after p2a, 7d
    evaluation Wildtrack/metric          :p2c, after p2b, 5d
    section Phase3
    robot_vision per-measurement R       :done, p3a, after p1c, 10d
    producer integration + deprecation   :p3b, after p2c, 7d
    final evaluation + default flip      :p3c, after p3b, 5d
```

---

## File touch list

| Component                                                                 | Phase 1 | Phase 2 | Phase 3 |
| ------------------------------------------------------------------------- | ------- | ------- | ------- |
| `robot_vision/ObjectMatching.*`                                           | ✓       | ✓       |         |
| `robot_vision/TrackedObject.*`                                            |         | ✓       | ✓       |
| `robot_vision/MultiModelKalmanEstimator.*`                                | ✓       |         | ✓       |
| Tracker / Controller observation processor client (#2149)                 |         | ✓       | ✓       |
| `tracker/config_loader.*`, schema                                         | ✓       | ✓       | ✓       |
| `tracker/tracking_worker.cpp`                                             | ✓       | ✓       | ✓       |
| `controller/ilabs_tracking.py`                                            | ✓       | ✓       | ✓       |
| `controller/config/`, `tracker/config/` (shipped and Mahalanobis configs) | ✓       |         |         |
| `scene_common/association.py`                                             | ✓       |         |         |
| `manager/models.py` (deprecation)                                         |         |         | ✓       |
| `tools/tracker/evaluation/`                                               | ✓       | ✓       | ✓       |
