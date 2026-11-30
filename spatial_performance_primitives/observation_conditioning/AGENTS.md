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
  __init__.py                   — lazy exports: AmodalReasoner, DepthMap
cpp/                            — C++20 library (namespace oc), design: docs/design/observation-conditioning-cpp.md
  include/observation_conditioning/  public API (pimpl; no Embree/TBB headers)
  src/, src/detail/             — implementation; detail/stages.* holds one function per MVP stage
  third_party/xsf/              — vendored SciPy primitives for the truncated normal (see its README)
  tests/                        — gtest: unit, stages, corpus regression vs tests/data, concurrency
tests/                          — unit tests, scenario corpus (oc_corpus), frozen baselines (data/)
Makefile, Dockerfile.test       — test environments (make venv / test-container / test-in-container)
README.md                       — quick start
amodal_reasoner_algorithm.md    — full algorithm notes (Steps 0–10, Future Work)
implementation.md               — what the C++ port drops or changes versus the original MVP
```

Import root is `spatial_performance_primitives/observation_conditioning/python/` on `PYTHONPATH`:

```python
from observation_conditioning import AmodalReasoner
```

---

## Invariants — never break these

1. **World frame everywhere; `mu` is the camera origin.**
   Rays must emanate from the camera (`mu == extrinsics[:3, 3]` for every row).
   Upstream frustum camera-frame outputs must be transformed to world first.

2. **Tensor mesh required.**
   Pass `o3d.t.geometry.TriangleMesh` (convert legacy with `from_legacy`). The mesh
   must be static and must **not** contain the dynamic objects being tracked.

3. **Extrinsics are camera→world.**
   `DepthMap` / `AmodalReasoner` treat the 4×4 pose as camera-to-world. Do not pass
   world-to-camera without inverting.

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
   not require open3d until `AmodalReasoner` / `DepthMap` are touched.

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
intermediates (tests / debugging only).

---

## C++ library invariants

The C++ port reproduces the cleaned Python reference; the Python code stays the parity oracle.

- A behaviour change goes into both implementations together and regenerates nothing silently:
  `tests/data/mvp-original.ocb` is the frozen original MVP (`make baseline-original-in-container`).
- Numerics follow design §5.5: `-ffp-contract=off`, NumPy's evaluation order and precision
  (`src/detail/vec3.hpp`, `detail::pairwise_sum`), SciPy's primitives (`third_party/xsf`).
- Tuning values live in `constants.py` and `constants.hpp`; a C++ test compares the two files.

## Build and test

```bash
# From repo root, with the package's python/ directory on PYTHONPATH:
PYTHONPATH="spatial_performance_primitives/observation_conditioning/python${PYTHONPATH:+:$PYTHONPATH}" \
  tests/.venv/bin/python -m pytest \
  spatial_performance_primitives/observation_conditioning/tests -q

# C++ library and gtest (builds the pinned Embree once, ~3 min), from the package directory:
make test-cpp

# Reference environment (Debian 12, GCC 12, Python 3.11; Python, OP and C++ suites):
make test-in-container

# Or via the Observation Processor unit suite (also exercises integration):
make run_sscape_unit_suite
```

Dependencies: Python ≥ 3.11, `numpy`, `open3d` (> 0.19), `scipy`, `pytest`.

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
