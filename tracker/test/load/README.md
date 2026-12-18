<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Copyright (C) 2026 Intel Corporation -->

# Tracker Load Tests

Pytest-based load tests that validate the tracker service under sustained camera
load. The Makefile orchestrates the full lifecycle:

```
compose up (broker, otel-collector, tracker) → k6 run → pytest → compose down
```

## Quick Start

```bash
cd tracker/
make test-load                     # Default: 2D, 4 cameras × 15 fps × 300 objects, 1 min
```

Override defaults for boundary testing:

```bash
NUM_CAMERAS=8 FPS=30 NUM_OBJECTS=500 DURATION=5m make test-load
```

Exercise scene hierarchy: `NUM_CHILD_SOURCES` linked child scenes (one k6 VU each, after
the cameras) publish `CHILD_OBJECTS` static tracks each at `FPS` on
`scenescape/external/load-child-{n}/person`. `make_scenes.py` links them to the load scene
(`CHILD_RETRACK=true|false`, default `true`):

```bash
NUM_CHILD_SOURCES=4 CHILD_OBJECTS=50 make test-load
```

The active tracks gate then expects `NUM_OBJECTS + NUM_CHILD_SOURCES * CHILD_OBJECTS`. Child
tracks expire after the load stops, so the gate uses the peak recorded during the run by
`sample_gauge.py` instead of the final gauge value.

Exercise the metadata hot path with deterministic float-list embeddings:

```bash
NUM_OBJECTS=50 REID_EMBEDDING_DIMENSIONS=256 make test-load
NUM_OBJECTS=50 REID_EMBEDDING_DIMENSIONS=512 make test-load
NUM_OBJECTS=300 REID_EMBEDDING_DIMENSIONS=512 REID_EMBEDDING_ENCODING=base64 make test-load
NUM_OBJECTS=300 EXTRA_METADATA=age_gender make test-load
```

`REID_EMBEDDING_ENCODING` accepts `float_list` (default) or `base64`
(little-endian float32). Base64 reduces message size and generator serialization
cost for high object counts. `EXTRA_METADATA=age_gender` adds deterministic age
and gender fields independently of embeddings; both options can be combined.

Run generator unit tests without Docker or k6 (Node.js required):

```bash
make -C test/load test-generator
```

Run the dropped-message SLI unit tests without Docker or k6 (after `make -C test/load setup`):

```bash
cd test/load && .venv/bin/pytest test_sli.py
```

ReID load-test embeddings are generated for pixel-box detections, since a
`reid_sighting` requires the source frame's pixel bounding box. In mixed mode,
3D detections exercise geometry without an embedding; the 2D detections carry
the configured ReID payload.

Use identical camera/object counts, FPS, duration, hardware, and vector dimensions
for before/after runs. Record the image revision and the terminal SLI/stage-latency
summary for each run; the dropped-message gate remains below 0.1%.

Select the detection geometry to exercise:

```bash
LOAD_MODE=2d make test-load                         # Existing bbox-only baseline (default)
LOAD_MODE=3d make test-load                         # Sensor-frame translation + size + rotation
LOAD_MODE=mixed MIXED_3D_RATIO=0.5 make test-load   # Both forms in each camera message
```

`mixed` keeps the total detections per message at `NUM_OBJECTS`; the ratio
chooses which object IDs use 3D geometry. All cameras use the same deterministic
modality assignment and corresponding sensor-frame positions, allowing the
tracker to fuse camera observations into the same tracks. The load scene's
co-located 50 m camera poses are used to convert the existing bbox grid into
sensor-frame positions. Each detection still uses exactly one geometry form,
as required by `camera-data.schema.json`.

Run one load stack at a time and stop other local Scenescape instances first.
Competing tracker instances can consume host CPU and distort the dropped-message
gate; the existing `<0.1%` threshold applies unchanged to every mode.

## Architecture

```mermaid
graph LR
    k6["k6 load generator<br/>(simulate-detections.js)"]
    broker["MQTT Broker"]
    tracker["Tracker Service"]
    otel["OTel Collector<br/>(:8889 Prometheus)"]
    pytest["pytest<br/>SLI checks"]

    k6 -- "MQTT detections" --> broker
    broker --> tracker
    tracker -- "OTLP/gRPC metrics" --> otel
    otel -- "Prometheus scrape" --> pytest
```

- **k6** ([simulate-detections.js](simulate-detections.js)) publishes MQTT
  detection messages simulating `NUM_CAMERAS` cameras at `FPS` frames/sec,
  each with `NUM_OBJECTS` detections in the selected geometry mode.
- **Tracker** processes messages and exports metrics via OTLP/gRPC.
- **OTel Collector** ([config/otel-collector.yaml](config/otel-collector.yaml))
  receives OTLP and exposes a Prometheus scrape endpoint on port 8889.
- **pytest** scrapes Prometheus and validates SLIs.

## SLI Thresholds

| SLI              | Target         | Kind    | Metric                  | Description                           |
| ---------------- | -------------- | ------- | ----------------------- | ------------------------------------- |
| Dropped messages | < 0.1%         | Gate    | `tracker.mqtt.dropped`  | Ratio of dropped to received messages |
| Active tracks    | == NUM_OBJECTS | Gate    | `tracker.tracks.active` | Tracks match expected object count    |
| Throughput       | ≥ input rate   | Warning | `tracker.mqtt.messages` | Sustained received msg/s vs input     |
| Latency p50      | < 1/FPS s      | Warning | `tracker.mqtt.latency`  | Median end-to-end latency             |
| Latency p99      | < 2/FPS s      | Warning | `tracker.mqtt.latency`  | 99th percentile tail latency          |

**Gate** tests fail the build. **Warning** tests emit `pytest.warns()` but always pass.

Received messages are `tracker.mqtt.messages`, which counts accepted messages only, plus the messages
rejected on arrival (`tracker.mqtt.dropped` with a `rejected_*` reason, e.g. lag or schema). Messages
dropped later (`dropped_*`, e.g. queue full) were already accepted, and count once per active
category, so with several categories the ratio errs high and can exceed 100%. A run in which the
tracker received no messages fails the dropped-message gate. The computation is in [sli.py](sli.py).
Messages from cameras that are not in `config/scenes.json` never reach the tracker (it subscribes
only to registered cameras), so they show only as a throughput warning.

### Latency Threshold Rationale

The tracker uses **time-chunking** (default 15 FPS = 66.7ms chunks) with a **2-chunk queue depth** per worker:

- **Chunk buffering**: Messages wait 0-67ms depending on arrival time within chunk (median ~33ms)
- **Processing time**: Parse, transform, track, publish (~10-50ms depending on object count)
- **Queue capacity**: 2 chunks maximum before drops

**p50 < 1 chunk period (67ms @ 15 FPS)**: Warning threshold indicating system is keeping pace. Typical p50 is 30-60ms (half-chunk buffer wait + processing). Exceeding 1 chunk suggests processing is slow but not yet causing drops.

**p99 < 2 chunk periods (133ms @ 15 FPS)**: Hard warning before systematic drops. With 2-chunk queue capacity, if p99 latency approaches 3 chunk periods (200ms), the queue saturates and `tracker.mqtt.dropped{reason="dropped_queue_full"}` increments. The 2-chunk threshold catches performance degradation before data loss occurs.

**Drops are determined by sustained median latency, not tail spikes**: Occasional p99 spikes beyond 2 chunks won't cause drops if p50 remains low—the queue absorbs transient slowness. Drops occur when median processing consistently exceeds chunk arrival rate (p50 > ~134ms).

## Terminal Summary

After all tests, a summary table is printed with hardware context, observed values, thresholds, and pass/warn/fail status. When per-stage latency metrics are available, a breakdown is also shown:

```
===================================================================================================== Load Test Summary ======================================================================================================

  Hardware: Intel(R) Core(TM) Ultra 9 285H (16 cores), 62.1 GB, kernel 6.17.0-14-generic
  Load:     4 cam × 15 FPS × 900 obj = 60 msg/s for 1m (60s)

  KPI                            Actual       Threshold  Result
  -------------------------------------------------------------
  Dropped messages              0.0000%       < 0.1000%    PASS
  Active tracks                     900          == 900    PASS
  Throughput                 59.5 msg/s   >= 57.0 msg/s      OK
  Latency p50                 106.82 ms       < 66.7 ms    WARN
  Latency p99                 181.19 ms      < 133.3 ms    WARN

  Messages: 3572 received, 0 dropped

  Stage Latency (informational):
    Stage                    p50 (ms)    p99 (ms)
    ----------------------------------------------
    Parse                        1.78        9.11
    Buffer                       0.50        0.99
    Queue wait                  41.89       74.30
    Transform                    8.77       48.40
    Track                       49.88       87.45
    Publish                      1.03       12.80
    ----------------------------------------------
    End-to-end                 106.82      181.19
```

When messages are rejected, the messages line splits them, e.g.
`Messages: 3568 received (96 accepted, 3472 rejected), 3472 dropped (rejected_lag)`. A KPI that was
not measured (its test errored or was deselected) shows `n/a`. The hardware section helps reproduce
results across machines. The per-stage breakdown is informational only — no thresholds are enforced. Note how the 900-object load test shows WARN on latency (p50/p99 exceed thresholds) but PASS on drops—the queue absorbs transient slowness as long as median processing keeps pace.

## Configuration

All parameters are environment-variable driven:

| Variable                    | Default                       | Description                                                          |
| --------------------------- | ----------------------------- | -------------------------------------------------------------------- |
| `NUM_CAMERAS`               | 4                             | Simulated camera count                                               |
| `FPS`                       | 15                            | Frames per second per camera                                         |
| `NUM_OBJECTS`               | 300                           | Detections per message                                               |
| `REID_EMBEDDING_DIMENSIONS` | 0                             | Vector length per 2D object; 0 disables embeddings, maximum 4096     |
| `REID_EMBEDDING_ENCODING`   | float_list                    | Embedding encoding: `float_list` or `base64` (little-endian float32) |
| `EXTRA_METADATA`            | none                          | Semantic metadata profile: `none` or `age_gender`                    |
| `DURATION`                  | 1m                            | Nominal test duration (SLI window)                                   |
| `LOAD_MODE`                 | 2d                            | `2d`, `3d`, or `mixed` geometry                                      |
| `MIXED_3D_RATIO`            | 0.5                           | Fraction of mixed-mode detections using 3D geometry                  |
| `LATENCY_P50_MS`            | 1000/FPS                      | p50 warning: 1 chunk period (ms)                                     |
| `LATENCY_P99_MS`            | 2000/FPS                      | p99 warning: 2 chunk periods (ms)                                    |
| `THROUGHPUT_MIN`            | cameras × FPS × 0.95          | Minimum sustained msg/s                                              |
| `DROP_MAX_RATIO`            | 0.001                         | Maximum allowed drop ratio                                           |
| `PROMETHEUS_URL`            | http://localhost:8889/metrics | OTel Collector endpoint                                              |
| `METRICS_TIMEOUT`           | 30                            | Seconds to wait for stable counters                                  |

## Simulation Model

The k6 script ([simulate-detections.js](simulate-detections.js)) generates
synthetic MQTT detection messages that mimic real camera output.

### Object placement

Objects are placed on a **grid** across the camera's pixel space (1280×720).
The grid dimensions are derived from `NUM_OBJECTS`:

```
cols = ceil(sqrt(NUM_OBJECTS))
rows = ceil(NUM_OBJECTS / cols)
```

Each object occupies a unique cell with a small seeded-random jitter (±5 px),
guaranteeing a minimum pixel separation between any two objects. Deterministic
seeding (`SeededRandom(personId)`) ensures reproducible layouts across runs.

### World-space separation

The scene cameras in [config/scenes.json](config/scenes.json) are positioned at
50 m height with `fx = fy = 905` and resolution 1280×720. At that height each
pixel maps to ≈ 5.5 cm on the ground plane, giving a visible area of roughly
70 m × 40 m. Each object stays inside its own grid cell, whose centres are about
2 m apart at the default 300 objects, so every detection is far closer to its
own track's prediction than to a neighbour's. The tracker's association
(`tracking.association` in the tracker config, by default the
`euclidean` 2 m gate) therefore matches each detection to its own track,
and each detection produces exactly one track regardless of object count.

### Movement

Each object moves linearly within its grid cell—start and end positions are
computed from the cell center with a bounded random offset. This creates
realistic per-frame position changes without any two objects crossing into each
other's matching radius. When an object reaches its endpoint it resets to a new
path within the same cell.

### Cross-camera deduplication

All four cameras share **identical extrinsics**: the same pixel coordinates
project to the same world point. The tracker's batched Hungarian matcher
correctly merges the four cameras' views of each object into a single track
(distance ≈ 0 between cameras). This validates the multi-camera deduplication
path under load.

## Files

| File                                                     | Purpose                               |
| -------------------------------------------------------- | ------------------------------------- |
| [test_load.py](test_load.py)                             | SLI test cases                        |
| [sli.py](sli.py)                                         | Dropped-message SLI computation       |
| [test_sli.py](test_sli.py)                               | SLI computation unit tests            |
| [conftest.py](conftest.py)                               | Fixtures, Prometheus scraper, summary |
| [simulate-detections.js](simulate-detections.js)         | k6 MQTT load generator                |
| [compose.yml](compose.yml)                               | Docker Compose stack                  |
| [config/scenes.json](config/scenes.json)                 | Scene & camera configuration          |
| [config/otel-collector.yaml](config/otel-collector.yaml) | Collector config                      |
| [Dockerfile.k6](Dockerfile.k6)                           | k6 image with MQTT extension          |
