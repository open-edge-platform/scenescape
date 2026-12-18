// SPDX-FileCopyrightText: 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include "config_loader.hpp"
#include "id_map.hpp"
#include "object_class.hpp"
#include "observation_processor.hpp"
#include "reid_sighting.hpp"
#include "time_utils.hpp"
#include "tracking_types.hpp"
#include "z_reference.hpp"

#include <rv/tracking/MultipleObjectTracker.hpp>

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <deque>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <thread>
#include <unordered_map>

namespace tracker {

constexpr int kWorkerQueueCapacity = 2;

/**
 * @brief Callback type for publishing tracked objects.
 *
 * @param scene_id Scene identifier
 * @param scene_name Human-readable scene name
 * @param category Object category
 * @param timestamp ISO 8601 timestamp
 * @param tracks Vector of tracked objects
 */
using PublishCallback = std::function<void(
    const std::string& scene_id, const std::string& scene_name, const std::string& category,
    const std::string& timestamp, const std::vector<Track>& tracks)>;

/**
 * @brief Build the RobotVision tracker config from the service config.
 *
 * Lifecycle timings and the filter settings (q, r, P0) come from the config; the motion models are
 * the production set shared with the Scene Controller.
 */
rv::tracking::TrackManagerConfig build_tracker_config(const TrackingConfig& config);

constexpr double kRotationSpeedThresholdOn = 1.0;
constexpr double kRotationSpeedThresholdOff = 0.5;

struct VelocityRotationState {
    bool active = false;
    std::array<double, 4> rotation = {0.0, 0.0, 0.0, 1.0};
};

/**
 * @brief Update velocity-derived orientation using hysteresis.
 *
 * A new heading is enabled above the on threshold and remains enabled until
 * speed falls to or below the lower off threshold. When disabled, the last
 * valid quaternion is retained.
 */
std::array<double, 4> update_velocity_rotation(double vx, double vy, VelocityRotationState& state);

/// Published rotation of a track and whether it is the filter yaw.
struct TrackRotation {
    std::array<double, 4> value;
    /// True when `value` is the filter yaw: the orientation was observed and the yaw agrees with
    /// the velocity heading (or the track is below the speed gate). False for the velocity heading
    /// and the identity quaternion.
    bool filter_yaw;
};

/**
 * @brief Select published yaw, preferring observed orientation over velocity fallback.
 */
TrackRotation select_track_rotation(const rv::tracking::TrackedObject& track,
                                    bool rotation_from_velocity, VelocityRotationState& state);

/**
 * @brief Per-scope worker thread for processing detection chunks.
 *
 * Each worker owns a bounded queue and processes chunks independently.
 * Uses MultipleObjectTracker for Hungarian-matching-based association
 * and Kalman filter tracking of world-space detections.
 *
 * Thread-safety: Queue operations are thread-safe. Worker runs on its own thread.
 */
class TrackingWorker {
public:
    /**
     * @brief Construct and start a worker for a specific scope.
     *
     * Detections are processed with the camera model (CameraModelProcessor).
     *
     * @param scope Tracking scope (scene_id + category)
     * @param scene_name Human-readable scene name
     * @param queue_capacity Maximum chunks in queue (drops current on full)
     * @param publish_callback Callback to publish tracking results
     * @param tracking_config Configuration for RobotVision tracker
     * @param cameras Map of camera_id to CameraConfig for coordinate transform
     * @param object_class Per-category projection settings from Manager assets
     * @param clock_fn Wall-clock source for track timestamps
     */
    TrackingWorker(TrackingScope scope, std::string scene_name, int queue_capacity,
                   PublishCallback publish_callback, const TrackingConfig& tracking_config,
                   const std::unordered_map<std::string, Camera>& cameras,
                   ObjectClassConfig object_class = {}, ClockFn clock_fn = makeSystemClock());

    /**
     * @brief Construct and start a worker that processes detections with `processor`.
     *
     * @param scope Tracking scope (scene_id + category)
     * @param scene_name Human-readable scene name
     * @param queue_capacity Maximum chunks in queue (drops current on full)
     * @param publish_callback Callback to publish tracking results
     * @param tracking_config Configuration for RobotVision tracker
     * @param processor Source of world-space geometry for the detections
     * @param rotation_from_velocity Publish velocity heading for tracks without observed yaw
     * @param z_reference Vertical reference of the tracker inputs
     * @param clock_fn Wall-clock source for track timestamps
     * @throws std::invalid_argument if `processor` is null.
     */
    TrackingWorker(TrackingScope scope, std::string scene_name, int queue_capacity,
                   PublishCallback publish_callback, const TrackingConfig& tracking_config,
                   std::unique_ptr<ObservationProcessor> processor, bool rotation_from_velocity,
                   ZReference z_reference, ClockFn clock_fn = makeSystemClock());

    /// Destructor joins worker thread
    ~TrackingWorker();

    // Non-copyable, non-movable (owns thread)
    TrackingWorker(const TrackingWorker&) = delete;
    TrackingWorker& operator=(const TrackingWorker&) = delete;
    TrackingWorker(TrackingWorker&&) = delete;
    TrackingWorker& operator=(TrackingWorker&&) = delete;

    /**
     * @brief Attempt to enqueue a chunk for processing.
     *
     * If queue is full, the chunk is dropped (backpressure handling).
     *
     * @param chunk Chunk to enqueue
     * @return true if enqueued, false if dropped due to full queue
     */
    bool try_enqueue(Chunk&& chunk);

    /**
     * @brief Push a sentinel chunk to signal shutdown.
     *
     * This bypasses the queue capacity check to ensure shutdown signal
     * is always delivered.
     */
    void push_sentinel();

    /**
     * @brief Get current queue depth.
     */
    [[nodiscard]] size_t queue_depth() const;

    /**
     * @brief Get the scope this worker handles.
     */
    [[nodiscard]] const TrackingScope& scope() const { return scope_; }

    /**
     * @brief Get count of chunks processed.
     */
    [[nodiscard]] int processed_count() const { return processed_count_.load(); }

    /**
     * @brief Get count of chunks dropped due to full queue.
     */
    [[nodiscard]] int dropped_count() const { return dropped_count_.load(); }

    /**
     * @brief True while the worker holds child tracks that need chunks to expire.
     *
     * Read by the scheduler to send empty (aging) chunks to scopes without new input.
     */
    [[nodiscard]] bool holds_tracks() const { return holds_tracks_.load(); }

    /**
     * @brief Association settings applied to RobotVision match()/track().
     */
    [[nodiscard]] const AssociationConfig& associationConfig() const { return association_config_; }

private:
    /**
     * @brief Worker thread main loop.
     */
    void run();

    /**
     * @brief Process a single chunk through tracking pipeline.
     *
     * @param chunk Chunk to process
     */
    void process_chunk(Chunk chunk);

    /**
     * @brief Run Hungarian matching, Kalman update, and ID conversion.
     *
     * Takes already-transformed world-coordinate detections, runs
     * MOT association and Kalman filter update, then converts
     * RobotVision tracks to output Track structs with UUID IDs.
     *
     * @param objects_per_camera Per-camera world-coordinate detections
     * @param chunk Input chunk (for category and debug logging)
     * @param timestamp Canonical timestamp for tracker time advancement
     * @return Vector of reliable tracks in world coordinates
     */
    std::vector<Track>
    match_and_convert(std::vector<std::vector<rv::tracking::TrackedObject>>&& objects_per_camera,
                      const Chunk& chunk, std::chrono::system_clock::time_point timestamp);

    /**
     * @brief Process the detections of each camera batch and attach their detection data.
     *
     * Skips batches the processor cannot process and detections without geometry.
     *
     * @param chunk Input chunk with per-camera detection batches
     * @return Per-camera vectors of TrackedObjects in world coordinates
     */
    std::vector<std::vector<rv::tracking::TrackedObject>> transform_detections(const Chunk& chunk);

    /**
     * @brief Convert RobotVision tracks to output Track structs.
     *
     * Manages the int-to-UUID ID map and maps fields from TrackedObject.
     *
     * @param rv_tracks Reliable tracks from RobotVision
     * @param category Object category for the output tracks
     * @return Vector of Track structs ready for publishing
     */
    std::vector<Track> convert_tracks(std::vector<rv::tracking::TrackedObject>&& rv_tracks,
                                      const std::string& category);

    /**
     * @brief Replace the held track set of each publisher in the chunk and drop expired sets.
     *
     * An empty batch clears its publisher. Sets not replaced within the hold time
     * (`max_unreliable_time_s`) are removed.
     */
    void update_held_tracks(const Chunk& chunk);

    /**
     * @brief Append the held child tracks to the scope's own tracks.
     *
     * `retrack=false` sets keep their child IDs; a track whose ID is already taken is dropped.
     * `retrack=true` tracks get parent IDs that stay with the child track while it lives.
     */
    void append_child_tracks(std::vector<Track>& tracks);

    TrackingScope scope_;
    std::string scene_name_;
    int queue_capacity_;
    PublishCallback publish_callback_;
    bool rotation_from_velocity_;
    ZReference z_reference_;

    // RobotVision tracker instance (Hungarian matching + Kalman filter)
    rv::tracking::MultipleObjectTracker tracker_;

    AssociationConfig association_config_;

    // Source of world-space geometry for the detections (camera model by default)
    std::unique_ptr<ObservationProcessor> processor_;

    // RobotVision int ID -> UUID v4 string mapping (single-thread access, no mutex)
    std::unordered_map<int32_t, std::string> id_map_;

    ReidSightingIndex reid_sightings_;

    /// Latest track set of one child publisher, already in the scene frame.
    struct HeldTracks {
        std::vector<Track> tracks;
        bool retrack = true;
        std::chrono::steady_clock::time_point received;
    };
    double hold_time_s_;
    std::map<std::string, HeldTracks>
        held_tracks_; ///< publisher_id -> set; the order decides ID clashes
    /// publisher_id -> child track ID -> parent ID, for `retrack=true` sets
    std::unordered_map<std::string, std::unordered_map<std::string, std::string>> parent_ids_;
    std::atomic<bool> holds_tracks_{false};

    std::unordered_map<int32_t, VelocityRotationState> rotation_states_;
    uint64_t chunk_sequence_ = 0;

    std::thread worker_thread_;
    mutable std::mutex queue_mutex_;
    std::condition_variable queue_cv_;
    std::deque<Chunk> queue_;

    ClockFn clock_fn_;

    std::atomic<bool> stop_requested_{false};
    std::atomic<int> processed_count_{0};
    std::atomic<int> dropped_count_{0};
};

} // namespace tracker
