// SPDX-FileCopyrightText: 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include "tracking_worker.hpp"

#include "json_utils.hpp"
#include "logger.hpp"
#include "metrics.hpp"
#include "time_utils.hpp"
#include "track_transform.hpp"
#include "uuid.hpp"

#include <rv/tracking/MetadataFusion.hpp>
#include <rv/tracking/ObjectMatching.hpp>
#include <rv/tracking/OrientationAttributes.hpp>
#include <rv/tracking/TrackManager.hpp>

#include <omp.h>

#include <algorithm>
#include <charconv>
#include <chrono>
#include <cmath>
#include <numeric>
#include <rapidjson/document.h>
#include <stdexcept>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace tracker {

namespace {

constexpr size_t kMinDetectionsForMultiThreadedTracking = 32;
constexpr std::string_view kMetadataPrefix = rv::tracking::metadata_fusion::ValuePrefix;

/**
 * Temporarily lower the calling task's OpenMP thread setting for subsequent
 * parallel regions. Create a local guard, e.g. ScopedOpenMpThreadLimit limit(1),
 * before the work; scope exit restores the previous setting. Never raises it.
 */
class ScopedOpenMpThreadLimit {
public:
    explicit ScopedOpenMpThreadLimit(int thread_limit)
        : previous_limit_(omp_get_max_threads()), changed_(previous_limit_ > thread_limit) {
        if (changed_) {
            omp_set_num_threads(thread_limit);
        }
    }

    ~ScopedOpenMpThreadLimit() {
        if (changed_) {
            omp_set_num_threads(previous_limit_);
        }
    }

    ScopedOpenMpThreadLimit(const ScopedOpenMpThreadLimit&) = delete;
    ScopedOpenMpThreadLimit& operator=(const ScopedOpenMpThreadLimit&) = delete;

private:
    int previous_limit_;
    bool changed_;
};

std::string metadataJson(const std::unordered_map<std::string, std::string>& attributes) {
    rapidjson::Document merged;
    merged.SetObject();
    auto& allocator = merged.GetAllocator();

    std::vector<std::pair<std::string_view, std::string_view>> fields;
    for (const auto& [key, value] : attributes) {
        if (!key.starts_with(kMetadataPrefix)) {
            continue;
        }
        const auto field = std::string_view(key).substr(kMetadataPrefix.size());
        if (field != "reid") {
            fields.emplace_back(field, value);
        }
    }
    std::sort(fields.begin(), fields.end(),
              [](const auto& lhs, const auto& rhs) { return lhs.first < rhs.first; });

    for (const auto& [field, json] : fields) {
        rapidjson::Document value;
        if (value.Parse(json.data(), json.size()).HasParseError()) {
            continue;
        }
        rapidjson::Value field_name(field.data(), static_cast<rapidjson::SizeType>(field.size()),
                                    allocator);
        rapidjson::Value field_value(value, allocator);
        merged.AddMember(field_name, field_value, allocator);
    }

    if (merged.ObjectEmpty()) {
        return {};
    }

    return detail::to_json_string(merged);
}

} // namespace

rv::tracking::TrackManagerConfig build_tracker_config(const TrackingConfig& config) {
    rv::tracking::TrackManagerConfig rv_config;

    // Track lifecycle timing
    rv_config.mMaxUnreliableTime = config.max_unreliable_time_s;
    rv_config.mNonMeasurementTimeDynamic = config.non_measurement_time_dynamic_s;
    rv_config.mNonMeasurementTimeStatic = config.non_measurement_time_static_s;
    rv_config.mSuspendedTrackMaxAgeSecs = 60.0;

    // Kalman filter noise settings (defaults: the production constants) and the motion models
    // shared with the Scene Controller
    rv_config.mDefaultProcessNoise = config.filter.process_noise;
    rv_config.mDefaultMeasurementNoise = config.filter.base_measurement_noise;
    rv_config.mInitStateCovariance = config.filter.init_state_covariance;
    rv_config.mMotionModels = rv::tracking::kProductionMotionModels;

    return rv_config;
}

std::array<double, 4> update_velocity_rotation(double vx, double vy, VelocityRotationState& state) {
    const double speed = std::hypot(vx, vy);
    if (state.active) {
        state.active = speed > kRotationSpeedThresholdOff;
    } else {
        state.active = speed > kRotationSpeedThresholdOn;
    }

    if (state.active) {
        state.rotation = CoordinateTransformer::yawToQuaternion(std::atan2(vy, vx));
    }
    return state.rotation;
}

TrackRotation select_track_rotation(const rv::tracking::TrackedObject& track,
                                    bool rotation_from_velocity, VelocityRotationState& state) {
    using rv::tracking::orientation::orientationObserved;

    if (orientationObserved(track)) {
        const double speed = std::hypot(track.vx, track.vy);
        if (speed >= rv::tracking::orientation::MIN_SPEED_FOR_YAW_GATE) {
            const double velocity_heading = std::atan2(track.vy, track.vx);
            const double yaw_error = std::abs(rv::angleDifference(velocity_heading, track.yaw));
            if (yaw_error > rv::tracking::orientation::MAX_YAW_VELOCITY_RESIDUAL) {
                return {CoordinateTransformer::yawToQuaternion(velocity_heading), false};
            }
        }
        return {CoordinateTransformer::yawToQuaternion(track.yaw), true};
    }

    if (!rotation_from_velocity) {
        return {{0.0, 0.0, 0.0, 1.0}, false};
    }
    return {update_velocity_rotation(track.vx, track.vy, state), false};
}

TrackingWorker::TrackingWorker(TrackingScope scope, std::string scene_name, int queue_capacity,
                               PublishCallback publish_callback,
                               const TrackingConfig& tracking_config,
                               const std::unordered_map<std::string, Camera>& cameras,
                               ObjectClassConfig object_class, ClockFn clock_fn)
    : TrackingWorker(
          std::move(scope), std::move(scene_name), queue_capacity, std::move(publish_callback),
          tracking_config, std::make_unique<CameraModelProcessor>(cameras, object_class),
          object_class.rotation_from_velocity, ZReference::FootprintBase, std::move(clock_fn)) {
    LOG_INFO("TrackingWorker initialized with {} cameras for scope {}/{} (shift_type={}, "
             "footprint_half={}, rotation_from_velocity={})",
             cameras.size(), scope_.scene_id, scope_.category, object_class.shift_type,
             object_class.footprint_half.value_or(-1.0), rotation_from_velocity_);
}

TrackingWorker::TrackingWorker(TrackingScope scope, std::string scene_name, int queue_capacity,
                               PublishCallback publish_callback,
                               const TrackingConfig& tracking_config,
                               std::unique_ptr<ObservationProcessor> processor,
                               bool rotation_from_velocity, ZReference z_reference,
                               ClockFn clock_fn)
    : scope_(std::move(scope)), scene_name_(std::move(scene_name)), queue_capacity_(queue_capacity),
      publish_callback_(std::move(publish_callback)),
      rotation_from_velocity_(rotation_from_velocity), z_reference_(z_reference),
      tracker_(build_tracker_config(tracking_config)),
      association_config_(tracking_config.association), processor_(std::move(processor)),
      hold_time_s_(tracking_config.max_unreliable_time_s), clock_fn_(std::move(clock_fn)) {
    if (!processor_) {
        throw std::invalid_argument("TrackingWorker requires an observation processor");
    }

    // Adapt frame-rate-dependent timing parameters
    tracker_.updateTrackerParams(tracking_config.time_chunking_rate_fps);

    worker_thread_ = std::thread(&TrackingWorker::run, this);
}

TrackingWorker::~TrackingWorker() {
    // Signal stop and wake up worker
    {
        std::lock_guard lock(queue_mutex_);
        stop_requested_ = true;
    }
    queue_cv_.notify_one();

    if (worker_thread_.joinable()) {
        worker_thread_.join();
    }
}

bool TrackingWorker::try_enqueue(Chunk&& chunk) {
    std::lock_guard lock(queue_mutex_);

    if (static_cast<int>(queue_.size()) >= queue_capacity_) {
        // Drop current chunk (not oldest) per implementation.md
        size_t msg_count = chunk.camera_batches.size() + chunk.track_batches.size();
        dropped_count_.fetch_add(1);
        Metrics::inc_dropped_n(msg_count, {{kAttrScene, scope_.scene_id},
                                           {kAttrCategory, scope_.category},
                                           {kAttrReason, kReasonDroppedQueueFull}});
        LOG_WARN("Dropped chunk for scope {}/{}: queue full (capacity={}, messages={})",
                 scope_.scene_id, scope_.category, queue_capacity_, msg_count);
        return false;
    }

    queue_.push_back(std::move(chunk));
    queue_cv_.notify_one();
    return true;
}

void TrackingWorker::push_sentinel() {
    {
        std::lock_guard lock(queue_mutex_);
        // Sentinel bypasses capacity check
        queue_.push_back(Chunk::make_sentinel());
    }
    queue_cv_.notify_one();
}

size_t TrackingWorker::queue_depth() const {
    std::lock_guard lock(queue_mutex_);
    return queue_.size();
}

void TrackingWorker::run() {
    LOG_INFO("TrackingWorker started for scope {}/{}", scope_.scene_id, scope_.category);

    while (true) {
        Chunk chunk;
        {
            std::unique_lock lock(queue_mutex_);
            queue_cv_.wait(lock, [this] { return !queue_.empty() || stop_requested_; });

            if (stop_requested_ && queue_.empty()) {
                break;
            }

            if (queue_.empty()) {
                continue;
            }

            chunk = std::move(queue_.front());
            queue_.pop_front();
        }

        // Check for sentinel
        if (chunk.is_sentinel()) {
            LOG_DEBUG("TrackingWorker received sentinel for scope {}/{}", scope_.scene_id,
                      scope_.category);
            break;
        }

        // One chunk that fails must not end the worker: an exception leaving the thread function
        // calls std::terminate and stops every scope. An exception thrown inside robot_vision's
        // OpenMP loops still terminates; this covers the serial parts of the processor, track()
        // and the publish callback.
        const size_t msg_count = chunk.camera_batches.size() + chunk.track_batches.size();
        try {
            process_chunk(std::move(chunk));
        } catch (const std::exception& error) {
            dropped_count_.fetch_add(1);
            Metrics::inc_dropped_n(msg_count, {{kAttrScene, scope_.scene_id},
                                               {kAttrCategory, scope_.category},
                                               {kAttrReason, kReasonDroppedProcessingError}});
            LOG_ERROR("Dropped chunk for scope {}/{}: processing failed (messages={}): {}",
                      scope_.scene_id, scope_.category, msg_count, error.what());
        }
    }

    LOG_INFO("TrackingWorker stopped for scope {}/{} (processed={}, dropped={})", scope_.scene_id,
             scope_.category, processed_count_.load(), dropped_count_.load());
}

void TrackingWorker::process_chunk(Chunk chunk) {
    // Compute canonical timestamp once: prefer newest batch, fall back to now.
    auto now = clock_fn_();
    auto track_timestamp =
        chunk.camera_batches.empty() ? now : chunk.camera_batches.back().timestamp;
    std::string timestamp_iso = chunk.camera_batches.empty()
                                    ? formatTimestamp(now)
                                    : chunk.camera_batches.back().timestamp_iso;

    // Transform pixel detections to world coordinates (camera intrinsics + extrinsics)
    reid_sightings_.reset(std::to_string(++chunk_sequence_));
    auto objects_per_camera = transform_detections(chunk);
    if (z_reference_ == ZReference::CentreOfMass) {
        toCentreOfMass(objects_per_camera);
    }
    chunk.obs_ctx.captureTransformTime();

    // Run Hungarian matching, Kalman filter, and ID conversion
    auto tracks = match_and_convert(std::move(objects_per_camera), chunk, track_timestamp);
    reid_sightings_.clear();
    update_held_tracks(chunk);
    append_child_tracks(tracks);
    chunk.obs_ctx.captureTrackTime();

    // Update active tracks gauge for this scope
    Metrics::set_active_tracks(scope_.scene_id, scope_.category,
                               static_cast<int64_t>(tracks.size()));

    // Always publish (even with empty tracks — downstream needs heartbeats)
    if (publish_callback_) {
        publish_callback_(scope_.scene_id, scene_name_, scope_.category, timestamp_iso, tracks);
    }

    chunk.obs_ctx.capturePublishTime();
    chunk.obs_ctx.finalize();

    processed_count_.fetch_add(1);
}

void TrackingWorker::update_held_tracks(const Chunk& chunk) {
    for (const auto& batch : chunk.track_batches) {
        if (batch.tracks.empty()) {
            held_tracks_.erase(batch.publisher_id);
            parent_ids_.erase(batch.publisher_id);
            continue;
        }
        HeldTracks held;
        held.retrack = batch.retrack;
        held.received = batch.receive_time;
        held.tracks.reserve(batch.tracks.size());
        for (const auto& track : batch.tracks) {
            held.tracks.push_back(transform_track(track, batch.transform));
        }
        held_tracks_[batch.publisher_id] = std::move(held);
    }

    const auto hold_time = std::chrono::duration<double>(hold_time_s_);
    for (auto it = held_tracks_.begin(); it != held_tracks_.end();) {
        if (chunk.chunk_time - it->second.received > hold_time) {
            parent_ids_.erase(it->first);
            it = held_tracks_.erase(it);
        } else {
            ++it;
        }
    }
    holds_tracks_ = !held_tracks_.empty();
}

void TrackingWorker::append_child_tracks(std::vector<Track>& tracks) {
    std::unordered_set<std::string> taken_ids;
    for (const auto& track : tracks) {
        taken_ids.insert(track.id);
    }

    // held_tracks_ is ordered by publisher ID: on a clash the lowest publisher ID keeps the track.
    for (const auto& [publisher_id, held] : held_tracks_) {
        if (held.retrack) {
            auto& previous = parent_ids_[publisher_id];
            std::unordered_map<std::string, std::string> current;
            for (const auto& track : held.tracks) {
                auto [entry, is_new] = current.try_emplace(track.id);
                if (!is_new) {
                    continue; // same child ID twice in one message
                }
                const auto known = previous.find(track.id);
                entry->second = known != previous.end() ? known->second : generate_uuid_v4();
                tracks.push_back(track);
                tracks.back().id = entry->second;
            }
            previous = std::move(current);
            continue;
        }

        for (const auto& track : held.tracks) {
            if (!taken_ids.insert(track.id).second) {
                Metrics::inc_dropped_n(1, {{kAttrScene, scope_.scene_id},
                                           {kAttrCategory, scope_.category},
                                           {kAttrReason, kReasonDroppedDuplicateTrackId}});
                LOG_DEBUG("Dropped child track with duplicate ID in {}/{} from {}", scope_.scene_id,
                          scope_.category, publisher_id);
                continue;
            }
            tracks.push_back(track);
        }
    }
}

std::vector<std::vector<rv::tracking::TrackedObject>>
TrackingWorker::transform_detections(const Chunk& chunk) {
    const auto& batches = chunk.camera_batches;
    auto processed = processor_->process(batches);
    if (processed.size() != batches.size()) {
        LOG_ERROR("Processor returned {} results for {} camera batches, skipping all",
                  processed.size(), batches.size());
        return {};
    }

    std::vector<std::vector<rv::tracking::TrackedObject>> objects_per_camera;
    objects_per_camera.reserve(batches.size());

    for (size_t i = 0; i < batches.size(); ++i) {
        const auto& batch = batches[i];
        auto& geometry = processed[i];
        if (!geometry) {
            LOG_WARN("Unknown camera '{}' in detection batch, skipping", batch.camera_id);
            continue;
        }
        if (!geometry->covers(batch.detections.size())) {
            LOG_ERROR("Processor returned {} objects and {} geometry flags for {} detections of "
                      "camera '{}', skipping",
                      geometry->objects.size(), geometry->has_geometry.size(),
                      batch.detections.size(), batch.camera_id);
            continue;
        }
        const auto sightings = reid_sightings_.add_batch(batch);
        objects_per_camera.push_back(
            toTrackerInputs(batch.detections, std::move(*geometry), sightings));
    }

    return objects_per_camera;
}

std::vector<Track>
TrackingWorker::convert_tracks(std::vector<rv::tracking::TrackedObject>&& rv_tracks,
                               const std::string& category) {
    // Extract active RobotVision IDs for map update
    std::vector<int32_t> active_ids;
    active_ids.reserve(rv_tracks.size());
    for (const auto& t : rv_tracks) {
        active_ids.push_back(t.id);
    }

    // Update ID map: preserve UUIDs for continuing tracks, generate new for new tracks
    id_map_ = update_id_map(id_map_, active_ids);
    if (!rotation_from_velocity_) {
        rotation_states_.clear();
    } else {
        std::unordered_set<int32_t> active_id_set(active_ids.begin(), active_ids.end());
        std::erase_if(rotation_states_, [&active_id_set](const auto& entry) {
            return !active_id_set.contains(entry.first);
        });
    }

    std::vector<Track> tracks;
    tracks.reserve(rv_tracks.size());

    for (auto& rv_track : rv_tracks) {
        Track track;
        track.id = id_map_.at(rv_track.id);
        track.category = category;
        const double z =
            z_reference_ == ZReference::CentreOfMass ? footprintBaseZ(rv_track) : rv_track.z;
        track.translation = {rv_track.x, rv_track.y, z};
        track.velocity = {rv_track.vx, rv_track.vy, rv_track.vz};
        // Filter estimates yaw rate about world Z only; ωx and ωy stay 0.
        track.angular_velocity = {0.0, 0.0, rv_track.w};
        track.size = {rv_track.length, rv_track.width, rv_track.height};

        VelocityRotationState default_rotation_state;
        VelocityRotationState* rotation_state = &default_rotation_state;
        if (rotation_from_velocity_) {
            rotation_state = &rotation_states_[rv_track.id];
        }
        const auto rotation =
            select_track_rotation(rv_track, rotation_from_velocity_, *rotation_state);
        track.rotation = rotation.value;
        track.reid_sighting_json = reid_sightings_.take(rv_track.attributes);
        track.metadata_json = metadataJson(rv_track.attributes);

        // Retrieve confidence stored in attributes by toTrackerInputs().
        // NOTE: multi-camera last-write-wins — same limitation as metadata_json.
        auto conf_it = rv_track.attributes.find("confidence");
        if (conf_it != rv_track.attributes.end()) {
            const auto& s = conf_it->second;
            double value{};
            auto [ptr, ec] = std::from_chars(s.data(), s.data() + s.size(), value);
            if (ec == std::errc{} && ptr == s.data() + s.size()) {
                track.confidence = value;
            }
        }

        track.association_window = buildAssociationWindow(association_config_, rv_track);
        if (z_reference_ == ZReference::CentreOfMass) {
            track.uncertainty = buildTrackUncertainty(rv_track);
        }

        tracks.push_back(std::move(track));
    }

    return tracks;
}

std::vector<Track> TrackingWorker::match_and_convert(
    std::vector<std::vector<rv::tracking::TrackedObject>>&& objects_per_camera, const Chunk& chunk,
    std::chrono::system_clock::time_point timestamp) {
    const auto transformed_detections = std::accumulate(
        objects_per_camera.begin(), objects_per_camera.end(), size_t{0},
        [](size_t sum, const auto& camera_objects) { return sum + camera_objects.size(); });
    // Feed all cameras as a batch — MOT performs Hungarian matching across cameras,
    // deduplicates objects seen by multiple cameras, and runs Kalman filter update.
    // When no detections are present, track() still advances the Kalman filter and
    // increments non-measurement counters so tracks can age and expire.
    std::vector<rv::tracking::TrackedObject> rv_tracks;
    {
        const auto thread_limit = transformed_detections < kMinDetectionsForMultiThreadedTracking
                                      ? 1
                                      : omp_get_max_threads();
        ScopedOpenMpThreadLimit openmp_thread_limit(thread_limit);
        tracker_.track(std::move(objects_per_camera), timestamp, association_config_.distanceType(),
                       association_config_.costThreshold(), 0.5, association_config_.max_radius_m,
                       association_config_.birth_cluster_radius_m);
        if (const auto rejected = tracker_.getRejectedDetectionCount(); rejected > 0) {
            LOG_WARN(
                "Dropped {} detection(s) with an invalid measurement noise covariance for {}/{}",
                rejected, scope_.scene_id, scope_.category);
        }

        // Get reliable tracks and map RobotVision int IDs to UUID strings
        rv_tracks = tracker_.getReliableTracks();
    }
    auto tracks = convert_tracks(std::move(rv_tracks), chunk.category);

    const auto input_detections = std::accumulate(
        chunk.camera_batches.begin(), chunk.camera_batches.end(), size_t{0},
        [](size_t sum, const auto& batch) { return sum + batch.detections.size(); });
    LOG_DEBUG("Processed chunk for {}/{}: input_detections={} transformed_detections={} "
              "reliable_tracks={}",
              scope_.scene_id, scope_.category, input_detections, transformed_detections,
              tracks.size());

    return tracks;
}

} // namespace tracker
