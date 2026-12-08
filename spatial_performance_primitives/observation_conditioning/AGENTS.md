# observation_conditioning — AI Agent Guide

This file provides context for AI coding agents working in this package.
Read it before making any changes.

Library scope only: APIs, invariants, and local tests. How Observation Processor
warms meshes, chooses AUTO/FULL/FRUSTUM_ONLY, or serves gRPC is documented in
[docs/design/observation-processor-service.md](../../docs/design/observation-processor-service.md)
— do not duplicate service behavior here.

---

## What this library is

Mesh-aware **depth conditioning** for frustum-Gaussian observations. Given
world-frame ray Gaussians from `frustum_gaussian` plus a **static** scene mesh, it
updates per-object depth mean and variance for floor/shelf contact, occlusion, and
walls (`AmodalReasoner.generate`).

It does **not**:

- Project 2D boxes into Gaussians (that is `frustum_gaussian`)
- Associate tracks or fuse multi-camera measurements
- Handle dynamic meshes (depth map is baked once at construction)

One `AmodalReasoner` instance is bound to a single `(mesh, camera K, camera→world
pose, resolution)`. Rebuild if the mesh or camera geometry changes.

---

## Package layout

```
python/observation_conditioning/
  amodal_reasoner.py            — AmodalReasoner pipeline (generate)
  intersection_map.py           — DepthMap: dense ray-cast depth/normal bake + query
  constants.py                  — every tuning value in effect (single source, mirrored in C++)
  _native.py                    — native backend: the same API on the C++ extension
  __init__.py                   — lazy exports, backend selection (OBSERVATION_CONDITIONING_BACKEND)
cpp/                            — C++20 library (namespace oc), design: docs/design/observation-conditioning-cpp.md
  cmake/                        — pinned Embree build (embree.cmake); embree/ builds only it (OP image stage)
  include/observation_conditioning/  public API (pimpl; no Embree/TBB headers)
  src/, src/detail/             — implementation; detail/stages.* holds one function per MVP stage
  python/                       — pybind11 extension _observation_conditioning_cpp (embeds the core)
  third_party/xsf/              — vendored SciPy primitives for the truncated normal (see its README)
  tests/                        — gtest: unit, stages, corpus regression vs tests/data, concurrency
tests/                          — unit, backend and native parity tests, scenario corpus (oc_corpus),
                                  frozen baselines (data/)
pyproject.toml                  — wheel (scikit-build-core): make build-python
Makefile, Dockerfile.test       — test environments (make venv / test-container / test-in-container)
README.md                       — quick start
amodal_reasoner_algorithm.md    — full algorithm notes (Steps 0–10, Future Work)
implementation.md               — what the C++ port drops or changes versus the original MVP
```

Import root is `spatial_performance_primitives/observation_conditioning/python/` on `PYTHONPATH`:

```python
from observation_conditioning import AmodalReasoner
```

`OBSERVATION_CONDITIONING_BACKEND` picks the implementation: `auto` (default: native when the
extension is built, else the Python reference with a warning), `native` or `python`;
`observation_conditioning.backend()` reports it.

---

## Invariants — never break these

1. **World frame everywhere; `mu` is the camera origin.**
   Rays must emanate from the camera (`mu == extrinsics[:3, 3]` for every row).
   Upstream frustum camera-frame outputs must be transformed to world first.

2. **Tensor mesh required.**
   Pass `o3d.t.geometry.TriangleMesh` (convert legacy with `from_legacy`); the native
   backend also accepts `(vertices, indices)`. The mesh must be static and must **not**
   contain the dynamic objects being tracked.

3. **Extrinsics are camera→world.**
   `DepthMap` / `AmodalReasoner` treat the 4×4 pose as camera-to-world. Do not pass
   world-to-camera without inverting. The pose may be affine (the Observation Processor
   applies the camera `scale`); its bottom row must be `[0, 0, 0, 1]`.

4. **Bake once per camera geometry.**
   `DepthMap.populate()` runs in `__init__`. Do not mutate mesh/K/pose on a live
   instance; construct a new reasoner.

5. **`generate` returns scalar depth along `ray`, not a full 3D Gaussian.**
   Callers rebuild centroids as `mu + ray * updated_depth`. Do not change the
   return contract to world XYZ without updating Observation Processor.

6. **FREE_3D and unbound objects pass through.**
   When no scene bound applies, `updated_depth = depth_est` and
   `updated_var = σ_d²` from the input covariance. Do not force surface hits on
   free-flying classes.

7. **Downward-ish cameras are assumed.**
   Floor/occlusion probe logic expects a camera angled toward the scene. Level or
   upward cameras are Future Work — do not silently “fix” them without tests.

8. **Keep open3d imports lazy at package import.**
   `__init__.py` uses `__getattr__` so installing/importing the package name does
   not require open3d until `AmodalReasoner` / `DepthMap` are touched. The backend is
   chosen then; `_native.py` imports neither open3d nor scipy (`tests/test_backend.py`).

9. **Both backends keep one API.**
   A change to a signature, attribute, shape or dtype of the reference goes into
   `_native.py` too. `make test` runs the library and Observation Processor suites once
   per backend; tests about the reference itself import `amodal_reasoner` directly.

---

## Key algorithm steps (for code review / extension)

See `amodal_reasoner_algorithm.md` for math. Code map:

| Step | Where                 | What it does                                           |
| ---- | --------------------- | ------------------------------------------------------ |
| 0    | `intersection_map.py` | Bake per-pixel depth/normal maps via Open3D raycasting |
| 1–2  | `amodal_reasoner.py`  | Orthonormal ray frame; probe offsets from Σ            |
| 5–6  | `amodal_reasoner.py`  | At-premise / over-premise mesh queries                 |
| 7    | `_get_free_3d_mask`   | FREE_3D passthrough decision                           |
| 8    | occlusion path        | Depth discontinuity / plane decision                   |
| 9    | wall / spectrum path  | Nearer-surface-as-wall candidates                      |
| 9.5  | visibility fraction   | Partial vs total occlusion                             |
| 10   | truncnorm update      | Condition depth mean/variance on interval bounds       |

Tunable constants live in `constants.py` and inline in `amodal_reasoner.py`. Prefer
documenting changes in Future Work over silent retunes.

---

## Input / output contract

**Constructor:** mesh, `rwc_z_up` `(3,)`, `K` 3×3 or 3×4, camera→world `4×4`,
`width`, `height`, optional `num_layers` (default 1, first hit only; `> 1` enables depth peeling, which no
step reads beyond the front hit).

**`generate(gaus_rays)` reads:** `mu`, `Sigma`, `ray`, `depth_est`, `depth_hi`.
Other frustum fields (`depth_lo`, `depth_sigma`, `score`, `edge_valid`) may be
present but are not consumed today.

**Returns:** `(updated_depth, updated_var)` each shape `(N,)`.

Set `reasoner.debug = True` before `generate` to fill `reasoner.trace` with
intermediates (tests / debugging only). Both backends fill `trace["decisions"]` (per-object
flags and stage outputs); the native one adds `trace["beta"]` and no geometry dumps.

---

## C++ library invariants

The C++ port reproduces the cleaned Python reference; the Python code stays the parity oracle.

- A behaviour change goes into both implementations together and regenerates nothing silently:
  `tests/data/mvp-original.ocb` is the frozen original MVP (`make baseline-original-in-container`).
- Numerics follow design §5.5: `-ffp-contract=off`, NumPy's evaluation order and precision
  (`src/detail/vec3.hpp`, `detail::pairwise_sum`), SciPy's primitives (`third_party/xsf`).
- Tuning values live in `constants.py` and `constants.hpp`; a C++ test compares the two files,
  and `tests/test_native.py` compares the compiled values (the extension's `CONSTANTS`).
- The extension only adapts arrays: no logic in `cpp/python/bindings.cpp`, and no GIL held
  during a C++ call.

## Build and test

```bash
# From the package directory, with a Python that has tests/requirements.txt installed: the C++
# build (the pinned Embree once, ~3 min) with the extension, the library and Observation
# Processor suites once per backend, and gtest. BACKENDS=python skips the C++ build.
make test PYTHON=/path/to/venv/bin/python
make coverage-python PYTHON=...   # Python coverage gate (>= 90 %) over both backends
make coverage-cpp                 # C++ coverage gates

# One suite, one backend (the extension must be built: make build-cpp PYTHON=...):
OBSERVATION_CONDITIONING_BACKEND=native PYTHONPATH=python python -m pytest tests -q

# Install the package with the extension (wheel) into an environment:
make build-python PYTHON=/path/to/venv/bin/python
# Only the extension, next to the sources, without gtest (as setup-pytest does for tests/.venv):
make build-extension PYTHON=/path/to/venv/bin/python

# Reference environment (Debian 12, GCC 12, Python 3.11; Python, OP and C++ suites):
make test-in-container

# Or via the repository unit suite (from the repo root; native backend, then the OP and library
# suites again with the python one; includes the service harness test_conditioning_harness.py):
make setup-pytest && make run_sscape_unit_suite
```

Dependencies: Python ≥ 3.11 and `numpy`; the reference backend also needs `open3d` (> 0.19) and
`scipy`; the tests `pytest`; building the extension CMake ≥ 3.24, GCC ≥ 12, oneTBB, and the pinned
`pybind11` and `scikit-build-core`.

---

## Common pattern

```python
import numpy as np
import open3d as o3d
from observation_conditioning import AmodalReasoner

mesh = o3d.t.geometry.TriangleMesh.from_legacy(
    o3d.io.read_triangle_mesh("scene.glb"))
reasoner = AmodalReasoner(mesh, z_up, K, extrinsics_c2w, W, H, num_layers=1)
updated_depth, updated_var = reasoner.generate(gaus_rays_world)
```

---

## Known limitations and open work

Documented in `amodal_reasoner_algorithm.md` **Future Work**: robust ground-plane
fit, outlier rejection in pin-dropping, non-downward cameras, dynamic scenes,
replacing heuristic constants, upright-axis refinements.

Attribution for algorithm notes: preserve author credit in
`amodal_reasoner_algorithm.md` (Michael Gadda, Robert A. Watts) when deriving from
that document.
