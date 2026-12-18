// SPDX-FileCopyrightText: 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include "time_chunk_buffer.hpp"

#include "metrics.hpp"

#include <utility>

namespace tracker {

void TimeChunkBuffer::add(const TrackingScope& scope, const std::string& camera_id,
                          DetectionBatch&& batch) {
    std::lock_guard lock(mutex_);
    auto& cameras = buffer_[scope];
    if (cameras.find(camera_id) != cameras.end()) {
        // Overwriting an un-dispatched frame for this camera within the scope.
        Metrics::inc_time_chunking_duplicated_cameras(
            {{kAttrScene, scope.scene_id}, {kAttrCategory, scope.category}});
    }
    cameras[camera_id] = std::move(batch);
}

BufferMap TimeChunkBuffer::pop_all() {
    std::lock_guard lock(mutex_);
    BufferMap snapshot = std::move(buffer_);
    buffer_.clear();
    return snapshot;
}

void TimeChunkBuffer::add_tracks(const TrackingScope& scope, const std::string& publisher_id,
                                 TrackBatch&& batch) {
    std::lock_guard lock(mutex_);
    auto& publishers = track_buffer_[scope];
    if (publishers.find(publisher_id) != publishers.end()) {
        Metrics::inc_time_chunking_duplicated_cameras(
            {{kAttrScene, scope.scene_id}, {kAttrCategory, scope.category}});
    }
    publishers[publisher_id] = std::move(batch);
}

TrackBufferMap TimeChunkBuffer::pop_all_tracks() {
    std::lock_guard lock(mutex_);
    TrackBufferMap snapshot = std::move(track_buffer_);
    track_buffer_.clear();
    return snapshot;
}

bool TimeChunkBuffer::empty() const {
    std::lock_guard lock(mutex_);
    return buffer_.empty() && track_buffer_.empty();
}

size_t TimeChunkBuffer::scope_count() const {
    std::lock_guard lock(mutex_);
    return buffer_.size();
}

} // namespace tracker
