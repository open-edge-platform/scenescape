---
name: cpp
description: C++ coding standards for Scenescape (Tracker service, robot_vision) — style, naming, warnings, API design, error handling, performance and unit-test conventions. Use when editing or reviewing .cpp/.hpp files or C++ CMakeLists.
---

# C++ Coding Standards for Scenescape

Component specifics (build, config, logging, schemas, tests, performance targets) live in the
component's `Agents.md`, for example [`tracker/Agents.md`](../../../tracker/Agents.md); read it
before changing the component, and do not duplicate it here.
Security rules: [`intel-secure-cpp-specifics.md`](../intel-secure-cpp-specifics.md).

## Local Style

- Language standard: C++20.
- Match the style of the file and component you edit. Do not mix styles within one file.

## Formatting

- Format only the files you changed: `clang-format -i <files>` (uses the nearest
  `.clang-format`).
- Do not run repo-wide format targets that rewrite untouched files: clang-format versions differ
  in output. Revert formatting changes in files you did not touch; a lint failure only in such
  files is not caused by your change.

## Naming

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
- Headers use `#pragma once`.

## Compiler Warnings

- Fix the cause of a warning; do not suppress it with pragmas, `-Wno-*` flags or SYSTEM includes.

## API Design

- Inject dependencies (clock, clients, factories) through the constructor with production
  defaults, so code is testable without globals.
- Use `virtual` only at real extension points. Prefer free functions declared next to the type.
- Document public declarations in headers with Doxygen `@brief` / `@param`.

## Error Handling

- Startup and configuration: throw with context and fail fast.
- Runtime threads: never let an exception escape a thread. Catch at the work-unit boundary
  (chunk, message), log, count it in a metric, and drop only that unit of work.

## Performance

- Back a performance claim, and any cost added to a hot path, with a measurement; do not
  guess.
- Per element in hot loops, avoid:
  - allocations (`reserve` up front, `std::move`, `emplace_back`);
  - copies of `std::string` and JSON values;
  - `std::function` calls;
  - `shared_ptr` where unique ownership is enough;
  - map lookups in the inner loop (look up once, outside);
  - logging and string formatting.
- Keep critical sections short: move data out under the lock and process it outside it.
- Process data in batches instead of one element at a time where the API allows it.

## Unit Tests (GoogleTest)

- Register every new test file in the component's test `CMakeLists.txt`; an unregistered test
  silently never runs.
- Name the suite `<Class>Test` and the test as a behavior statement
  (`FactoryRequiresManagerConfig`); follow the naming already used in the file.
- Use injected dependencies (for example the clock) for time-dependent tests instead of
  sleeping.
- Test commands and coverage requirements are in the component's `Agents.md`.
- Follow the `test-verification-gate` skill when running tests or diagnosing failures.
