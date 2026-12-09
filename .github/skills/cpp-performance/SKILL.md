---
name: cpp-performance
description: Performance rules for the Tracker service hot path (MQTT receive, parse, chunk buffer, tracking worker, publish) — latency budget, measurement, allocations, locking and batching. Use when changing or reviewing Tracker code that runs per message, per chunk or per detection.
---

# C++ Performance for the Tracker

General C++ rules: `cpp` skill. Targets and load profile: [SLIs](../../../docs/design/tracker-service.md#slis).

## Budget

- All processing for one chunk must finish within one chunk period (66.7 ms at the default
  15 FPS), or latency and drops grow. Size your change against the SLI load profile, not
  against a single detection.

## Measure, Do Not Guess

- Back every performance claim, and every added cost on the hot path, with numbers: a Release
  micro-benchmark, `make -C tracker profile` / `flamegraph`, or `make -C tracker test-load`.
- Example of the expected reasoning:
  ["Why local processing runs on every frame"](../../../tracker/docs/implementation.md#why-local-processing-runs-on-every-frame).
- Justify new copies or allocations per message in the PR description.

## Hot Path

Per detection and per message, avoid:

- allocations inside loops (`reserve` up front, `std::move`, `emplace_back`);
- copies of `std::string` and JSON values;
- `std::function` calls per element;
- `shared_ptr` where unique ownership is enough;
- map lookups in the inner loop (look up once, outside);
- logging and string formatting.

## Locking

- Keep critical sections short: move the data out under the lock and process it outside, as
  `TimeChunkBuffer::pop_all()` does.

## Batching

- Process a camera's detections as one batch, not one object at a time, as
  `CoordinateTransformer` does when it undistorts all boxes in one call.

## Metrics

- A new pipeline stage gets its own `tracker.stage.*` duration histogram (`inc/metrics.hpp`),
  so its cost is visible under load.
