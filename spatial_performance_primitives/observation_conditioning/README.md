# observation_conditioning — Quick Start

`observation_conditioning` takes per-object depth observations from **frustum-gaussian** and a
**static scene mesh**, then conditions each object's depth Gaussian on the geometry — resolving
floor contact, occlusion, and walls/backings. The core entry point is the `AmodalReasoner` class:
you build it once per camera (it bakes a depth map from the mesh), then call `generate()` per frame.

For the math, see [`amodal_reasoner_algorithm.md`](amodal_reasoner_algorithm.md). Agent edit
constraints are in [`AGENTS.md`](AGENTS.md). How Observation Processor deploys this package
(gRPC modes, Manager cache, TLS) is only in the
[service design doc](../../docs/design/observation-processor-service.md) — do not duplicate it
here.

---

## 1. Install / dependencies

Requires Python ≥ 3.11 (the Observation Processor image runs 3.11) and `numpy`. Two backends
provide the same API:

- **native** — the C++ library (`cpp/`) through the `_observation_conditioning_cpp` extension.
  Needs no Open3D or SciPy.
- **python** — the reference implementation; needs `open3d` (> 0.19) and `scipy`.

Install the package with the native extension into an environment (builds the pinned Embree once;
CMake ≥ 3.24, GCC ≥ 12 and oneTBB, `libtbb-dev`, are needed):

```bash
make build-python PYTHON=/path/to/venv/bin/python      # pip install . (scikit-build-core)
```

The Observation Processor image installs the wheel this way, with Embree from its own cached build
stage (`OC_EMBREE_PREFIX`).

For development, `make build-cpp PYTHON=...` (with gtest) or `make build-extension PYTHON=...`
(the extension only) puts the extension next to the sources instead; then put
`spatial_performance_primitives/observation_conditioning/python/` on `PYTHONPATH` (the repository
unit suite does this, and `make setup-pytest` builds the extension for `tests/.venv`) and import
the package:

```python
from observation_conditioning import AmodalReasoner
```

`OBSERVATION_CONDITIONING_BACKEND` selects the backend: `auto` (default: native when the extension
is built, else python with a warning), `native` (a missing extension is an error) or `python`.
`observation_conditioning.backend()` reports the active one.

---

## 2. What you provide

### a) Scene mesh — static, world frame, **tensor** mesh

```python
import open3d as o3d
legacy = o3d.io.read_triangle_mesh("scene.glb")
mesh = o3d.t.geometry.TriangleMesh.from_legacy(legacy)   # must be a tensor mesh
```

The mesh must be in the **world frame** and must **not** contain the dynamic objects you are
tracking (Assumptions §2 in the algorithm doc).

### b) Camera

| Arg                       | Shape          | Meaning                                                                                       |
| ------------------------- | -------------- | --------------------------------------------------------------------------------------------- |
| `camera_intrinsics` (`K`) | `3×3` or `3×4` | pinhole `[[fx,0,cx],[0,fy,cy],[0,0,1]]` (a trailing zero column is accepted)                  |
| `camera_extrinsics`       | `4×4`          | **camera→world** pose `[R \| t]`; `t = extrinsics[:3,3]` is the camera origin in world coords |
| `width`, `height`         | `int`          | image size in pixels (depth-map resolution)                                                   |
| `rwc_z_up`                | `(3,)`         | world-up unit vector                                                                          |

For real cameras supply your calibrated `K` and pose.

### c) Observations (`gaus_rays`) — **world frame**, one batch of `N` objects

A dict of parallel arrays. Everything is in **world coordinates**, and `mu` is the camera origin (the
shared ray origin), so the object centroid is `mu + ray * depth_est`.

```python
gaus_rays = {
    "mu":         float32 (N, 3),   # camera world position (shared ray origin)
    "Sigma":      float32 (N, 3, 3),# world-frame covariance (depth variance drives σ_d)
    "ray":        float32 (N, 3),   # unit world direction from the camera to the centroid
    "depth_est":  float32 (N,),     # along-ray distance to the centroid
    "depth_lo":   float32 (N,),     # near depth band (carried-through, not read by generate)
    "depth_hi":   float32 (N,),     # far depth band (used for FREE_3D)
    "depth_sigma": float32 (N,),    # carried-through (not read by generate)
    "score":      float32 (N,),     # carried-through (not read by generate)
    "edge_valid": uint8   (N,),     # carried-through (not read by generate)
}
```

**Read by `generate()`:** `mu`, `Sigma`, `ray`, `depth_est`, `depth_hi`. The depth
variance `σ_d²` comes from `Sigma` projected onto `ray` (not from `depth_sigma`). `depth_lo`, `depth_sigma`,
`score`, and `edge_valid` are part of the frustum-gaussian schema but are **not** consumed here.

---

## 3. What you get back

```python
updated_depth, updated_var = reasoner.generate(gaus_rays)
```

| Output          | Shape  | Meaning                                                                         |
| --------------- | ------ | ------------------------------------------------------------------------------- |
| `updated_depth` | `(N,)` | new depth mean along `ray` (floor/occluder/wall-conditioned)                    |
| `updated_var`   | `(N,)` | new variance along the depth axis (inflated when occluded, shrunk when bounded) |

Objects flagged `FREE_3D`, or with no scene bound, pass through unchanged
(`updated_depth = depth_est`, `updated_var = σ_d²`).

To rebuild the full 3D Gaussian from the scalar outputs:

```python
import numpy as np
updated_centroid = gaus_rays["mu"] + gaus_rays["ray"] * updated_depth[:, None]
# world covariance: swap the depth-axis variance in the ray-aligned frame, then rotate back
#   frame = [r, e_h, e_v];  Λ = frameᵀ Σ frame;  Λ[0,0] = updated_var;  Σ' = frame Λ frameᵀ
```

(See `generate()`'s debug block in `amodal_reasoner.py` for the exact reconstruction.)

---

## 4. Minimal end-to-end example

```python
import numpy as np
import open3d as o3d
from observation_conditioning import AmodalReasoner

# --- scene (static, world frame) ---
legacy = o3d.io.read_triangle_mesh("scene.glb")
mesh = o3d.t.geometry.TriangleMesh.from_legacy(legacy)

# --- camera ---
W = H = 1600
fx = fy = 1200.0
cx, cy = W / 2, H / 2
K = np.array([[fx, 0, cx, 0],
              [0, fy, cy, 0],
              [0,  0,  1, 0]], dtype=float)

cam_pos = np.array([0.0, 1.2, -4.7])          # camera origin in world
extrinsics = np.eye(4)
extrinsics[:3, 3] = cam_pos                    # (set [:3,:3] = R for a rotated camera)
z_up = np.array([0.0, 1.0, 0.0])              # world-up

# build once: this casts the mesh into a depth/normal map (the expensive step)
reasoner = AmodalReasoner(mesh, z_up, K, extrinsics, W, H, num_layers=1)

# --- per-frame observations (world frame; mu = camera origin) ---
centroids = np.array([[0.0, 0.0, 1.0], [1.0, 0.0, 3.0]])   # example object centers
rays = centroids - cam_pos
depth_est = np.linalg.norm(rays, axis=1)
rays /= depth_est[:, None]
N = len(centroids)

gaus_rays = {
    "mu":          np.broadcast_to(cam_pos, (N, 3)).copy(),
    "Sigma":       np.tile(np.diag([0.02, 0.03, 0.15]), (N, 1, 1)),
    "ray":         rays,
    "depth_est":   depth_est,
    "depth_sigma": np.sqrt(0.15) * np.ones(N),
    "depth_lo":    depth_est - 1.0,
    "depth_hi":    depth_est + 1.0,
    "score":       np.ones(N),
    "edge_valid":  np.full(N, 255, np.uint8),
}

updated_depth, updated_var = reasoner.generate(gaus_rays)
print(updated_depth, updated_var)
```

---

## 5. Conventions & gotchas

- **Tensor mesh required.** Pass `o3d.t.geometry.TriangleMesh`; convert legacy meshes with
  `from_legacy(...)`.
- **World frame everywhere, `mu` = camera origin.** Occluder/wall depths are camera ranges, so the
  observation rays must emanate from the camera (`mu == extrinsics[:3,3]`). The upstream
  frustum-gaussian "camera frame" schema must be transformed to world before calling here.
- **`num_layers`.** Default `1` (first hit only); `> 1` enables depth-peeling (the reasoner keeps
  the front hit, so results do not change; maps get a layer axis).
- **Rebuild per camera pose.** The depth map is baked at construction for one `(K, extrinsics)`; make
  a new `AmodalReasoner` if the camera moves. The mesh must be static.
- **Downward-ish camera.** The floor/occlusion logic assumes a camera angled toward the scene
  (Future Work covers level/upward cameras).

---

## 6. Debugging

Set `reasoner.debug = True` **before** `generate()` to record intermediates into `reasoner.trace`.
Both backends record the per-object decisions in `trace["decisions"]` (flags as in
`DECISION_FLAGS`, signed wall angle, total-occlusion fraction, occlusion and wall bounds); the
reference also records geometry (probe rays, Gaussian ellipsoids, …), the native backend the
truncation bound `trace["beta"]`. Standalone
visual demo scripts from the upstream package are not vendored in this tree; use the unit tests
under `tests/` and the Observation Processor loopback tests for regression coverage.

---

## 7. Commands: build, test, evaluate

Run from this directory unless noted. `PY` is a Python with `tests/requirements.txt` installed;
`make venv` creates one in `.venv` (the Observation Processor's pinned versions).

```bash
make venv
PY=$PWD/.venv/bin/python

# Build. The first build includes the pinned Embree (3-5 min); later builds are incremental.
make build-cpp PYTHON=$PY                  # C++ library, gtest suites, extension next to the sources
make build-extension PYTHON=$PY            # only the extension (no gtest needed)
make build-python PYTHON=/path/to/venv/bin/python   # install as a wheel (no PYTHONPATH afterwards)

# Pick a backend for any script (auto: native when built, else python with a warning).
OBSERVATION_CONDITIONING_BACKEND=python PYTHONPATH=python $PY -c \
  "import observation_conditioning as oc; print(oc.backend())"
OBSERVATION_CONDITIONING_BACKEND=native PYTHONPATH=python $PY your_script.py

# Tests.
make test-python PYTHON=$PY                # library suite, once per backend
make test-python PYTHON=$PY BACKENDS=native
make test-cpp                              # gtest: unit, stages, corpus regression, concurrency
OBSERVATION_CONDITIONING_BACKEND=native PYTHONPATH=python $PY -m pytest tests/test_native_parity.py -q
make test-in-container                     # authoritative: Debian 12, GCC 12, Python 3.11; library
                                           # and Observation Processor suites (with the service
                                           # harness) per backend, and gtest
(cd ../.. && make setup-pytest && make run_sscape_unit_suite)   # repository unit suite, both backends

# Coverage gates.
make coverage-python PYTHON=$PY            # Python >= 90 % over both backends
make coverage-cpp                          # C++ lines >= 90 %, branches >= 50 % (or -in-container)

# Regenerate the frozen fixtures, only for an intended behaviour change (container, full git history).
make baseline-original-in-container        # tests/data/mvp-original.ocb from the original MVP
make truncnorm-grid-in-container           # tests/data/truncnorm-grid.ocb from SciPy

# Observation Processor image with the wheel, and its backend.
make -C ../../observation_processor
docker run --rm --entrypoint python3 intel/scenescape-observation-processor:latest -c \
  "import observation_conditioning as oc; print(oc.backend())"
```

Both backends side by side on a corpus scene: bake and `generate` times, and how far the native
results are from the reference (rough numbers; benchmarks come with WP 4.8):

```bash
PYTHONPATH=python:tests $PY - <<'EOF'
import time
import numpy as np
from observation_conditioning import _native
from observation_conditioning.amodal_reasoner import AmodalReasoner as Reference
from oc_corpus import baseline
from oc_corpus.capture import build_reasoner
from oc_corpus.ocb import read_ocb

arrays, meta = read_ocb("tests/data/mvp-original.ocb")
scenario = baseline.load_scenario(arrays, meta, "terrain_cam_front_left")
results = {}
for cls in (Reference, _native.AmodalReasoner):
    start = time.perf_counter()
    reasoner = build_reasoner(scenario, cls)
    baked = time.perf_counter()
    with np.errstate(all="ignore"):
        results[cls] = reasoner.generate({k: v.copy() for k, v in scenario.observations.items()})
    print(f"{cls.__module__:40s} bake {1e3 * (baked - start):6.1f} ms  "
          f"generate {1e3 * (time.perf_counter() - baked):6.2f} ms")
(depth, var), (ref_depth, ref_var) = results[_native.AmodalReasoner], results[Reference]
print(f"{len(depth)} objects: max |depth diff| {np.max(np.abs(depth - ref_depth)):.1e} m, "
      f"max variance rel. diff {np.max(np.abs(var - ref_var) / ref_var):.1e}")
EOF
```

The corpus scenario names are in `tests/oc_corpus/scenarios.py` (`build_corpus`).

---

## 8. Where to look next

- [`amodal_reasoner_algorithm.md`](amodal_reasoner_algorithm.md) — full algorithm (Steps 0–10) and the **Future Work** list.
- `python/observation_conditioning/amodal_reasoner.py` — `AmodalReasoner` (the pipeline).
- `python/observation_conditioning/intersection_map.py` — `DepthMap` (`populate`, `query`, `cast_np`).
- `python/observation_conditioning/constants.py` — every tuning value in effect (the C++ `constants.hpp` mirrors it).
- `python/observation_conditioning/_native.py` — the native backend's drop-in classes.
- `cpp/` — the C++20 library (`oc::AmodalReasoner`, `oc::DepthMap`) that reproduces this package for
  C++ services and, via bindings, for the Observation Processor; design in
  [`docs/design/observation-conditioning-cpp.md`](../../docs/design/observation-conditioning-cpp.md).
  `make test` builds it with the extension and runs the Python suites once per backend and gtest.
