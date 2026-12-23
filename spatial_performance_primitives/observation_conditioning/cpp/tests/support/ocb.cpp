// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include "support/ocb.hpp"

#include <cstring>
#include <fstream>

namespace oc::test {
namespace {

class Cursor {
public:
    Cursor(const std::byte* data, size_t size) : data_(data), size_(size) {}

    template <class T>
    T read() {
        T value;
        require(sizeof(T));
        std::memcpy(&value, data_ + offset_, sizeof(T));  // OCB is little endian, as x86-64
        offset_ += sizeof(T);
        return value;
    }
    std::string read_string(size_t length) {
        require(length);
        std::string value(reinterpret_cast<const char*>(data_ + offset_), length);
        offset_ += length;
        return value;
    }
    void align8() { offset_ += (8 - offset_ % 8) % 8; }
    const std::byte* take(size_t length) {
        require(length);
        const std::byte* at = data_ + offset_;
        offset_ += length;
        return at;
    }

private:
    void require(size_t length) const {
        if (offset_ + length > size_) {
            throw std::runtime_error("OCB: truncated file");
        }
    }
    const std::byte* data_;
    size_t size_;
    size_t offset_ = 0;
};

}  // namespace

OcbFile::OcbFile(const std::filesystem::path& path) {
    std::ifstream file(path, std::ios::binary | std::ios::ate);
    if (!file) {
        throw std::runtime_error("OCB: cannot open " + path.string());
    }
    const auto size = static_cast<size_t>(file.tellg());
    buffer_.resize(size);
    file.seekg(0);
    file.read(reinterpret_cast<char*>(buffer_.data()), static_cast<std::streamsize>(size));
    Cursor cursor(buffer_.data(), size);
    if (cursor.read_string(4) != "OCB1") {
        throw std::runtime_error("OCB: bad magic in " + path.string());
    }
    const auto count = cursor.read<uint32_t>();
    for (uint32_t i = 0; i < count; ++i) {
        const auto name = cursor.read_string(cursor.read<uint16_t>());
        Array array{};
        array.dtype = static_cast<DType>(cursor.read<uint8_t>());
        array.shape.resize(cursor.read<uint8_t>());
        for (auto& dim : array.shape) {
            dim = cursor.read<uint64_t>();
        }
        array.bytes = cursor.read<uint64_t>();
        cursor.align8();
        array.data = cursor.take(array.bytes);
        arrays_.emplace(name, std::move(array));
    }
}

const Array& OcbFile::at(const std::string& name) const {
    const auto it = arrays_.find(name);
    if (it == arrays_.end()) {
        throw std::runtime_error("OCB: no array " + name);
    }
    return it->second;
}

}  // namespace oc::test
