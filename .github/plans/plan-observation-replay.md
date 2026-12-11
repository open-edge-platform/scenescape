<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Implementation Plan: Observation Replay for UKF-IMM and Fusion Debugging

- **Author(s)**: Tomasz Dorau
- **Date**: 2026-11-25, updated 2026-12-08
- **Status**: Replay tool implemented; root cause found; fixes B1–B5 planned, none implemented
- **Related**: [Probabilistic tracking plan](plan-probabilistic-tracking.md), [Tracker Evaluation Pipeline](../../docs/design/tracker-evaluation-pipeline.md), [Observation Replay usage](../../tools/tracker/evaluation/README.md#observation-replay), [Visualization](../../tools/tracker/evaluation/visualization/README.md), PR #2222 (Rolling Terrain dataset)

## Summary

- **Problem.** On the Rolling Terrain dataset the track drifts up to 2 m while only one camera sees the person.
- **Tool.** The observation replay records the observation processor output, the fused measurement, the UKF-IMM
  internals and the tracks of any evaluation dataset. It is implemented (see [Replay tool](#replay-tool)).
- **Root cause.** It is not a tuning problem. The single-camera depth from the frustum kernel is biased 2.2 m toward
  the camera, and its σ (1.9 m) reports that bias as noise, so the filter follows it slowly and cannot detect it.
- **Fixes.** Five changes, B1–B5, in the frustum kernel, the size priors and the configuration
  (see [F2 — Frustum depth bias](#f2--frustum-depth-bias)). Prototypes bring the single-camera peak error from 2.0 m
  to 0.24–0.29 m and remove the duplicate track at birth.
- **Evidence.** All fix numbers come from prototypes replayed through the tracker, on one dataset with one person
  (see [Method and limits](#method-and-limits)). The fixes still have to be implemented and verified. Statements
  marked _to be verified_ are inferred, or prototyped outside the service, and have not been checked directly.

## Terms

| Term                   | Meaning                                                                                                                                          |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| Along-ray error        | Measurement minus ground-truth centre, projected on the camera's ray through the box centre. Negative means toward the camera                    |
| Single-camera interval | 5.87–9.93 s of the 0–12 s window: only `cam_front_left` detects the person (59 frames). Both cameras see the person again from 10.05 s           |
| Frustum kernel         | `frustum_gaussian`: turns a 2D box and a size prior into a 3D Gaussian along the camera ray. Depth comes from the box size                       |
| Axis-aware sizing      | Kernel option (`axis_aware_sizing`): box width is compared with the prior width and box height with the prior height. Off by default             |
| Mesh-foot              | Observation processor path for assets with `project_to_map`: the ray through the box's bottom centre is intersected with the scene mesh          |
| NIS, NEES              | Normalised innovation squared and normalised estimation error squared, position only. A consistent filter stays in the χ²(3) 95 % band 0.22–9.35 |

## Problem and baseline

**Dataset.** [Rolling Terrain](../../tests/system/metric/rolling_terrain_dataset/README.md): one person on a
non-planar mesh, two facing cameras (fx 350, 640×480, pitched 19.4° down), 685 frames over 52 s. The ground truth is
the footprint, 2–7 cm above `scene.glb`. Only 79 of 663 evaluated frames are single-camera, 59 of them in the first
12 s.

**Baseline run.** Tracker Service with Mahalanobis association, observation processor in `full` mode, first 12 s
(`black_box_tracker_service_mahalanobis.yaml` with `time_start` and `time_end` added under `dataset.config`; the
windowed YAML is not committed).

| Interval [s] | Cameras          | Track error                                             |
| ------------ | ---------------- | ------------------------------------------------------- |
| 1.4–5.87     | both             | about 0.16 m                                            |
| 5.87–9.93    | `cam_front_left` | grows to 2.0 m horizontal (at 9.2 s) and 0.9 m vertical |
| 10.05–12     | both             | back below 0.3 m in 0.5 s                               |

A second symptom appears at birth. When both cameras' first detections reach the tracker in one `track()` call, it
births one track per camera, and the two never fuse (see F1 in [Follow-ups](#follow-ups)).

## Replay tool

```
pipeline YAML ─► Stage 1: observation processor in a container ─► replay input ─► Stage 2: robot-vision replay gtest ─► scenario dir
(dataset,         (mock Manager, broker, include_diagnostics)       observation-data.jsonl   (RV_REPLAY_DIR, RV_SCENARIO_DIR)    tracks.jsonl
 harness config,                                                    groundtruth.jsonl                                           estimator.jsonl
 tracker config)                                                    replay_config.json                                          observation-data.jsonl, …
scenario dir ─► plots and videos (visualization/), parity check against a black-box run, variant summary
```

| Part               | Location                                                                         | Notes                                                                                                                                                             |
| ------------------ | -------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Observation format | `tracker/schema/observation-data.schema.json`                                    | JSONL, one line per camera frame; mirrors `ProcessDetectionsResponse`, with the frustum and amodal diagnostics                                                    |
| Stage 1            | `tools/tracker/evaluation/replay/{process_observations.py, client/}`             | Runs the batch client inside the observation processor container, so requests match the image's proto                                                             |
| Service lifecycle  | `harnesses/black_box_harness/observation_processor_service.py`                   | Shared with `BlackBoxHarness`                                                                                                                                     |
| Stage 2            | `controller/src/robot_vision/test/ReplayScenarioTests.cpp`                       | One `track()` per timestamp; skipped unless `RV_REPLAY_DIR` is set; needs RapidJSON (`make -C tracker build-debug`)                                               |
| Recorder           | `controller/src/robot_vision/test/support/ScenarioRecorder.hpp`                  | Per step: `x`, `P`, `z_pred`, `S`, `HPHt`, `measured`, `measurement` {`z`, `R`}; per model: `x`, `P`, `z_pred`, `Pyy`, `S`, `K`, `innovation`, `prior` {`x`, `P`} |
| Driver             | `replay/run_replay.py`                                                           | `--sweep` (Q/R variants), `--split`, `--axis-aware-sizing`, `--black-box` (parity), `--observations` (reuse or inject data)                                       |
| Parity, summary    | `replay/{compare_runs.py, summarize_variants.py}`, `replay/sweeps/q_r_grid.yaml` | Parity: same track count, accuracy within 10 %, track difference RMS ≤ 0.2 m after 1.5 s                                                                          |
| Plots, video       | `visualization/{plot_scenario.py, render_video.py, uncertainty.py}`              | `consistency`, `ray_uncertainty`, `gain`, `innovation` plots; uncertainty ellipses in the zoom video                                                              |
| Fix prototypes     | `replay/experimental/`                                                           | Initial draft, in development: prototype measurements of B1–B5, replayed through Stage 2 (see [Method and limits](#method-and-limits))                            |

Production code is unchanged; the recorder reads private members (`-fno-access-control`).

**Chunking.** The live Tracker Service chunks detections by arrival time: it dispatched 171 chunks for 162
published timestamps. The replay feeds one `track()` per timestamp. With both cameras in the first call it births two
tracks; with `--split first` (one call per camera at the first timestamp) it reproduces the live run: one track,
horizontal RMS 0.85 m and maximum 1.99 m against 0.93 m and 2.02 m live, track difference RMS 0.14 m. The live run's
first chunk therefore presumably held one camera only (to be verified: the tracker log does not show which
timestamps were split). `split_timestamps` is temporary and goes away with F1.

**Prototyping fixes.** `--observations FILE` replays a given `observation-data.jsonl`. Rewriting the measurements in
that file tests a fix at tracker level before it is implemented; the results in this plan were obtained this way.
An initial draft of the scripts is in `replay/experimental/` (in development).

## Findings

All numbers are for the 0–12 s window with `--split first` unless stated otherwise.

### The filter is not the cause

| Hypothesis                               | Evidence in the single-camera interval                                                                                                                                   | Verdict                                       |
| ---------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | --------------------------------------------- |
| H1: R underestimates the along-ray error | Error −2.16 m on average, σ_R 1.92 m, always within 2σ. But the error is a bias: normalised error −1.12 ± 0.04. NIS is below its band in 46 % of the steps (median 0.31) | R is large enough, but models a bias as noise |
| H2: the depth measurements are biased    | Along-ray error −2.4 to −1.8 m, always toward the camera; `cam_back_right` is biased too (−2.3 to −3.8 m while it sees the whole person)                                 | Confirmed: root cause                         |
| H3: P along the ray is large             | Share of the innovation applied along the ray 0.01–0.09; σ_P along the ray 0.19 to 0.54 m                                                                                | Rejected                                      |
| H4: the motion model carries the drift   | Of the −2.2 m drift, −1.4 m comes from the predictions (the velocity learns the biased innovations) and −0.8 m from the updates                                          | Amplifies H2                                  |

NIS cannot reveal the bias, but innovation whiteness can: the lag-1 autocorrelation of the along-ray innovation is
+1.00 and √n times its normalised mean is −3.8 (both about 0 for a consistent filter). NEES rises to 17.6.

Q/R sweep (`q_r_grid.yaml`): peak horizontal error in the single-camera interval [m] / time to recover below 0.3 m
[s]. The error with both cameras stays 0.15–0.22 m RMS in every variant.

| Q \ R scale | ×1          | ×2          | ×4          | ×8          |
| ----------- | ----------- | ----------- | ----------- | ----------- |
| ×0.1        | 0.90 / 0.96 | 0.59 / 1.03 | 0.41 / 1.10 | 0.35 / –    |
| ×0.3        | 1.49 / 0.74 | 1.05 / 0.89 | 0.68 / 0.96 | 0.43 / 0.96 |
| ×1          | 1.99 / 0.53 | 1.72 / 0.61 | 1.31 / 0.74 | 0.89 / 0.89 |
| ×3          | 2.23 / 0.44 | 2.06 / 0.44 | 1.84 / 0.61 | 1.52 / 0.68 |

– : not below 0.3 m within 2 s.

Lower Q or larger R only slow the drift. In 13 of 16 variants the peak is at the end of the 4 s interval, so a
longer interval reaches the bias anyway, and recovery slows from 0.5 to about 1 s.

### Where the depth comes from today

- The measurement depth is the frustum kernel's depth. In `full` mode the amodal conditioning left it unchanged in
  268 of 269 measurements, although `depth_source` says `amodal`: the reasoner only truncates the depth Gaussian at
  an occluder or a wall and has no ground-contact term.
- The mesh-foot path, which does use ground contact, was never active. The config has no `object_classes`, so
  `person` gets the fallback prior (0.55 × 0.55 × 1.70 m, σ 0.10, 0.10, 0.15 m) with `project_to_map` off.
- The clients leave `axis_aware_sizing` unset.

## F2 — Frustum depth bias

The kernel ([frustum.cpp](../../spatial_performance_primitives/frustum_gaussian/cpp/src/frustum.cpp),
[\_pure.py](../../spatial_performance_primitives/frustum_gaussian/python/frustum_gaussian/_pure.py)) estimates the
depth per box axis as `d_k = size_k / (2·tan(α_k/2))`, with `α_x = atan(xn_max) − atan(xn_min)` (likewise `α_y`), and
fuses the two by inverse variance. Four things make the result too short here.

| Cause                    | Explanation                                                                                                                                                                                                                            |
| ------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Off-axis geometry        | The box's top and bottom planes contain the camera x axis, so `d_y` is the distance from that axis, `r·√(1+yn²)/√(1+xn²+yn²)`, not the range r (`d_x`: x and y swapped). A 1 m sphere 36° off axis at 6.2 m comes out 0.71 m short     |
| Averaged size            | Without axis-aware sizing both box axes use one size, 1.15 m (σ 0.72 m), for a 1.70 m tall and 0.36 m wide person                                                                                                                      |
| Width prior              | The person is 0.36 m wide against a 0.55 m prior with σ 0.10 m, so the width axis is wrong by 1–2 m and still gets weight                                                                                                              |
| Tilt in a pitched camera | Off-centre, an upright object looks tilted (up to 15°) and is seen from above, so its box is larger than the prior's projection. An ideal 1.70 × 0.55 m cylinder comes out 0.91 m short with axis-aware sizing, after the off-axis fix |

Size-based depth also inherits every prior error: a 6 % height error (1.80 m prior) moves the measurement by 0.3 m
and doubles the track error.

### Fixes

The order below is the proposed implementation order. Each fix has an issue draft; B3 and B4 share one.

| ID  | Change                                                                                                                                                                                                                                                                                                            | Location                                                                                                                                                           |
| --- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| B1  | Off-axis correction, always on, camera frame, no API change: scale each axis's depth, σ and depth bounds to the range along the box-centre ray, `d_y·√(1+xn²+yn²)/√(1+yn²)` and `d_x·√(1+xn²+yn²)/√(1+xn²)` (xn, yn of the box centre)                                                                            | Kernel: C++ scalar and batch, numpy reference, `ALGORITHM.md` Step 5; `AGENTS.md` invariant 7 pins the old `depth_hi` formula and needs updating                   |
| B3  | Axis-aware sizing for upright classes: `axis_aware_sizing` option next to `mode`, default on for the pedestrian fallback                                                                                                                                                                                          | `tracker/src/{config_loader.cpp, grpc_observation_processor_client.cpp}`, `controller/src/controller/observation_processor.py`, `observation_processor_service.py` |
| B4  | Realistic width weight: fallback `sigma_x` (and `sigma_y`) 0.10 → 0.25 m; per-dimension σ for asset priors instead of a flat 15 % (which weakens the height axis)                                                                                                                                                 | `observation_processor/src/observation_processor/scene_provider.py` (`PEDESTRIAN_PRIOR`, `DEFAULT_SIGMA_FRACTION`)                                                 |
| B5  | Ground contact where a mesh exists: `object_classes` entry for `person` with `project_to_map: true` in the Rolling Terrain configs; replace the fixed 5 cm mesh-foot σ by the pixel noise propagated through the ray–surface intersection, at least 0.15 m                                                        | `pipeline_configs/black_box_rolling_terrain/*.yaml`, `observation_processor/src/observation_processor/conditioning.py` (`MESH_FOOT_VARIANCE`)                      |
| B2  | After B4, decided by Verification 4: `up` input (world up in the camera frame, `pose_mat[:3,:3]ᵀ·(0,0,1)`, normalised). With axis-aware sizing, model the prior as an upright cylinder, project it at the current range and rescale each axis's range and σ by projected ÷ observed extent (3 iterations from B1) | Kernel API, bindings, numpy, `conditioning.py` (`project_batch`)                                                                                                   |

B1, B3 and B4 remain the fallback when B5 does not apply: no mesh, objects off the ground, or a foot ray that misses.

### Prototype results

Each row replays prototype measurements through the tracker at the baseline Q/R. Bias and σ (single-camera along-ray
median), the peak error and the track count are for the 0–12 s window. The last two columns cover the whole 52 s
dataset after the first 1.5 s.

| Measurements                           | Bias (σ)       | Peak error, single-camera | Tracks without `--split first` | Whole dataset: horizontal RMS / max | NEES above band |
| -------------------------------------- | -------------- | ------------------------- | ------------------------------ | ----------------------------------- | --------------- |
| Today                                  | −2.18 m (1.92) | 1.99 m                    | 2                              | 0.42 / 1.99 m                       | 4 %             |
| B1                                     | −1.26 m (2.31) | 0.87 m                    | 2                              | 0.20 / 0.87 m                       | 0 %             |
| B1 + B3                                | −0.40 m (0.47) | 0.51 m                    | 1                              | 0.16 / 0.51 m                       | 10 %            |
| B1 + B3 + B4                           | −0.22 m (0.52) | 0.29 m                    | 1                              | 0.13 / 0.61 m                       | 0 %             |
| B1 + B3 + B2                           | +0.26 m (0.52) | 0.38 m                    | 1                              | 0.14 / 0.38 m                       | 12 %            |
| B1 + B3 + B4 + B2                      | +0.10 m (0.55) | 0.24 m                    | 1                              | 0.09 / 0.24 m                       | 1 %             |
| B1 + B3 + B4 + B2, height prior 1.80 m | +0.41 m (0.55) | 0.53 m                    | 1                              | 0.18 / 0.53 m                       | 12 %            |
| Mesh-foot as implemented (σ 5 cm)      | +0.07 m (0.05) | 0.33 m                    | 1                              | 0.16 / 0.51 m                       | 89 %            |
| B5: mesh-foot, σ 15 cm                 | +0.07 m (0.15) | 0.29 m                    | 1                              | 0.13 / 0.56 m                       | 5 %             |
| B5 with height prior 1.80 m            | +0.05 m (0.15) | 0.30 m                    | 1                              | 0.13 / 0.57 m                       | 5 %             |

What the results say:

- **B1** is the largest single gain, but two cameras' measurements stay 3.6–4.0 m apart at birth (2 m birth radius),
  so the duplicate track remains.
- **B3** removes the duplicate track (0.5–0.8 m apart) and halves the peak again.
- **B4** gains more than B2 in the 0–12 s window (peak 0.29 m against 0.38 m) and needs no API change.
- **B2** on top of B4 gains little in the 0–12 s window (0.29 → 0.24 m, 17 %) but more over the whole dataset: the
  single-camera peak falls from 0.46 to 0.24 m (48 %) and the maximum from 0.61 to 0.24 m. It meets the 25 % bar of
  Verification 4 on the whole dataset only.
- **B5** is on par with the size-based results and does not depend on the size prior. Its foot point is 0.16 m off
  horizontally (median, whole dataset), which a 5 cm σ does not cover. The mesh-foot rows come from a prototype ray
  caster, not from the service: to be verified with `project_to_map` in a service run.
- **Tuning matters little afterwards**: with B1 + B3 or better, the peak varies 0.15–0.56 m over five Q/R settings.

Ideal shapes confirm the geometry: B1 takes the sphere from −0.69 m to −0.02 m, and B2 takes the cylinder from
−0.91 m to +0.04 m (single-camera medians).

### Occlusion

- In 44 `cam_back_right` frames (3.4 %) a terrain feature 3.5 m from the camera hides the person and the box shrinks
  to a few pixels. Size-based depth is then up to 69 m too far; with axis-aware sizing this is 3–4σ.
- The tracker keeps one track through these frames, but the largest whole-dataset errors of B1 + B3 + B4 (0.61 m)
  and of B5 (0.56 m) occur there, at 46–47 s.
- A depth-map guard prototype drops a box axis when the mesh is hit well in front of the object just outside the
  box. It found all 44 frames and flagged 157 others. It did not help the size-based sets (B1 + B3 + B2: 0.38 →
  0.39 m; B1 + B3 + B4: 0.61 m with and without). With B5 it lowers the maximum from 0.56 to 0.36 m. The guard is not
  part of B1–B5; see F5.
- Mesh-foot with the guard, the 5 cm σ and a B1 + B3 + B2 fallback produced duplicate tracks (3 ids, 97 frames) on
  the whole dataset. Two runs with 15 cm and other fallbacks did not. Whether the σ or the fallback causes it is to
  be verified. The σ change in B5 rests on the NEES result, not on this.

### Tests

- Kernel (gtest and pytest, native equal to numpy): a sphere with a matching prior, 0–40° off axis along both image
  axes, at a range of at least 5 diameters and with a synthetic wide-angle camera, is within 1 % of the range for
  both `axis_aware` values. On-axis outputs are unchanged. (On axis the tangent geometry alone gives −1.4 % at 3
  diameters, and at 40° the Rolling Terrain image clips the box.)
- Kernel, if B2 is implemented: an upright cylinder matching the prior, camera pitch 0–45°, up to 35° off axis, is
  within 2 %; without `up` or without axis-aware sizing the output equals B1; a ray near `up` gives finite output and
  a PSD covariance.
- Observation processor: the fallback prior and asset σ of B4; the mesh-foot σ of B5 grows with range and grazing
  angle; an `axis_aware_sizing` request reaches the kernel.

### Verification

Rolling Terrain, images built from the branch. The prototype table is the reference: an implementation should
reproduce its row within 0.05 m.

1. Replay `--split first --sweep replay/sweeps/q_r_grid.yaml` per fix set. Report per camera, for the single-camera
   interval and the whole dataset: along-ray median, mean and standard deviation of the normalised error, share
   beyond 3σ and maximum. Target for the final set: peak horizontal error ≤ 0.5 m, NEES above its band in ≤ 10 % of
   the frames.
2. Replay without `--split first`: one track. Expected to fail with B1 alone and to pass from B3 on. Then remove
   `split_timestamps`.
3. `run_black_box_evaluation.py --dataset rolling_terrain --association both` (six configs, whole dataset), 3 runs
   each, against a build of the PR base: HOTA, MOTA, IDF1, horizontal and vertical RMS and maximum must not regress.
4. Decisions: B3 default on if items 1–3 hold with it; B2 only if it still lowers the single-camera peak over the
   whole dataset by ≥ 25 % after B4 (prototype: 0.46 → 0.24 m).
5. Prior sensitivity: repeat item 1 with a 1.80 m height prior for the size-based set and for B5.

### Tooling tasks

| Task                                                                                                                                                                                              | Location                                           |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------- |
| Single-camera along-ray bias, normalised-error mean and deviation, and NEES columns                                                                                                               | `replay/summarize_variants.py`                     |
| Innovation autocorrelation and running mean in the `consistency` plot                                                                                                                             | `visualization/{uncertainty.py, plot_scenario.py}` |
| Prototype replay scripts: initial draft in place (in development). Once the fixes are implemented, remove them or turn them into a general `observation-data.jsonl` rewriter for `--observations` | `replay/experimental/`                             |
| Commit a 0–12 s windowed Rolling Terrain config                                                                                                                                                   | `pipeline_configs/black_box_rolling_terrain/`      |
| Use a release build for sweeps (the debug build needs 4 min for 16 variants of 164 frames)                                                                                                        | `replay/run_replay.py` (`--rv-tests`)              |

## Follow-ups

| ID  | Issue                                                                                                                                                                            | State                                                                                                     |
| --- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| F1  | Detections of several cameras in one `track()` are clustered by a Euclidean birth radius (2 m), so biased single-camera measurements far apart along their rays birth two tracks | Symptom gone from B3 on (Verification 2). Clustering by R or ray geometry stays a robustness option       |
| F2  | Single-camera depth biased toward the camera                                                                                                                                     | Root-caused; fixes B1–B5 above                                                                            |
| F3  | A biased single-camera depth drags the track along the ray; tuning only slows it                                                                                                 | Probably unnecessary after F2. Decide after Verification 1; a bearing-only update is the fallback         |
| F4  | The kernel's `depth_est` lies below its own `depth_lo` in 89 % of today's measurements, and the true range is inside the bounds in under 1 %                                     | Open. Recheck after B1 and B3; the amodal reasoner reads these bounds                                     |
| F5  | Size-based depth fails on partly occluded boxes that do not touch the image border (see [Occlusion](#occlusion))                                                                 | Open. Sets the largest error of B1 + B3 + B4 and of B5 on this dataset; the guard prototype helps B5 only |

## Method and limits

- The fixes are prototyped in numpy, outside the service. `replay/experimental/frustum_prototype.py` rebuilds the
  tracker measurement of one detection with B1–B5 switched on or off. With all fixes off it matches the recorded
  service output in 268 of 269 measurements; the remaining one was changed by the amodal conditioning, which the
  prototype leaves out.
- Mesh-foot is prototyped with a brute-force ray caster on `scene.glb`, following `mesh_foot_points()`. It was not
  run through the service (to be verified).
- `replay/experimental/inject_measurements.py` writes the prototype measurements as `observation-data.jsonl` and
  replays them with the replay gtest; `summarize_prototypes.py` prints the columns of the prototype results table.
  These scripts are an initial draft, in development, with unit tests in `replay/tests/test_frustum_prototype.py`.
  They reproduce the prototype results table. The occlusion labels, the foot-point error, the birth separation and
  the ideal-shape figures came from ad-hoc scripts that were not kept.
- One dataset, one person, cameras pitched 19.4°. Vehicles, steep or overhead cameras and crowded scenes are not
  covered. Each fix set was replayed with five Q/R settings, the baseline measurements with all sixteen.

## Exit criteria

- [x] `observation-data.schema.json` in `tracker/schema/`, validated in unit tests
- [x] `BlackBoxHarness` uses the extracted service module
- [x] Replay of Rolling Terrain 0–12 s (first timestamp split) within the parity criterion
- [x] Plots and video overlays rendered from the replay; old recordings still load
- [x] Analysis concluded: root cause in the measurement, not in the filter tuning
- [ ] B1, B3, B4 and B5 implemented with their tests; B2 decided
- [ ] Verification 1–5 done; `split_timestamps` removed
- [ ] F3 decided; F4 and F5 rechecked

## Open questions

- Scope of the axis-aware default: it maps box width to `mu_x` only, which is wrong for long objects (vehicles) and
  for overhead cameras, where the box shows the footprint.
- Where the axis-aware default lives: per asset in the observation processor (as `project_to_map`), or only as a
  client option.
- Mesh-foot σ model: range and grazing angle only, or also the offset between the box bottom and the object centre.
- Whether to wrap the two replay stages as a `TrackerHarness`, so the pipeline evaluators and `summary.txt` apply.
