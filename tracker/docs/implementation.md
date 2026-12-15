# Tracker Service Implementation Guide

## Overview

This document focuses on the most challenging implementation concepts in the Tracker Service — threading model, synchronization patterns, and data flow. It is not intended to be a complete reference. Consult the [source code](../src/) for full implementation details.

For high-level design, goals, SLIs, and observability details, see [Design Document](../../docs/design/tracker-service.md). For message and configuration schemas, see [`tracker/schema/`](../schema/).

---

## Bounding Box Projection

For each pixel bounding box, the tracker undistorts its top-left and bottom-right
corners in one batch across detections. These two points define a rectangle in
normalized image coordinates. The tracker projects that rectangle's bottom-center
to the ground plane for the foot position; its bottom-left, bottom-right,
and top-left determine object width and height. The foot is then shifted away
from the camera by half the estimated object width to approximate the center
of the object's footprint.

For TYPE_2 objects, the tracker uses the projected bottom corners to calculate
the base angle, then shifts the foot up within the normalized (undistorted)
bounding box and projects that shifted point, matching Controller `camLoc`.

Each `TrackingWorker` gets this geometry from an `ObservationProcessor`
([`observation_processor.hpp`](../inc/observation_processor.hpp)). The default
`CameraModelProcessor` processes every camera batch with that camera's
`CoordinateTransformer` and skips batches from unknown cameras. A processor sets
geometry only: position, size, `z_measured`, measurement noise when known, and
world yaw from a supplied rotation. Its `ProcessedObservations` hold one object per
detection plus a `has_geometry` flag, which is 0 for a detection without a
measurement. `toTrackerInputs` then attaches the detection's own data (id,
metadata, confidence, ReID sighting token) and drops detections without
geometry, the same way for every processor.

### Experimental observation processor

With `tracking.experimental_observation_processor` set and
`infrastructure.observation_processor` defining host and port, the scheduler builds
each worker's processor with an `ObservationProcessorFactory`
([`remote_observation_processor.hpp`](../inc/remote_observation_processor.hpp)): a `RemoteObservationProcessor`
around the worker's `CameraModelProcessor`. All workers share one
`ObservationProcessorClient` and its gRPC channel
([`grpc_observation_processor_client.hpp`](../inc/grpc_observation_processor_client.hpp)).

`RemoteObservationProcessor` first processes locally, then sends the pixel boxes of each
camera frame in one `ProcessDetections` call
([`observation_processor.proto`](../../observation_processor/proto/observation_processor.proto)); the
`detection_id` of a box is its index in the request. The calls of one chunk
run concurrently on a completion queue under one deadline (`timeout_ms`).
The channel starts connecting at startup, so the first chunk does not spend
its deadline on name resolution and the handshake.
Each valid measurement replaces the local position and size, sets
`z_measured` and `measurementNoiseCov` (R), and keeps the returned z, the
object's centre of mass (see
[z reference in experimental mode](#z-reference-in-experimental-mode)). Yaw
and `has_orientation` stay as set
locally. Sensor-frame translations, boxes the service would reject, cameras
the local processor cannot process, unobservable depths and invalid
measurements keep the local processing. A failed call, a malformed reply or
an invalid measurement (including an `OK` entry without a measurement and an
unspecified or unknown status) increments `tracker.observation_processor.failed_calls`
and logs a warning at most every 10 s per worker; `process()` does not throw
for remote failures, so the worker never stops on them.

The gRPC C++ code is generated at build time from `observation_processor/proto`
into the `tracker_observation_processor_proto` library (protobuf and
`grpc_cpp_plugin` from Conan).

#### z reference in experimental mode

The returned position and its R describe the object's centre of mass, so the
workers that use a `RemoteObservationProcessor` track the centre of mass
([`z_reference.hpp`](../inc/z_reference.hpp)):

- After processing, every input without measured z (a pixel box that keeps its local
  result) is raised by half its height (`toCentreOfMass`). Remote
  measurements and sensor-frame translations carry measured z and are used
  unchanged; translations are assumed to be the centre of mass. A track that has
  measured z keeps it: robot_vision omits z from later planar updates, so a raised
  pixel box that keeps its local result does not move it.
- Published tracks report the footprint base: `translation[2]` is the track's
  z minus half its height (`footprintBaseZ`). x, y, velocity, size and rotation
  are not converted.

The scheduler passes `ZReference::CentreOfMass` only to workers built by the
`ObservationProcessorFactory`. Workers built with the camera-model constructor use
`ZReference::FootprintBase` and convert nothing, so the output without the
observation processor is unchanged. The factory is fixed at startup, so tracks never mix
references. A 3D source that reports its footprint base instead of its centre
is published half its height too low. Pixel-box tracks publish a z that follows
the per-frame box height instead of 0: in a simulation with production tracker
settings at 15 fps, about 5–6 cm RMS in z and 3–5 cm/s RMS in `velocity[2]`.

#### Track uncertainty in the output

Workers with `ZReference::CentreOfMass` also publish the covariance of the published state
(`uncertainty` in the scene output, [`track_uncertainty.hpp`](../inc/track_uncertainty.hpp)). It is built
from `TrackedObject::errorCovariance` (P, the IMM-combined posterior), per published element:

- `translation`: the 3×3 position block. The filter tracks the centre of mass and the published z is
  the footprint base z − height / 2, so the z entries are J P Jᵀ with J = [1 on z, −1/2 on height].
- `velocity`: the 3×3 block of vx, vy, vz. `size`: the 3×3 block of length, width and height.
- Without measured z (`z_measured`) the z row and column of `translation` and the vz row and column of
  `velocity` are 0.
- Yaw variance is deferred; see the probabilistic-tracking plan. `TrackRotation::filter_yaw` from
  `select_track_rotation()` still records whether the published `rotation` is the filter yaw.
- Each block is symmetrized and a block with a non-finite value is omitted. Cross-block terms are not
  published. Workers with `ZReference::FootprintBase` publish no `uncertainty`, so the legacy output
  is unchanged.

Published tracks also carry `angular_velocity` `[ωx, ωy, ωz]` from `TrackedObject::w` (yaw rate
about world Z; `ωx` and `ωy` are 0). Always on; not gated on `ZReference`.

#### Why local processing runs on every frame

`RemoteObservationProcessor` processes every frame locally first and replaces a detection's
geometry only with a validated remote measurement. Every failure path therefore
keeps the local result with nothing to undo, and the camera check, detector yaw
and sensor-frame translations still come from the local processor. In a Release
micro-benchmark with one camera, local processing took about 1 µs for 1
detection and 0.22–0.37 ms for 1,000. That is under 0.6% of the 66.7 ms chunk
budget at 15 fps, and 1–10% of the remote path even against an instantly
replying mock service (0.1–4.0 ms round trip). Processing locally only after a
failure would save at most about 0.4 ms per frame, comparable to the call's own
run-to-run variation, which does not justify the extra complexity.

---

## Time-Chunk Processing Pipeline

The tracker aggregates detections into fixed time intervals (chunks) before processing. This enables multi-camera fusion, improves tracker efficiency, and decouples camera FPS from output rate.

### Chunk Timing

```
Camera A:    |--D1--|--D2--|--D3--|--D4--|--D5--|
Camera B:      |--D1--|--D2--|--D3--|--D4--|
Chunk:       [=======CHUNK 0=======][=======CHUNK 1=======]
             0ms                   66.7ms                 133.3ms
```

- **Default interval**: 66.7ms (15 FPS, configurable via `time_chunking_rate_fps`)
- **Timer**: `std::condition_variable::wait_for()` with `steady_clock` (~1-10ms jitter, acceptable for 15 FPS)

### Threading Model

```mermaid
flowchart LR
    subgraph "MQTT Thread"
        CB[on_message callback]
    end

    subgraph "Scheduler Thread"
        T[Timer 66.7ms] --> DISP[dispatch]
    end

    subgraph "Worker Threads"
        W1[Tracking<br/>Scene A + Person]
        W2[Tracking<br/>Scene B + Vehicle]
    end

    subgraph "Publish Thread"
        PUB[MQTT Library]
    end

    CB --> BUF[(TimeChunkBuffer)]
    BUF --> DISP
    DISP --> Q1["Queue A [2]"]
    DISP --> Q2["Queue B [2]"]
    Q1 --> W1
    Q2 --> W2
    W1 --> PUB
    W2 --> PUB
```

- **MQTT thread**: Parses messages, adds to buffer (producer)
- **Scheduler thread**: Single timer loop, dispatches to all scopes each interval
- **Worker threads**: One per `TrackingScope` (scene+category), owns RobotVision instance, processes independently
- **Publish thread**: MQTT library background thread, handles async network I/O for outgoing messages

### Time Chunk Buffer Structure

Per-scope (scene+category), per-camera buffer with **keep-latest** semantics:

```cpp
// Composite key for worker routing. Each scope gets its own tracker instance.
struct TrackingScope {
    std::string scene_id;
    std::string category;
    auto operator==(const TrackingScope&) const -> bool = default;
};

// Hash specialization (XOR-shift combine)
template <>
struct std::hash<TrackingScope> {
    auto operator()(const TrackingScope& s) const noexcept -> std::size_t {
        const auto h1 = std::hash<std::string>{}(s.scene_id);
        const auto h2 = std::hash<std::string>{}(s.category);
        return h1 ^ (h2 * 0x9e3779b97f4a7c15ULL + (h1 << 6) + (h1 >> 2));
    }
};

// Static cameras keep only `latest`. PTZ batches (enforcing mode) with distinct
// timestamps move the previous batch into `earlier` (at most 8 per camera and chunk);
// a gated PTZ heartbeat never displaces a batch with detections.
struct CameraSlot {
    DetectionBatch latest;
    std::vector<DetectionBatch> earlier;  // empty, no allocation, for static cameras
};

using CameraMap = std::unordered_map<std::string, CameraSlot>;       // camera_id → batches
using BufferMap = std::unordered_map<TrackingScope, CameraMap>;      // scope → cameras

struct TimeChunkBuffer {
    BufferMap buffer_;
    std::mutex mutex_;

    void add(const std::string& scene_id, const std::string& category,
             const std::string& camera_id, DetectionBatch&& detections);
    auto pop_all() -> BufferMap;  // Atomic swap, clears buffer
};
```

### Scheduler Loop

```cpp
void TimeChunkScheduler::run() {
    while (!stop_requested_) {
        wait_for_interval();  // 66.7ms default

        BufferMap snapshot = buffer_.pop_all();
        for (auto& [scope, cameras] : snapshot) {
            dispatch(scope, std::move(cameras));
        }
    }
}

void TimeChunkScheduler::dispatch(const TrackingScope& scope, CameraMap&& cameras) {
    if (!workers_.contains(scope)) create_worker(scope);

    // Convert map to sorted vector for deterministic ordering
    std::vector<DetectionBatch> batches;
    for (auto& [camera_id, batch] : cameras) {
        batches.push_back(std::move(batch));
    }
    std::sort(batches.begin(), batches.end(),
        [](auto& a, auto& b) { return a.timestamp < b.timestamp; });

    Chunk chunk{scope.scene_id, scope.category, steady_clock::now(), std::move(batches)};
    if (!queues_[scope].try_enqueue(std::move(chunk))) {
        metrics_.increment_dropped(scope.scene_id, scope.category, "tracker_busy");
    }
}
```

Workers are created lazily on first detection per scene+category. Each owns a dedicated thread and RobotVision instance.

---

## Message Flow

```mermaid
sequenceDiagram
    participant MQTT as MQTT Client
    participant MH as MessageHandler
    participant TCB as TimeChunkBuffer
    participant TCS as TimeChunkScheduler
    participant TW as TrackingWorker
    participant PUB as Publisher

    MQTT->>MH: on_message(topic, payload)
    Note over MH: Parse, validate, route
    MH->>TCB: add(scene_id, category, camera_id, detections)

    loop Every 66.7ms
        TCS->>TCB: pop_all()
        TCS->>TW: try_enqueue(chunk)
    end

    TW->>TW: track(chunk) via RobotVision
    TW->>PUB: publish(tracks)
    PUB->>MQTT: publish async
```

### Memory Management

Allocations occur at format boundaries (JSON parse, RobotVision conversion, JSON serialize). Between stages, move semantics transfer heap pointers without copying detection data.

| Stage                      | Allocations                               |
| -------------------------- | ----------------------------------------- |
| Parse JSON → Detection     | Create Detection objects (unavoidable)    |
| Buffer → Scheduler → Queue | None (pointer swap via `std::move`)       |
| Detection → TrackedObject  | Create TrackedObject (RobotVision format) |
| TrackedObject → Track      | Create Track objects (output format)      |
| Track → JSON               | Serialize output string                   |

**Optimization**: Use `reserve()` to avoid reallocations during parsing and conversion:

```cpp
// Reserve capacity before iteration to avoid reallocations
const auto& objects_array = doc["objects"][category].GetArray();
detections.reserve(objects_array.Size());

rv_objects.reserve(chunk.total_detections());
```

Object pools are a future optimization if profiling shows allocation as a bottleneck.

---

## Error Handling

All errors increment `scenescape_tracker_messages_dropped_total{scene, category, reason}`.

| Scenario                       | Action                                |
| ------------------------------ | ------------------------------------- |
| Lag > `max_lag_s` (default 1s) | Drop with `reason="fell_behind"`      |
| Malformed JSON                 | Drop with `reason="parse_error"`      |
| Schema validation fail         | Drop with `reason="validation_error"` |
| Queue full (backpressure)      | Drop with `reason="tracker_busy"`     |
| Unknown camera                 | Drop with `reason="unknown_camera"`   |
| Out-of-order in chunk          | Sort by timestamp before tracking     |
| No detections in chunk         | Skip dispatch; Kalman filter predicts |

### Backpressure Strategy

Bounded queue (capacity=2) per scene+category. Drop **current** chunk if full - preserve in-flight work:

```cpp
if (!queue.try_enqueue(std::move(chunk))) {
    metrics_.increment_dropped(scene_id, category, "tracker_busy");
    return;  // Drop this chunk
}
```

Per-scene+category isolation ensures overload in one does not affect others.

---

## Core Data Structures

```mermaid
flowchart LR
    D[Detection] -->|per object| DB[DetectionBatch]
    DB -->|per camera| C[Chunk]
    C -->|RobotVision| T[Track]

    subgraph "Pixel Coordinates"
        D
        DB
    end
    subgraph "World Coordinates"
        T
    end
```

### Detection (Input)

A single detected object from inference, in pixel coordinates. See [`camera-data.schema.json`](../schema/camera-data.schema.json) for the input message schema.

```cpp
struct BoundingBoxPx { double x, y, width, height; };

struct Detection {
    std::optional<int64_t> id;  // Frame-local detection ID (optional)
    BoundingBoxPx bounding_box_px;
    std::string metadata_json;  // Semantic metadata only
    std::string reid_json;      // Normalized ReID object, separate from semantic metadata
    std::optional<double> reid_confidence;
};
```

### DetectionBatch

All detections from a single camera frame. This is the unit stored in `TimeChunkBuffer`.

```cpp
struct PtzContext {
    std::shared_ptr<const positioning::PoseSnapshot> pose;  // admitting PoseContext (PTZ only)
    bool preserve = false;  // PTZ enforcing mode: multi-batch slot semantics
    bool gated = false;     // rejected PTZ batch: detection-less heartbeat
};

struct DetectionBatch {
    std::string camera_id;
    std::chrono::steady_clock::time_point receive_time;
    std::string timestamp_iso;  // Original ISO 8601 timestamp from message
    std::chrono::system_clock::time_point timestamp;  // Parsed acquisition time
    std::vector<Detection> detections;
    ObservabilityContext obs_ctx;
    PtzContext ptz;  // PTZ pose-consumption state (default for static cameras)
};
```

`TrackingWorker` projects each batch with
`transformDetections(batch.detections, pose)`, where `pose` is the batch's PoseContext
view when `ptz.pose` is set and the transformer's static pose otherwise. The view is
precomputed once per PoseContext. See [PTZ Pose Consumption](ptz-pose-consumption.md).

The pose that fills `ptz.pose` comes from the pose consumer, which is split by what depends
on the source type. The core lives in `namespace tracker::positioning`
(`positioning_*` files): `PositionedSource` and `positionedSources()` (which cameras),
`PoseRegistry` (routing, schema validation, and the clock rule), `PoseConsumer` (the gate and
the decision recorder), and the `AdmissionPolicy` interface with one policy per source.
PTZ is the only source type: `Camera::ptz` is read only in `positionedSources()`, and
`ptz::DwellTracker` (`ptz_dwell.*`) is its policy. See
[Adding a pose source type](ptz-pose-consumption.md#adding-a-pose-source-type).

### Chunk

Aggregated batches from multiple cameras within one time interval (66.7ms). Dispatched to `TrackingWorker` for tracking.

When detections from multiple camera batches match one track, RobotVision merges metadata by top-level field. For a field reported by multiple cameras, the value with the highest available confidence is selected. If none of the values has confidence, the value from the latest camera batch is selected.

RobotVision retains the selected metadata for the lifetime of the track. A value from a later chunk replaces the stored value only when it has strictly higher confidence. Missing fields, lower or equal confidence, and values without confidence do not replace stored metadata. If the stored value has no confidence, a new value with confidence replaces it.

Transient fields are the exception: historical values never replace fresh
measurements, and old ReID tokens cannot resolve into a later chunk's sighting.
The generic policy, confidence selection, and companion-attribute handling live
in RobotVision's `MetadataFusion.hpp` / `MetadataFusion.cpp` (C++17-compatible).

At ingestion, `parse_detection_metadata` separates `Detection::reid_json` and
its confidence from semantic `metadata_json`. `ReidSightingIndex` stores a vector
of pointers to batches/detections owned by the current `Chunk`. Its optional
`ReidSightingContext` lets `toTrackerInputs` tag bbox detections with a
`<chunk>:<index>` token, without serializing embeddings or complete sightings.
After fusion, the worker resolves only published winners and lazily writes the
sighting directly to a JSON writer. Each index can be consumed once; it is
cleared before the chunk is destroyed. This lifetime is confined to
`process_chunk`, including all OpenMP work and track conversion.

```cpp
struct Chunk {
    std::string scene_id;
    std::string category;
    std::chrono::steady_clock::time_point chunk_time;
    std::vector<DetectionBatch> camera_batches;  // Sorted by timestamp

    bool is_sentinel() const { return scene_id.empty(); }
};
```

`TrackingWorker` runs one tracking update per wave: the chunk's batches are split so that a
camera appears at most once per wave (frames of one camera are right-aligned in capture
order). Chunks with at most one frame per camera form a single wave. Tracks are published
once per chunk after the last wave. See
[Multiple batches of one camera in a chunk](ptz-pose-consumption.md#multiple-batches-of-one-camera-in-a-chunk).

### Track (Output)

RobotVision output in world coordinates. See [`scene-data.schema.json`](../schema/scene-data.schema.json) for the output message schema.

```cpp
struct Track {
    std::string id;             // Persistent track ID (UUID v4, mapped from RobotVision int ID)
    std::string category;       // Object category (e.g., person, vehicle)
    std::array<double, 3> translation;      // World position [x, y, z] meters
    std::array<double, 3> velocity;         // Velocity [vx, vy, vz] m/s
    std::array<double, 3> angular_velocity; // [ωx, ωy, ωz] rad/s (only ωz from filter)
    std::array<double, 3> size;             // Object size [length, width, height] meters
    std::array<double, 4> rotation;         // Orientation quaternion [x, y, z, w]
    std::string metadata_json;          // Per-field fused detection metadata
    std::string reid_sighting_json;     // Selected current-chunk sighting, if any
};
```

### Manager asset cache

API-backed startup authenticates once, fetches scenes, and fetches
`/api/v1/assets`. Each asset is parsed into a category-keyed `ObjectClassConfig`
(`shift_type`, footprint size, and the `rotation_from_velocity` Boolean; a
missing, null, or non-Boolean value disables it). The `ObjectClassMap` is passed
to the `TimeChunkScheduler`, which resolves `TrackingScope.category` for each
lazily created `TrackingWorker`. In file-backed mode, no Manager asset catalog
is available, so `rotation_from_velocity` defaults to false. Asset changes are
picked up through the existing API database update restart path.

### Detection inputs and coordinate conversion

The camera-data schema uses JSON Schema Draft-04 for RapidJSON compatibility,
with `#/definitions/...` references and `minimum: 0` plus
`exclusiveMinimum: true` for strictly positive size components. When schema
validation is enabled, invalid detections reject the entire message before
parsing, including mixed pixel-box and sensor-frame geometry.

Detections can provide either `bounding_box_px` or `translation` plus `size`.
Pixel boxes keep the existing camera-calibrated ground-plane projection. Direct
3D detections provide sensor-frame position and dimensions in metres; the
configured camera pose transforms XYZ into world coordinates. An optional
`rotation` quaternion uses `[x, y, z, w]` order and is composed as camera-to-world
rotation times detection rotation. RobotVision stores yaw only, so the composed
world orientation is reduced to Z-yaw and marked with `has_orientation`.
This also applies to bounding-box detections, whose rotation was previously
ignored by the tracker; supplied orientation can now change their published rotation.

Translation detections keep their measured z and are marked `z_measured`;
pixel boxes are projected to z = 0. The filter estimates vertical velocity, so
tracks publish `translation[2]` and `velocity[2] = vz`. Track-to-detection
association gates z only when the detection and the track both have measured z
(a track keeps `z_measured` once an update measured it): XYZ with χ² of 3 degrees
of freedom for `position_mahalanobis`, XY with 2 otherwise; `euclidean` uses the
XY or XYZ distance by the same rule. The published `association_window` ellipse
is the XY shadow of the track's gate, with 3 degrees of freedom for a track with
measured z and 2 without. Birth clustering across cameras uses XY distance
unless both detections have measured z, so stacked 3D detections stay separate
while a pixel box and a 3D detection of the same object still fuse. Pixel boxes
report the ground point and 3D detectors usually report the box centre, so a
track fed by both sources mixes the two z references. With observation processor,
the workers convert pixel boxes to the centre of mass, so the references agree
(see [z reference in experimental mode](#z-reference-in-experimental-mode)).

### Rotation publishing

For tracks with observed orientation, published yaw follows the Scene Controller
`IntelLabsTracking.from_tracked_object` policy. At speeds below
`rv::tracking::orientation::MIN_SPEED_FOR_YAW_GATE`, or when the
wrapped yaw-to-velocity-heading error is at most
`rv::tracking::orientation::MAX_YAW_VELOCITY_RESIDUAL`, publish Kalman
yaw. Otherwise, publish velocity heading. This observed-orientation policy
takes precedence over `rotation_from_velocity`; the fallback heading is not fed
back into the Kalman filter.

For tracks that have never received an orienting measurement,
`rotation_from_velocity` controls the fallback. When enabled, each worker keeps
velocity-orientation state per RobotVision track ID. It activates above
`kRotationSpeedThresholdOn`, stays active above
`kRotationSpeedThresholdOff`, and retains the last quaternion when it
deactivates. When disabled, never-oriented tracks publish identity rotation.

### ObservabilityContext

Carries trace context, span lifecycle, and stage timestamps through the pipeline. Each `DetectionBatch` owns its `ObservabilityContext`, enabling per-camera-batch trace correlation and latency breakdown. See [Design Document](../../docs/design/tracker-service.md#observability) for metrics, tracing, and logging specifications.

```cpp
struct ObservabilityContext {
    // W3C Trace Context (extracted from MQTT user properties)
    std::array<uint8_t, 16> trace_id;
    std::array<uint8_t, 8> span_id;
    std::string tracestate;

    // OTel span lifecycle
    otel::trace::Span process_span;        // Parent: tracker.process (child of upstream)
    otel::trace::Span current_stage_span;  // Active child span for current stage
    std::string current_stage;             // Stage name for drop metrics

    // Stage timestamps for latency calculation
    std::chrono::steady_clock::time_point receive_time;   // Set: MessageHandler::handleCameraMessage
    std::chrono::steady_clock::time_point parse_time;     // Set: after parseCameraMessage()
    std::chrono::steady_clock::time_point buffer_time;    // Set: before TimeChunkBuffer::add()
    std::chrono::steady_clock::time_point dispatch_time;  // Set: TimeChunkScheduler::dispatch()
    std::chrono::steady_clock::time_point track_time;     // Set: TrackingWorker after RobotVision::track()
    std::chrono::steady_clock::time_point publish_time;   // Set: after MqttClient::publish()

    // Trace context propagation
    auto to_traceparent() const -> std::string;
    static auto from_mqtt_properties(const mqtt::properties& props, Tracer& tracer)
        -> ObservabilityContext;

    // Stage transitions (end current child span, start new child span, record timestamp)
    void begin_tracking(Tracer& tracer);
    void begin_publish(Tracer& tracer);

    // Single-point emission for all telemetry (metrics, traces, logs)
    void finalize(Meter& meter, Logger& logger);  // Success: ends spans OK, records latency histogram
    void abort(std::string_view reason, Meter& meter, Logger& logger);  // Drop: ends spans with error, records drop metrics
};
```

**Unified Emission Pattern**: Context is recorded at each pipeline stage; telemetry is emitted only at pipeline end. Call `finalize()` after successful publish or `abort(reason)` when dropping a message. Both methods:

1. End all open spans (with OK or Error status)
2. Record latency histogram with exemplar linking to trace
3. Emit structured log with `trace_id`, `span_id`, and latency/error details

This ensures metrics, traces, and logs are correlated and emitted from a single code path, avoiding scattered instrumentation throughout the pipeline.

**Metrics Emission**: The `ObservabilityContext::finalize()` method emits 7 metrics per successfully processed message:

- `tracker.mqtt.latency` — End-to-end latency (receive → publish)
- `tracker.stage.parse_duration` — Parse time (receive → parse_time)
- `tracker.stage.buffer_duration` — Buffer time (parse_time → buffer_time, includes scene lookup and lag check)
- `tracker.stage.queue_duration` — Queue time (buffer_time → dispatch_time, time waiting for scheduler)
- `tracker.stage.transform_duration` — Transform time (dispatch_time → track_time, includes coordinate conversion)
- `tracker.stage.track_duration` — Tracking time (part of dispatch → track_time, Hungarian matching + Kalman filter)
- `tracker.stage.publish_duration` — Publish time (track_time → publish_time)

The `abort()` method emits rejection/drop metrics at the failure point:

- `tracker.mqtt.messages{reason="rejected_*"}` — Incremented for parse/validation/lag failures
- `tracker.mqtt.dropped{reason="dropped_*"}` — Incremented for queue saturation

See [`observability_context.cpp`](../src/observability_context.cpp) for emission logic.

### RobotVision Types

RobotVision is the external multi-object tracking library that provides Kalman filtering, track association, and world-coordinate projection. The following types from `rv::tracking` namespace define the interface between the Tracker Service and RobotVision.

```cpp
namespace rv {

struct CameraParams {
    const cv::Mat& intrinsics;
    const cv::Mat& distortion;
};

// Convert pixel bounding box to undistorted world coordinates
cv::Rect2f computePixelsToMeterPlane(const cv::Rect2f& bbox, const CameraParams& params);

namespace tracking {

struct TrackedObject {
    Id id;                      // Track ID assigned by RobotVision
    double x, y, z;             // Position (meters)
    double vx, vy;              // Velocity (m/s)
    double length, width, height;  // Size (meters)
    double yaw;                 // Orientation (radians)
    Classification classification;
    std::unordered_map<std::string, std::string> attributes;
};

class MultipleObjectTracker {
    void track(std::vector<std::vector<TrackedObject>> objects_per_camera,
               time_point timestamp, DistanceType type, double threshold);
    auto getReliableTracks() -> std::vector<TrackedObject>;
};

}  // namespace tracking
}  // namespace rv
```

---

## Synchronization

**Thread Boundaries:**

| Component         | Producer → Consumer | Notes                                               |
| ----------------- | ------------------- | --------------------------------------------------- |
| `TimeChunkBuffer` | MQTT → Scheduler    | Protected by `mutex_`; atomic swap on `pop_all()`   |
| Per-scope queues  | Scheduler → Worker  | SPSC pattern; bounded capacity (2) for backpressure |

**Key Pattern:** Minimal lock scope with atomic swap:

```cpp
auto TimeChunkBuffer::pop_all() -> BufferSnapshot {
    std::lock_guard lock(mutex_);
    auto snapshot = std::move(buffer_);
    buffer_.clear();
    return snapshot;
}
```

**Shutdown Signaling:** Atomic flag with condition variable notification:

```cpp
std::atomic<bool> stop_requested_{false};
void request_stop() {
    stop_requested_.store(true, std::memory_order_release);
    cv_.notify_all();
}
```

---

## Lifecycle

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Starting
    Starting --> Running : MQTT connected
    Running --> Draining : SIGTERM
    Draining --> Stopped : queues empty
    Stopped --> [*]
```

**Startup**: Load configuration → initialize telemetry → start scheduler thread → connect to MQTT broker.

**Shutdown**: Stop accepting new messages → drain queues (2s timeout) → send sentinel chunks to workers → flush telemetry → disconnect from MQTT.

**Reconnection**: The MQTT client reconnects with exponential backoff while the scheduler continues processing buffered data. OpenTelemetry export is best-effort; the service continues operating if the collector is unavailable.

See [Design Document](../../docs/design/tracker-service.md#operations) for health checks and configuration details.
