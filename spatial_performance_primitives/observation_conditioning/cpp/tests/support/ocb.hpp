// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <map>
#include <span>
#include <stdexcept>
#include <string>
#include <vector>

// Test-only reader of the OCB1 named-array container (tests/oc_corpus/ocb.py documents the
// layout). Arrays are views into one buffer that lives as long as the OcbFile.
namespace oc::test {

enum class DType : uint8_t { F32 = 1, F64 = 2, U8 = 3, U32 = 4, I32 = 5, I64 = 6, U16 = 7 };

template <class T>
constexpr DType dtype_of();
template <> constexpr DType dtype_of<float>() { return DType::F32; }
template <> constexpr DType dtype_of<double>() { return DType::F64; }
template <> constexpr DType dtype_of<uint8_t>() { return DType::U8; }
template <> constexpr DType dtype_of<uint32_t>() { return DType::U32; }
template <> constexpr DType dtype_of<int32_t>() { return DType::I32; }
template <> constexpr DType dtype_of<int64_t>() { return DType::I64; }
template <> constexpr DType dtype_of<uint16_t>() { return DType::U16; }

struct Array {
    DType dtype;
    std::vector<uint64_t> shape;
    const std::byte* data;
    size_t bytes;

    size_t size() const noexcept {
        size_t n = 1;
        for (const uint64_t dim : shape) {
            n *= dim;
        }
        return n;
    }

    template <class T>
    std::span<const T> as() const {
        if (dtype != dtype_of<T>()) {
            throw std::runtime_error("OCB: dtype mismatch");
        }
        return {reinterpret_cast<const T*>(data), bytes / sizeof(T)};
    }
};

class OcbFile {
public:
    explicit OcbFile(const std::filesystem::path& path);

    const Array& at(const std::string& name) const;
    bool contains(const std::string& name) const { return arrays_.count(name) != 0; }
    const std::map<std::string, Array>& arrays() const noexcept { return arrays_; }

private:
    std::vector<std::byte> buffer_;  // 8-byte aligned storage of the file
    std::map<std::string, Array> arrays_;
};

}  // namespace oc::test
