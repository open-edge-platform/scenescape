// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include "observation_conditioning/amodal_reasoner.hpp"

#include <algorithm>
#include <cmath>
#include <iterator>
#include <span>
#include <stdexcept>
#include <utility>

#include <tbb/blocked_range.h>
#include <tbb/parallel_for.h>

#include "detail/depth_map_impl.hpp"
#include "detail/executor.hpp"
#include "detail/stages.hpp"
#include "observation_conditioning/constants.hpp"

namespace oc {
namespace {

using namespace detail::vector_ops;
using detail::kNaN;
using detail::Vec3d;
using detail::Vec3f;

Vec3d unit_world_up(const std::array<double, 3>& up) {
    const Vec3d v = {up[0], up[1], up[2]};
    if (!detail::all_finite(v) || detail::norm(v) == 0.0) {
        throw std::invalid_argument("oc::AmodalReasoner: world_up must be finite and non-zero");
    }
    return detail::normalized(v);
}

/// The fields condition() reads; rejects what would make the MVP return NaN.
bool valid_input(const fg::FrustumObservation& o, const double* origin) noexcept {
    const Vec3f ray = {o.ray[0], o.ray[1], o.ray[2]};
    const auto finite = [](float v) { return std::isfinite(v); };
    return detail::all_finite(ray) && detail::norm(ray) > 0.f && std::isfinite(o.depth_est) &&
           !std::isnan(o.depth_hi) && std::all_of(std::begin(o.Sigma), std::end(o.Sigma), finite) &&
           (origin == nullptr || detail::all_finite(Vec3d{origin[0], origin[1], origin[2]}));
}

/// One object through the cleaned MVP pipeline (`AmodalReasoner.generate`).
void condition_one(const detail::MapLookup& lookup, const Vec3d& up, const fg::FrustumObservation& o,
                   const Vec3d& origin, ConditionedDepth& out, DecisionTrace* trace) noexcept {
    namespace c = constants;
    const Vec3f ray = {o.ray[0], o.ray[1], o.ray[2]};
    // Centroid: ray·depth_est is float32 in the MVP, the origin float64.
    const Vec3d centroid = detail::cast<double>(o.depth_est * ray) + origin;
    const detail::RayFrame frame = detail::ray_frame(ray, up);
    const Vec3d variances = detail::frame_variances(frame, std::span<const float, 9>(o.Sigma));
    const double sigma_d_sq = variances[0];
    const double sigma_v = std::sqrt(variances[2]);

    // Vertical probes, e_v oriented to world-up (`_create_probe_points`); the horizontal probes
    // of the MVP are never read.
    const Vec3d e_v = (detail::dot(frame.e3, up) < 0 ? -1.0 : 1.0) * frame.e3;
    const Vec3d top = centroid + (c::PROBE_DEVS_AT_PREMISE * sigma_v) * e_v;
    const Vec3d lower = centroid - (c::PROBE_DEVS_AT_PREMISE * sigma_v) * e_v;
    const Vec3d lower_over = centroid - (c::PROBE_DEVS_OVER_PREMISE * sigma_v) * e_v;
    const detail::MapSample lower_hit = lookup(lower);
    const detail::MapSample lower_over_hit = lookup(lower_over);
    const detail::MapSample centroid_hit = lookup(centroid);

    const bool free3d = detail::free_3d(lower_hit.t, lower_over_hit.t, o.depth_hi);
    const double occlusion =
        detail::naive_occlusion(sigma_d_sq, lower_hit.t, lower_over_hit.t, o.depth_est, free3d);

    // Wall (`_get_wall_depth`): the signed test on the centroid hit, else the spectrum.
    const double angle = detail::signed_wall_angle(centroid_hit.normal, frame.e1, up);
    const bool vertical = angle >= c::VERT_BAND_LOW_DEG && angle < c::VERT_BAND_HIGH_DEG;
    double wall = vertical ? centroid_hit.t : kNaN;
    bool spectrum_only = false;
    if (!vertical) {
        const detail::Spectrum spectrum = detail::wall_spectrum(lookup, origin, centroid, top, up);
        spectrum_only = spectrum.wall;
        wall = spectrum.wall ? spectrum.depth : kNaN;
    }

    // A fully occluded object cannot lie behind the surface: drop the occluder and let the
    // nearest blocker act as a wall that pulls it in front.
    const detail::Column column = detail::total_occlusion(lookup, lower, top);
    const double occlusion_post = column.total ? kNaN : occlusion;
    const double wall_post = column.total ? column.nearest : wall;
    const detail::DepthUpdate update = detail::update_depth(o.depth_est, sigma_d_sq, occlusion_post, wall_post, free3d);
    out = update.depth;
    if (trace != nullptr) {
        const auto flags = static_cast<uint16_t>(update.flags | (free3d ? FREE_3D : 0) |
                                                 (vertical ? WALL_VERTICAL : 0) | (spectrum_only ? WALL_SPECTRUM : 0) |
                                                 (column.total ? TOTAL_OCCLUSION : 0));
        *trace = {flags, angle, column.fraction, occlusion, wall, occlusion_post, wall_post, update.beta};
    }
}

}  // namespace

struct AmodalReasoner::Impl {
    std::array<double, 3> world_up;
    Vec3d up;  // unit world-up
    DepthMap depth_map;
    detail::Executor executor;
};

AmodalReasoner::AmodalReasoner(std::shared_ptr<const SceneGeometry> geometry, const CameraModel& camera,
                               const std::array<double, 3>& world_up, const DepthMapOptions& options,
                               const ExecutionOptions& execution) {
    const Vec3d up = unit_world_up(world_up);  // validated before the bake
    impl_ = std::make_unique<Impl>(Impl{world_up, up, DepthMap(std::move(geometry), camera, options, execution),
                                        detail::Executor(execution)});
}

AmodalReasoner::~AmodalReasoner() = default;
AmodalReasoner::AmodalReasoner(AmodalReasoner&&) noexcept = default;
AmodalReasoner& AmodalReasoner::operator=(AmodalReasoner&&) noexcept = default;

Status AmodalReasoner::condition(const fg::FrustumObservation* obs, size_t n, ConditionedDepth* out,
                                 DecisionTrace* trace, const double* origins) const noexcept {
    if (n == 0) {
        return Status::Ok;
    }
    if (obs == nullptr || out == nullptr) {
        return Status::InvalidArgument;
    }
    for (size_t i = 0; i < n; ++i) {
        if (!valid_input(obs[i], origins != nullptr ? origins + 3 * i : nullptr)) {
            return Status::NonFiniteInput;
        }
    }
    const Impl& m = *impl_;
    const detail::MapLookup lookup = m.depth_map.impl().lookup();
    const auto run = [&](size_t begin, size_t end) noexcept {
        for (size_t i = begin; i < end; ++i) {
            const Vec3d origin = origins != nullptr ? Vec3d{origins[3 * i], origins[3 * i + 1], origins[3 * i + 2]}
                                                    : lookup.camera().origin;
            condition_one(lookup, m.up, obs[i], origin, out[i], trace != nullptr ? trace + i : nullptr);
        }
    };
    // Typical batches (1-64) stay on the caller thread; each output is written by one thread
    // with a fixed operation order, so results do not depend on the thread count.
    if (n < m.executor.options().parallel_threshold) {
        run(0, n);
    } else {
        m.executor.run([&] {
            tbb::parallel_for(tbb::blocked_range<size_t>(0, n),
                              [&](const tbb::blocked_range<size_t>& range) { run(range.begin(), range.end()); });
        });
    }
    return Status::Ok;
}

const DepthMap& AmodalReasoner::depth_map() const noexcept { return impl_->depth_map; }
const std::array<double, 3>& AmodalReasoner::world_up() const noexcept { return impl_->world_up; }

}  // namespace oc
