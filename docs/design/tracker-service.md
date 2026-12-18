# Design Document: Tracker Service

- **Author(s)**: [Józef Daniecki](https://github.com/jdanieck)
- **Date**: 2026-01-16
- **Version**: 0.1
- **Status**: `Accepted`
- **Related ADRs**:
  - [ADR-0003: Scaling Controller Performance](../adr/0003-scaling-controller-performance.md)
  - [ADR-0007: Tracker Service](../adr/0007-tracker-service.md)
  - [ADR-0008: Tracker Service Horizontal Scaling](https://github.com/open-edge-platform/scenescape/pull/841)

---

## Overview

This document describes the high-level design, interfaces, and operational characteristics of the Tracker Service. For implementation details including threading model and data structures, see the [Implementation Guide](../../tracker/docs/implementation.md).

The Tracker Service transforms camera detections to world coordinates and applies Kalman filtering along with Hungarian association algorithm for persistent multi-object tracking. It addresses performance limitations in the existing Python-based tracking by using C++ with data-oriented design for true parallelism and SIMD optimization.

See [ADR-0007: Tracker Service](../adr/0007-tracker-service.md) for full rationale, alternatives considered, and architectural decisions.

---

## Goals

- Real-time tracking without frame drops meeting SLIs
- Horizontal scalability via static scene partitioning
- Observable and debuggable via standard telemetry

### SLIs

SLIs are measured under load: 4 cameras × 15 fps, up to 300 objects per message.

| SLI                  | Target     | Metric                  | Description                                               |
| -------------------- | ---------- | ----------------------- | --------------------------------------------------------- |
| **Latency (p50)**    | < 100ms    | `tracker.mqtt.latency`  | Median end-to-end time (≤ 1.5 chunk periods @ 15 FPS)     |
| **Latency (p99)**    | < 133ms    | `tracker.mqtt.latency`  | 99th percentile tail latency (≤ 2 chunk periods @ 15 FPS) |
| **Throughput**       | 60 msg/sec | `tracker.mqtt.messages` | Sustained message rate                                    |
| **Dropped Messages** | < 0.1%     | `tracker.mqtt.dropped`  | Ratio of dropped to total messages                        |

**Note**: Latency includes variable chunk buffering (0-67ms depending on arrival time within chunk) plus processing time. Messages arriving early in a chunk wait longest; messages arriving late wait minimally.

## Non-Goals

Explicitly out of scope:

- **Kubernetes deployment** — Docker Compose only
- **Dynamic re-configuration** — Config changes require restart (by design for simplicity)
- **Object re-identification** — Track IDs reset on camera handoff (when non-overlapping) or long-term occlusion or object re-entry
- **Historical persistence** — Tracking state lost on service restart
- **Lease-based scaling** — Static scene partitioning only
- **Sensor tagging of a track** — No visibility array or per-sensor metadata on tracks
- **Multi-camera detection metadata merging** — When a track is observed by multiple cameras in the same time chunk, detection metadata (`confidence`, `metadata`) from the last processed camera overwrites earlier values (last-write-wins, inherent RobotVision attributes API limitation)

## Architecture

```mermaid
graph LR
    DLS[DL Streamer] -->|Detections| MQTT[MQTT Broker]
    MQTT -->|Detections| TS[Tracker Service]
    TS -->|Tracks| MQTT
    MQTT -->|Tracks| AS[Analytics Service]
    TS -.->|Telemetry| OTEL[OTLP Collector]
```

**DL Streamer** publishes detections (bounding boxes in camera coordinates) to MQTT. **Tracker Service** consumes detections, transforms them to world coordinates, applies Kalman filtering, and publishes tracks. **Analytics Service** consumes tracks for business logic (counting, dwell time, etc.). Telemetry flows to the OpenTelemetry Collector.

## Communication

### Input

**Topics Subscribed:**

| Topic                                | Description                                                                                               |
| ------------------------------------ | --------------------------------------------------------------------------------------------------------- |
| `scenescape/data/camera/{camera_id}` | Detection messages with pixel bounding boxes or sensor-frame 3D measurements, one subscription per camera |
| `scenescape/external/{child_id}/+`   | Tracks of a linked child scene (scene hierarchy), one subscription per child link                         |
| `scenescape/cmd/database`            | Database change notifications from Manager API (dynamic mode only)                                        |

**Scene hierarchy.** A parent scene lists its linked children (`children` in the scene configuration; in API mode read from `GET /api/v1/scenes/child`). The Tracker subscribes to `scenescape/external/{child_id}/+` for each link, validates messages against `scene-data.schema.json` and the `max_lag_s` check, moves the child's tracks into the parent frame with the link pose (position, velocity and rotation; size is unchanged) and publishes them with the parent's own tracks on `scenescape/data/scene/{parent_id}/{category}`. Child tracks are not tracked again:

- `retrack=false`: the child's track IDs are kept.
- `retrack=true`: the parent assigns its own IDs, stable while the child keeps reporting the track.

The latest set of each child is held until the child's next message replaces it, or removed after `tracking.max_unreliable_time_s` of silence (an empty message removes it at once). While a scope holds child tracks it receives a chunk on every tick, so a parent without cameras keeps publishing and ends with an empty message. Link and `retrack` changes restart the service like any other database change. A scene may have no cameras if it has linked children. The `GET scenes/child` response contains broker credentials of remote children; only `child`, `remote_child_id`, `parent`, `retrack` and `transform` are read and the response is never logged.

**Detection Message:**

See full schema: [`camera-data.schema.json`](../../tracker/schema/camera-data.schema.json)

Each detection must use exactly one geometry form: `bounding_box_px`, or
`translation` plus `size`. Pixel boxes are projected using the configured
camera calibration. A 3D position is expressed in the sensor frame associated
with the registered sensor ID in the topic, in metres; Tracker transforms it
into world coordinates using that sensor's configured pose. `size` is `[length, width, height]` in
metres. Optional `rotation` is a sensor-frame quaternion in `[x, y, z, w]`
order. Tracker composes it with the sensor pose and supplies the resulting
world Z-yaw to the tracking filter; pitch and roll are not tracked. A zero-norm
quaternion is treated as absent orientation.

Example sensor-frame 3D detection:

```json
{
  "id": "atag-qcam1",
  "timestamp": "2026-01-20T10:05:01.482Z",
  "objects": {
    "vehicle": [
      {
        "id": 1,
        "translation": [1.25, -2.5, 0.75],
        "size": [4.0, 1.8, 1.6],
        "rotation": [0.0, -0.3429, 0.0, 0.9394]
      }
    ]
  }
}
```

```json
{
  "id": "atag-qcam1",
  "timestamp": "2026-01-20T10:05:01.482Z",
  "objects": {
    "person": [
      {
        "id": 1,
        "bounding_box_px": { "x": 4, "y": 0, "width": 127, "height": 309 },
        "metadata": { "reid": "...", "gender": "male" },
        "confidence": 0.92
      }
    ]
  }
}
```

### Output

**Topics Published:**

| Topic                                           | Description                                                               |
| ----------------------------------------------- | ------------------------------------------------------------------------- |
| `scenescape/data/scene/{scene_id}/{thing_type}` | Track messages with world coordinates, velocity, and persistent track IDs |

**Track Message:**

See full schema: [`scene-data.schema.json`](../../tracker/schema/scene-data.schema.json)

Objects may omit ReID fields or carry either `reid_sighting` or legacy
`metadata.reid`, but never both. The schema isolates this mutual-exclusion
rule in `allOf` to support both JSON Schema contract validation and Analytics'
`fastjsonschema` runtime validation.

```json
{
  "id": "3bc091c7-e449-46a0-9540-29c499bca18c",
  "name": "Retail",
  "timestamp": "2026-01-20T10:05:01.590Z",
  "objects": [
    {
      "id": "8cce2bc7-51fc-4a6e-8c5d-a73ac72d3eb2",
      "category": "person",
      "translation": [-0.33, 2.48, 0.0],
      "velocity": [-0.04, 0.2, 0.0],
      "angular_velocity": [0.0, 0.0, 0.1],
      "size": [0.5, 0.5, 1.85],
      "rotation": [0, 0, 0, 1],
      "metadata": { "reid": "...", "gender": "male" },
      "confidence": 0.92
    }
  ]
}
```

## Data

In-memory only - no persistent storage. Stateless design for horizontal scalability.

| Data                           | Retention                                   |
| ------------------------------ | ------------------------------------------- |
| Tracking state (Kalman filter) | While running; lost on restart              |
| Detection buffers              | Flushed `time_chunking_rate_fps` per second |
| Publish queue                  | Drained on shutdown (2s timeout)            |
| Scene configuration            | Loaded at startup                           |

### Detection Data Passthrough

Detection metadata fields are passed through from the camera detection message to the corresponding track in the scene output. Both fields are optional — when absent in the detection message they are omitted from the track output.

| Field        | Type   | Description                                                       |
| ------------ | ------ | ----------------------------------------------------------------- |
| `confidence` | number | Detection confidence score in \[0, 1\] from the AI model          |
| `metadata`   | object | Semantic attributes from the AI pipeline (e.g. reid, age, gender) |

**Multi-camera limitation**: When a track is matched against detections from multiple cameras within the same time chunk, detection metadata (`confidence`, `metadata`) reflects the last matched camera only (last-write-wins). This is an inherent limitation of the RobotVision attributes API used for per-track data storage.

## Operations

### Health Checks

HTTP server on configurable port (default 8080):

- `/healthz` — Liveness probe (process alive?)
- `/readyz` — Readiness probe (MQTT connected and subscribed?)

Built-in `healthcheck` subcommand for distroless containers (no shell/curl):

```yaml
healthcheck:
  test: ["CMD", "/scenescape/tracker", "healthcheck"]
  interval: 1s
  timeout: 1s
  retries: 3
  start_period: 2s
```

### Configuration

Service and scene configuration loaded at startup. See [`config.schema.json`](../../tracker/schema/config.schema.json) for complete schema.

Configuration changes require service restart. This simplifies implementation (no partial state migration) and tracking state re-establishes within seconds.

**Environment Variable Overrides:** Configuration values can be overridden via `TRACKER_*` environment variables. Environment variables take precedence over config file values, enabling deployment-specific overrides.

#### Static Mode

Scenes defined in external file:

- Set `scenes.source: "file"` and provide `scenes.file_path`
- Self-contained deployment with no external dependencies
- Enables horizontal scaling via static scene partitioning (see [Horizontal Scaling](#horizontal-scaling))
- Suitable for development and production deployments with pre-defined scene assignments

#### Dynamic Mode

Scenes and object-class assets fetched from Manager API at startup:

- Set `scenes.source: "api"` or omit `scenes` section (defaults to API mode)
- Requires `infrastructure.manager` with API URL and credentials
- Fetches `/api/v1/assets` for per-category projection (`shift_type`, `x_size`/`y_size`, `rotation_from_velocity`); if the request fails, all categories fall back to TYPE_1 with a footprint derived from the projected bounding box and rotation is not calculated from velocity
- Subscribes to `scenescape/cmd/database` for change notifications
- On notification: logs change, exits gracefully (Docker restarts the service which loads new config at startup)
- Fires on any database change: scene create/update/delete, camera changes, region edits, asset edits, etc.
- Suitable for multi-node deployments with centralized scene management

#### Experimental Observation Processor

Camera detections can be processed by an external observation processor service
([`observation_processor.proto`](../../observation_processor/proto/observation_processor.proto)) that returns a
world measurement with its measurement noise covariance R for each pixel box. The service is called
only when both are set:

- `tracking.experimental_observation_processor: true` (`TRACKER_EXPERIMENTAL_OBSERVATION_PROCESSOR`)
- `infrastructure.observation_processor.host` and `.port` (`TRACKER_OBSERVATION_PROCESSOR_HOST`,
  `TRACKER_OBSERVATION_PROCESSOR_PORT`)

Optional settings: `tracking.observation_processor_mode` (`auto` (default): full conditioning when the
scene has a mesh, frustum only otherwise; `full`; `frustum_only`), and in
`infrastructure.observation_processor`: `timeout_ms` (deadline for the calls of one chunk, 1–100,
default 50; a warning is logged when it exceeds the chunk interval), `insecure` (plaintext, default
`false`) and `ca_cert_path`. The matching environment variables are
`TRACKER_OBSERVATION_PROCESSOR_MODE`, `_TIMEOUT_MS`, `_INSECURE` and `_CA_CERT`.

Each camera frame of a chunk is one call; the calls of a chunk run concurrently. Valid measurements
replace the local processing of their detections; everything
else keeps the local processing. A failed call or an invalid reply never stops the service: it is
counted in `tracker.observation_processor.failed_calls` and logged as a rate-limited warning. The call
time is part of `tracker.stage.transform_duration`. There is no retry backoff beyond gRPC's own
reconnection backoff: an unreachable service fails fast, and an unresponsive one costs at most
`timeout_ms` per chunk.

The returned position and its R describe the object's centre of mass, so with an observation processor the
workers track the centre of mass: remote measurements are used as returned, pixel boxes that keep
the local processing are raised by half their height, and 3D `translation` detections are assumed
to be the centre of mass. Published tracks report the footprint base (`translation[2]` is the
tracked z minus half the tracked height). Without an observation processor nothing is converted. With it,
pixel-box tracks publish a z that follows the per-frame box height instead of 0 (about 5–6 cm RMS
in z and 3–5 cm/s RMS in `velocity[2]` in simulation).

### Observability

All telemetry is exported via OTLP/HTTP to the OpenTelemetry Collector. Metrics, traces, and logs are correlated:

- **`trace_id`** — Links logs and spans across DL Streamer → Tracker → Analytics for a single detection flow
- **`span_id`** — Links logs to the specific span within that trace
- **Exemplars** — Metrics include `trace_id` exemplars, linking latency spikes to specific traces

This correlation enables jumping from a latency spike in metrics → trace → logs in observability backends (e.g., Grafana).

#### Metrics

##### Core Metrics

| Metric                  | Type      | Attributes               | Unit  | Description                           |
| ----------------------- | --------- | ------------------------ | ----- | ------------------------------------- |
| `tracker.mqtt.latency`  | histogram | scene, category          | ms    | End-to-end processing latency         |
| `tracker.mqtt.messages` | counter   | scene, camera_id, reason | msgs  | Messages received (accepted/rejected) |
| `tracker.mqtt.dropped`  | counter   | scene, camera_id, reason | msgs  | Messages dropped                      |
| `tracker.tracks.active` | gauge     | scene, category          | count | Currently active tracks               |

**Histogram Buckets** (milliseconds): `[0, 1, 2, 5, 10, 15, 20, 25, 30, 35, 40, 50, 75, 100, 150, 200, 300, 500, 1000, 2500, 5000]`

Fine-grained buckets enable accurate p95/p99 calculation for 100ms and 133ms SLI targets (default OpenTelemetry buckets too coarse).

##### Stage-Level Pipeline Metrics

Detailed latency breakdown for bottleneck identification:

| Metric                             | Type      | Attributes       | Unit | Description                                  |
| ---------------------------------- | --------- | ---------------- | ---- | -------------------------------------------- |
| `tracker.stage.parse_duration`     | histogram | scene, camera_id | ms   | JSON parse & schema validation               |
| `tracker.stage.buffer_duration`    | histogram | scene, camera_id | ms   | Scene lookup, lag check, buffer insertion    |
| `tracker.stage.queue_duration`     | histogram | scene, category  | ms   | Time waiting in chunk buffer                 |
| `tracker.stage.transform_duration` | histogram | scene, category  | ms   | Coordinate transform + observation processor |
| `tracker.stage.track_duration`     | histogram | scene, category  | ms   | Hungarian matching & Kalman filter           |
| `tracker.stage.publish_duration`   | histogram | scene, category  | ms   | MQTT serialize & publish                     |

**Attribute Strategy**: Early-stage metrics (parse, buffer) use `camera_id` since category is not yet determined; late-stage metrics (queue, transform, track, publish) use `category` after detection classification.

##### Time-Chunking Metrics

Performance counters for the time-chunk buffer and scheduler:

| Metric                                     | Type    | Attributes      | Unit      | Description                                        |
| ------------------------------------------ | ------- | --------------- | --------- | -------------------------------------------------- |
| `tracker.time_chunking.duplicated_cameras` | counter | scene, category | {message} | Buffered camera frames overwritten before dispatch |
| `tracker.time_chunking.unique_cameras`     | counter | —               | {camera}  | Distinct cameras dispatched per non-empty chunk    |
| `tracker.time_chunking.non_empty_chunks`   | counter | —               | {chunk}   | Dispatch intervals that had buffered data          |
| `tracker.time_chunking.empty_chunks`       | counter | —               | {chunk}   | Dispatch intervals with no buffered data           |

##### Observation Processor Metrics

Emitted only with [experimental observation processor](#experimental-observation-processor):

| Metric                                       | Type    | Attributes                         | Unit   | Description                                                     |
| -------------------------------------------- | ------- | ---------------------------------- | ------ | --------------------------------------------------------------- |
| `tracker.observation_processor.failed_calls` | counter | scene, category, camera_id, reason | {call} | Camera frames whose call failed or returned an invalid response |

The `reason` is the gRPC status name of a failed call (for example `UNAVAILABLE`,
`DEADLINE_EXCEEDED`, `FAILED_PRECONDITION`), `invalid_response` (wrong measurement count or
order), `invalid_measurement` (a measurement that breaks the contract, including an `OK` entry
without a measurement and an unspecified or unknown status; counted once per call) or
`client_error`. An unobservable depth is not a failure.

##### Rejection/Drop Reasons

The `reason` attribute on `tracker.mqtt.messages` and `tracker.mqtt.dropped` uses these values:

| Reason                      | Stage     | Description                         |
| --------------------------- | --------- | ----------------------------------- |
| `accepted`                  | message   | Successfully processed              |
| `rejected_parse`            | parse     | JSON parse failure                  |
| `rejected_schema`           | parse     | Schema validation failure           |
| `rejected_unknown_topic`    | buffer    | Unknown MQTT topic                  |
| `rejected_lag`              | buffer    | Message timestamp exceeds max_lag_s |
| `rejected_invalid_category` | buffer    | Unknown object category             |
| `dropped_queue_full`        | scheduler | Worker queue saturated              |
| `dropped_max_workers`       | scheduler | Maximum worker limit reached        |
| `dropped_processing_error`  | worker    | Chunk processing threw an exception |

#### Distributed Tracing

| Span                   | Parent            | Attributes          | Description                       |
| ---------------------- | ----------------- | ------------------- | --------------------------------- |
| `tracker.process`      | DL Streamer span  | scene_id, camera_id | End-to-end detection processing   |
| `tracker.mqtt_handler` | `tracker.process` | topic, message_id   | MQTT message receive and parse    |
| `tracker.tracking`     | `tracker.process` | object_count        | Kalman filter tracking processing |
| `tracker.publish`      | `tracker.process` | topic, track_count  | MQTT track publish                |

```mermaid
gantt
    title Trace Span Timeline
    dateFormat ss
    axisFormat %S

    section DL Streamer
    dlstreamer.detect       :a1, 00, 3s

    section MQTT Broker
    broker transfer         :a2, after a1, 1s

    section Tracker
    tracker.process         :a3, after a2, 6s
    tracker.mqtt_handler    :a4, after a2, 1s
    tracker.tracking        :a5, after a4, 4s
    tracker.publish         :a6, after a5, 1s
```

Trace context follows W3C Trace Context: extract `traceparent` from inbound MQTT, propagate to outbound messages.

#### Structured Logging

JSON format defined by [`log.schema.json`](../../tracker/schema/log.schema.json):

```json
{
  "timestamp": "2025-07-15T14:32:01.847Z",
  "level": "info",
  "msg": "tracks published",
  "trace_id": "0af7651916cd43dd8448eb211c80319c",
  "span_id": "b7ad6b7169203331"
}
```

The `trace_id` and `span_id` fields enable log correlation across DL Streamer → Tracker → Analytics in observability backends.

## Security

### Input Validation

All inputs are validated against JSON schemas with unknown fields explicitly allowed (`additionalProperties: true`):

| Input              | Schema                    | On Failure                |
| ------------------ | ------------------------- | ------------------------- |
| Service config     | `config.schema.json`      | Fail-fast at startup      |
| Scene topology     | `scene.schema.json`       | Fail-fast at startup      |
| Detection messages | `camera-data.schema.json` | Log warning, drop message |

Unknown fields allowed for forward compatibility - older services ignore new fields from newer producers.

### Transport Security

All MQTT connections require mTLS (mutual TLS):

- **Server verification** — Validates broker certificate against CA
- **Client authentication** — Presents client certificate to broker
- **No plaintext** — TLS required; unencrypted connections rejected

The experimental observation processor gRPC channel uses TLS by default, verified with
`infrastructure.observation_processor.ca_cert_path` or the system roots. Plaintext requires
`insecure: true` and is meant for development and tests. The channel bypasses HTTP proxies.

### Secrets Management

Secrets (certificates, API credentials) are injected via Docker or Kubernetes secrets — never stored in configuration files. The configuration references file paths only (e.g., `/run/secrets/client-cert`).

### Container Hardening

The container has a minimal attack surface: non-root user, distroless base image, read-only filesystem, all capabilities dropped, and `no-new-privileges` enabled.

## Deployment

### Docker Compose

Docker Compose is the primary deployment method for development and production. Per-instance configurations are managed via Docker Compose config files.

**Resources:**

- CPU requirements scale with object count and number of scenes
- Memory dominated by detection buffers and tracking state
- Storage: Ephemeral only (no persistent volumes)

### Kubernetes

Kubernetes deployment is planned for a future release. The implementation will use StatefulSet with ConfigMap per instance.

### Horizontal Scaling

#### Static Scene Partitioning

Each instance handles a fixed set of scenes configured at startup via config file. No coordination between instances — each subscribes only to its assigned scene topics.

```mermaid
flowchart TB
    subgraph CFG["Configuration"]
        C0["config-0.json<br/>scenes: [1-10]"]
        C1["config-1.json<br/>scenes: [11-20]"]
    end

    subgraph MQTT["MQTT Topics"]
        D0["scenescape/data/camera/*<br/>(scenes 1-10)"]
        D1["scenescape/data/camera/*<br/>(scenes 11-20)"]
        T["scenescape/data/scene/+/+"]
    end

    subgraph INST["Tracker Instances"]
        I0["tracker-0"]
        I1["tracker-1"]
    end

    AS["Analytics Service"]

    C0 -.configures.- I0
    C1 -.configures.- I1

    D0 -->|subscribe| I0
    I0 -->|publish| T

    D1 -->|subscribe| I1
    I1 -->|publish| T

    T -->|subscribe| AS
```

Add/remove instances by deploying with new config files specifying scene assignments.

#### Dynamic Scaling (Proposed)

Lease-based dynamic scaling for automatic scene distribution and failover is under consideration. See [ADR-0008: Tracker Service Horizontal Scaling](https://github.com/open-edge-platform/scenescape/pull/841) for details.

## Testing

### Unit Tests

Unit tests are GoogleTest-based, fast, and deterministic with mocked dependencies.

```mermaid
flowchart LR
    subgraph Unit["Unit Tests"]
        T1["Message Parsing"]
        T2["Routing Logic"]
        T3["Buffer Management"]
        T4["Coordinate Transform"]
    end

    M["Mocks:<br/>MQTT, OTLP"]

    M --> Unit
```

- Test message parsing, routing, buffering, coordinate transformation
- Run in CI on every commit

### Service Tests

Service tests use pytest, Docker Compose, and k6 for full-stack validation. Tests are isolated at the process level — real binaries, real MQTT broker, no mocks.

```mermaid
flowchart LR
    subgraph Infra["Docker Compose"]
        MQTT["MQTT Broker"]
        OTLP["OTLP Collector"]
        T["Tracker"]
    end

    K6["k6<br/>Load Generator"] -->|detections| MQTT
    MQTT <--> T
    T --> OTLP

    PY["pytest<br/>Orchestrator"] -.controls.-> Infra
    PY -.controls.-> K6
```

- Validate normal operation, broker outage recovery, backpressure handling, graceful shutdown
- Validate experimental observation processor against a mock observation processor service
  (`tracker/test/service/mocks/observation_processor`): remote measurements, failure fallback with the
  failed-calls metric, and the latency cost of the calls
- Multi-instance testing for scene partitioning validation
- Doubles as load testing when configured with realistic message rates and object counts
- Run in CI on every commit

### End-to-End Tests

End-to-end tests are validated manually for this release. Automation is planned for the next release — it will validate the full pipeline from DL Streamer through Tracker to Analytics with real video streams.
