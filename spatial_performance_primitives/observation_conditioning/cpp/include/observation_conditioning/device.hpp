// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include <memory>
#include <string>

#include "observation_conditioning/export.hpp"

namespace oc {

/// Embree device configuration.
struct DeviceOptions {
    /// Highest ISA Embree may select: "" (best the CPU supports), "sse4.2", "avx", "avx2" or
    /// "avx512". Parity runs against Open3D use "avx2" (Open3D's build stops there).
    std::string max_isa;
    /// Embree BVH build threads; 0 = one per CPU in the affinity mask.
    int build_threads = 0;
};

/// Owns an Embree device (`RTCDevice`). Thread-safe; shared by all geometries built on it.
class OC_API Device {
public:
    explicit Device(const DeviceOptions& options = {});  ///< throws std::runtime_error
    ~Device();
    Device(const Device&) = delete;
    Device& operator=(const Device&) = delete;

    /// Process-wide device with default options, created on first use. It is never destroyed,
    /// so process exit does not join Embree threads (design §5.8).
    static std::shared_ptr<Device> default_instance();

    const DeviceOptions& options() const noexcept;

    struct Impl;  ///< defined in the library sources
    const Impl& impl() const noexcept { return *impl_; }

private:
    std::unique_ptr<Impl> impl_;
};

}  // namespace oc
