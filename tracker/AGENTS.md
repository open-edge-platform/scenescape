# Tracker Service AI Agent Instructions

<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Copyright (C) 2026 Intel Corporation -->

## Service Overview

The Tracker Service is a high-performance C++ microservice that aggregates detection messages from cameras using time-chunked processing and publishes tracked object data to scene topics. It uses Kalman filtering via RobotVision library for temporal consistency.

**Key Difference**: Unlike other Scenescape services (Python), the Tracker Service is implemented in C++ with Conan 2.x dependency management, CMake + Ninja builds, and distroless production images.

## Architecture Overview

The service uses a multi-threaded pipeline: `MqttClient` receives detections → `TimeChunkBuffer` aggregates by time window → `TrackingManager` runs per-scope tracking workers → `TrackPublisher` emits tracked objects. Time-chunk processing aggregates detections into fixed intervals (default 66.7ms / 15 FPS) before tracking.

**For detailed architecture, see**: [Design Document](../docs/design/tracker-service.md) | [Implementation Guide](docs/implementation.md)

**Related ADRs**: [ADR-0003](../docs/adr/0003-scaling-controller-performance.md) (C++ Implementation), [ADR-0007](../docs/adr/0007-tracker-service.md) (Time Chunking), [ADR-0008](../docs/adr/0008-tracker-service-horizontal-scaling.md) (Horizontal Scaling), [ADR-0019](../docs/adr/0019-probabilistic-tracking-association.md) (Probabilistic Association; Phase 1 accepted — [design](../docs/design/probabilistic-tracking-association.md))

## Build System

Uses dedicated Makefile with Conan 2.x + CMake + Ninja. All builds run inside Docker containers for reproducibility.

Add C++ dependencies only through `conanfile.txt` with a pinned version, and only when no existing dependency (Eigen, OpenCV, RapidJSON, Quill, cpp-httplib, stduuid) covers the need.

### Key Makefile Targets

| Target                    | Description                        |
| ------------------------- | ---------------------------------- |
| `make build`              | Release build                      |
| `make build-debug`        | Debug build with test binaries     |
| `make build-image`        | Production distroless Docker image |
| `make build-image-debug`  | Debug image with gdbserver         |
| `make test-unit`          | Run unit tests                     |
| `make test-unit-coverage` | Coverage with enforced thresholds  |
| `make test-robot-vision`  | RobotVision unit tests             |
| `make test-service`       | pytest integration tests           |
| `make test-load`          | k6 load test + drop-rate assertion |
| `make lint-all`           | C++, Python, Dockerfile linting    |
| `make profile`            | perf profiling                     |
| `make flamegraph`         | Generate flamegraph visualization  |

## Schema Validation

All configuration and message formats have JSON schemas in `schema/` — inspect that directory for current schemas.

**CRITICAL**: All config and message format changes MUST validate against schemas. Schema modifications require updating BOTH the schema file AND design documentation in `docs/`.

Validate external input (MQTT, REST, gRPC) against these schemas and with checks in code. RapidJSON validates schemas as draft-04: numeric `exclusiveMinimum`/`exclusiveMaximum` are ignored, so range checks must be in code (or use the Boolean form).

## RobotVision Changes

RobotVision (`controller/src/robot_vision/`) is shared with the Scene Controller (Python bindings). Change it only when the requirement cannot be met in the Tracker. If you change it, verify that legacy outputs stay bit-exact: run `RobotVisionTests` with `RV_SCENARIO_DIR` set on the base and changed builds, then `diff -r` the recordings, and run `make test-robot-vision`.

## Code Conventions

- Code lives in `namespace tracker`.
- Log only with the `LOG_TRACE/DEBUG/INFO/WARN/ERROR` macros from `inc/logger.hpp` (Quill, `{}` format strings); no `printf`, `std::cout` or string concatenation. Do not log per detection or per message at INFO or above; rate-limit repeated warnings and check `Logger::should_log_debug()` before building expensive debug output.
- Startup and configuration (`config_loader`, scene loading) throw with context and fail fast. The worker and message handler never let an exception escape their thread: catch at the chunk or message boundary, log, count it in a metric, and drop only that unit of work.
- Inject the clock as `ClockFn clock_fn = makeSystemClock()`; see [NTP Time Synchronization](#ntp-time-synchronization).

## Unit Tests

- Put tests in `test/unit/<module>_test.cpp` and add the file to `add_executable(tracker_tests ...)` in `test/unit/CMakeLists.txt`.
- Fixtures of code that logs call `Logger::init("warn")` in `SetUp` and `Logger::shutdown()` in `TearDown`.

## Environment Variable Overrides

**CRITICAL**: Any new config option MUST have a corresponding environment variable override. There is no library handling this automatically — manual implementation in `src/config_loader.cpp` is required.

All `TRACKER_*` environment variables are defined in `inc/env_vars.hpp` — inspect that file for the current list. The config schema (`schema/config.schema.json`) documents valid values and ranges.

### Adding New Config Options

1. Add field to `schema/config.schema.json`
2. Add default in `config/tracker.json` and `TrackingConfig` struct in `inc/config_loader.hpp`
3. Add env var constant in `inc/env_vars.hpp`
4. Add env var parsing in `src/config_loader.cpp`
5. Update design docs

## NTP Time Synchronization

**Two clocks, two purposes — do not mix them:**

- **`ClockFn` / `system_clock`** — absolute UTC time. Use `ClockFn clock_fn_` (injected via constructor, default `makeSystemClock()`) wherever code produces or compares wall-clock timestamps: message lag checks, Kalman filter time advancement, published ISO timestamps. Never call `system_clock::now()` directly in these paths — call `clock_fn_()` so NTP adjustment flows through.
- **`steady_clock`** — monotonic relative time. Use `steady_clock::now()` for all latency/observability measurements (`receive_time`, `parse_time`, `buffer_time`, `dispatch_time`, `transform_time`, `track_time`, `publish_time`, `chunk_time`). Never replace these with `ClockFn` — `steady_clock` is immune to NTP jumps and is the correct choice for measuring durations.

## Coverage Requirements (Enforced)

The Tracker Service enforces strict test coverage thresholds via CI:

- **Line coverage**: ≥ 90%
- **Branch coverage**: ≥ 50%

Run `make test-unit-coverage` to verify locally. New code MUST maintain these thresholds or CI will fail.

## MQTT Topics

**Subscribes**: `scenescape/data/camera/+` — Detection messages from cameras

**Publishes**: `scenescape/data/scene/<scene_id>` — Tracked object messages

**PTZ (only when `ptz.enabled` or `ptz.shadow_mode` is on)**: subscribes to
`scenescape/positioning/pose/{source_id}` for the assigned PTZ cameras of its scenes and to
`scenescape/positioning/status/{resolver_id}` for their Resolvers. The dwell contract is a
port of `scene_common.positioning_dwell` and must stay decision-identical with the
Controller: both replay `tests/data/ptz/dwell_conformance.json` unmodified. The consumer core
is source-agnostic (`positioning_*` files, `namespace tracker::positioning`); `Camera::ptz`
is read only in `positionedSources()` and the PTZ admission is `ptz::DwellTracker`. Keep the
PTZ hot path (`isPositioned` + `admit`) allocation-free (`ptz_allocation_test.cpp`) and keep
`schema/pose-context.schema.json` and `schema/positioning-status.schema.json` verbatim
copies of the Controller definitions (`ptz_schema_sync_test`). See
[PTZ Pose Consumption](docs/ptz-pose-consumption.md).

When `scenes.source=api`, the service also loads Manager `/api/v1/assets` for
per-category projection (`shift_type`, footprint sizes) used by
`CoordinateTransformer` and the `rotation_from_velocity` fallback used by
`TrackingWorker` only for tracks without observed orientation. Missing assets
soft-falls back to TYPE_1 defaults with velocity rotation disabled. Orienting
detections use the Kalman-versus-velocity yaw publishing rule regardless of
this asset flag.

Tracker camera detections accept either `bounding_box_px` or sensor-frame
`translation` plus `size`; optional `[x, y, z, w]` rotation is transformed to
world Z-yaw and passed to RobotVision as an orienting measurement. Keep the
camera-data schema, parser validation, and both transform paths aligned when
changing this input contract.

## Development Workflows

### Building and Testing

```bash
cd tracker
make build                    # Release build
make test-unit                # Run unit tests
make test-unit-coverage       # Verify coverage thresholds
make test-robot-vision        # RobotVision unit tests
make test-service             # Integration tests (requires running services)
make test-load                # k6 load test + drop-rate assertion
make lint-all                 # All linting checks
```

### Running Locally

```bash
make run              # Run tracker binary directly
make run-image        # Run tracker in container
```

### Debugging

VSCode configurations exist in `.vscode/` for:

- Native debugging (local builds)
- Remote debugging via gdbserver (container builds)

Use `make build-image-debug` for debuggable container images.

## File Structure

```
tracker/
├── Makefile          # Build orchestration (Conan + CMake)
├── CMakeLists.txt    # CMake configuration
├── config/           # Default config files
├── schema/           # JSON schemas for validation
├── src/              # C++ source files
├── inc/              # C++ headers
└── test/             # Unit tests and integration tests
```

Key entry points: `src/main.cpp` (service startup), `src/config_loader.cpp` (config + env vars), `inc/env_vars.hpp` (environment variable definitions).

## Common Tasks

### Adding New MQTT Message Types

1. Create/update schema in `schema/`
2. Update message handling in `src/message_handler.cpp` / `src/mqtt_client.cpp`
3. Add unit tests maintaining coverage thresholds
4. Update design docs in `docs/`

### Performance Analysis

All processing for one chunk must finish within one chunk period (66.7 ms at the default 15 FPS), or latency and drops grow. Size changes against the [SLI](../docs/design/tracker-service.md#slis) load profile (4 cameras × 15 fps × 300 objects), not a single detection.

Back every performance claim, and every cost added on the hot path (per message, chunk or detection), with numbers: a Release micro-benchmark, `make profile` / `make flamegraph`, or `make test-load`. See ["Why local processing runs on every frame"](docs/implementation.md#why-local-processing-runs-on-every-frame) for the expected reasoning. Justify new per-message copies or allocations in the PR description.

- Keep critical sections short, as `TimeChunkBuffer::pop_all()` does: move the data out under the lock and process it outside.
- Process a camera's detections as one batch, as `CoordinateTransformer` does when it undistorts all boxes in one call.
- A new pipeline stage gets its own `tracker.stage.*` duration histogram (`inc/metrics.hpp`).

```bash
make profile       # Run perf profiling
make flamegraph    # Generate flamegraph (requires perf data)
```

## Testing Checklist

Before submitting changes:

- [ ] `make lint-all` passes
- [ ] `make test-unit-coverage` meets thresholds (90% line, 50% branch)
- [ ] `make test-service` passes (if MQTT changes)
- [ ] `make test-load` passes (if metrics/performance changes — drops < 0.1%)
- [ ] Schema changes validated and documented
- [ ] Environment variable overrides added for new config options
- [ ] Design docs updated if architecture/behavior changes

## Related Documentation

- [Tracker Service Design](../docs/design/tracker-service.md) — High-level design document
- [Implementation Guide](docs/implementation.md)
- [Controller AGENTS.md](../controller/AGENTS.md) — Scene Controller integration
- [ADR-0003](../docs/adr/0003-scaling-controller-performance.md) — C++ Implementation Decision
- [ADR-0007](../docs/adr/0007-tracker-service.md) — Tracker Service Design
- [ADR-0008](../docs/adr/0008-tracker-service-horizontal-scaling.md) — Horizontal Scaling Strategy
