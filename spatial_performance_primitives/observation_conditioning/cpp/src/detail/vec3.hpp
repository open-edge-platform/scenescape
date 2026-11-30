// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include <array>
#include <cmath>
#include <limits>

// Small fixed-size vector math in the MVP's NumPy evaluation order: 3-term sums run left to right
// in the operand type (as np.linalg.norm and the MVP's 3-vector products), np.cross's formula,
// and no FMA contraction (the library is compiled with -ffp-contract=off).
namespace oc::detail {

template <class T>
using Vec3 = std::array<T, 3>;
using Vec3d = Vec3<double>;
using Vec3f = Vec3<float>;

inline constexpr double kInf = std::numeric_limits<double>::infinity();
inline constexpr double kNaN = std::numeric_limits<double>::quiet_NaN();

template <class T>
constexpr T dot(const Vec3<T>& a, const Vec3<T>& b) noexcept {
    return (a[0] * b[0] + a[1] * b[1]) + a[2] * b[2];
}

/// np.cross: (a1 b2 - a2 b1, a2 b0 - a0 b2, a0 b1 - a1 b0).
template <class T>
constexpr Vec3<T> cross(const Vec3<T>& a, const Vec3<T>& b) noexcept {
    return {a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]};
}

template <class T>
T norm(const Vec3<T>& a) noexcept {
    return std::sqrt(dot(a, a));
}

/// Arithmetic operators on std::array are not found by ADL; code outside oc::detail imports them
/// with `using namespace oc::detail::vector_ops;`.
namespace vector_ops {

template <class T>
constexpr Vec3<T> operator+(const Vec3<T>& a, const Vec3<T>& b) noexcept {
    return {a[0] + b[0], a[1] + b[1], a[2] + b[2]};
}

template <class T>
constexpr Vec3<T> operator-(const Vec3<T>& a, const Vec3<T>& b) noexcept {
    return {a[0] - b[0], a[1] - b[1], a[2] - b[2]};
}

template <class T>
constexpr Vec3<T> operator*(T s, const Vec3<T>& a) noexcept {
    return {s * a[0], s * a[1], s * a[2]};
}

template <class T>
constexpr Vec3<T> operator/(const Vec3<T>& a, T s) noexcept {
    return {a[0] / s, a[1] / s, a[2] / s};
}

}  // namespace vector_ops
using namespace vector_ops;

template <class T>
Vec3<T> normalized(const Vec3<T>& a) noexcept {
    return a / norm(a);
}

template <class To, class From>
constexpr Vec3<To> cast(const Vec3<From>& a) noexcept {
    return {static_cast<To>(a[0]), static_cast<To>(a[1]), static_cast<To>(a[2])};
}

template <class T>
bool all_finite(const Vec3<T>& a) noexcept {
    return std::isfinite(a[0]) && std::isfinite(a[1]) && std::isfinite(a[2]);
}

/// np.maximum: NaN-propagating, unlike std::max and std::fmax.
constexpr double np_maximum(double a, double b) noexcept {
    if (a != a || b != b) {
        return kNaN;
    }
    return a < b ? b : a;
}

}  // namespace oc::detail
