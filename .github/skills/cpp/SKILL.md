---
name: cpp
description: C++ coding standards for Scenescape (Tracker service, robot_vision) — style, naming, warnings, errors, logging, dependencies and GoogleTest unit tests. Use when editing or reviewing .cpp/.hpp files or C++ CMakeLists.
---

# C++ Coding Standards for Scenescape

Service specifics (config options, env vars, schemas, MQTT, clocks, coverage gate) live in
[`tracker/Agents.md`](../../../tracker/Agents.md); do not duplicate them here.
Security rules: [`intel-secure-cpp-specifics.md`](../intel-secure-cpp-specifics.md).
Hot-path changes (per message, chunk or detection): `cpp-performance` skill.

## Change Scope

- **Keep changes in the Tracker.** Change the shared [RobotVision library](../../../controller/src/robot_vision/)
  only if the requirement cannot be met in the Tracker. If you change it, verify that legacy
  outputs stay bit-exact: run `RobotVisionTests` with `RV_SCENARIO_DIR` set on the base and
  changed builds, then `diff -r` the recordings.
- **Extend, don't duplicate.** Find the code that already owns the behavior and extend it
  rather than building a parallel implementation.
- **Keep the diff focused.** Make the smallest coherent change that fully solves the problem.
  Leave unrelated code untouched.
- **Apply Occam's razor.** Don't add a class, interface, configuration option, or dependency
  unless the current requirement needs it.

## Local Style

- Language standard: C++20 (`TRACKER_CXX_STANDARD` in `tracker/CMakeLists.txt`).
- Match the style of the file and component you edit. Do not mix styles within one file.

## Formatting

- Format only the files you changed: `clang-format -i <files>` (style from
  `tracker/.clang-format`). Check with `make -C tracker lint-cpp`.
- `make -C tracker format-cpp` rewrites every file in `src/`, `inc/` and `test/unit/`, and
  clang-format versions differ in output. Revert formatting changes in files you did not touch;
  a `lint-cpp` failure only in such files is not caused by your change.

## Naming (Tracker)

- Types: `PascalCase` (`TrackingWorker`, `TimeChunkBuffer`).
- Functions and methods: `camelCase` (`footprintBaseZ`, `parseCameraMessage`) in new code.
  When extending an existing class or group, match its style; do not rename existing functions
  in unrelated changes.
- Overrides of third-party interfaces keep the library's names (Paho `message_arrived`,
  GoogleTest `SetUp`).
- Local variables and parameters: `snake_case` (`scene_id`, `queue_capacity`).
- Data members: trailing underscore (`scope_`, `clock_fn_`).
- Constants: `kPascalCase` (`kWorkerQueueCapacity`) in new code. When extending an existing
  group, match its style; do not rename existing constants in unrelated changes.
- Code lives in `namespace tracker`; headers use `#pragma once`.

## Compiler Warnings

- Fix the cause of a warning; do not suppress it with pragmas, `-Wno-*` flags or SYSTEM includes.

## API Design

- Inject dependencies through the constructor with production defaults
  (`ClockFn clock_fn = makeSystemClock()`), so code is testable without globals.
- Use `virtual` only at real extension points (`ObservationProcessor`). Prefer free functions
  declared next to the type (`footprintBaseZ`, `update_velocity_rotation`).
- Document public declarations in `inc/*.hpp` with Doxygen `@brief` / `@param`.

## Error Handling

- Startup and configuration (`config_loader`, scene loading): throw with context and fail fast.
- Runtime threads (worker, message handler): never let an exception escape a thread.
  Catch at the chunk or message boundary, log, count it in a metric, and drop only that unit
  of work.
- Validate external input (MQTT, REST, gRPC) against the JSON schemas in `tracker/schema/`
  and with checks in code.
- RapidJSON validates schemas as draft-04: numeric `exclusiveMinimum`/`exclusiveMaximum` are
  ignored, so range checks must be in code (or use the Boolean form).

## Logging

- Use only the `LOG_TRACE/DEBUG/INFO/WARN/ERROR` macros from `inc/logger.hpp` (Quill, `{}`
  format strings). No `printf`, `std::cout` or string concatenation.
- Do not log per detection or per message at INFO or above. Rate-limit repeated warnings, and
  check `Logger::should_log_debug()` before building expensive debug output.

## Dependencies

- Add C++ dependencies only through `tracker/conanfile.txt` with a pinned version.
- First check whether an existing dependency covers the need (Eigen, OpenCV, RapidJSON, Quill,
  cpp-httplib, stduuid).

## Unit Tests (GoogleTest)

- Put tests in `tracker/test/unit/<module>_test.cpp` and add the file to
  `add_executable(tracker_tests ...)` in `tracker/test/unit/CMakeLists.txt`.
- Name the suite `<Class>Test` and the test as a behavior statement
  (`FactoryRequiresManagerConfig`); follow the naming already used in the file.
- Code that logs needs the logger: fixtures call `Logger::init("warn")` in `SetUp` and
  `Logger::shutdown()` in `TearDown`.
- Use the injected `ClockFn` for time-dependent tests instead of sleeping.
- Test commands and coverage requirements are documented in `tracker/Agents.md`.
- Follow the `test-verification-gate` skill when running tests or diagnosing failures.
