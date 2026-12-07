// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

// _observation_conditioning_cpp: the oc:: API on NumPy arrays (design §5.6, §5.8). The MVP-shaped
// wrappers live in observation_conditioning/_native.py, which also converts dtypes: arrays here
// must already have the documented dtype (only safe casts are accepted) and are made C-contiguous
// when needed. Shapes are validated and outputs allocated while holding the GIL; every C++ call
// (BVH build, bake, query, cast, condition) runs without it.

#include <pybind11/numpy.h>
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <initializer_list>
#include <memory>
#include <optional>
#include <span>
#include <string>
#include <utility>
#include <vector>

#include "observation_conditioning/amodal_reasoner.hpp"
#include "observation_conditioning/constants.hpp"
#include "observation_conditioning/depth_map.hpp"
#include "observation_conditioning/device.hpp"
#include "observation_conditioning/scene_geometry.hpp"

namespace py = pybind11;

namespace {

/// C-contiguous array of T; other dtypes are rejected unless NumPy can cast them safely.
template <class T>
using Array = py::array_t<T, py::array::c_style>;
template <class T>
using OptionalArray = std::optional<Array<T>>;

constexpr py::ssize_t kAny = -1;  // any extent in require_shape

/// Throws ValueError unless `array` has `shape` (kAny matches any extent).
void require_shape(const py::array& array, std::initializer_list<py::ssize_t> shape, const char* name) {
    bool ok = array.ndim() == static_cast<py::ssize_t>(shape.size());
    for (py::ssize_t i = 0; ok && i < array.ndim(); ++i) {
        const py::ssize_t extent = shape.begin()[i];
        ok = extent == kAny || array.shape(i) == extent;
    }
    if (!ok) {
        std::string expected;
        for (const py::ssize_t extent : shape) {
            expected += (expected.empty() ? "" : ", ") + (extent == kAny ? std::string("n") : std::to_string(extent));
        }
        throw py::value_error(std::string(name) + ": expected shape (" + expected + (shape.size() == 1 ? ",)" : ")") +
                              ", got " + py::str(array.attr("shape")).cast<std::string>());
    }
}

template <size_t N>
std::array<double, N> copy_values(const Array<double>& values) {
    std::array<double, N> out{};
    std::copy_n(values.data(), N, out.begin());
    return out;
}

oc::CameraModel make_camera(const Array<double>& K, const Array<double>& pose, uint32_t width, uint32_t height,
                            const OptionalArray<double>& K_inv, const OptionalArray<double>& pose_inv) {
    require_shape(K, {3, 3}, "K");
    require_shape(pose, {4, 4}, "pose");
    oc::CameraModel camera;
    camera.K = copy_values<9>(K);
    camera.pose = copy_values<16>(pose);
    camera.width = width;
    camera.height = height;
    if (K_inv) {
        require_shape(*K_inv, {3, 3}, "K_inv");
        camera.K_inv = copy_values<9>(*K_inv);
    }
    if (pose_inv) {
        require_shape(*pose_inv, {4, 4}, "pose_inv");
        camera.pose_inv = copy_values<16>(*pose_inv);
    }
    return camera;
}

template <size_t N>
Array<double> matrix(const std::array<double, N>& values, py::ssize_t rows, py::ssize_t cols) {
    return Array<double>({rows, cols}, values.data());  // a copy
}

/// Read-only view of a DepthMap buffer. `owner` (the Python DepthMap) is the view's base, so the
/// map (and, for a reasoner's map, the reasoner) lives as long as the view.
py::array map_view(py::handle owner, std::span<const float> data, std::vector<py::ssize_t> shape) {
    py::array view(py::dtype::of<float>(), std::move(shape), {}, data.data(), owner);
    view.attr("flags").attr("writeable") = false;
    return view;
}

/// SceneGeometry::cast; `origins` is (n, 3), or (3,) for one shared origin.
py::tuple cast_rays(const oc::SceneGeometry& geometry, const Array<float>& origins, const Array<float>& dirs) {
    require_shape(dirs, {kAny, 3}, "dirs");
    const py::ssize_t n = dirs.shape(0);
    const bool broadcast = origins.ndim() == 1;
    if (broadcast) {
        require_shape(origins, {3}, "origins");
    } else {
        require_shape(origins, {n, 3}, "origins");
    }
    Array<float> t_hit(n);
    Array<float> normals({n, py::ssize_t{3}});
    const float* o = origins.data();
    const float* d = dirs.data();
    float* t = t_hit.mutable_data();
    float* nrm = normals.mutable_data();
    {
        py::gil_scoped_release release;
        geometry.cast(o, broadcast, d, static_cast<size_t>(n), t, nrm);
    }
    return py::make_tuple(std::move(t_hit), std::move(normals));
}

py::tuple query(const oc::DepthMap& map, const Array<double>& points) {
    require_shape(points, {kAny, 3}, "points");
    const py::ssize_t n = points.shape(0);
    const auto layers = static_cast<py::ssize_t>(map.layers());
    Array<double> t_hit({n, layers});
    Array<double> normals({n, layers, py::ssize_t{3}});
    const double* p = points.data();
    double* t = t_hit.mutable_data();
    double* nrm = normals.mutable_data();
    {
        py::gil_scoped_release release;
        map.query(p, static_cast<size_t>(n), t, nrm);
    }
    return py::make_tuple(std::move(t_hit), std::move(normals));
}

/// DecisionTrace fields returned by condition(trace=True), in the reference's order.
constexpr std::pair<const char*, double oc::DecisionTrace::*> kTraceFields[] = {
    {"signed_angle", &oc::DecisionTrace::signed_angle},
    {"total_occ_fraction", &oc::DecisionTrace::total_occ_fraction},
    {"occlusion_pre", &oc::DecisionTrace::occlusion_pre},
    {"wall_pre", &oc::DecisionTrace::wall_pre},
    {"occlusion_post", &oc::DecisionTrace::occlusion_post},
    {"wall_post", &oc::DecisionTrace::wall_post},
    {"beta", &oc::DecisionTrace::beta},
};
constexpr size_t kNumTraceFields = std::size(kTraceFields);

const char* status_message(oc::Status status) {
    switch (status) {
        case oc::Status::InvalidArgument:
            return "condition: null input";
        case oc::Status::NonFiniteInput:
            return "condition: every observation needs a finite non-zero ray, finite depth_est, Sigma and origin, "
                   "and a depth_hi that is not NaN";
        case oc::Status::Ok:
            break;
    }
    return "condition: unexpected status";
}

py::tuple condition(const oc::AmodalReasoner& reasoner, const Array<float>& ray, const Array<float>& sigma,
                    const Array<float>& depth_est, const Array<float>& depth_hi, const OptionalArray<double>& origins,
                    bool with_trace) {
    require_shape(depth_est, {kAny}, "depth_est");
    const py::ssize_t n = depth_est.shape(0);
    require_shape(ray, {n, 3}, "ray");
    require_shape(sigma, {n, 3, 3}, "sigma");
    require_shape(depth_hi, {n}, "depth_hi");
    if (origins) {
        require_shape(*origins, {n, 3}, "origins");
    }
    const auto count = static_cast<size_t>(n);
    Array<double> depth(n);
    Array<double> variance(n);
    std::optional<Array<uint16_t>> flags;
    std::vector<Array<double>> fields;
    if (with_trace) {
        flags.emplace(n);
        for (size_t f = 0; f < kNumTraceFields; ++f) {
            fields.emplace_back(n);
        }
    }

    // Raw pointers are taken with the GIL held; the arrays stay referenced for the whole call.
    const float* r = ray.data();
    const float* s = sigma.data();
    const float* d = depth_est.data();
    const float* hi = depth_hi.data();
    const double* o = origins ? origins->data() : nullptr;
    double* depth_out = depth.mutable_data();
    double* variance_out = variance.mutable_data();
    uint16_t* flags_out = flags ? flags->mutable_data() : nullptr;
    std::array<double*, kNumTraceFields> field_out{};
    for (size_t f = 0; f < fields.size(); ++f) {
        field_out[f] = fields[f].mutable_data();
    }

    std::vector<fg::FrustumObservation> obs(count);
    std::vector<oc::ConditionedDepth> out(count);
    std::vector<oc::DecisionTrace> trace(with_trace ? count : 0);
    oc::Status status{};
    {
        py::gil_scoped_release release;
        for (size_t i = 0; i < count; ++i) {
            std::copy_n(r + 3 * i, 3, obs[i].ray);
            std::copy_n(s + 9 * i, 9, obs[i].Sigma);
            obs[i].depth_est = d[i];
            obs[i].depth_hi = hi[i];
        }
        status = reasoner.condition(obs.data(), count, out.data(), with_trace ? trace.data() : nullptr, o);
        if (status == oc::Status::Ok) {
            for (size_t i = 0; i < count; ++i) {
                depth_out[i] = out[i].depth;
                variance_out[i] = out[i].variance;
            }
            for (size_t i = 0; i < trace.size(); ++i) {
                flags_out[i] = trace[i].flags;
                for (size_t f = 0; f < kNumTraceFields; ++f) {
                    field_out[f][i] = trace[i].*kTraceFields[f].second;
                }
            }
        }
    }
    if (status != oc::Status::Ok) {
        throw py::value_error(status_message(status));
    }
    if (!with_trace) {
        return py::make_tuple(std::move(depth), std::move(variance));
    }
    py::dict decisions;
    decisions["flags"] = std::move(*flags);
    for (size_t f = 0; f < kNumTraceFields; ++f) {
        decisions[kTraceFields[f].first] = std::move(fields[f]);
    }
    return py::make_tuple(std::move(depth), std::move(variance), std::move(decisions));
}

py::dict decision_flags() {
    py::dict flags;
    flags["FREE_3D"] = static_cast<int>(oc::FREE_3D);
    flags["OCCLUDED"] = static_cast<int>(oc::OCCLUDED);
    flags["WALL_VERTICAL"] = static_cast<int>(oc::WALL_VERTICAL);
    flags["WALL_SPECTRUM"] = static_cast<int>(oc::WALL_SPECTRUM);
    flags["TOTAL_OCCLUSION"] = static_cast<int>(oc::TOTAL_OCCLUSION);
    flags["WALL_DROPPED"] = static_cast<int>(oc::WALL_DROPPED);
    flags["EMPTY_INTERVAL"] = static_cast<int>(oc::EMPTY_INTERVAL);
    flags["UPDATED"] = static_cast<int>(oc::UPDATED);
    return flags;
}

/// The compiled oc::constants, for the parity test against constants.py.
py::dict compiled_constants() {
    namespace c = oc::constants;
    py::dict values;
    values["DEFAULT_NUM_LAYERS"] = c::DEFAULT_NUM_LAYERS;
    values["PEEL_EPS"] = c::PEEL_EPS;
    values["DEGENERATE_CROSS_TOL"] = c::DEGENERATE_CROSS_TOL;
    values["PROBE_DEVS_AT_PREMISE"] = c::PROBE_DEVS_AT_PREMISE;
    values["PROBE_DEVS_OVER_PREMISE"] = c::PROBE_DEVS_OVER_PREMISE;
    values["OCC_SIGMA_FRAC"] = c::OCC_SIGMA_FRAC;
    values["VERT_BAND_LOW_DEG"] = c::VERT_BAND_LOW_DEG;
    values["VERT_BAND_HIGH_DEG"] = c::VERT_BAND_HIGH_DEG;
    values["SPECTRUM_SAMPLES"] = c::SPECTRUM_SAMPLES;
    values["SPECTRUM_MIN_RISE_M"] = c::SPECTRUM_MIN_RISE_M;
    values["TOTAL_OCC_SAMPLES"] = c::TOTAL_OCC_SAMPLES;
    values["TOTAL_OCC_FRACTION"] = c::TOTAL_OCC_FRACTION;
    values["TOTAL_OCC_BLOCK_MARGIN_M"] = c::TOTAL_OCC_BLOCK_MARGIN_M;
    values["ADAPTIVE_DAMPING_K"] = c::ADAPTIVE_DAMPING_K;
    values["OCC_RESIDUAL_R"] = c::OCC_RESIDUAL_R;
    values["WALL_OCCLUDER_MARGIN_M"] = c::WALL_OCCLUDER_MARGIN_M;
    return values;
}

}  // namespace

PYBIND11_MODULE(_observation_conditioning_cpp, m) {
    m.doc() = "observation_conditioning C++ core (oc::). Use the observation_conditioning package; "
              "_native.py wraps these classes in the MVP API.";
    m.attr("__version__") = OC_VERSION;
    m.attr("DECISION_FLAGS") = decision_flags();
    m.attr("CONSTANTS") = compiled_constants();

    py::class_<oc::Device, std::shared_ptr<oc::Device>>(m, "Device", "Embree device (oc::Device).")
        .def(py::init([](std::string max_isa, int build_threads) {
                 return std::make_shared<oc::Device>(oc::DeviceOptions{std::move(max_isa), build_threads});
             }),
             py::arg("max_isa") = "", py::arg("build_threads") = 0,
             "max_isa: '' (best), 'sse4.2', 'avx', 'avx2' or 'avx512'; build_threads: 0 = all CPUs.")
        .def_static("default_instance", &oc::Device::default_instance, "The process-wide default device.")
        .def_property_readonly("max_isa", [](const oc::Device& d) { return d.options().max_isa; })
        .def_property_readonly("build_threads", [](const oc::Device& d) { return d.options().build_threads; });

    py::class_<oc::SceneGeometry, std::shared_ptr<oc::SceneGeometry>>(
        m, "SceneGeometry", "Ray-casting scene (BVH) of a static world-frame mesh (oc::SceneGeometry).")
        .def(py::init([](const Array<float>& vertices, const Array<uint32_t>& indices,
                         std::shared_ptr<oc::Device> device) {
                 require_shape(vertices, {kAny, 3}, "vertices");
                 require_shape(indices, {kAny, 3}, "indices");
                 const oc::MeshView mesh{{vertices.data(), static_cast<size_t>(vertices.size())},
                                         {indices.data(), static_cast<size_t>(indices.size())}};
                 if (!device) {
                     device = oc::Device::default_instance();
                 }
                 py::gil_scoped_release release;
                 return std::const_pointer_cast<oc::SceneGeometry>(oc::SceneGeometry::create(mesh, std::move(device)));
             }),
             py::arg("vertices"), py::arg("indices"), py::arg("device") = nullptr,
             "vertices: float32 (V, 3); indices: uint32 (T, 3). The mesh is copied.")
        .def("cast", &cast_rays, py::arg("origins"), py::arg("dirs"),
             "Casts float32 rays; origins (n, 3) or (3,). Returns (t_hit (n,), normals (n, 3)): inf and 0 "
             "on a miss.")
        .def_property_readonly("num_vertices", &oc::SceneGeometry::num_vertices)
        .def_property_readonly("num_triangles", &oc::SceneGeometry::num_triangles);

    py::class_<oc::CameraModel>(m, "CameraModel", "Pinhole camera (oc::CameraModel); validated when used.")
        .def(py::init(&make_camera), py::arg("K"), py::arg("pose"), py::arg("width"), py::arg("height"),
             py::kw_only(), py::arg("K_inv") = py::none(), py::arg("pose_inv") = py::none(),
             "K: float64 (3, 3); pose: float64 (4, 4) camera->world; optional exact inverses.")
        .def_property_readonly("K", [](const oc::CameraModel& c) { return matrix(c.K, 3, 3); })
        .def_property_readonly("pose", [](const oc::CameraModel& c) { return matrix(c.pose, 4, 4); })
        .def_readonly("width", &oc::CameraModel::width)
        .def_readonly("height", &oc::CameraModel::height);

    py::class_<oc::DepthMap>(m, "DepthMap", "Baked per-pixel range and normal maps (oc::DepthMap).")
        .def(py::init([](std::shared_ptr<oc::SceneGeometry> geometry, const oc::CameraModel& camera,
                         uint32_t num_layers, size_t max_map_bytes, int max_threads) {
                 const oc::DepthMapOptions options{num_layers, max_map_bytes};
                 const oc::ExecutionOptions execution{.max_threads = max_threads};
                 py::gil_scoped_release release;
                 return std::make_unique<oc::DepthMap>(std::move(geometry), camera, options, execution);
             }),
             py::arg("geometry"), py::arg("camera"), py::kw_only(), py::arg("num_layers") = 1,
             py::arg("max_map_bytes") = 0, py::arg("max_threads") = 0)
        .def("query", &query, py::arg("points"),
             "Looks float64 world points (n, 3) up; returns (t_hit (n, L), normals (n, L, 3)): inf and NaN "
             "for misses.")
        .def(
            "cast",
            [](const oc::DepthMap& map, const Array<float>& origins, const Array<float>& dirs) {
                return cast_rays(map.geometry(), origins, dirs);
            },
            py::arg("origins"), py::arg("dirs"), "SceneGeometry.cast on the map's geometry.")
        .def_property_readonly("t_hit_map",
                               [](py::object self) {
                                   const auto& map = self.cast<const oc::DepthMap&>();
                                   return map_view(self, map.t_hit_map(), {map.height(), map.width(), map.layers()});
                               },
                               "Read-only float32 view (H, W, L).")
        .def_property_readonly("normal_map",
                               [](py::object self) {
                                   const auto& map = self.cast<const oc::DepthMap&>();
                                   return map_view(self, map.normal_map(),
                                                   {map.height(), map.width(), map.layers(), 3});
                               },
                               "Read-only float32 view (H, W, L, 3).")
        .def_property_readonly("width", &oc::DepthMap::width)
        .def_property_readonly("height", &oc::DepthMap::height)
        .def_property_readonly("layers", &oc::DepthMap::layers)
        .def_property_readonly("camera", [](const oc::DepthMap& map) { return map.camera(); });

    py::class_<oc::AmodalReasoner>(m, "AmodalReasoner", "Per-camera depth conditioning (oc::AmodalReasoner).")
        .def(py::init([](std::shared_ptr<oc::SceneGeometry> geometry, const oc::CameraModel& camera,
                         const std::array<double, 3>& world_up, uint32_t num_layers, size_t max_map_bytes,
                         int max_threads, size_t parallel_threshold) {
                 const oc::DepthMapOptions options{num_layers, max_map_bytes};
                 const oc::ExecutionOptions execution{max_threads, parallel_threshold};
                 py::gil_scoped_release release;
                 return std::make_unique<oc::AmodalReasoner>(std::move(geometry), camera, world_up, options,
                                                             execution);
             }),
             py::arg("geometry"), py::arg("camera"), py::arg("world_up"), py::kw_only(), py::arg("num_layers") = 1,
             py::arg("max_map_bytes") = 0, py::arg("max_threads") = 0,
             py::arg("parallel_threshold") = oc::ExecutionOptions{}.parallel_threshold)
        .def("condition", &condition, py::arg("ray"), py::arg("sigma"), py::arg("depth_est"), py::arg("depth_hi"),
             py::kw_only(), py::arg("origins") = py::none(), py::arg("trace") = false,
             "ray float32 (n, 3), sigma float32 (n, 3, 3), depth_est and depth_hi float32 (n,), origins float64 "
             "(n, 3) or None (camera origin). Returns (depth, variance) float64 (n,), plus a dict of per-object "
             "decision arrays when trace=True. Raises ValueError for non-finite input.")
        .def_property_readonly(
            "depth_map", [](const oc::AmodalReasoner& r) -> const oc::DepthMap& { return r.depth_map(); },
            py::return_value_policy::reference_internal)
        .def_property_readonly("world_up", &oc::AmodalReasoner::world_up);
}
