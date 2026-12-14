// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include "positioning_assignments.hpp"

#include <fstream>
#include <sstream>
#include <stdexcept>

#include <rapidjson/document.h>

namespace tracker::positioning {

namespace {

constexpr size_t kMaxTopicSegmentLength = 256;

bool isTopicSegment(std::string_view value) {
    return !value.empty() && value.size() <= kMaxTopicSegmentLength &&
           value.find_first_of(std::string_view("/+#\0", 4)) == std::string_view::npos;
}

} // namespace

Assignments parseAssignments(std::string_view json_text) {
    rapidjson::Document doc;
    if (doc.Parse(json_text.data(), json_text.size()).HasParseError() || !doc.IsObject()) {
        throw std::runtime_error("Positioning assignment manifest must be a JSON object");
    }
    Assignments assignments;
    for (auto it = doc.MemberBegin(); it != doc.MemberEnd(); ++it) {
        std::string_view source_id(it->name.GetString(), it->name.GetStringLength());
        if (source_id.starts_with('$')) {
            continue;
        }
        if (!isTopicSegment(source_id) || !it->value.IsString() ||
            !isTopicSegment({it->value.GetString(), it->value.GetStringLength()})) {
            throw std::runtime_error("Assignment '" + std::string(source_id) +
                                     "' must map a source_id to a resolver_id topic segment");
        }
        assignments.emplace(std::string(source_id),
                            std::string(it->value.GetString(), it->value.GetStringLength()));
    }
    return assignments;
}

Assignments loadAssignments(const std::filesystem::path& path) {
    std::ifstream ifs(path);
    if (!ifs.is_open()) {
        throw std::runtime_error("Cannot read positioning assignment manifest " + path.string());
    }
    std::ostringstream content;
    content << ifs.rdbuf();
    try {
        return parseAssignments(content.str());
    } catch (const std::runtime_error& error) {
        throw std::runtime_error("Positioning assignment manifest " + path.string() + ": " +
                                 error.what());
    }
}

} // namespace tracker::positioning
