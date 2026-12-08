<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Tracker Evaluation Pipeline

A pluggable framework for evaluating multi-camera 3D tracking systems using industry-standard datasets, metrics, and evaluation toolkits.

## Overview

This pipeline implements the [Tracker Evaluation Pipeline Design](../../../docs/design/tracker-evaluation-pipeline.md) and supports the [Tracking Evaluation Strategy (ADR 9)](../../../docs/adr/0009-tracking-evaluation.md).

### Architecture

The pipeline consists of three core components:

1. **Tracking Dataset**: Provides scene configuration, input detections, and ground-truth
2. **Tracker Harness**: Executes the tracking system on input data
3. **Tracker Evaluator**: Computes tracking quality metrics

These components communicate using canonical data formats defined by JSON schemas in `tracker/schema/`.

## Quick Start

### Prerequisites

**System requirements**:

- Docker installed and running on the host machine
- Scenescape scene controller container image available locally (e.g., `intel/scenescape-controller:2026.0.0-dev`)

To verify Docker is available:

```bash
docker --version
docker images | grep intel/scenescape-controller
```

### Installation

```bash
cd tools/tracker/evaluation
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### Usage

Create a YAML configuration file (see `pipeline_configs/` directory):

**Full tracker evaluation** (black-box suite under [`pipeline_configs/black_box_unity/`](pipeline_configs/black_box_unity/); other datasets under `pipeline_configs/black_box_*/`):

Example pipeline shape (see the YAML files in those directories for complete, runnable configs):

```yaml
pipeline:
  output:
    path: /tmp/tracker-evaluation # Base output directory

dataset:
  class: datasets.unity_dataset.UnityDataset
  config:
    data_path: /path/to/dataset
    cameras: [Cam_x1_0, Cam_x2_0]
    camera_fps: 30

harness:
  class: harnesses.scene_controller_harness.SceneControllerHarness
  config:
    container_image: intel/scenescape-controller:latest
    tracker_config_path: /path/to/tracker-config.json

evaluators:
  - class: evaluators.trackeval_evaluator.TrackEvalEvaluator
    config:
      metrics: [HOTA, MOTA, IDF1]
      # space: xy   # optional: measure the ground plane (xy) or the height (z) only, default x, y and z
  - class: evaluators.diagnostic_evaluator.DiagnosticEvaluator
    config:
      metrics: [LOC_T_X, LOC_T_Y, DIST_T]
  - class: evaluators.jitter_evaluator.JitterEvaluator
    config:
      metrics:
        [
          rms_jerk,
          rms_jerk_gt,
          rms_jerk_ratio,
          acceleration_variance,
          acceleration_variance_gt,
          acceleration_variance_ratio,
        ]
```

**Camera projection accuracy** (`pipeline_configs/camera_projection_evaluation.yaml`):

Bypasses the tracker and only applies camera-pose projection to isolate per-camera calibration error:

```yaml
pipeline:
  output:
    path: /tmp/camera-projection-evaluation

dataset:
  class: datasets.unity_dataset.UnityDataset
  config:
    data_path: /path/to/dataset
    cameras: [Cam_x1_0, Cam_x2_0]
    camera_fps: 30

harness:
  class: harnesses.camera_projection_harness.CameraProjectionHarness
  config:
    container_image: intel/scenescape-controller:latest
    # Optional: per-category projection settings.
    # shift_type 1 = bottom-centre (TYPE_1, default)
    # shift_type 2 = perspective-corrected point (TYPE_2)
    # x_size / y_size push the result away from the camera by mean([x,y])/2 metres.
    object_classes:
      - name: person
        shift_type: 1
        x_size: 0.5
        y_size: 0.5

evaluators:
  - class: evaluators.camera_accuracy_evaluator.CameraAccuracyEvaluator
    config:
      metrics: [DIST_T, VISIBILITY]
```

Run the pipeline:

```bash
python -m pipeline_engine config.yaml
```

**Output Structure**: Each pipeline run creates a unique timestamped directory:

The pipeline creates a unique output directory for each run: `<pipeline.output.path>/<run-ID>/` where `<run-ID>` is a timestamp in format `YYYYMMDD_HHMMSS`, optionally suffixed with the run_name if provided (e.g. `YYYYMMDD_HHMMSS_MyRun`).

Output directory layout:

```
  <pipeline.output.path>/<run-ID>/
    config/                          Pipeline YAML config copy
    dataset/                         Dataset-specific caches or exports
    harness/                         Harness logs or artifacts
    evaluators/<evaluator-key>/      One folder per evaluator
    summary.txt                      Evaluation summary
```

Evaluator results are saved to: `<pipeline.output.path>/<run-ID>/evaluators/<evaluator-key>/`

The `<evaluator-key>` is the evaluator class name (e.g., `TrackEvalEvaluator`). When two evaluators
share the same class name, an index suffix is appended to keep keys unique
(e.g., `TrackEvalEvaluator_0/`, `TrackEvalEvaluator_1/`).

**Multiple evaluators**: The `evaluators` list accepts any number of entries. Each evaluator runs
against the same tracker outputs independently.

### Black-Box Evaluation Suite

`run_black_box_evaluation.py` runs the complete black-box evaluation across all three
production container types in a single timestamped session. Three config sets are
available: the legacy Unity dataset (`pipeline_configs/black_box_unity/`, the default),
the WILDTRACK dataset (`pipeline_configs/black_box_wildtrack/`, `--dataset wildtrack`) and
the Rolling Terrain dataset (`pipeline_configs/black_box_rolling_terrain/`,
`--dataset rolling_terrain`).

**Association.** The default suite uses the euclidean meter gate (legacy baseline). Pass
`--association mahalanobis` to run the companion jobs that use `position_mahalanobis`
(HPHt + filter `base_measurement_noise` as R). `--association both` runs euclidean then
mahalanobis. Camera MQTT does not yet carry per-detection R; the mahalanobis jobs still
exercise the production covariance gate.

| Config                                            | Container               | Description                                     |
| ------------------------------------------------- | ----------------------- | ----------------------------------------------- |
| `black_box_controller_immediate.yaml`             | `scenescape-controller` | Controller immediate mode, euclidean            |
| `black_box_controller_tc.yaml`                    | `scenescape-controller` | Controller time-chunking, euclidean             |
| `black_box_tracker_service.yaml`                  | `scenescape-tracker`    | Tracker Service, euclidean                      |
| `black_box_controller_immediate_mahalanobis.yaml` | `scenescape-controller` | Same as immediate, `position_mahalanobis`       |
| `black_box_controller_tc_mahalanobis.yaml`        | `scenescape-controller` | Same as time-chunking, `position_mahalanobis`   |
| `black_box_tracker_service_mahalanobis.yaml`      | `scenescape-tracker`    | Same as Tracker Service, `position_mahalanobis` |

**Prerequisites** (in addition to the general prerequisites above):

- `intel/scenescape-controller:2026.1.0-dev` Docker image available locally
- `intel/scenescape-tracker:2026.1.0-dev` Docker image available locally
- `eclipse-mosquitto:2.1-alpine` Docker image available locally

Verify:

```bash
docker images | grep -E "scenescape-controller|scenescape-tracker|eclipse-mosquitto"
```

**Run** (from `tools/tracker/evaluation/`):

```bash
source .venv/bin/activate
python -m run_black_box_evaluation
```

By default results land under ` <repo>/tools/tracker/evaluation/output/black-box-evaluation/`.
Use `--output` to override, and `--dataset` to choose the config set (default `unity`):

```bash
python -m run_black_box_evaluation --output /custom/output/path
python -m run_black_box_evaluation --dataset wildtrack
python -m run_black_box_evaluation --dataset rolling_terrain
python -m run_black_box_evaluation --association mahalanobis
python -m run_black_box_evaluation --association both
```

**Experimental observation processor**: every black-box YAML (euclidean and mahalanobis) has a
`harness.config.observation_processor` block. With no CLI flag, the runner **keeps each YAML**
(this is not "force off": `rolling_terrain` enables the service; Unity and Wildtrack leave it
off). `--observation-processor` / `--no-observation-processor` override every config in the
session; they combine with `--association`. When the effective setting is enabled, the harness
starts the service container next to the tracker/controller, waits until it is SERVING, sets the
experimental client flag, and suffixes `pipeline.run_name` with `-ObservationProcessor` so
session folders stay distinguishable. The effective config of each run is stored in its
`config/` folder.

```bash
python -m run_black_box_evaluation --observation-processor
python -m run_black_box_evaluation --dataset rolling_terrain --no-observation-processor
```

Extra prerequisite: the `intel/scenescape-observation-processor` image (built from the
observation processor service branch with `make -C observation_processor`), or another tag set
in `observation_processor.image`.

**Output structure**:

```
<output>/<YYYYMMDD_HHMMSS>/
  <YYYYMMDD_HHMMSS>_Controller-Immediate/
    config/                # Pipeline YAML config copy
    dataset/
    harness/
      inputs.jsonl         # All input frames published to MQTT
      outputs.jsonl        # All tracker output frames collected from MQTT
      tracker_logs.txt     # Container stdout/stderr
      observation_processor_logs.txt  # Only with the observation processor enabled
    evaluators/
      TrackEvalEvaluator/
      DiagnosticEvaluator/
      JitterEvaluator/
    summary.txt            # Evaluation summary
  <YYYYMMDD_HHMMSS>_Controller-Time-Chunking/
    ...
  <YYYYMMDD_HHMMSS>_Tracker-Service/
    ...
```

The session summary is printed to stdout at the end:

```
========================================================================
  Session: /path/to/<YYYYMMDD_HHMMSS>
========================================================================
  [black_box_controller_immediate]
    TrackEvalEvaluator:
      HOTA: 0.7943
      MOTA: 0.9930
      IDF1: 0.9966
    ...
```

## Frame Rate Assumption

The pipeline assumes that **tracker output uses the same frame rate as the input dataset**. The `camera_fps` value in the dataset configuration is used to quantize both tracker output and ground-truth absolute timestamps onto a shared frame grid for comparison.

**Important**: If the tracker drops frames (e.g., due to missed detections or processing bottlenecks), the tracker output will have fewer frames than the input, but the frame rate used for time-to-frame conversion should still match the input dataset's frame rate. The pipeline will automatically handle frame count mismatches by matching frames based on timestamps.

The frame rate is **required** and is never inferred from tracker-output timestamps. Evaluators that quantize timestamps onto a frame grid (TrackEval, diagnostic, camera-accuracy) raise a clear error if it was not configured. Set it with `set_base_fps(fps)` on the evaluator before `process_tracker_outputs()` or `process_projected_outputs()` is called; the pipeline engine calls this automatically when `camera_fps` is configured in the dataset section.

## Scenario Visualization

[visualization/](visualization/README.md) plots and renders short videos of a pipeline run directory, or of motion
scenarios recorded by the robot-vision unit tests (`RV_SCENARIO_DIR`): trajectory, position error, speed, yaw, size,
model probabilities and covariance, plus overview and follow-camera videos.

## Observation Replay

[replay/](replay/) replays a black-box pipeline config through robot-vision, to debug the tracker internals
(UKF-IMM and the fusion of frustum Gaussians) on any dataset. Design and findings:
[plan-observation-replay.md](../../../.github/plans/plan-observation-replay.md).

1. **Stage 1** runs the config's dataset frames (time window included) through the observation processor service of
   `harness.config.observation_processor`, with the black-box harness's container, broker and mock Manager, and writes
   [observation data](#observation-data-format) with the diagnostics.
2. **Stage 2** replays it in `ReplayScenarioTest.ReplaysObservations` of `RobotVisionTests` with the `tracking` block
   of the config's Tracker Service config, once per sweep variant, and records each variant as a scenario
   recording with the fused measurements and the per-model filter internals.

Build `RobotVisionTests` with RapidJSON once (`make -C tracker build-debug`), then:

```bash
python -m replay.run_replay pipeline_configs/black_box_rolling_terrain/black_box_tracker_service_mahalanobis.yaml \
  --split first --black-box <black-box run dir of the same config> [--sweep replay/sweeps/q_r_grid.yaml]
python -m replay.summarize_variants output/replay/<run>        # sweep: errors around single-camera intervals
python visualization/plot_scenario.py <variant dir>            # incl. consistency, ray_uncertainty, gain, innovation
python visualization/render_video.py <variant dir> --zoom <object id> --uncertainty --zoom-size 10
```

| Option                | Effect                                                                                                                                                                       |
| --------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--black-box RUN_DIR` | Parity of the `baseline` variant with that run ([compare_runs.py](replay/compare_runs.py)): same tracks, accuracy within 10 %, difference RMS ≤ 0.2 m; exit code 1 otherwise |
| `--split TIMESTAMP`   | Feeds the cameras of that timestamp (or `first`) in separate `track()` calls, as a live split chunk; temporary, see the plan's Phase 4                                       |
| `--sweep FILE`        | Variants: partial `tracking` overrides and an R scale ([replay_config.py](replay/replay_config.py))                                                                          |
| `--observations FILE` | Reuses an `observation-data.jsonl` instead of running Stage 1                                                                                                                |
| `--axis-aware-sizing` | Stage 1 sets `axis_aware_sizing` on every detection (the Tracker Service leaves it unset); an experiment, no parity                                                          |
| `--stage1-only`       | Stops after Stage 1                                                                                                                                                          |

Output: `output/replay/<run>/` with `replay_input/` (observation data, ground truth, `replay_config.json`),
`rv_tests.log` and `scenarios/ReplayScenarioTest.ReplaysObservations/<variant>/`. The replay calls `track()` once per
distinct timestamp, while the live scheduler chunks by arrival time, so parity is approximate; the report lists the
live run's split chunks and merged timestamps.

[replay/experimental/](replay/experimental/) holds prototypes of the measurement fixes proposed in the plan (initial
draft, in development): `python -m replay.experimental.inject_measurements --output DIR` replays prototype
measurements of the Rolling Terrain dataset, `python -m replay.experimental.summarize_prototypes DIR` summarizes
them.

## Directory Structure

```
evaluation/
├── base/                 # Abstract base classes (component interfaces)
├── datasets/             # Dataset implementations
├── harnesses/            # Tracker harness implementations
├── evaluators/           # Evaluator implementations
├── utils/                # Shared utilities
├── visualization/        # Plots and videos of scenario recordings
├── replay/               # Observation replay through robot-vision
└── pipeline_configs/     # Pipeline configurations
```

## Extending the Pipeline

### Adding a New Dataset

1. Create a new file in `datasets/` (e.g., `wildtrack_dataset.py`)
2. Implement the `TrackingDataset` ABC from `base/tracking_dataset.py`
3. Convert dataset-specific formats to canonical formats

### Adding a New Harness

1. Create a new file in `harnesses/` (e.g., `standalone_tracker_harness.py`)
2. Implement the `TrackerHarness` ABC from `base/tracker_harness.py`

### Adding a New Evaluator

1. Create a new file in `evaluators/` (e.g., `custom_evaluator.py`)
2. Implement the `TrackerEvaluator` ABC from `base/tracker_evaluator.py`

### Available Evaluators

| Evaluator                 | Metrics                                                                                                                                                     | Description                                                                                                                                                                                                                         |
| ------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `TrackEvalEvaluator`      | HOTA, MOTA, IDF1, and more                                                                                                                                  | Industry-standard tracking accuracy metrics via the TrackEval library                                                                                                                                                               |
| `DiagnosticEvaluator`     | `LOC_T_X`, `LOC_T_Y`, `LOC_T_Z`, `DIST_T` → summary scalars: `DIST_T_mean`, `LOC_T_X_mae`, `LOC_T_Y_mae`, `LOC_T_Z_mae`, `num_matches`                      | Per-frame location and distance error between matched tracker output tracks and ground-truth tracks; uses bipartite (Hungarian) assignment over overlapping frames; x, y and z by default                                           |
| `JitterEvaluator`         | `rms_jerk`, `rms_jerk_gt`, `rms_jerk_ratio`, `acceleration_variance`, `acceleration_variance_gt`, `acceleration_variance_ratio`, `rms_angular_displacement` | Trajectory smoothness metrics based on numerical differentiation of 3D positions and frame-to-frame quaternion angular displacement; GT and ratio variants allow comparing tracker-added positional jitter against test-data jitter |
| `CameraAccuracyEvaluator` | `DIST_T` → `dist_mean_all`, `dist_mean_{cam}`, `dist_mean_{cam}_{obj}`; `VISIBILITY` → `visibility_{cam}_{obj}` (frames + %)                                | Per-camera, per-object projection accuracy: mean distance error and visibility frame count. Designed to pair with `CameraProjectionHarness`.                                                                                        |

## Canonical Data Formats

The pipeline uses standardized data formats defined by JSON schemas to enable interoperability between components. All implementations must conform to these canonical formats.

### Scene Configuration Format

**Schema**: `tracker/schema/scene.schema.json`

**Purpose**: Describes scene and camera setup including camera intrinsics and extrinsics.

### Input Detection Format

**Schema**: `tracker/schema/camera-data.schema.json`

**Purpose**: Object detections from individual cameras (tracker input).

### Tracker Output Format

**Schema**: `tracker/schema/scene-data.schema.json`

**Purpose**: 3D tracking results from the tracker (evaluator input).

### Observation Data Format

**Schema**: `tracker/schema/observation-data.schema.json`

**Purpose**: Observation processor output with its uncertainty (observation replay Stage 1, visualization input). One
JSONL line per camera frame: `scene_id`, `camera_id`, `timestamp`, applied `mode` and `measurements[]`, each with its
`detection_id` (index in the frame's `objects[category]`), `status`, `depth_source`, the 7-value `measurement` mean
and noise covariance R in robot-vision layout, and the `frustum` (ray, depth estimate and σ) and `amodal` diagnostics.
It mirrors `ProcessDetectionsResponse` v1.

### Ground Truth Format (Canonical JSONL)

**Purpose**: Ground-truth tracks for evaluation (evaluator reference data).

**Format**: JSON Lines (`.jsonl`), one frame per line, using a translation-only
subset of the Tracker Output Format (`tracker/schema/scene-data.schema.json`).
Each frame carries an **absolute ISO 8601 timestamp** and a flat list of objects:

| Field                   | Description                          | Type          |
| ----------------------- | ------------------------------------ | ------------- |
| `timestamp`             | Absolute ISO 8601 time (e.g. `...Z`) | string        |
| `objects[].id`          | Object/track ID                      | int or string |
| `objects[].category`    | Object category (e.g. `person`)      | string        |
| `objects[].translation` | 3D position `[x, y, z]` in meters    | list of float |

**Example**:

```
{"timestamp": "2014-09-08T04:00:00.033Z", "objects": [{"id": 1, "category": "person", "translation": [5.2, 3.1, 0.0]}, {"id": 2, "category": "person", "translation": [7.8, 4.5, 0.0]}]}
{"timestamp": "2014-09-08T04:00:00.066Z", "objects": [{"id": 1, "category": "person", "translation": [5.3, 3.2, 0.0]}]}
```

**Notes**:

- Ground truth uses **absolute timestamps**, not frame numbers. Datasets that
  natively index by frame must convert to absolute time when emitting GT.
- Track vs ground-truth matching is timestamp-based: both GT and tracker output
  are quantized onto a shared frame grid using a common reference epoch and the
  configured `camera_fps`, so dropped tracker frames stay aligned with GT.
- The canonical GT format mirrors the tracker output format (translation only),
  removing the previous MOTChallenge 3D CSV representation.

## References

- [Design Document](../../../docs/design/tracker-evaluation-pipeline.md)
- [ADR 9: Tracking Evaluation Strategy](../../../docs/adr/0009-tracking-evaluation.md)
- [TrackEval Toolkit](https://github.com/JonathonLuiten/TrackEval)

## Limitations

- **TrackEval timestamp deduplication**: TrackEval requires unique frame indices while the production tracker can emit multiple frames with identical timestamps when time-chunking is disabled. To bridge this mismatch, [evaluators/trackeval_evaluator.py](evaluators/trackeval_evaluator.py) filters duplicate timestamps inside `TrackEvalEvaluator.process_tracker_outputs()` and keeps only the first frame per timestamp before metrics are computed. This prevents TrackEval from double-counting frames until tracker-side chunking aligns with TrackEval's expectations. The impact on metrics is not significant, since frames with duplicated timestamps in most cases contain almost the same object coordinates.

## Testing

### Test Organization

The evaluation pipeline has comprehensive test coverage:

- **Unit Tests**: Fast tests without external dependencies, located in component-specific test directories
  - `datasets/tests/test_*.py`: Datasets unit tests
  - `harnesses/tests/test_*.py`: Harnesses unit tests (includes `CameraProjectionHarness` — 23 tests; `run_projection.py` helpers — 7 tests)
  - `evaluators/tests/test_*.py`: Evaluator unit tests (includes `CameraAccuracyEvaluator` — 37 tests)
  - `visualization/tests/test_*.py`: Scenario loading, plot and video unit tests
  - `replay/tests/test_*.py`: Observation replay unit tests (observation data and its schema, replay config, Stage 1 with Docker mocked, parity, variant summary)
  - `tests/test_format_converters.py`: Format converter unit tests
  - `tests/test_tracks.py`: Track matching unit tests

- **Integration Tests**: Tests requiring Docker and real components, located in `tests/`
  - `tests/test_scene_controller_harness_integration.py`: End-to-end harness tests with container

### Running Tests

**Simple test runner** (recommended):

```bash
cd tools/tracker/evaluation

# Run all tests (including integration tests)
./run_tests.sh

# Run only unit tests (fast, no Docker required)
./run_tests.sh unit

# Run only integration tests (requires Docker)
./run_tests.sh integration
```

**Using pytest directly**:

**Run all tests** (including integration tests):

```bash
cd tools/tracker/evaluation
pytest . -v
```

**Run only unit tests** (fast, no Docker required):

```bash
pytest . -v -m "not integration"
```

**Run only integration tests** (requires Docker):

```bash
pytest . -v -m integration
```

**Run tests from a specific directory**:

```bash
pytest tests/ -v                     # Integration tests
pytest datasets/tests/ -v            # Dataset unit tests
pytest harnesses/tests/ -v           # Harness unit tests
pytest evaluators/tests/ -v          # Evaluators unit tests
```

**Run tests from a specific file**:

```bash
pytest harnesses/tests/test_scene_controller_harness.py -v
```

**Run a specific test**:

```bash
pytest harnesses/tests/test_scene_controller_harness.py::TestSceneControllerHarness::test_initialization -v
```

### Prerequisites for Integration Tests

Integration tests require:

- Docker installed and running
- Scenescape controller container image available (e.g., `intel/scenescape-controller:latest`)

Verify Docker setup:

```bash
docker --version
docker images | grep intel/scenescape-controller
```

### Expected Test Results

Some integration tests may be marked as `xfail` (expected to fail) to document known issues or format mismatches that are planned to be fixed in future work.
