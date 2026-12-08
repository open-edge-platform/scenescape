<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Implementation Plan: Observation Replay for UKF-IMM and Fusion Debugging

- **Author(s)**: Tomasz Dorau
- **Date**: 2026-11-25
- **Status**: Phases 1–6 implemented; F2 root-caused, fixes B1–B3 planned; F1, F3 open
- **Related**: [Probabilistic tracking plan](plan-probabilistic-tracking.md), [Tracker Evaluation Pipeline](../../docs/design/tracker-evaluation-pipeline.md), [Visualization](../../tools/tracker/evaluation/visualization/README.md), PR #2222 (Rolling Terrain dataset)

## Goal

Explain why the track drifts while only one camera sees the object, and decide whether tuning (Q, R) fixes it
or the algorithm needs a change. The tool records, for any dataset of the evaluation pipeline, the observation processor
output with its uncertainty, the fused measurement, the UKF-IMM internals and the tracker output, in canonical formats the
existing tools read.

**Baseline** (`output/black-box-evaluation/20261125_150228_rt-window-0-12s`, Tracker-Service-Mahalanobis, observation
processor `full`, Rolling Terrain 0–12 s):

| Interval [s] | Cameras        | Error                                                               |
| ------------ | -------------- | ------------------------------------------------------------------- |
| 1.4–5.87     | both           | ~0.13 m                                                             |
| 5.87–10.05   | cam_front_left | grows to 2.2 m at ~9.3 s; mostly along-track (2.0 m) and up (0.9 m) |
| 10.05–12     | both           | back to ~0.1 m in 0.6 s                                             |

## Design

```
dataset adapter ─► Stage 1: batch observation processing ─► replay input dir ─► Stage 2: robot-vision replay gtest ─► scenario dir
 (pipeline YAML)    (observation processor container,        observation-data.jsonl   (RV_REPLAY_DIR, RV_SCENARIO_DIR)    groundtruth.jsonl
                     mock Manager, include_diagnostics)       groundtruth.jsonl                                            detections.jsonl
                                                              replay_config.json                                           tracks.jsonl
                                                                                                                           estimator.jsonl
                                                                                                                           observation-data.jsonl
scenario dir ─► parity check against the black-box run (harness/outputs.jsonl)
             ─► visualizer (plot_scenario.py, render_video.py), TrackEval CLI
```

| Decision                  | Choice                                                                                                                                                                                                                                          |
| ------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Observation processing    | Batch, before tracking: the service is stateless per frame (request = one camera frame and static scene data)                                                                                                                                   |
| Stage 1 infrastructure    | Reuse the black-box harness's observation processor container, broker and mock Manager                                                                                                                                                          |
| Replay                    | gtest in `RobotVisionTests`, driven by `RV_REPLAY_DIR`; skipped when it is unset                                                                                                                                                                |
| Chunking                  | Plain robot-vision: one `track()` per distinct timestamp (`TrackerRun::play`); no arrival-time chunking or empty ticks. Temporary: `split_timestamps` gives the listed timestamps one `track()` per camera, as a live split chunk (see Phase 4) |
| Fidelity                  | Checked against the black-box output of the same dataset window, not reimplemented Tracker Service glue                                                                                                                                         |
| Observation output format | New canonical format with its own schema in `tracker/schema/` (may move later)                                                                                                                                                                  |
| Production code           | Unchanged; the recorder reads private members as today (`-fno-access-control`)                                                                                                                                                                  |

Stage 1 alone already compares each camera's measurement error along its ray with its reported σ, so it
gives early insight before Stage 2 is done.

---

## Phase 1 — Canonical observation format

| Task                                                                                                                                                                                                                                                                                                                                                                                                                                                                | Location                                          |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------- |
| `observation-data.schema.json`: JSONL, one line per camera frame, snake_case; mirrors `ProcessDetectionsResponse` (v1)                                                                                                                                                                                                                                                                                                                                              | `tracker/schema/`                                 |
| Fields: `scene_id`, `camera_id`, `timestamp` (ISO 8601 of the camera frame), `mode` (`full`, `frustum_only`), `measurements[]`                                                                                                                                                                                                                                                                                                                                      | schema                                            |
| `measurements[]`: `detection_id` (index in the camera frame's `objects[category]`), `category`, `status` (`ok`, `depth_unobservable`), `depth_source` (`frustum`, `amodal`, `mesh_foot`), `measurement` {`mean` [7], `noise_covariance` 7×7 rows, `z_measured`, `has_orientation`}, `frustum` {`ray_origin`, `ray`, `mean`, `covariance` 3×3, `depth_est`, `depth_sigma`, `depth_lo`, `depth_hi`, `score`, `edge_valid_mask`}, `amodal` {`depth`, `depth_variance`} | schema                                            |
| The schema description names the proto it mirrors; additive changes only, as for the proto                                                                                                                                                                                                                                                                                                                                                                          | schema                                            |
| Document under Canonical Data Formats                                                                                                                                                                                                                                                                                                                                                                                                                               | `tools/tracker/evaluation/README.md`, `Agents.md` |

## Phase 2 — Stage 1: batch observation processing

| Task                                                                                                                                                                                                                                                                                 | Location                                                       |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------- |
| Extract network, broker, mock Manager, auth file, observation processor container start and readiness wait from `BlackBoxHarness` into a reusable context manager; `BlackBoxHarness` uses it with no change in behaviour                                                             | `harnesses/black_box_harness/observation_processor_service.py` |
| Batch client run in the container (`docker exec`, script and inputs mounted) with the image's own stubs (`observation_processor.grpc_api`), so it always matches the image's proto version                                                                                           | `tools/tracker/evaluation/replay/process_observations.py`      |
| Requests built like the Tracker Service client (`grpc_observation_processor_client.cpp`): `detection_id` = index, `category`, `bounding_box_px`, frame timestamp, `mode`; plus `include_diagnostics: true`                                                                           | same                                                           |
| Proto to canonical conversion as a pure function, unit-tested on the host without gRPC                                                                                                                                                                                               | same                                                           |
| Driver `run_replay.py <pipeline.yaml> --output DIR --rv-tests PATH [--sweep FILE]`: reads the dataset, `harness.config.observation_processor`, `object_classes` and `tracker_config_path` from the same YAML as the black-box run (time window included); runs Stage 1, then Stage 2 | `tools/tracker/evaluation/replay/run_replay.py`                |
| Replay input dir: `observation-data.jsonl`, `groundtruth.jsonl` (dataset GT), `replay_config.json` (association, filter, lifecycle, `time_chunking_rate_fps`, category, z reference from the tracker config)                                                                         | driver                                                         |
| Validate `observation-data.jsonl` against the schema in the unit tests                                                                                                                                                                                                               | `tools/tracker/evaluation/replay/tests/`                       |

## Phase 3 — Stage 2: robot-vision replay gtest

| Task                                                                                                                                                                                                                              | Location                                         |
| --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------ |
| `ReplayScenarioTest.ReplaysObservations`: `GTEST_SKIP` unless `RV_REPLAY_DIR` is set; reads `replay_config.json` and `observation-data.jsonl`; records to `$RV_SCENARIO_DIR/ReplayScenarioTest.ReplaysObservations/<case>/`       | `test/ReplayScenarioTests.cpp`, `CMakeLists.txt` |
| JSON parsing with RapidJSON (header-only, used by the Tracker Service), optional test-only dependency; the replay test is not built without it                                                                                    | `test/CMakeLists.txt`                            |
| Detections from `ok` measurements of the configured category: x…yaw from `mean`, `measurementNoiseCov` = R symmetrized (as `acceptMeasurement`), `z_measured`; no `has_orientation`; sensor id = `camera_id`; absolute timestamps | `ReplayScenarioTests.cpp`                        |
| `depth_unobservable` dropped and counted (the live tracker keeps its local projection)                                                                                                                                            | same                                             |
| `TrackerRun`: config from `replay_config.json` like `build_tracker_config()` (lifecycle, filter noise, `kProductionMotionModels`), `updateTrackerParams(time_chunking_rate_fps)`, pass `birthClusterRadiusM`                      | `test/support/TrackerRun.hpp`                    |
| Sweep overrides in `replay_config.json`: `process_noise`, R scale factor (applied at ingest), `gate_probability`; one case directory per variant                                                                                  | `ReplayScenarioTests.cpp`, driver `--sweep`      |

**Recorder extensions** (`test/support/ScenarioRecorder.hpp`; old recordings stay readable):

| Field / option             | Content                                                                                                                                             |
| -------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- |
| Ground truth passthrough   | Write canonical GT lines as given (dataset GT, no synthetic truth fields)                                                                           |
| Category per detection     | Set without truth samples                                                                                                                           |
| `tracks.jsonl` z reference | Optional footprint base `z − height/2`, as the Tracker Service publishes with centre-of-mass inputs; GT uses it                                     |
| `observation-data.jsonl`   | Copied from the replay input, so the scenario dir is self-contained                                                                                 |
| step `measured`            | Whether the track got a measurement this step                                                                                                       |
| step `measurement`         | Fused z (7), R_f (7×7 or null), contributing camera ids: from `TrackManager::mMeasurementMap`, still valid after `track()` until the next predict   |
| step `innovation`          | `z − z_pred` (combined)                                                                                                                             |
| step `models[]`            | Per model: `x`, `P`, `z_pred`, `S`, `HPHt`, `K` (`mKalmanFilters[j]->gain`)                                                                         |
| step `models[].prior`      | `x⁻ = x⁺ − K ν_j`, `P⁻ = P⁺ + K S_j Kᵀ` per model, with S_j built from R_f; unit test against a direct predict, incl. the observed-rows update path |

## Phase 4 — Parity check

| Task                                                                                                                                                                                         | Location                             |
| -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------ |
| `compare_runs.py <scenario dir> <black-box run dir>`: pair tracks with `match_tracks()` on common timestamps; report track count, birth time, per-timestamp position difference, RMS and max | `tools/tracker/evaluation/replay/`   |
| Also report `compare_scenarios.py` metrics (horizontal/vertical RMS and max vs GT) for both, through shared functions                                                                        | `visualization/compare_scenarios.py` |
| Report known divergence sources: `observation processor call failed` lines in `tracker_logs.txt`, dropped `depth_unobservable`, timestamps the live run split into several chunks            | `compare_runs.py`                    |
| Initial thresholds: difference RMS ≤ 0.05 m and max ≤ 0.2 m after the first 1.5 s; set after the first Rolling Terrain run                                                                   | —                                    |

**Result of the first Rolling Terrain run (0–12 s).** Parity with plain chunking fails: the live scheduler chunks by
arrival time (171 chunks for 164 timestamps: 9 split, 2 merged), and its first chunk held only `cam_front_left`. The
replay feeds both cameras at t = 0 in one `track()`; their single-camera measurements are 4.7 m apart, beyond the 2 m
birth cluster radius, so it births one track per camera and they never fuse (two tracks until 7.19 s, horizontal RMS
1.97 m against 0.93 m live). Splitting the first timestamp reproduces the live run: 1 track, horizontal RMS 0.85 / max
2.00 m against 0.93 / 2.02 m, track difference RMS 0.13 m; the other 8 live split chunks are unknown.

| Decision (temporary)      | Choice                                                                                                                                           |
| ------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| Replay of the first frame | `split_timestamps` in `replay_config.json` (driver `--split first`): one `track()` per camera, in the harness's camera order                     |
| Parity criterion          | Same track count, all paired; accuracy vs GT (horizontal/vertical RMS and max) within 10 % (at least 0.05 m); difference RMS ≤ 0.2 m after 1.5 s |
| Root cause                | Not fixed here; see Follow-ups F1 and F2                                                                                                         |

## Phase 5 — Visualizer

| Task                                                                                                                                                                              | Location                         |
| --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------- |
| Load `observation-data.jsonl` and the new step fields (all optional)                                                                                                              | `visualization/` scenario loader |
| `consistency` plot: NIS `νᵀ(HPHt + R_f)⁻¹ν` (position, 3 dof) and position NEES against GT, with χ²(3) 95 % bands                                                                 | `plot_scenario.py`               |
| `ray_uncertainty` plot: per camera, measurement error along and across its ray against ±2σ (`depth_sigma`, lateral σ); R_f and P σ along each ray; single-camera intervals shaded | same                             |
| `gain` plot: share of the update along each camera ray `rᵀ K_pos r` (0 ignores the measurement, 1 follows it); prior → posterior shift along and across the ray                   | same                             |
| `innovation` plot: ν along and across the ray against ±2σ of `HPHt + R_f`                                                                                                         | same                             |
| Zoom video: camera rays to the object, each camera's R ellipse (reuse `--detection-gates`), R_f, prior and posterior P ellipses; side views                                       | `render_video.py`                |
| Small fixture recorded by the replay test; plot and video unit tests                                                                                                              | `visualization/tests/`           |

## Phase 6 — Analysis

1. Replay Rolling Terrain 0–12 s; parity check against the baseline run.
2. Read the plots for the single-camera interval against these hypotheses:

| Hypothesis                                                                          | Evidence                                                          | Remedy                                   |
| ----------------------------------------------------------------------------------- | ----------------------------------------------------------------- | ---------------------------------------- |
| H1: single-camera R underestimates the along-ray error                              | Along-ray error outside ±2σ of `depth_sigma`; NIS ≫ χ²(3)         | Observation processor calibration        |
| H2: depth measurements are biased (terrain / amodal / mesh conditioning)            | Along-ray error of one sign with a trend, not zero-mean           | Observation processor; not filter tuning |
| H3: R is right, but P along the ray is large, so the filter follows the measurement | Error within σ, `rᵀ K_pos r` high, P along the ray growing        | Q tuning                                 |
| H4: the motion model carries the drift                                              | Prior → posterior shifts small, drift in the prior (velocity, vz) | Motion model / process noise per axis    |

3. Sweep process noise ×{0.1, 0.3, 1, 3} and R scale ×{1, 2, 4, 8}; compare peak error in the single-camera
   interval, error with both cameras, and recovery time.
4. Write the conclusion (tuning or algorithm change) in the PR and, if it changes the plan, in
   [plan-probabilistic-tracking.md](plan-probabilistic-tracking.md).

**Result** (replay `--split first` of the 0–12 s baseline; single-camera interval 5.87–9.93 s, `cam_front_left`):

| Hypothesis | Evidence                                                                                                                                                                                        | Verdict                   |
| ---------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------- |
| H1         | Along-ray error −2.16 m on average against σ_R 1.92 m, within ±2σ in every frame; NIS 0.02–1.5, inside the χ²(3) band                                                                           | Rejected: R covers it     |
| H2         | Along-ray error of one sign all the time (−2.4 → −1.9 m, toward the camera); also with both cameras from t = 0 (`cam_back_right` −2.7 to −3.8 m), where the fusion across the rays hides it     | Confirmed: root cause     |
| H3         | rᵀ K_pos r 0.01–0.09: the filter already relies on the prediction; P along the ray grows 0.2 → 0.55 m                                                                                           | Rejected                  |
| H4         | Of the −2.21 m along-ray drift, −1.41 m comes from the predictions (the velocity learns the biased innovations) and −0.80 m from the updates; at Q ×0.1 the prediction share vanishes (−0.08 m) | Contributes: amplifies H2 |

NEES rises to 17 (band 0.22–9.35) by the end of the interval: P along the ray (0.55 m) is far below the error (2.2 m).

Sweep (`replay/sweeps/q_r_grid.yaml`, `replay.summarize_variants`): peak horizontal error in the single-camera interval
[m] / recovery below 0.3 m after it [s]; the error with both cameras stays 0.15–0.22 m RMS in all variants.

| Q \ R scale | ×1          | ×2          | ×4          | ×8          |
| ----------- | ----------- | ----------- | ----------- | ----------- |
| ×0.1        | 0.90 / 0.96 | 0.59 / 1.03 | 0.41 / 1.10 | 0.35 / –    |
| ×0.3        | 1.49 / 0.74 | 1.05 / 0.89 | 0.68 / 0.96 | 0.43 / 0.96 |
| ×1          | 1.99 / 0.53 | 1.72 / 0.61 | 1.31 / 0.74 | 0.89 / 0.89 |
| ×3          | 2.23 / 0.44 | 2.06 / 0.44 | 1.84 / 0.61 | 1.52 / 0.68 |

– : not below 0.3 m within the 2 s after the interval.

**Conclusion: inherent, not a tuning problem.** The single-camera depth is biased about 2.2 m toward the camera, with
an R that covers the error statistically, so the filter cannot detect it (NIS in band) and converges to it at a rate set
by the gain, amplified by the velocity states. Lower Q or a larger R only slow the drift: the peak falls at the end of the
4 s interval in 14 of 16 variants, so a longer single-camera interval reaches the bias anyway, and recovery slows from
0.5 to about 1 s; a filter that slow would also lag real manoeuvres on other datasets. Fix the depth (F2) and make the
tracker robust to single-camera depth (F3).

## Follow-ups

| ID  | Issue                                                                                                                                                                                                                                                                            | Direction                                                                                                                                                                                            |
| --- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| F1  | Whether one person gets one track or two depends on the chunk boundary at birth: detections of several cameras in one `track()` are clustered by a Euclidean birth radius (2 m), so single-camera measurements far apart along their rays birth one track each, which never fuse | Fix in birth clustering (e.g. cluster by the measurements' R / ray geometry, or triangulate before birth) or in the frustum Gaussian estimation (F2); then drop `split_timestamps`                   |
| F2  | The observation processor's single-camera estimates are ~2.5 m off along the ray for both cameras from t = 0 (`depth_source` amodal, depth 5–6 m ± ~3 m)                                                                                                                         | Root-caused in the frustum kernel: fixes B1–B3 in [F2 — Frustum depth bias](#f2--frustum-depth-bias)                                                                                                 |
| F3  | A single camera's depth, biased by ~2 m and reported with σ ≈ 2 m, drags the track along the ray (Phase 6); tuning only slows it                                                                                                                                                 | Tracker: update a single-camera measurement only across its ray (bearing-only), or inflate its along-ray R, or estimate a depth bias; keep the two-camera fusion as is; verify with the replay sweep |

Re-evaluate F1 and F3 once F2 is addressed with B1–B3: unbiased single-camera depths may remove the birth split
(F1, F2 Verification 2) and the single-camera drift (F3, replay sweep), so either may shrink or become unnecessary.

## F2 — Frustum depth bias

**Findings** (Rolling Terrain; `cam_front_left`, single-camera 5.87–10.05 s; in brackets: all frames). The dataset and
the height prior are right: the ground truth is the footprint (2–7 cm above `scene.glb`), and the boxes match an upright
1.70 m person at it within 2–3 px (exact inversion of the box height: −0.12 to +0.06 m). The person is narrower than the
pedestrian fallback prior (no `object_classes` in the config): 0.36 m against 0.55 m.

The kernel ([frustum.cpp](../../spatial_performance_primitives/frustum_gaussian/cpp/src/frustum.cpp) Step 5,
[\_pure.py](../../spatial_performance_primitives/frustum_gaussian/python/frustum_gaussian/_pure.py)) takes the depth
per box axis as `d_k = size_k / (2·tan(α_k/2))`, `α_x = atan(xn_max) − atan(xn_min)` (likewise `α_y`), which holds only
for an object on the image's central row or column whose height is image-vertical:

| ID  | Cause                                                                                                                                                                                                                      | Error along the ray                                                                                      |
| --- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| B1  | Off-axis: the box's top and bottom planes meet in the camera x axis, so their gap at the object scales with the distance from that axis, `ρ = r·√(1+yn²)/√(1+xn²+yn²)`, not with the range r (width path: x and y swapped) | 1 m sphere, 1 m prior: −0.78 m (−0.30 m); independent of the object's orientation and of `axis_aware`    |
| B2  | Upright objects in a camera pitched 19.4° look tilted off-centre (up to 15°) and are seen from above, so their axis-aligned box is larger than the prior's fronto-parallel projection                                      | Upright 1.70 × 0.55 m cylinder, B1 fixed, axis-aware: −0.91 m (−0.83 m)                                  |
| B3  | The clients leave `axis_aware_sizing` unset: one averaged size, 1.15 m (σ 0.72 m), for both box axes                                                                                                                       | −0.63 m (−1.17 m); the tracker got −2.18 m (−2.55 m) in total, with σ 1.92 m, so NIS could not reveal it |

**Fixes**

| ID  | Applies                                                   | Change                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| --- | --------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| B1  | Always                                                    | Kernel, camera frame, no API change: scale each axis's depth, σ and depth bounds from the distance-to-axis to the range along the box-centre ray: `d_y·√(1+xn²+yn²)/√(1+yn²)`, `d_x·√(1+xn²+yn²)/√(1+xn²)` (xn, yn of the box centre)                                                                                                                                                                                                                                          |
| B2  | `axis_aware_sizing = true` and a world-up direction given | Kernel: optional `up` (world up in the camera frame; default none, so B1 only). Model the prior as an upright cylinder (height `mu_z` along `up`, diameter `mu_x`); per box axis, project it at the current range on the box-centre ray and rescale that range and its σ by projected / observed box extent, 3 iterations from B1. Keep B1 for an axis whose ray is within 20° of `up` or whose factor leaves [0.5, 2]. The observation processor passes `up = R_cwᵀ·world_up` |
| B3  | Optional: on by default only if Verification 4 holds      | `axis_aware_sizing` option next to `mode`, default off (needed for Verification 3): Tracker Service (`tracking.observation_processor`, env), Controller (env), harness `observation_processor` block                                                                                                                                                                                                                                                                           |

Offline prototype on the Rolling Terrain boxes, single-camera interval (all frames): B1 alone, axis-aware off −1.26 m
(−2.02 m); B1 + B2, axis-aware on +0.26 m (+0.14 m) with σ 0.5 m (0.7 m), and ≤ 0.04 m on ideal upright cylinders. The
residual is the width prior: the width axis comes out ~1.8 m long, but the fusion weights it down.

| Task                                                                                                                                                                                    | Location                                                                                                                                                                                       |
| --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| B1, B2 in the C++ kernel (scalar and batch) and the numpy reference; `up` through the bindings and `project_frustum_batch`; `AGENTS.md` invariants (noexcept, PSD); ALGORITHM.md Step 5 | `spatial_performance_primitives/frustum_gaussian/`                                                                                                                                             |
| Pass `up` from the camera pose                                                                                                                                                          | `observation_processor/src/observation_processor/conditioning.py` (`project_batch`)                                                                                                            |
| B3 option, default off                                                                                                                                                                  | `tracker/src/{config_loader.cpp, grpc_observation_processor_client.cpp}`, `controller/src/controller/observation_processor.py`, `harnesses/black_box_harness/observation_processor_service.py` |
| Single-camera along-ray error, σ and NEES columns                                                                                                                                       | `tools/tracker/evaluation/replay/summarize_variants.py`                                                                                                                                        |

**Tests**

- Kernel, gtest and pytest, native equal to numpy: a sphere with a matching prior, 0–40° off axis along both image axes,
  is within 1 % of the range for both `axis_aware` values; on-axis outputs unchanged.
- Kernel: an upright cylinder matching the prior, camera pitch 0–45°, up to 35° off axis, is within 2 % with
  `axis_aware` and `up`; without either the output equals B1; a ray near `up` gives finite output, PSD Σ and B1.
- Observation processor: `up` comes from the camera pose; an `axis_aware_sizing` request takes the B2 path.

**Verification** (Rolling Terrain, images built from the branch)

1. Replay `--split first --sweep replay/sweeps/q_r_grid.yaml`, with and without `--axis-aware-sizing`; per camera in
   the single-camera interval: along-ray median error ≤ 1.3 m (B1, axis-aware off) and ≤ 0.3 m (B1 + B2, on), within
   2σ in ≥ 95 % of the frames; NEES median in the χ²(3) band; Q/R sweep repeated to see whether tuning now helps.
2. Replay without `--split first`: one track means the birth symptom of F1 is gone; then drop `split_timestamps`.
3. `run_black_box_evaluation.py --dataset rolling_terrain --association both`, 3 runs each: main, B1, B1 + B2 with
   axis-aware on; HOTA, MOTA, IDF1, horizontal and vertical RMS and max; B1 must not regress any of them.
4. B3 gain criterion: with B1 + B2, axis-aware on lowers the single-camera peak horizontal error (replay, item 1) by
   ≥ 25 % and the horizontal RMS (item 3), with HOTA, MOTA and IDF1 not lower (mean of 3 runs).

## Exit criteria

- [x] `observation-data.schema.json` in `tracker/schema/`, validated in unit tests
- [x] `BlackBoxHarness` uses the extracted service module; harness unit tests and a black-box run unchanged
- [x] Replay of Rolling Terrain 0–12 s (first timestamp split) within the parity criterion of Phase 4
- [x] New plots and video overlays rendered from the replay; visualizer unit tests pass; old recordings still load
- [x] Analysis concluded with the sweep results
- [ ] F2: B1 and B2 with their tests; Verification 1–3 done; B3 decided by Verification 4

## Open questions

- RapidJSON as an optional test-only dependency of `RobotVisionTests`, or a flat replay file written by the driver
- Folder for Stage 1 and the driver: `tools/tracker/evaluation/replay/` or under `harnesses/`
- Whether to wrap the two stages as a `TrackerHarness` later, so the pipeline evaluators and `summary.txt` apply

## File touch list

| Area               | Files                                                                                                                                                                                       |
| ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Schema             | `tracker/schema/observation-data.schema.json`                                                                                                                                               |
| Evaluation         | `tools/tracker/evaluation/replay/{process_observations.py, run_replay.py, compare_runs.py, tests/}`, `harnesses/black_box_harness/{observation_processor_service.py, black_box_harness.py}` |
| robot_vision tests | `controller/src/robot_vision/test/{ReplayScenarioTests.cpp, CMakeLists.txt, ScenarioRecorderTests.cpp}`, `test/support/{ScenarioRecorder.hpp, TrackerRun.hpp}`                              |
| Visualizer         | `tools/tracker/evaluation/visualization/{plot_scenario.py, render_video.py, compare_scenarios.py, tests/}`                                                                                  |
| Docs               | `tools/tracker/evaluation/{README.md, Agents.md}`, `visualization/README.md`, `controller/src/robot_vision/README.md` (Test scenario recordings)                                            |
