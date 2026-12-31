// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include "observation_conditioning/device.hpp"

#include <array>
#include <stdexcept>
#include <string>

#include "detail/embree.hpp"

namespace oc {
namespace {

void validate(const DeviceOptions& options) {
    constexpr std::array<const char*, 5> kIsas = {"", "sse4.2", "avx", "avx2", "avx512"};
    bool known = false;
    for (const char* isa : kIsas) {
        known = known || options.max_isa == isa;
    }
    if (!known) {
        throw std::invalid_argument("oc::Device: unknown max_isa '" + options.max_isa + "'");
    }
    if (options.build_threads < 0) {
        throw std::invalid_argument("oc::Device: build_threads must be >= 0");
    }
}

std::string config_string(const DeviceOptions& options) {
    std::string config = "verbose=0";
    if (!options.max_isa.empty()) {
        config += ",max_isa=" + options.max_isa;
    }
    if (options.build_threads > 0) {
        config += ",threads=" + std::to_string(options.build_threads);
    }
    return config;
}

}  // namespace

Device::Impl::~Impl() {
    if (device != nullptr) {
        rtcReleaseDevice(device);
    }
}

Device::Device(const DeviceOptions& options) : impl_(std::make_unique<Impl>()) {
    validate(options);
    impl_->options = options;
    impl_->device = rtcNewDevice(config_string(options).c_str());
    if (impl_->device == nullptr) {
        throw std::runtime_error(std::string("oc::Device: rtcNewDevice failed: ") +
                                 rtcGetErrorString(rtcGetDeviceError(nullptr)));
    }
}

Device::~Device() = default;

std::shared_ptr<Device> Device::default_instance() {
    // Intentionally leaked: never destroyed during static destruction or Python finalization.
    static const auto* instance = new std::shared_ptr<Device>(std::make_shared<Device>());
    return *instance;
}

const DeviceOptions& Device::options() const noexcept { return impl_->options; }

namespace detail {

void throw_on_embree_error(RTCDevice device, const char* what) {
    const RTCError error = rtcGetDeviceError(device);
    if (error != RTC_ERROR_NONE) {
        throw std::runtime_error(std::string(what) + ": " + rtcGetErrorString(error));
    }
}

}  // namespace detail
}  // namespace oc
