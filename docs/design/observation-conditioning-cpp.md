<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Design Document: Observation Conditioning in C++

- **Author(s)**: Tomasz Dorau
- **Date**: 2026-11-26
- **Status**: `Proposed`
- **Related ADRs**: [ADR-0019 — Probabilistic Tracking Association](../adr/0019-probabilistic-tracking-association.md), [ADR 13 — Controller Breakdown into Microservices](../adr/0013-controller-breakdown-microservices.md)
- **Plan**: [plan-observation-conditioning-cpp-port.md](../../.github/plans/plan-observation-conditioning-cpp-port.md) (ITEP-98737). The plan holds the MVP analysis, the porting challenges (C1–C7), the decisions (D1–D8), the issues (I1–I13) and the terminology.

---

## 1. Overview

This document describes the C++20 re-implementation of the `observation_conditioning` library (`AmodalReasoner`, `DepthMap`) and its Python bindings.

- C++ services such as the Tracker can link the library directly.
- The Observation Processor (OP) keeps calling the same Python API, now backed by native code.
- The Python MVP stays in the package as the reference backend and the fallback.

| Doc                                                                                                           | Owns                                                                                                |
| ------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------- |
| This doc                                                                                                      | C++ architecture, API, numerics, parallelism, packaging, test strategy                              |
| [Plan](../../.github/plans/plan-observation-conditioning-cpp-port.md)                                         | Scope, decisions, work breakdown, evaluation                                                        |
| [Algorithm notes](../../spatial_performance_primitives/observation_conditioning/amodal_reasoner_algorithm.md) | Math. It is not restated here.                                                                      |
| [implementation.md](../../spatial_performance_primitives/observation_conditioning/implementation.md)          | What the port drops from the original MVP                                                           |
| [OP design](../observation-processor-service.md)                                                              | Service modes, caching, gRPC. This doc only changes how the service builds and selects the library. |

## 2. Goals

- **G1. Native library.** The C++ library has no Python or Open3D dependency. It can be linked by the Tracker or any C++20 service.
- **G2. Aligned with `frustum_gaussian`.** It uses the `fg` naming, POD-struct and pointer + count batch conventions, takes `fg::FrustumObservation` as input, and uses the same build tooling.
- **G3. Drop-in Python API.** The OP and its tests run unchanged against the native backend (C3).
- **G4. Numerical parity with the cleaned MVP (D1, D4).** Per-object decisions are identical, and continuous outputs agree within the tolerances in §5.5.
- **G5. Faster.** The native backend is faster than the MVP and scales with cores and ISA, without oversubscribing a host process.
- **G6. Tested.** C++ line coverage ≥ 90%, Python ≥ 90%, a service harness, and benchmarks.

## 3. Non-Goals

- Algorithm changes or behavior fixes (I4–I6, I8, I9). These are follow-ups (D1). The I1–I3 and I7 cleanup is done in the MVP before the port (D4).
- GLB or mesh-file loading. The library takes vertex and index arrays (D2, option A). A C++ loader is a follow-up (option B).
- In-process Tracker integration itself. This doc only makes it possible.
- GPU (SYCL) bake or dynamic meshes. They are future work (C7).

## 4. Background / Context

The MVP (Python, Open3D 0.19, SciPy) is analyzed in [Plan → MVP](../../.github/plans/plan-observation-conditioning-cpp-port.md#mvp).

- **Cost.** `generate` costs about 0.7 ms plus about 37 µs per object, almost all Python and NumPy overhead. The bake costs 210 ms at 1080p with L=1.
- **Parity anchors** (C1). Open3D ray casting is Embree 4.3.3 with the ROBUST flag and `rtcIntersect1`. The truncated-normal moments come from SciPy's log-space algorithm.

## 5. Proposed Design

### 5.1 Package layout

The package moves to the `frustum_gaussian` layout with `git mv`, so history is kept:

```text
spatial_performance_primitives/observation_conditioning/
├── cpp/
│   ├── CMakeLists.txt              # options: OC_BUILD_TESTS, OC_BUILD_PYTHON, OC_NATIVE_ARCH,
│   │                               #   OC_EMBREE_SOURCE, OC_EMBREE_PREFIX, OC_CXX_STANDARD
│   ├── cmake/embree.cmake          # pinned Embree 4.3.3 source build (§5.7)
│   ├── cmake/embree/               # project that builds only that Embree (the OP image's stage)
│   ├── include/observation_conditioning/
│   │   ├── types.hpp               # CameraModel, MeshView, ConditionedDepth, DecisionTrace, options, Status
│   │   ├── constants.hpp           # inline constexpr mirror of constants.py
│   │   ├── device.hpp              # oc::Device (Embree device handle)
│   │   ├── scene_geometry.hpp      # oc::SceneGeometry (mesh → BVH, shareable)
│   │   ├── depth_map.hpp           # oc::DepthMap (bake, query, cast)
│   │   ├── amodal_reasoner.hpp     # oc::AmodalReasoner (condition)
│   │   └── export.hpp              # OC_API visibility macro
│   ├── src/                        # *.cpp; detail/: vec3, camera, embree, executor, map_lookup,
│   │                               #   stages (one function per MVP stage), truncnorm
│   ├── third_party/xsf/            # SciPy's erfcx, erfc, ndtr, log_ndtr (MIT, BSD-3-Clause; README)
│   ├── tests/                      # gtest: unit, stages, corpus regression, concurrency; support/
│   ├── python/                     # bindings.cpp: _observation_conditioning_cpp (pybind11);
│   │                               #   extension.map: exports PyInit only
│   └── benchmarks/                 # Google Benchmark (WP 4.8)
├── python/observation_conditioning/
│   ├── __init__.py                 # lazy exports, backend selection (§5.6)
│   ├── constants.py                # single source of tuning values (D4)
│   ├── amodal_reasoner.py          # MVP reference backend (cleaned)
│   ├── intersection_map.py         # MVP reference DepthMap
│   └── _native.py                  # drop-in wrappers around the extension
├── tests/                          # pytest: unit, parity (test_native*), backend selection,
│                                   #   regression, baseline tools
│   └── data/                       # mvp-original.ocb (baseline), truncnorm-grid.ocb (SciPy grid, §5.9)
├── conanfile.txt  pyproject.toml  Makefile  Dockerfile.test  tests/requirements.txt
└── README.md  AGENTS.md  implementation.md  amodal_reasoner_algorithm.md
```

The Python import root becomes `observation_conditioning/python`, as it already is for `fg`. The service Dockerfile, the root `Makefile` (`SPATIAL_PERFORMANCE_*`, `COMPLEXITY_SOURCES`) and the OP test `conftest.py` are updated to match.

### 5.2 Components

```mermaid
flowchart LR
  subgraph Callers
    OP[Observation Processor<br/>Python]
    TR[Tracker / C++ service<br/>future]
  end
  subgraph observation_conditioning
    PY[observation_conditioning<br/>Python package]
    REF[MVP reference<br/>numpy · open3d · scipy]
    NAT[_native.py wrappers]
    EXT[_observation_conditioning_cpp<br/>pybind11, embeds the core]
    CORE[observation_conditioning_core<br/>C++20 shared lib]
  end
  EMB[Embree 4.3.3<br/>static, hidden]
  TBB[oneTBB<br/>system]
  FG[frustum_gaussian<br/>types.hpp]
  OP --> PY
  PY -->|backend=python| REF
  PY -->|backend=native| NAT --> EXT --> CORE
  TR --> CORE
  CORE --> EMB
  CORE --> TBB
  CORE -. header only .-> FG
```

| C++ type             | Responsibility                                                                                                                                                                                                                                                                                                                                                                                                             | Lifetime and threading                                                                                                                                                                                            |
| -------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `oc::Device`         | Owns the `RTCDevice`. Config: max ISA (`auto` or `avx2` for parity), build threads.                                                                                                                                                                                                                                                                                                                                        | Shared via `shared_ptr`. `Device::default_instance()` is lazily created, thread-safe and never destroyed (a leaked `shared_ptr`), so no Embree thread is joined during static destruction or Python finalization. |
| `oc::SceneGeometry`  | Copies the mesh (float32 vertices, uint32 indices) into Embree's padded buffers, validates it, and builds the scene with Open3D's settings (`RTC_SCENE_FLAG_ROBUST`, filter functions from arguments, default build quality), committed eagerly with `rtcCommitScene` on the device threads. Open3D commits with a single-threaded `rtcJoinCommitScene`; the BVH layout does not change closest hits except at exact ties. | Immutable after construction. Shared by all `DepthMap`s of a scene (one BVH per mesh, where the MVP builds one per camera). Thread-safe queries.                                                                  |
| `oc::DepthMap`       | Bakes the per-pixel range (`t_hit`) and normal maps with L peeled layers. Provides `query` (world points → map lookups) and `cast` (arbitrary rays).                                                                                                                                                                                                                                                                       | Immutable after the bake. Thread-safe.                                                                                                                                                                            |
| `oc::AmodalReasoner` | Holds world-up and a `DepthMap`. `condition()` is the C++ form of `generate`.                                                                                                                                                                                                                                                                                                                                              | Immutable. `condition()` is `const`, re-entrant and allocation-free per object.                                                                                                                                   |

`Device` and `SceneGeometry` are shared through `shared_ptr` and are neither copyable nor movable; `DepthMap` and `AmodalReasoner` are move-only. All four use the pimpl idiom: public headers include no Embree or TBB header, and consumers need only `fg/types.hpp` and the standard library. Each `Impl` is defined in an internal header (`src/detail/`), so the library's own sources share it without exposing it.

The build compiles the sources once into an object library, then produces the shared `observation_conditioning_core` (the C++ product, hidden visibility, `OC_API` exports, Embree excluded) and a static archive. The tests link the archive for access to the `detail::` functions, and the Python extension embeds it (§5.7), so the wheel holds one self-contained module.

### 5.3 C++ API (namespace `oc`)

```cpp
namespace oc {

// --- inputs ---------------------------------------------------------------
struct MeshView {                        // world frame, static (AGENTS invariants 1–2)
    std::span<const float>    vertices;  // 3·V, xyz
    std::span<const uint32_t> indices;   // 3·T
};

struct CameraModel {
    std::array<double, 9>  K;            // 3×3 row-major pinhole (a 3×4 K is trimmed by the caller)
    std::array<double, 16> pose;         // 4×4 row-major camera→world (fg pose_mat layout); affine:
                                         // [A | t; 0 0 0 1], A may include the OP's camera scale
    uint32_t width = 0, height = 0;
    // Optional exact inverses (row-major). The bindings fill them from numpy
    // (np.linalg.inv); otherwise C++ computes them (adjugate K⁻¹ and [A⁻¹ | −A⁻¹t]).
    std::optional<std::array<double, 9>>  K_inv;
    std::optional<std::array<double, 16>> pose_inv;

    static CameraModel from_fg(const fg::Intrinsics&, const float pose_mat[16]);  // size from the intrinsics
};

struct DeviceOptions {
    std::string max_isa;                 // "" = best available; "avx2" for parity runs against Open3D
    int         build_threads = 0;       // Embree threads= (BVH build); 0 = all CPUs
};

struct DepthMapOptions {
    uint32_t  num_layers = 1;            // D4: default 1 (peeling kept)
    size_t    max_map_bytes = 0;         // 0 = unlimited; guard for W·H·L·16 B
};

struct ExecutionOptions {
    int    max_threads        = 0;       // 0 = TBB default; >0 runs in a tbb::task_arena (no oversubscription in a host)
    size_t parallel_threshold = 64;      // run condition() in parallel only for N ≥ threshold (as fg)
};

// --- outputs --------------------------------------------------------------
struct ConditionedDepth { double depth; double variance; };   // along ray; float64 as in the MVP

enum DecisionFlags : uint16_t {
    FREE_3D = 1 << 0, OCCLUDED = 1 << 1, WALL_VERTICAL = 1 << 2, WALL_SPECTRUM = 1 << 3,
    TOTAL_OCCLUSION = 1 << 4, WALL_DROPPED = 1 << 5,   // = Python DECISION_FLAGS
    EMPTY_INTERVAL = 1 << 6, UPDATED = 1 << 7,
};
struct DecisionTrace {                   // optional, per call (no instance state)
    uint16_t flags;
    // Same fields as the reference's trace["decisions"] (and the baseline's dec/* arrays),
    // so the parity test compares them one to one.
    double   signed_angle;                    // centroid-hit signed wall angle (deg)
    double   total_occ_fraction;              // blocked fraction of the 9-target column
    double   occlusion_pre, wall_pre;         // stage outputs (NaN or inf when absent)
    double   occlusion_post, wall_post;       // bounds after the total-occlusion override
    double   beta;                            // upper truncation bound (inf when no wall); selects the I13 tolerance
};

enum class Status : uint8_t { Ok, InvalidArgument, NonFiniteInput };

// --- classes --------------------------------------------------------------
class Device {
public:
    explicit Device(const DeviceOptions& = {});                    // throws
    static std::shared_ptr<Device> default_instance();            // leaked, never destroyed
};

class SceneGeometry {
public:
    static std::shared_ptr<const SceneGeometry> create(
        const MeshView&, std::shared_ptr<Device> = Device::default_instance());  // throws std::invalid_argument / std::runtime_error
    // origins: n·3, or 3 values when broadcast_origin; t_hit: n (inf = miss); normals: n·3 (0 = miss, as Open3D)
    void cast(const float* origins, bool broadcast_origin, const float* dirs, size_t n,
              float* t_hit, float* normals) const noexcept;
};

class DepthMap {
public:
    DepthMap(std::shared_ptr<const SceneGeometry>, const CameraModel&,
             const DepthMapOptions& = {}, const ExecutionOptions& = {});        // bakes; throws on invalid input
    // t_hit: n·L (inf = miss/out-of-frame); normals: n·L·3 (NaN = miss)
    void query(const double* world_xyz, size_t n, double* t_hit, double* normals) const noexcept;
    void cast(const float* origins, bool broadcast_origin, const float* dirs, size_t n,
              float* t_hit, float* normals) const noexcept;  // = geometry().cast(...)
    std::span<const float> t_hit_map()  const noexcept;  // H·W·L, C-order (y, x, layer)
    std::span<const float> normal_map() const noexcept;  // H·W·L·3
    uint32_t width() const noexcept; uint32_t height() const noexcept; uint32_t layers() const noexcept;
    const CameraModel& camera() const noexcept;
    const SceneGeometry& geometry() const noexcept;
};

class AmodalReasoner {
public:
    AmodalReasoner(std::shared_ptr<const SceneGeometry>, const CameraModel&,
                   const std::array<double, 3>& world_up,
                   const DepthMapOptions& = {}, const ExecutionOptions& = {});
    // obs: world-frame fg observations (after fg::transform_to_world). Only ray, Sigma,
    // depth_est and depth_hi are read; fg's mu (the centroid) is NOT used as the ray origin.
    // origins: optional n·3 per-row ray origins (nullptr = camera origin); used by the
    // Python binding to keep the MVP dict "mu" semantics.
    Status condition(const fg::FrustumObservation* obs, size_t n, ConditionedDepth* out,
                     DecisionTrace* trace = nullptr, const double* origins = nullptr) const noexcept;
    const DepthMap& depth_map() const noexcept;
    const std::array<double, 3>& world_up() const noexcept;
};

}  // namespace oc
```

**Design notes**

- **Error model.** Construction can fail (empty or out-of-range mesh, singular K, a singular pose or one whose bottom row is not `[0, 0, 0, 1]`, zero W×H, map over budget, Embree errors) and throws `std::invalid_argument` or `std::runtime_error`, as the Tracker code already does. The hot path is `noexcept` and returns `Status`:
  - Null pointers with n > 0 → `InvalidArgument`.
  - A non-finite or zero-length ray, a non-finite `depth_est`, `Sigma` or origin, or a NaN `depth_hi` → `NonFiniteInput`. The whole batch is validated first, so no output is written.
  - The MVP returned NaN in these cases, and the OP turned it into `ValueError`, so the service behavior does not change.
  - `depth_hi = ±inf` stays valid input, as in the MVP.
  - `n = 0` → `Ok`.
- **`fg` alignment** (C4). The library uses the `fg` input struct, row-major arrays and the `pose_mat` layout, and the pointer + count batch call with caller-allocated output. The only intentional difference is that outputs are float64, because the MVP returns float64 and parity requires it. It depends only on `fg`'s `types.hpp`; there is no link dependency.
- **Packet traversal** (`rtcIntersect8/16`, design §5.7) is not in the API yet. WP 4.8 measures it against the bake's `rtcIntersect1`, and the option is added only if the maps stay identical.
- **Shared BVH.** `SceneGeometry` lets N cameras of one scene share one BVH. The Python drop-in keeps one geometry per reasoner, as the MVP does. The service can opt in later through a `SceneGeometry` Python object without API breakage.

### 5.4 Algorithm mapping

`condition()` executes the cleaned MVP pipeline (Plan → MVP → Effective pipeline, minus I1 and I2) for each object, in a fixed order. There are no batched temporaries and no heap allocation. The MVP queries 10 probes but reads only 4 of them (the 2σ lower, top and centroid probes and the 2.1σ lower probe), and computes the spectrum also for objects the signed test already classified. C++ skips both, so an object needs 21 depth-map lookups at most (4 probes, 8 spectrum, 9 column) and one truncated-normal evaluation. Each MVP stage is one function in `src/detail/stages.hpp`, unit-tested on its own.

| MVP function                                                        | C++                                                                         | Notes                                                                                                                                                          |
| ------------------------------------------------------------------- | --------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `_build_orthonorm_frame`, `_deconstruct_cov`                        | `detail::ray_frame`, `detail::frame_variances`                              | The degenerate-axis fallback is kept (1e-6); only the diagonal of Λ is formed.                                                                                 |
| `_create_probe_points` (2.0σ, 2.1σ)                                 | `condition_one` (inline)                                                    | `e_v` is oriented to world-up.                                                                                                                                 |
| `DepthMap.populate`, `DepthMap.query`                               | `detail::pixel_ray`, `detail::pixel_index`, `detail::MapLookup`             | `pose_inv`, then K, the perspective divide, `std::nearbyint` (half-to-even) and the in-frame and `z > 0` checks; shared by `DepthMap::query` and the reasoner. |
| `_get_free_3d_mask`                                                 | `detail::free_3d`                                                           | Lower probe, layer 0.                                                                                                                                          |
| `_get_occlusion_depth` (naive)                                      | `detail::naive_occlusion`                                                   | `std::fmin` skips NaN.                                                                                                                                         |
| `_signed_wall_angle`, `_wall_spectrum`, `_get_wall_depth` (cleaned) | `detail::signed_wall_angle`, `detail::wall_spectrum`                        | Signed band [75°, 115°) (fires on back-facing hits only, I5); 8-ray spectrum with unsigned 75°, 0.1 m rise and NumPy's pairwise sum.                           |
| `_total_occlusion`                                                  | `detail::total_occlusion`                                                   | 9 targets; frac ≥ 0.9; 0.1 m margin.                                                                                                                           |
| `_update_depth_gaussian` + `truncnorm.stats`                        | `detail::update_depth`, `detail::truncated_moments`, `detail::truncnorm_mv` | Port of SciPy's algorithm (§5.5); the crossed-bounds midpoint lives in `truncated_moments`.                                                                    |

The constants come from `constants.hpp`, which mirrors `constants.py` one-to-one; a C++ test parses `constants.py` and the Python `DECISION_FLAGS` and compares them.

### 5.5 Numerics and parity contract

- **Dtype-faithful.** Each expression is evaluated at the precision NumPy uses for it under NEP 50 promotion: float32 where the MVP is float32 (for example `ray * depth_est` in the centroid, the normalized ray `e1`, peeling arithmetic, ray-cast inputs), float64 elsewhere. The casts to float32 happen at the same points as in the MVP.
- **Not bit-faithful to NumPy.** The MVP's float64 `@` products (Λ = FᵀΣF, `query`'s pose and K products, the bake's pixel rays) run through OpenBLAS, which picks an FMA or non-FMA kernel per CPU, and NumPy dispatches some float64 math to AVX-512 on Xeon. The MVP's own results therefore change in the last bits from host to host (2.6e-10 on `out/var` with a non-FMA kernel), and C++ does not try to match them bit for bit. Float32 casts absorb most of the difference before ray casting; the rest is covered by decision-exact comparison plus tolerances.
- **Compiler flags.** `-fno-fast-math -ffp-contract=off`, and no `-march=native` by default, so the C++ results are the same for every compiler and host. The ISA comes only from Embree's runtime dispatch.
- **NaN semantics.** `np.fmin` skips NaN (`std::fmin`); `np.maximum` propagates it (write `std::max(v, 0.0)` with `v` first, or an explicit `isnan` check). Pixel bounds are tested on the rounded double before any integer conversion (NumPy's `astype(int)` of NaN or ±inf yields `INT64_MIN`, which fails the bounds).
- **Ray casting** (C1). Embree 4.3.3, `RTC_SCENE_FLAG_ROBUST`, `tnear=0`, `tfar=inf`, `rtcIntersect1`, and normals = `Ng · (1.f / std::sqrt(Ng·Ng))` in float, exactly as Open3D writes them (a multiply by the reciprocal, not a division). Ng is Embree's CCW normal `(v1 − v0) × (v2 − v0)`.
  - Miss conventions: `cast` returns 0 normals; the bake and `query` return NaN normals and inf `t_hit`.
  - Peeling uses the float32 nudge `t_total + 1e-4`, as in `_peel_rays`.
- **Truncated normal** (`detail::truncnorm_mv`) ports `scipy.stats.truncnorm.stats(moments="mv")` operation by operation. The executable specification is `tests/oc_corpus/truncnorm_spec.py`:
  - NaN unless `a < b`, `scale > 0` and `loc == loc` (SciPy's argument check).
  - The log mass uses the left (`b ≤ 0`), right (`a > 0`, by symmetry) and central (`log1p(−ndtr(a) − ndtr(−b))`) cases. `_log_diff(p, q)` is the real part of SciPy's complex `logsumexp`: `log(hypot(1 − e, e·sin π)) + p`, `e = exp(q − p)`.
  - `log_ndtr(x)` is `log(erfcx(−x/√2)/2) − x²/2` for x < −1, otherwise `log1p(−erfc(x/√2)/2)`. It uses SciPy's primitives: the Faddeeva `erfcx` (MIT, vendored, listed in the third-party inventory) and Cephes `ndtr`.
  - `pA`, `pB` are `exp((−x²/2 − log√(2π)) − log_mass)`, 0 at ±inf. `mu = pA − pB`, `mu2 = 1 + (pA(a−mu) + (−pB)(b−mu))` with zero-probability terms dropped. The outputs are `mu·scale + loc` and `(mu2·scale)·scale`.
  - The MVP's empty-interval fallback (midpoint, inflated variance) is kept.
  - It is validated against SciPy on a dense grid with ±inf, tails to |x| = 1e3 and narrow intervals. The specification already meets rtol 1e-12 there (96% bit-equal, max 2.7e-14). Replacing `erfcx` by `log(std::erfc)` plus an asymptotic series does not: 3e-11 at β = −8, 3e-7 at β = −40.
  - The formula itself is inaccurate for β ≪ 0 (I13): off by 1.7e-5 at β = −100 and negative at −1000. The port keeps it (D1); the fix is a follow-up for both implementations.
- **Tolerances** (Phase 4 confirms them, Phase 5 reports them):

| Quantity                  | Target                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| ------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Per-object decision flags | Identical. A flip fails the test and is investigated with the trace: the stored `signed_angle`, `total_occ_fraction` and pre/post bounds show which threshold it crossed. The corpus margins that the baseline records are far above ULP noise (signed angle ≥ 8.5e-5° from the band edges in `wall_angle_sweep`, wall-drop ≥ 7 cm, whole column counts). The free-3D, occlusion, spectrum-rise and pixel-rounding margins are not traced, so no automatic margin exemption is made. |
| `updated_depth`           | rtol 1e-6, atol 1e-9 when the decisions match                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| `updated_var`             | rtol 1e-6, atol 1e-9 when the decisions match and β ≥ −100. Below that the variance is ill-conditioned (I13): the difference is reported, not gated, until the I13 fix.                                                                                                                                                                                                                                                                                                              |
| `t_hit` maps vs Open3D    | ≤ 4 float32 ULP, with ≥ 99.99% of pixels exactly equal                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `truncnorm_mv` vs SciPy   | rtol 1e-12                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |

- **Inverse matrices.** NumPy's `inv` (OpenBLAS LAPACK) and Eigen's differ by ULPs. Ray directions and pixel rounding depend on them, so the binding passes `K_inv` and `pose_inv` from NumPy, which removes one source of difference. The matrix products that follow still differ (see _Not bit-faithful_). Standalone C++ computes the inverses itself and is checked with tolerance only.
- **Precision of origins.** The OP contract is a float64 camera origin `mu` and float32 for the other fields; the binding keeps that mix. Other dtype mixes (for example a float32 `mu` in library tests) are converted at the boundary and compared with the same tolerances.

### 5.6 Python package and drop-in

- **Backend selection.** `observation_conditioning.AmodalReasoner` and `observation_conditioning.DepthMap` resolve lazily to `_native` or to the reference classes.
  - The env var `OBSERVATION_CONDITIONING_BACKEND` takes `auto` (default: native if importable, else reference with a single warning), `native` (an import error is fatal) or `python`.
  - `observation_conditioning.backend()` reports the active backend.
  - Open3D is still not imported at package import (AGENTS invariant 8).
- **Wrappers in `_native.py`.** They are plain Python classes holding the native object, so `patch.object` works (C3). They keep the MVP constructor signatures, attributes, shapes and dtypes, and import neither Open3D nor SciPy:
  - `AmodalReasoner(mesh, rwc_z_up, camera_intrinsics, camera_extrinsics, width, height, num_layers=1)`.
    - `mesh` is duck-typed: an Open3D tensor mesh (`vertex.positions`, `triangle.indices`), a `SceneGeometry`, or a `(vertices, indices)` pair (`_native.scene_geometry`).
    - It builds one C++ reasoner, so the map is baked once; `depth_map` is a `DepthMap` wrapper over the reasoner's own map.
    - `generate(gaus_rays)` returns `(depth, var)` as float64 arrays of shape `(N,)`, with the GIL released. It reads `ray`, `Sigma`, `depth_est`, `depth_hi` (converted to float32, as `fg` produces them) and `mu` (float64, broadcast to `(N, 3)`) as the per-row ray origins.
    - `depth_map`, `rwc_z_up`, `mesh`, `debug`/`trace` are kept. With `debug = True`, `trace["decisions"]` holds the per-call `DecisionTrace` as arrays with the reference's keys, and `trace["beta"]` the truncation bound, not the MVP's geometry dumps.
  - `DepthMap(camera_intrinsics, camera_extrinsics, mesh, width, height, num_layers=1)` builds the BVH at construction and bakes in the explicit `populate()` (once; the camera and mesh are fixed).
    - `query()` returns float64 arrays; before `populate()` it returns misses, as the MVP.
    - `cast_np(dir_vecs, origin=None)` takes `(..., 3)` directions and returns `(normals, t_hit)` as float32, with 0 normals on a miss. It needs no bake (`SceneGeometry::cast`).
    - `t_hit_map` and `normal_map` are zero-copy, read-only NumPy views that keep the native object alive. Their shapes are `(H, W)` and `(H, W, 3)` when L = 1, otherwise `(H, W, L)` and `(H, W, L, 3)`.
  - The camera goes in as K (a 3×4 K must have a zero last column), the pose and NumPy's inverses of both (§5.5).
- **Affine camera poses.** The OP's `pose_mat` is `[R | t] · diag(scale, 1)` for a camera `scale`, which the MVP handles consistently (the bake uses the pose, `query` its NumPy inverse). The C++ therefore accepts any invertible affine pose, not only rigid ones; the fuzz parity test covers scaled poses.
- **Exceptions.** `std::invalid_argument` and `Status::{InvalidArgument, NonFiniteInput}` become `ValueError` (the MVP returned NaN there, which the OP already turns into `ValueError`); `std::runtime_error` becomes `RuntimeError`. Wrong argument dtypes on the extension itself raise `TypeError`; the wrappers convert first.
- **Service changes (WP 4.7).** There are no logic changes. Rollback is `OBSERVATION_CONDITIONING_BACKEND=python`.
  - The OP image builds the wheel in its builder stage (Embree in its own cached stage, §5.7), checks that the native backend loads, and installs the wheel into `/opt/venv`. The package sources are no longer copied into `/app`.
  - The image sets `OBSERVATION_CONDITIONING_BACKEND=native`: it always has the extension, so a broken one must not fall back silently.
  - `server.main()` resolves and logs the backend (`conditioning_backend()`) before it serves. An unavailable required backend or an invalid value stops the service at startup; otherwise the `ImportError` would end the readiness worker at the first cache warm and leave the service `NOT_SERVING`.
  - `DEFAULT_NUM_LAYERS = 1` (D4) already came with WP 4.2.

### 5.7 Parallelism, HW scaling, build and packaging

- **Bake.**
  - `tbb::parallel_for` runs over `blocked_range2d` tiles of 16×16 pixels. Pixel→ray generation is fused into the tile loop, so there are no H×W×3 float64 temporaries and no retained pixel grid.
  - Output is written directly into C-order maps.
  - Packet traversal (`rtcIntersect8/16` over coherent 4×2 or 4×4 pixel packets) is evaluated in WP 4.8. It becomes an option, and later the default, only if the corpus maps stay identical to `rtcIntersect1` (C7); until then every pixel uses `rtcIntersect1`, as Open3D does.
- **`condition()`.** It runs serially below `parallel_threshold` and with TBB `parallel_for` above it. It writes no shared state and does no per-object heap allocation. The bindings release the GIL, so the 4 gRPC workers run concurrently.
- **Threading runtime, decided (D8): oneTBB.** This is the same runtime as `fg`. The Tracker and robot_vision use OpenMP today; they move to oneTBB in follow-ups, so the end state has one runtime per process. The follow-ups are ordered so a mixed TBB + OpenMP Tracker process never ships (§8).
- **No oversubscription.** With `ExecutionOptions::max_threads > 0`, the bake and `condition()` run in a `tbb::task_arena`. `Device` takes Embree `threads=` for the BVH build.
- **Intel HW hooks** (C7):
  - Embree is built with SSE4.2, AVX, AVX2 and AVX-512 kernels and dispatches at runtime, so Xeon uses AVX-512. Open3D 0.19's Linux x86 build has AVX and AVX2 only (verified in its `embree.cmake`). `Device` accepts `isa=avx2` for parity runs.
  - icpx multi-ISA builds (`-ax`) are possible; the CMake adds `-fp-model=precise` for IntelLLVM, whose default floating-point model is fast (not exercised in CI yet).
  - Hybrid P/E-core placement is a documented extension point: `ExecutionOptions` can grow oneTBB core-type constraints. It is not implemented in this ticket.
- **Embree sourcing (C5), decided (D5).** `cmake/embree.cmake` does an `ExternalProject` build of the pinned 4.3.3 release tarball (Open3D's URL and SHA256) as a **static, PIC, `EMBREE_TASKING_SYSTEM=INTERNAL`** library with only triangle geometry. This is the Open3D configuration plus SSE4.2 and AVX-512.
  - It takes about 3 minutes on 8 cores (GCC 12 or 13) and is cached in the build directory. `OC_EMBREE_URL` accepts a local tarball for offline builds. CMake 4 needs `CMAKE_POLICY_VERSION_MINIMUM=3.5` for Embree's own CMake, which the module passes.
  - The ten static libraries reference each other and are linked as one rescanned group (`$<LINK_GROUP:RESCAN,…>`, CMake ≥ 3.24).
  - It is linked privately with `-Wl,--exclude-libs,ALL` and hidden visibility, so it cannot clash with Open3D's own static Embree in the same Python process.
  - It does not bring a second TBB. Conan's `embree/4.3.3` forces TBB tasking and pulls in conan's `onetbb/2021.12`, next to the system `libtbb12` that `fg` uses: two different builds with the same soname in one process.
  - `OC_EMBREE_SOURCE=SYSTEM` (for example Ubuntu 24.04's `libembree-dev` 4.3.0) is allowed for local development only, and parity is not guaranteed with it.
  - `OC_EMBREE_PREFIX` links a prebuilt copy instead: `cmake/embree/` is a project that builds only this Embree, from the same module and so with the same options. The OP image builds it in its own Docker stage (`scenescape-observation-conditioning-embree`, about 3.5 minutes), which stays cached until `cpp/cmake/` changes; the wheel build then takes about 10 seconds. That stage downloads the tarball with `curl` (CMake still checks the SHA256), so the URL appears in the image's upstream-dependency list (`make upstream-deps`).
- **Other dependencies.**
  - TBB: system oneTBB, the same as `fg` (`libtbb12` is already in the OP runtime image).
  - No Eigen: the only linear algebra is the adjugate inverse of K and of the pose's 3×3 block (`src/camera.cpp`).
  - SciPy's normal-distribution primitives, vendored from xsf (`third_party/xsf/`: Faddeeva `erfcx` under MIT, Cephes `erfc`/`ndtr` and xsf `log_ndtr` under BSD-3-Clause), so the truncated-normal moments match SciPy (§5.5).
  - pybind11 3.0.4 and scikit-build-core 1.1.2 (pinned as in `fg`).
  - gtest and Google Benchmark, for tests only: Debian packages in the test container, conan elsewhere.
- **C++ standard.** C++20, set by the `OC_CXX_STANDARD` cache variable (default 20), the same as `fg`, the Tracker and robot_vision. C++23 (`std::expected`, `std::mdspan`) is revisited when common-base moves to GCC 14. The OP runtime ships GCC 12's `libstdc++`, so a GCC 14 build would not load there.
- **Toolchain.** GCC ≥ 12.2 (common-base) and GCC 13/14. The wheel is built for the image interpreter (Python 3.11).
- **Python packaging.** `pyproject.toml` builds the wheel with scikit-build-core (`make build-python`). The extension links the static archive, so the wheel holds one module and no separate core library; a linker version script exports only `PyInit__observation_conditioning_cpp`, which keeps the bundled Embree hidden next to Open3D's. It depends on `libtbb12` and the C++ runtime only, and is about 29 MB stripped (mostly Embree's four ISA kernel sets). Development builds (`make build-cpp`, `OC_BUILD_PYTHON=ON`) put the module next to the package sources, as `fg` does; the ABI tag in its name keeps the local and container builds apart.
- **CMake install** (WP 4.8). It will export `observation_conditioningConfig.cmake` with the target `oc::observation_conditioning` (already the alias in the build tree), for the Tracker.

### 5.8 Threading model

**Principle:** construct once, then share immutable objects. All parallelism lives inside a library call. When a call returns, no library work is still running and no library thread holds a reference to caller memory.

#### Threads involved

| Thread kind              | Created by                                                                                                                                                                                                      | Lifetime                                                                                               | Runs                                                                                                    |
| ------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------- |
| **Caller threads**       | The host. OP: 4 gRPC `ThreadPoolExecutor` workers (requests) plus the `readiness-monitor` daemon thread (`SceneProvider.warm()`, which builds reasoners). Tracker (future): one worker `std::thread` per scope. | Host-defined                                                                                           | Every API call. Serial work runs here; a caller thread also participates in its own TBB `parallel_for`. |
| **TBB worker pool**      | oneTBB, lazily on the first parallel algorithm. Process-global and shared with `fg` (the same `libtbb12`).                                                                                                      | Until process exit. Workers sleep when idle after a short spin.                                        | `parallel_for` bodies: bake tiles, and `condition()` objects when N ≥ threshold.                        |
| **Embree build threads** | The `oc::Device` (internal tasking, D5). They are not TBB threads.                                                                                                                                              | Until the device is released. The default device lives for the whole process; threads sleep when idle. | The BVH build inside `rtcCommitScene`, in `SceneGeometry::create` only.                                 |

The pool sizes default to the CPUs in the process affinity mask. CPU quotas (for example `docker --cpus`) may not be reflected, so hosts with quotas set `ExecutionOptions::max_threads` and the `Device` `threads=` setting.

#### What runs in parallel

| Call                                | Parallel work                                                                                                                                                                                                    | Synchronization                                                                                                       |
| ----------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| `SceneGeometry::create`             | The BVH build runs on the Embree build threads while the caller blocks. The commit is **eager**, in the factory. Open3D commits lazily on the first query instead, which concurrent first queries could race on. | Returns after the commit completes. The geometry is immutable from then on.                                           |
| `DepthMap` constructor (bake)       | `parallel_for` over 16×16 pixel tiles. Each tile generates its rays, calls `rtcIntersect1` per pixel (peeling layers sequentially per pixel), and writes its own pixels' map slots.                              | No locks or atomics: tiles write disjoint memory. The only barrier is the implicit join at the end of `parallel_for`. |
| `AmodalReasoner::condition`         | N < `parallel_threshold` (64): serial on the caller thread, which is typical. N ≥ 64: `parallel_for` over objects, each reading the immutable map and writing only `out[i]` and `trace[i]`.                      | No locks or atomics. There is an implicit join; the output is complete on return.                                     |
| `DepthMap::query`, `DepthMap::cast` | Serial on the caller thread. N is the number of detections, and each lookup or ray is µs-scale.                                                                                                                  | Read-only.                                                                                                            |

**Concurrent calls.** Any number of caller threads may call `condition`, `query` and `cast` on the same or different objects at once. They only read immutable data. Committed Embree scenes are safe for concurrent `rtcIntersect1`. Parallel parts of concurrent calls share the single TBB pool, so the total thread count stays at about the pool size plus the callers; it does not multiply as OpenMP teams would.

#### Shared resources and ownership

| Resource                                             | Shared by                                  | Mutability                           | Protection                                                                                                                                                           |
| ---------------------------------------------------- | ------------------------------------------ | ------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `oc::Device` (`RTCDevice`, build threads)            | All geometries                             | Internal only (the Embree scheduler) | `shared_ptr`. `default_instance()` is a function-local static (thread-safe initialization) that is intentionally leaked, so process exit never joins Embree threads. |
| `SceneGeometry` (owned vertex and index copies, BVH) | All `DepthMap`s of a mesh                  | Immutable after `create`             | `shared_ptr<const>` with an atomic reference count. The last owner frees it.                                                                                         |
| `DepthMap` maps (`t_hit`, normals)                   | All callers of a reasoner, and NumPy views | Immutable after the bake             | Read-only. NumPy views hold a reference to the owner, so they can outlive the Python wrapper.                                                                        |
| `AmodalReasoner` (world-up, options)                 | All callers                                | Immutable                            | No member state is written after construction. The decision trace is per call (I9 avoided).                                                                          |
| `tbb::task_arena` (only when `max_threads > 0`)      | All calls on that object                   | TBB-internal                         | It is owned by the object and is thread-safe to `execute()` from many threads.                                                                                       |
| TBB worker pool                                      | `oc`, `fg`, and later the Tracker (D8)     | TBB-internal                         | Global work-stealing scheduler.                                                                                                                                      |

**Publication and replacement.** Objects are fully built before the caller publishes them. The OP publishes under `SceneProvider._lock` when it swaps in a new snapshot, which gives the required happens-before ordering. When a mesh or camera changes, a new reasoner is built on the `readiness-monitor` thread while requests keep using the old one. In-flight calls hold references (the Python reference count, or `shared_ptr`), so the old object is freed only after its last call returns. There is no use-after-free and no lock on the request path.

#### Python and the GIL

The bindings convert inputs to contiguous arrays and allocate outputs **while holding the GIL**. They then release it (`py::gil_scoped_release`) for the compute and reacquire it to return. Released-GIL code touches no Python objects. During a request, the 4 gRPC workers therefore run truly concurrently, and a bake on `readiness-monitor` does not block them.

#### Errors, cancellation and determinism

- The hot path is `noexcept`, so no exception crosses a parallel region. Embree can fail only while creating and committing the scene, which runs on the caller thread; `rtcGetDeviceError` is checked there and turned into `std::runtime_error`. Queries (`rtcIntersect1`) on a committed scene cannot fail, so the bake and `condition()` bodies never throw.
- No reductions are done across threads. Each output element is computed by exactly one thread with a fixed operation order, so **results are bit-identical regardless of thread count or scheduling**. Parity and regression tests depend on this, and a test asserts it.
- **Not fork-safe after first use.** The TBB and Embree threads don't survive `fork()`. Hosts must not fork after creating library objects; the OP does not fork.

#### Contention scenarios

- **Requests during a bake** (OP refresh): bake tiles and the requests' parallel parts share the pool fairly. If warm-up must not affect request latency, give the bake `max_threads` (its own arena), and cap the `Device` build threads.
- **Many-camera warm-up:** building reasoners sequentially on one thread, each with a parallel bake, saturates the machine without oversubscribing it. Sharing one `SceneGeometry` per mesh avoids repeated BVH builds.
- **Tracker (after D8):** per-scope worker threads call `condition()`. Small batches stay serial on the worker; large ones join the shared pool, the same pool as the migrated robot_vision loops. That gives one scheduler per process, and hybrid-core or NUMA constraints can be applied per arena.

### 5.9 Test architecture

| Layer                    | Content                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              | Gate                                                                                                                                                                |
| ------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Frozen baselines**     | A generator builds the scenario corpus. Synthetic meshes as code: floor, occluder, wall, occluder-face wall, full column, slope, degenerate up-ray, 3×4 K, behind and out of frame, peeled, mixed winding. Plus the rolling-terrain GLB, converted to arrays. Seeded random and threshold-edge observations. It stores mesh, camera, inputs, outputs, decisions and map samples in a small `.ocb` container: named typed arrays, written in Python, read by a test-only C++ reader.                                                                                                                                  | `mvp-original.ocb` comes from commit `5cc7f08a8`. The cleaned MVP reproduces it bit-exactly (the baseline also stores the decisions), so it is the single baseline. |
| **C++ unit (gtest)**     | Camera math and rounding; bake, peel, query, cast and miss conventions; each pipeline stage; `truncnorm_mv` against a SciPy grid fixture; errors (empty, invalid indices, singular K, zero size, budget, null pointers, non-finite input); concurrency (many threads compared to serial); determinism (bit-identical output for 1 and P threads); the TBB path (N ≥ threshold); `max_threads` arena; constants.                                                                                                                                                                                                      | Line ≥ 90%, branch ≥ 50% (gcovr, as in `fg`; `make coverage-cpp`, with `-fprofile-update=atomic` because TBB threads update the counters)                           |
| **C++ regression**       | Every corpus scenario read directly from `mvp-original.ocb` (scenario parameters are stored as `info/*` arrays, so the reader needs no JSON): depth maps, `query` and `cast` against Open3D on an `avx2`-capped device; `condition()` against `generate` (decisions, outputs, trace). A test checks that the shared library exports no Embree symbol.                                                                                                                                                                                                                                                                | §5.5 tolerances                                                                                                                                                     |
| **Python unit**          | `test_native.py`: wrapper API, dtypes and shapes, `t_hit_map` view lifetime, `patch.object`, error mapping, GIL release and concurrent calls, the compiled constants and flags. `test_backend.py`: backend selection, and that the package import loads neither backend and the native one neither Open3D nor SciPy.                                                                                                                                                                                                                                                                                                 | ≥ 90% over both backends (pytest-cov, `make coverage-python`)                                                                                                       |
| **Python parity**        | `test_native_parity.py`: native vs `mvp-original.ocb` on the corpus, and native vs the reference on seeded fuzz scenes (random cameras, scaled poses, 3×4 K, two layers), in one process with Open3D's Embree; decision-exact, then the §5.5 tolerances (`oc_corpus/parity.py`). The existing library and OP unit suites run once per backend (`make test-python`, `make test-service`).                                                                                                                                                                                                                             | §5.5 tolerances                                                                                                                                                     |
| **Service harness (D3)** | `tests/sscape_tests/observation_processor/test_conditioning_harness.py`. In-process gRPC: `create_server(ObservationProcessorServicer(provider))` on an ephemeral port, once per backend (the provider's reasoner class is set through the package export). The terrain GLB from the media root, real `fg` projection and the dataset's person detections: 9 requests of 16 detections, FULL, AUTO and FRUSTUM_ONLY with `project_to_map`, on both dataset cameras and on a scaled camera (affine pose). The responses are compared field by field; 4 concurrent workers reproduce the sequential responses exactly. | Statuses and depth sources identical; numbers within §5.5                                                                                                           |
| **Performance**          | Google Benchmark: bake {720p, 1080p, 4K} × L {1, 4} × {toy, terrain} × traversal; `condition` N ∈ {1, 16, 64, 256, 1024} × threads. A Python script compares the backends through the public API, plus the harness's per-request latency.                                                                                                                                                                                                                                                                                                                                                                            | Reported in Plan → Evaluation                                                                                                                                       |

#### Test environments (reproducibility)

| Environment                        | Used for                                                                                                                                                                                         | Definition                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| ---------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Python venv, pinned**            | Library Python unit, parity and regression tests; baseline and fixture generation; the Python backend benchmark                                                                                  | `tests/requirements.txt` in the package. Pinned to the OP runtime versions: `numpy==2.2.6`, `scipy==1.17.1`, `open3d-cpu==0.19.0`, plus `pytest` and `pytest-cov`. Created by `make venv` (gitignored `.venv`), with the pinned extension build tools. The test targets use the development build of the extension; `make build-python` installs the wheel. Baseline metadata records the interpreter and package versions and the numerics settings.                                                                                                                                                                                                 |
| **Repo test venv** (`tests/.venv`) | The OP unit suites per backend, and the service harness (`make run_sscape_unit_suite`)                                                                                                           | Existing `tests/requirements.txt` (already pins open3d 0.19.0 and scipy 1.17.1). `make setup-pytest` builds the extension in place for the venv interpreter (`make build-extension`: Release, no gtest) with a stamp file, following the robot_vision `RV_BUILD_STAMP` pattern; an installed wheel would be shadowed, because the unit suite imports the package from its sources. `make run_sscape_unit_suite` runs everything with the native backend, then the OP and library suites again with `OBSERVATION_CONDITIONING_BACKEND=python`.                                                                                                         |
| **Dedicated test container**       | Everything that needs system dependencies: the C++ build with the pinned Embree source build, gtest, gcovr coverage, Google Benchmark, and the authoritative Python 3.11 parity and harness runs | `Dockerfile.test` in the package. It is based on `intel/scenescape-common-base` (Debian 12, GCC 12.2, Python 3.11, the same as the OP builder), adds the system TBB, gtest and Google Benchmark (Debian packages) and the Open3D runtime libraries, plus the package's pinned Python requirements (including `scikit-build-core` and `pybind11`) and `gcovr` in `/opt/venv`, and is built through the package `Makefile` (`make test-container`, `make test-in-container`). The CI workflow (D6) uses the same image. The local machine has no Python 3.11, so the container is the reference environment. The local venv is for fast iteration only. |

**Reference numerics.** NumPy's float64 `@` uses an OpenBLAS kernel chosen per CPU, and NumPy dispatches some float64 math to AVX-512, so the MVP's last bits depend on the host. The package `Makefile` runs the bit-exact baseline checks (`OC_BASELINE_STRICT=1`, as in `make test-in-container`) and the baseline generator with `OPENBLAS_CORETYPE=Haswell`, `OPENBLAS_NUM_THREADS=1` and NumPy's AVX-512 paths disabled; both refuse to run without them. That makes the reference identical on every x86-64-v3 host (CI runners, Xeon). Tolerant mode (rtol 1e-9 on float64) covers unpinned local runs. Benchmarks never use these settings, so the MVP is measured at its real speed.

Performance runs record the host CPU, core count, ISA, the container image digest and the library versions next to every number in Plan → Evaluation.

## 6. Alternatives Considered

| Alternative                                      | Why not                                                                       |
| ------------------------------------------------ | ----------------------------------------------------------------------------- |
| Link Open3D C++                                  | Large dependency for one class; heavy build; Open3D in the Tracker            |
| Custom BVH, or nanort / tinybvh                  | Parity risk at triangle edges vs Embree; no Intel ISA tuning                  |
| Conan `embree/4.3.3`                             | Forces TBB tasking and conan `onetbb` (a second TBB in the process, see §5.7) |
| Embree 3 (bookworm apt)                          | Different API and not Open3D's version, so no parity                          |
| Vectorize NumPy and keep Python                  | `generate` stays overhead-bound and is not linkable from C++ (G1)             |
| Pybind class as the public type                  | `patch.object` on instances fails, which breaks OP tests (C3)                 |
| Approximate truncated normal (naive closed form) | NaN in the tails (β ≪ 0), no SciPy parity                                     |

## 7. Risks and Mitigations

- **Discrete decision flips** from ULP differences → decision trace, margin-aware assertions, NumPy-supplied inverses, dtype-faithful code (§5.5).
- **ISA-dependent results** (AVX-512 vs AVX2) → `isa=avx2` for parity runs; the corpus keeps away from triangle edges; report any cross-ISA differences in Evaluation.
- **Two Embree copies in one process** (Open3D's and ours) → static, hidden and `--exclude-libs`. A test imports both and casts with both.
- **Host-dependent reference** (OpenBLAS kernel, NumPy SIMD dispatch) → reference numerics for the bit-exact checks; decision-exact plus tolerance for C++ parity (§5.5, §5.9).
- **Ill-conditioned truncated-normal tail** (I13) → SciPy's primitives (Faddeeva `erfcx`, Cephes `ndtr`) so the port tracks SciPy closely; a conditioning-aware `updated_var` gate; `total_occlusion_deep` in the corpus; the formula fix is a follow-up.
- **Provenance checks need git history** → CI checks out with full history (`fetch-depth: 0`), otherwise `test_baseline_records_its_provenance` skips and the generator refuses to run.
- **Embree build time and source availability** → its own cached Docker stage (`OC_EMBREE_PREFIX`, §5.7); a pinned tarball with SHA256, listed by `make upstream-deps`; add it to the third-party sources image and the license inventory.
- **Packet traversal differs from `rtcIntersect1`** → it stays off unless proven identical.
- **The baseline is only as good as the corpus** → each branch is tied to a named scenario; coverage reports the branches the corpus reaches.
- **Layout move breaks paths** → one mechanical commit that updates every reference, with the full unit suite green before any logic change.

## 8. Rollout / Migration Plan

1. Freeze the baseline, move the layout, clean up the MVP (D4). These are behavior-neutral commits.
2. C++ core, bindings and tests. The OP image builds the wheel, and the default backend is `auto`, so native is used.
3. Rollback is `OBSERVATION_CONDITIONING_BACKEND=python`. The MVP stays importable until a follow-up removes it, together with SciPy (open3d stays for GLB loading, D2).
4. Follow-ups: the C++ GLB loader (option B), the behavior fixes (D1), and the authors' plan for the removed parts (implementation.md).
5. Threading follow-ups (D8). The order is required:
   1. **Migrate the Tracker from OpenMP to oneTBB.** That covers 3 loops and replacing `ScopedOpenMpThreadLimit` with a `task_arena`. TBB is packaged through conan or Debian (pick one), and the change is validated with tracker evaluation and the performance-degradation workflow.
   2. **Migrate robot_vision from OpenMP to oneTBB** (8 loops). This should ideally happen **after the Controller is deprecated** (planned for 2027.0). It then avoids Controller-only work: adding TBB to the Controller image, and the TBB soname clash with Open3D's bundled copy in the Controller process.
   3. **In-process `oc`/`fg` integration into the Tracker.** It comes only after steps 1 and 2. Until then, `oc` runs only in the OP.

## 9. Testing & Monitoring

See §5.9. The OP's existing request metrics capture end-to-end latency. Nothing new is needed at runtime. The service logs the active backend once at startup.

## 10. Open Questions

1. ~~Embree sourcing~~ → resolved: source build (D5).
2. ~~CI~~ → resolved: a path-filtered workflow is included (D6).
3. ~~Xeon host~~ → resolved: Phase 5 includes a Xeon (AVX-512) run (D7).
4. ~~Threading runtime~~ → resolved: oneTBB now, with the Tracker and robot_vision migrating in follow-ups (D8, §8).

## 11. References

- ITEP-98737 (this story), ITEP-98710 (epic)
- [Open3D v0.19.0 `RaycastingScene.cpp`](https://github.com/isl-org/Open3D/blob/v0.19.0/cpp/open3d/t/geometry/RaycastingScene.cpp), [Open3D `embree.cmake`](https://github.com/isl-org/Open3D/blob/v0.19.0/3rdparty/embree/embree.cmake)
- SciPy 1.17 `scipy/stats/_continuous_distns.py` (`truncnorm_gen._stats`, `_log_gauss_mass`)
- [Embree 4 API](https://github.com/RenderKit/embree/blob/v4.3.3/doc/src/api.md)
