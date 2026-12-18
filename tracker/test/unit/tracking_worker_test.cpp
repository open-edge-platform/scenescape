// SPDX-FileCopyrightText: 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include <gtest/gtest.h>

#include "logger.hpp"
#include "metrics.hpp"
#include "telemetry.hpp"
#include "tracking_worker.hpp"
#include "utils/in_memory_metrics.hpp"

#include <opentelemetry/sdk/metrics/data/point_data.h>
#include <rv/tracking/ObjectMatching.hpp>
#include <rv/tracking/OrientationAttributes.hpp>
#include <rv/Utils.hpp>

#include <algorithm>
#include <array>
#include <bit>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <cstdint>
#include <format>
#include <functional>
#include <memory>
#include <mutex>
#include <numbers>
#include <optional>
#include <span>
#include <stdexcept>
#include <thread>
#include <utility>

namespace tracker {
namespace {

// Default tracking config for tests
TrackingConfig make_test_tracking_config() {
    TrackingConfig config;
    config.max_lag_s = 1.0;
    config.time_chunking_rate_fps = 15;
    config.max_workers = 100;
    return config;
}

// Default camera config for tests
std::unordered_map<std::string, Camera> make_test_cameras() {
    Camera cam;
    cam.uid = "cam-1";
    cam.name = "Test Camera";
    cam.intrinsics = {
        905.0, 905.0, 640.0, 360.0, {0.0, 0.0, 0.0, 0.0}}; // fx, fy, cx, cy, distortion
    cam.extrinsics.translation = {0.0, 0.0, 3.0};          // 3m height
    cam.extrinsics.rotation = {-90.0, 0.0, 0.0};           // Looking straight down
    cam.extrinsics.scale = {1.0, 1.0, 1.0};
    return {{"cam-1", cam}};
}

// processed_count() is bumped after the publish callback returns, so poll instead of reading once.
int get_processed_count_wait(const TrackingWorker& worker, int expected) {
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
    while (worker.processed_count() < expected && std::chrono::steady_clock::now() < deadline) {
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    return worker.processed_count();
}

class TrackingWorkerTest : public ::testing::Test {
protected:
    void SetUp() override { Logger::init("warn"); }
    void TearDown() override { Logger::shutdown(); }

    TrackingConfig tracking_config_ = make_test_tracking_config();
    std::unordered_map<std::string, Camera> cameras_ = make_test_cameras();
};

TEST(VelocityRotationTest, ActivatesAboveOnThreshold) {
    VelocityRotationState state;

    const auto rotation = update_velocity_rotation(1.01, 0.0, state);

    EXPECT_TRUE(state.active);
    EXPECT_NEAR(rotation[2], 0.0, 1e-12);
    EXPECT_NEAR(rotation[3], 1.0, 1e-12);
}

TEST(VelocityRotationTest, InactiveStateIgnoresSpeedInsideHysteresisBand) {
    VelocityRotationState state;

    const auto rotation = update_velocity_rotation(0.75, 0.0, state);

    EXPECT_FALSE(state.active);
    EXPECT_EQ(rotation, (std::array<double, 4>{0.0, 0.0, 0.0, 1.0}));
}

TEST(VelocityRotationTest, ActiveStateStaysActiveInsideHysteresisBand) {
    VelocityRotationState state;
    update_velocity_rotation(1.1, 0.0, state);

    const auto rotation = update_velocity_rotation(0.75, 0.0, state);

    EXPECT_TRUE(state.active);
    EXPECT_NEAR(rotation[2], 0.0, 1e-12);
    EXPECT_NEAR(rotation[3], 1.0, 1e-12);
}

TEST(VelocityRotationTest, DeactivatesAtOffThresholdAndRetainsLastRotation) {
    VelocityRotationState state;
    const auto first_rotation = update_velocity_rotation(0.0, 1.1, state);

    const auto stopped_rotation = update_velocity_rotation(0.0, 0.5, state);

    EXPECT_FALSE(state.active);
    EXPECT_EQ(stopped_rotation, first_rotation);
}

TEST(VelocityRotationTest, UsesConfiguredFallbackOnlyWhenOrientationWasNeverObserved) {
    rv::tracking::TrackedObject track;
    track.vx = 0.0;
    track.vy = 1.1;
    VelocityRotationState state;

    const auto inferred = select_track_rotation(track, true, state).value;
    EXPECT_TRUE(state.active);
    EXPECT_NEAR(inferred[2], std::sin(std::numbers::pi / 4.0), 1e-12);
    EXPECT_NEAR(inferred[3], std::cos(std::numbers::pi / 4.0), 1e-12);

    state = {};
    const auto identity = select_track_rotation(track, false, state).value;
    EXPECT_FALSE(state.active);
    EXPECT_EQ(identity, (std::array<double, 4>{0.0, 0.0, 0.0, 1.0}));
}

TEST(VelocityRotationTest, UsesKalmanYawForObservedTrackBelowSpeedGate) {
    rv::tracking::TrackedObject track;
    track.yaw = 0.4;
    track.vx = 0.99;
    rv::tracking::orientation::setHasOrientation(track, true);
    VelocityRotationState state;

    const auto rotation = select_track_rotation(track, true, state).value;
    const auto expected = CoordinateTransformer::yawToQuaternion(track.yaw);

    EXPECT_EQ(rotation, expected);
    EXPECT_FALSE(state.active);
}

TEST(VelocityRotationTest, UsesKalmanYawAtYawResidualThreshold) {
    rv::tracking::TrackedObject track;
    track.yaw = 0.6;
    track.vx = 1.0;
    track.attributes[rv::tracking::orientation::ORIENTATION_OBSERVED] =
        rv::tracking::orientation::TRUE_VALUE;
    VelocityRotationState state;

    const auto rotation = select_track_rotation(track, true, state).value;
    const auto expected = CoordinateTransformer::yawToQuaternion(track.yaw);

    EXPECT_NEAR(rotation[2], expected[2], 1e-12);
    EXPECT_NEAR(rotation[3], expected[3], 1e-12);
}

TEST(VelocityRotationTest, UsesVelocityHeadingWhenObservedYawDisagrees) {
    rv::tracking::TrackedObject track;
    track.yaw = 0.0;
    track.vx = 0.0;
    track.vy = 2.0;
    rv::tracking::orientation::setHasOrientation(track, true);
    VelocityRotationState state;

    const auto rotation = select_track_rotation(track, false, state).value;

    EXPECT_DOUBLE_EQ(rotation[0], 0.0);
    EXPECT_DOUBLE_EQ(rotation[1], 0.0);
    EXPECT_NEAR(rotation[2], std::sin(std::numbers::pi / 4.0), 1e-12);
    EXPECT_NEAR(rotation[3], std::cos(std::numbers::pi / 4.0), 1e-12);
}

TEST(VelocityRotationTest, WrapsYawResidualAcrossPi) {
    rv::tracking::TrackedObject track;
    const double velocity_heading = -std::numbers::pi + 0.2;
    track.yaw = std::numbers::pi - 0.2;
    track.vx = 2.0 * std::cos(velocity_heading);
    track.vy = 2.0 * std::sin(velocity_heading);
    rv::tracking::orientation::setHasOrientation(track, true);
    VelocityRotationState state;

    const auto rotation = select_track_rotation(track, false, state).value;
    const auto expected = CoordinateTransformer::yawToQuaternion(track.yaw);

    EXPECT_NEAR(rotation[2], expected[2], 1e-12);
    EXPECT_NEAR(rotation[3], expected[3], 1e-12);
}

TEST(VelocityRotationTest, ReportsWhetherTheFilterYawIsPublished) {
    VelocityRotationState state;

    rv::tracking::TrackedObject unobserved;
    unobserved.vx = 2.0;
    EXPECT_FALSE(select_track_rotation(unobserved, true, state).filter_yaw)
        << "the velocity fallback is published";
    EXPECT_FALSE(select_track_rotation(unobserved, false, state).filter_yaw)
        << "the identity quaternion is published";

    rv::tracking::TrackedObject observed;
    observed.yaw = 0.4;
    observed.vx = 0.99;
    rv::tracking::orientation::setHasOrientation(observed, true);
    const auto filter = select_track_rotation(observed, true, state);
    EXPECT_TRUE(filter.filter_yaw);
    EXPECT_EQ(filter.value, CoordinateTransformer::yawToQuaternion(observed.yaw));

    rv::tracking::TrackedObject disagreeing;
    disagreeing.yaw = 0.0;
    disagreeing.vy = 2.0;
    rv::tracking::orientation::setHasOrientation(disagreeing, true);
    const auto heading = select_track_rotation(disagreeing, true, state);
    EXPECT_FALSE(heading.filter_yaw) << "the velocity heading is published";
    EXPECT_EQ(heading.value, CoordinateTransformer::yawToQuaternion(std::numbers::pi / 2.0));
}

// Test that worker processes chunks and calls publish callback
TEST_F(TrackingWorkerTest, ProcessesChunks_CallsPublishCallback) {
    std::mutex mtx;
    std::condition_variable cv;
    int publish_count = 0;
    std::string published_scene_id;
    std::string published_category;

    PublishCallback callback = [&](const std::string& scene_id, const std::string& scene_name,
                                   const std::string& category, const std::string& timestamp,
                                   const std::vector<Track>& tracks) {
        std::lock_guard lock(mtx);
        publish_count++;
        published_scene_id = scene_id;
        published_category = category;
        cv.notify_one();
    };

    TrackingScope scope{"scene-1", "person"};
    TrackingWorker worker(scope, "Test Scene", 2, callback, tracking_config_, cameras_);

    // Create chunk with detections
    Chunk chunk;
    chunk.scene_id = "scene-1";
    chunk.category = "person";
    chunk.chunk_time = std::chrono::steady_clock::now();

    DetectionBatch batch;
    batch.camera_id = "cam-1";
    batch.timestamp_iso = "2026-01-27T12:00:00.000Z";
    batch.detections.push_back(Detection{.id = 1, .bounding_box_px = {10, 20, 50, 100}});
    chunk.camera_batches.push_back(std::move(batch));

    EXPECT_TRUE(worker.try_enqueue(std::move(chunk)));

    // Wait for processing
    {
        std::unique_lock lock(mtx);
        EXPECT_TRUE(cv.wait_for(lock, std::chrono::seconds(1), [&] { return publish_count > 0; }));
    }

    EXPECT_EQ(publish_count, 1);
    EXPECT_EQ(published_scene_id, "scene-1");
    EXPECT_EQ(published_category, "person");
    EXPECT_EQ(get_processed_count_wait(worker, 1), 1);
}

// Test queue backpressure (drops when full)
TEST_F(TrackingWorkerTest, QueueFull_DropsChunk) {
    // Use a blocking callback to fill the queue
    std::mutex block_mtx;
    std::condition_variable block_cv;
    bool blocked = true;

    PublishCallback blocking_callback = [&](const std::string&, const std::string&,
                                            const std::string&, const std::string&,
                                            const std::vector<Track>&) {
        std::unique_lock lock(block_mtx);
        block_cv.wait(lock, [&] { return !blocked; });
    };

    TrackingScope scope{"scene-1", "person"};
    TrackingWorker worker(scope, "Test Scene", 2, blocking_callback, tracking_config_, cameras_);

    // Enqueue chunks to fill the queue
    for (int i = 0; i < 3; ++i) {
        Chunk chunk;
        chunk.scene_id = "scene-1";
        chunk.category = "person";
        chunk.chunk_time = std::chrono::steady_clock::now();

        DetectionBatch batch;
        batch.camera_id = "cam-1";
        batch.timestamp_iso = std::format("2026-01-27T12:00:{:02d}.000Z", i);
        chunk.camera_batches.push_back(std::move(batch));

        worker.try_enqueue(std::move(chunk));
    }

    // Give worker time to pick up one chunk (which will block)
    std::this_thread::sleep_for(std::chrono::milliseconds(50));

    // Queue should have been full at some point, causing drops
    // Note: exact count depends on timing, but dropped_count should be > 0
    // if we filled beyond capacity while processing was blocked

    // Unblock the callback
    {
        std::lock_guard lock(block_mtx);
        blocked = false;
    }
    block_cv.notify_all();

    // Give time for processing
    std::this_thread::sleep_for(std::chrono::milliseconds(100));

    // At least some chunks should have been processed
    EXPECT_GT(worker.processed_count(), 0);
}

// Test sentinel chunk causes worker to exit
TEST_F(TrackingWorkerTest, Sentinel_CausesExit) {
    int publish_count = 0;
    PublishCallback callback = [&](const std::string&, const std::string&, const std::string&,
                                   const std::string&,
                                   const std::vector<Track>&) { publish_count++; };

    TrackingScope scope{"scene-1", "person"};

    {
        TrackingWorker worker(scope, "Test Scene", 2, callback, tracking_config_, cameras_);

        // Enqueue a normal chunk first
        Chunk chunk;
        chunk.scene_id = "scene-1";
        chunk.category = "person";
        DetectionBatch batch;
        batch.camera_id = "cam-1";
        batch.timestamp_iso = "2026-01-27T12:00:00.000Z";
        chunk.camera_batches.push_back(std::move(batch));

        worker.try_enqueue(std::move(chunk));

        // Push sentinel to trigger shutdown
        worker.push_sentinel();

        // Worker destructor will join the thread
    }

    // Worker should have exited cleanly
    // If it didn't, the destructor would hang (test would timeout)
    EXPECT_GE(publish_count, 0); // May or may not have processed the chunk before sentinel
}

// Test tracking produces tracks from detections
TEST_F(TrackingWorkerTest, Tracking_ProducesTracksFromDetections) {
    std::vector<Track> published_tracks;
    std::mutex mtx;
    std::condition_variable cv;
    bool callback_called = false;

    PublishCallback callback = [&](const std::string&, const std::string&, const std::string&,
                                   const std::string&, const std::vector<Track>& tracks) {
        std::lock_guard lock(mtx);
        published_tracks = tracks;
        callback_called = true;
        cv.notify_one();
    };

    TrackingScope scope{"scene-1", "vehicle"};
    TrackingWorker worker(scope, "Test Scene", 2, callback, tracking_config_, cameras_);

    Chunk chunk;
    chunk.scene_id = "scene-1";
    chunk.category = "vehicle";
    chunk.chunk_time = std::chrono::steady_clock::now();

    DetectionBatch batch;
    batch.camera_id = "cam-1";
    batch.timestamp_iso = "2026-01-27T12:00:00.000Z";
    batch.detections.push_back(Detection{.id = 1, .bounding_box_px = {100, 200, 50, 100}});
    batch.detections.push_back(Detection{.id = 2, .bounding_box_px = {300, 400, 60, 120}});
    chunk.camera_batches.push_back(std::move(batch));

    worker.try_enqueue(std::move(chunk));

    // Wait for processing
    {
        std::unique_lock lock(mtx);
        // With real tracking, callback is always called but tracks may be empty
        // until the Kalman filter builds confidence
        ASSERT_TRUE(cv.wait_for(lock, std::chrono::seconds(1), [&] { return callback_called; }))
            << "Publish callback was never invoked";
    }

    // Check tracking output - tracks may be empty initially until Kalman filter builds confidence
    // With RobotVision tracking, tracks are only published once they become "reliable"
    // which requires multiple consistent detections
    for (const auto& track : published_tracks) {
        EXPECT_FALSE(track.id.empty()); // UUID string should not be empty
        EXPECT_EQ(track.category, "vehicle");
        // Uses identity quaternion
        EXPECT_EQ(track.rotation[3], 1.0);
    }
}

// Test scope accessor
TEST_F(TrackingWorkerTest, Scope_ReturnsCorrectScope) {
    PublishCallback callback = [](const std::string&, const std::string&, const std::string&,
                                  const std::string&, const std::vector<Track>&) {};

    TrackingScope scope{"my-scene", "my-category"};
    TrackingWorker worker(scope, "My Scene", 2, callback, tracking_config_, cameras_);

    EXPECT_EQ(worker.scope().scene_id, "my-scene");
    EXPECT_EQ(worker.scope().category, "my-category");
}

// Test that unknown camera in batch is skipped with warning (not crash)
TEST_F(TrackingWorkerTest, SkipsUnknownCamera_InBatch) {
    std::mutex mtx;
    std::condition_variable cv;
    int publish_count = 0;

    PublishCallback callback = [&](const std::string&, const std::string&, const std::string&,
                                   const std::string&, const std::vector<Track>&) {
        std::lock_guard lock(mtx);
        publish_count++;
        cv.notify_one();
    };

    TrackingScope scope{"scene-1", "person"};
    TrackingWorker worker(scope, "Test Scene", 2, callback, tracking_config_, cameras_);

    // Create chunk with camera_id NOT in cameras_ map (only "cam-1" exists)
    Chunk chunk;
    chunk.scene_id = "scene-1";
    chunk.category = "person";
    chunk.chunk_time = std::chrono::steady_clock::now();

    DetectionBatch batch;
    batch.camera_id = "unknown-camera"; // Not in cameras_ map
    batch.timestamp_iso = "2026-01-27T12:00:00.000Z";
    batch.detections.push_back(Detection{.id = 1, .bounding_box_px = {10, 20, 50, 100}});
    chunk.camera_batches.push_back(std::move(batch));

    EXPECT_TRUE(worker.try_enqueue(std::move(chunk)));

    // Wait for processing - worker should log warning and continue
    {
        std::unique_lock lock(mtx);
        cv.wait_for(lock, std::chrono::milliseconds(500), [&] { return publish_count > 0; });
    }

    // Worker should process chunk (call callback) but skip unknown camera detections
    EXPECT_EQ(publish_count, 1);
    EXPECT_EQ(get_processed_count_wait(worker, 1), 1);
}

// Test that empty chunk (no detections) flows through tracker and publishes
TEST_F(TrackingWorkerTest, EmptyChunk_FlowsThroughTracker) {
    std::mutex mtx;
    std::condition_variable cv;
    int publish_count = 0;
    std::string published_timestamp;
    std::vector<Track> published_tracks;

    PublishCallback callback = [&](const std::string&, const std::string&, const std::string&,
                                   const std::string& timestamp, const std::vector<Track>& tracks) {
        std::lock_guard lock(mtx);
        publish_count++;
        published_timestamp = timestamp;
        published_tracks = tracks;
        cv.notify_one();
    };

    TrackingScope scope{"scene-1", "person"};
    TrackingWorker worker(scope, "Test Scene", 2, callback, tracking_config_, cameras_);

    // Create chunk with empty camera_batches - tracker still advances time for aging
    Chunk chunk;
    chunk.scene_id = "scene-1";
    chunk.category = "person";
    chunk.chunk_time = std::chrono::steady_clock::now();

    EXPECT_TRUE(worker.try_enqueue(std::move(chunk)));

    {
        std::unique_lock lock(mtx);
        cv.wait_for(lock, std::chrono::milliseconds(500), [&] { return publish_count > 0; });
    }

    EXPECT_EQ(publish_count, 1);
    EXPECT_EQ(get_processed_count_wait(worker, 1), 1);
    // Empty detections -> no reliable tracks
    EXPECT_TRUE(published_tracks.empty());
    // Fallback timestamp should be valid ISO 8601
    EXPECT_FALSE(published_timestamp.empty());
    EXPECT_NE(published_timestamp.find('T'), std::string::npos);
    EXPECT_NE(published_timestamp.find('Z'), std::string::npos);
}

// Empty objects lists free-run: no detections is still publishable state.
// Regression for suppressing empties after the first empty publish (UI marks linger).
TEST_F(TrackingWorkerTest, EmptyChunks_PublishEveryTime) {
    std::mutex mtx;
    std::condition_variable cv;
    int publish_count = 0;
    std::vector<std::vector<Track>> published_track_lists;

    PublishCallback callback = [&](const std::string&, const std::string&, const std::string&,
                                   const std::string&, const std::vector<Track>& tracks) {
        std::lock_guard lock(mtx);
        publish_count++;
        published_track_lists.push_back(tracks);
        cv.notify_one();
    };

    TrackingScope scope{"scene-1", "person"};
    TrackingWorker worker(scope, "Test Scene", 2, callback, tracking_config_, cameras_);

    for (int i = 0; i < 2; ++i) {
        Chunk chunk;
        chunk.scene_id = "scene-1";
        chunk.category = "person";
        chunk.chunk_time = std::chrono::steady_clock::now();
        EXPECT_TRUE(worker.try_enqueue(std::move(chunk)));
    }

    {
        std::unique_lock lock(mtx);
        EXPECT_TRUE(cv.wait_for(lock, std::chrono::seconds(1), [&] { return publish_count >= 2; }));
    }

    EXPECT_EQ(publish_count, 2);
    EXPECT_EQ(get_processed_count_wait(worker, 2), 2);
    ASSERT_EQ(published_track_lists.size(), 2u);
    EXPECT_TRUE(published_track_lists[0].empty());
    EXPECT_TRUE(published_track_lists[1].empty());
}

// Test queue_depth() returns correct queue size
TEST_F(TrackingWorkerTest, QueueDepth_ReturnsCorrectSize) {
    // Use blocking callback to keep chunks in queue
    std::mutex block_mtx;
    std::condition_variable block_cv;
    std::atomic<bool> blocked{true};
    std::atomic<bool> in_callback{false};

    PublishCallback blocking_callback = [&](const std::string&, const std::string&,
                                            const std::string&, const std::string&,
                                            const std::vector<Track>&) {
        in_callback = true;
        std::unique_lock lock(block_mtx);
        block_cv.wait(lock, [&] { return !blocked.load(); });
    };

    TrackingScope scope{"scene-1", "person"};
    TrackingWorker worker(scope, "Test Scene", 10, blocking_callback, tracking_config_, cameras_);

    // Queue depth starts at 0
    EXPECT_EQ(worker.queue_depth(), 0);

    // Enqueue a chunk
    Chunk chunk1;
    chunk1.scene_id = "scene-1";
    chunk1.category = "person";
    chunk1.chunk_time = std::chrono::steady_clock::now();
    DetectionBatch batch1;
    batch1.camera_id = "cam-1";
    batch1.timestamp_iso = "2026-01-27T12:00:00.000Z";
    chunk1.camera_batches.push_back(std::move(batch1));
    worker.try_enqueue(std::move(chunk1));

    // Wait for worker to pick up first chunk (will block in callback)
    auto deadline1 = std::chrono::steady_clock::now() + std::chrono::seconds(5);
    while (!in_callback.load()) {
        ASSERT_LT(std::chrono::steady_clock::now(), deadline1)
            << "Timed out waiting for worker to enter callback";
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }

    // Enqueue second chunk - this should stay in queue
    Chunk chunk2;
    chunk2.scene_id = "scene-1";
    chunk2.category = "person";
    chunk2.chunk_time = std::chrono::steady_clock::now();
    DetectionBatch batch2;
    batch2.camera_id = "cam-1";
    batch2.timestamp_iso = "2026-01-27T12:00:01.000Z";
    chunk2.camera_batches.push_back(std::move(batch2));
    worker.try_enqueue(std::move(chunk2));

    // Queue should have 1 item (second chunk, first is being processed)
    EXPECT_EQ(worker.queue_depth(), 1);

    // Unblock and cleanup
    blocked = false;
    block_cv.notify_all();

    // Wait for processing to complete
    auto deadline2 = std::chrono::steady_clock::now() + std::chrono::seconds(5);
    while (worker.queue_depth() > 0) {
        ASSERT_LT(std::chrono::steady_clock::now(), deadline2)
            << "Timed out waiting for queue to drain";
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    EXPECT_EQ(worker.queue_depth(), 0);
}

// Test that queue full condition reliably increments dropped_count
TEST_F(TrackingWorkerTest, QueueFull_IncrementsDroppedCount) {
    // Use blocking callback to prevent any processing
    std::mutex block_mtx;
    std::condition_variable block_cv;
    std::atomic<bool> blocked{true};
    std::atomic<bool> in_callback{false};

    PublishCallback blocking_callback = [&](const std::string&, const std::string&,
                                            const std::string&, const std::string&,
                                            const std::vector<Track>&) {
        in_callback = true;
        std::unique_lock lock(block_mtx);
        block_cv.wait(lock, [&] { return !blocked.load(); });
    };

    TrackingScope scope{"scene-1", "person"};
    // Small queue capacity of 1
    TrackingWorker worker(scope, "Test Scene", 1, blocking_callback, tracking_config_, cameras_);

    EXPECT_EQ(worker.dropped_count(), 0);

    // Enqueue first chunk - will be picked up by worker and block
    Chunk chunk1;
    chunk1.scene_id = "scene-1";
    chunk1.category = "person";
    chunk1.chunk_time = std::chrono::steady_clock::now();
    DetectionBatch batch1;
    batch1.camera_id = "cam-1";
    batch1.timestamp_iso = "2026-01-27T12:00:00.000Z";
    chunk1.camera_batches.push_back(std::move(batch1));
    EXPECT_TRUE(worker.try_enqueue(std::move(chunk1)));

    // Wait for worker to pick up and block on first chunk (polling, not fixed sleep)
    auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
    while (!in_callback.load()) {
        ASSERT_LT(std::chrono::steady_clock::now(), deadline)
            << "Timed out waiting for worker to enter callback";
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }

    // Enqueue second chunk - fills queue (capacity=1)
    Chunk chunk2;
    chunk2.scene_id = "scene-1";
    chunk2.category = "person";
    chunk2.chunk_time = std::chrono::steady_clock::now();
    DetectionBatch batch2;
    batch2.camera_id = "cam-1";
    batch2.timestamp_iso = "2026-01-27T12:00:01.000Z";
    chunk2.camera_batches.push_back(std::move(batch2));
    EXPECT_TRUE(worker.try_enqueue(std::move(chunk2)));

    // Queue is now full. Third chunk should be dropped.
    Chunk chunk3;
    chunk3.scene_id = "scene-1";
    chunk3.category = "person";
    chunk3.chunk_time = std::chrono::steady_clock::now();
    DetectionBatch batch3;
    batch3.camera_id = "cam-1";
    batch3.timestamp_iso = "2026-01-27T12:00:02.000Z";
    chunk3.camera_batches.push_back(std::move(batch3));
    EXPECT_FALSE(worker.try_enqueue(std::move(chunk3))); // Should return false

    // Dropped count should be 1
    EXPECT_EQ(worker.dropped_count(), 1);

    // Unblock and cleanup
    {
        std::lock_guard lock(block_mtx);
        blocked = false;
    }
    block_cv.notify_all();
}

// Test that metadata_json is preserved end-to-end through the tracker pipeline:
// transform_detections() -> RobotVision tracker -> convert_tracks() -> Track::metadata_json.
//
// Uses max_unreliable_time_s = 0.0 so tracks become reliable on first observation,
// guaranteeing published tracks exist and the assertion is actually exercised.
TEST_F(TrackingWorkerTest, Tracking_MetadataJson_PreservedThroughTracker) {
    std::vector<Track> all_published_tracks;
    std::mutex mtx;
    std::condition_variable cv;
    int callback_count = 0;
    const int kChunksToSend = 3;

    PublishCallback callback = [&](const std::string&, const std::string&, const std::string&,
                                   const std::string&, const std::vector<Track>& tracks) {
        std::lock_guard lock(mtx);
        all_published_tracks.insert(all_published_tracks.end(), tracks.begin(), tracks.end());
        callback_count++;
        cv.notify_one();
    };

    // Set max_unreliable_time_s = 0.0 so tracks are reliable immediately
    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;

    TrackingScope scope{"scene-1", "person"};
    TrackingWorker worker(scope, "Test Scene", 10, callback, config, cameras_);

    const std::string expected_metadata = R"({"score":0.95})";

    for (int i = 0; i < kChunksToSend; ++i) {
        Chunk chunk;
        chunk.scene_id = "scene-1";
        chunk.category = "person";
        chunk.chunk_time = std::chrono::steady_clock::now();

        DetectionBatch batch;
        batch.camera_id = "cam-1";
        batch.timestamp_iso = std::format("2026-01-27T12:00:{:02d}.000Z", i);

        Detection det;
        det.id = 1;
        det.bounding_box_px = cv::Rect2f(100.0f, 200.0f, 50.0f, 100.0f);
        det.metadata_json = expected_metadata;
        det.reid_json = R"({"model_name":"test"})";
        batch.detections.push_back(std::move(det));

        chunk.camera_batches.push_back(std::move(batch));
        worker.try_enqueue(std::move(chunk));
    }

    // Wait for all chunks to be processed
    {
        std::unique_lock lock(mtx);
        ASSERT_TRUE(cv.wait_for(lock, std::chrono::seconds(2),
                                [&] { return callback_count >= kChunksToSend; }))
            << "Timed out waiting for " << kChunksToSend << " publish callbacks";
    }

    // At least one reliable track must have been published; if not, the test
    // isn't validating the metadata passthrough path at all.
    ASSERT_GT(all_published_tracks.size(), 0u)
        << "No reliable tracks published - metadata passthrough cannot be verified";

    // Non-ReID fields keep their merge behavior; ReID is carried only by the sighting.
    for (const auto& track : all_published_tracks) {
        rapidjson::Document metadata;
        ASSERT_FALSE(metadata.Parse(track.metadata_json.c_str()).HasParseError());
        ASSERT_TRUE(metadata.HasMember("score"));
        EXPECT_DOUBLE_EQ(metadata["score"].GetDouble(), 0.95);
        EXPECT_FALSE(metadata.HasMember("reid"));
        rapidjson::Document sighting;
        ASSERT_FALSE(sighting.Parse(track.reid_sighting_json.c_str()).HasParseError());
        EXPECT_STREQ(sighting["reid"]["model_name"].GetString(), "test");
        EXPECT_STREQ(sighting["camera_id"].GetString(), "cam-1");
        EXPECT_DOUBLE_EQ(sighting["bounding_box_px"]["width"].GetDouble(), 50.0);
        EXPECT_TRUE(sighting["timestamp"].IsString());
    }
}

TEST_F(TrackingWorkerTest, ReidSighting_ThreeFreshEmbeddingsThenPrediction) {
    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;
    std::vector<std::vector<Track>> frames;
    std::mutex mutex;
    std::condition_variable cv;
    TrackingWorker worker(
        {"scene-1", "person"}, "Scene", 4,
        [&](const std::string&, const std::string&, const std::string&, const std::string&,
            const std::vector<Track>& tracks) {
            std::lock_guard lock(mutex);
            frames.push_back(tracks);
            cv.notify_one();
        },
        config, cameras_);

    for (int i = 0; i < 5; ++i) {
        Chunk chunk;
        chunk.scene_id = "scene-1";
        chunk.category = "person";
        DetectionBatch batch;
        batch.camera_id = "cam-1";
        batch.timestamp_iso = std::format("2026-01-27T12:00:00.{:03d}Z", i * 67);
        batch.timestamp =
            std::chrono::system_clock::time_point(std::chrono::milliseconds(1000 + i * 67));
        if (i != 3) {
            Detection detection;
            detection.id = 1;
            detection.bounding_box_px = {100, 200, 50, 100};
            const int embedding = i < 3 ? i + 1 : 4;
            const double confidence = i < 3 ? 0.99 : 0.5;
            detection.metadata_json = R"({"age":{"label":"adult"}})";
            detection.reid_json = std::format(R"({{"embedding_vector":[[{},0]],"confidence":{}}})",
                                              embedding, confidence);
            detection.reid_confidence = confidence;
            batch.detections.push_back(std::move(detection));
        }
        chunk.camera_batches.push_back(std::move(batch));
        ASSERT_TRUE(worker.try_enqueue(std::move(chunk)));
        std::unique_lock lock(mutex);
        ASSERT_TRUE(cv.wait_for(lock, std::chrono::seconds(3),
                                [&] { return frames.size() >= static_cast<size_t>(i + 1); }));
    }

    ASSERT_FALSE(frames[0].empty());
    ASSERT_FALSE(frames[1].empty());
    ASSERT_FALSE(frames[2].empty());
    ASSERT_FALSE(frames[3].empty());
    ASSERT_FALSE(frames[4].empty());
    EXPECT_EQ(frames[0][0].id, frames[1][0].id);
    EXPECT_EQ(frames[1][0].id, frames[2][0].id);
    EXPECT_EQ(frames[2][0].id, frames[3][0].id);
    EXPECT_EQ(frames[3][0].id, frames[4][0].id);
    for (int i = 0; i < 3; ++i) {
        rapidjson::Document sighting;
        ASSERT_FALSE(sighting.Parse(frames[i][0].reid_sighting_json.c_str()).HasParseError());
        EXPECT_STREQ(sighting["camera_id"].GetString(), "cam-1");
        EXPECT_DOUBLE_EQ(sighting["bounding_box_px"]["width"].GetDouble(), 50.0);
        EXPECT_EQ(sighting["reid"]["embedding_vector"][0][0].GetInt(), i + 1);
        EXPECT_STREQ(sighting["timestamp"].GetString(),
                     std::format("2026-01-27T12:00:00.{:03d}Z", i * 67).c_str());
        EXPECT_FALSE(sighting.HasMember("chunk_id"));
        rapidjson::Document metadata;
        ASSERT_FALSE(metadata.Parse(frames[i][0].metadata_json.c_str()).HasParseError());
        EXPECT_FALSE(metadata.HasMember("reid"));
        EXPECT_STREQ(metadata["age"]["label"].GetString(), "adult");
    }
    EXPECT_TRUE(frames[3][0].reid_sighting_json.empty());
    rapidjson::Document predicted_metadata;
    ASSERT_FALSE(predicted_metadata.Parse(frames[3][0].metadata_json.c_str()).HasParseError());
    EXPECT_FALSE(predicted_metadata.HasMember("reid"));
    EXPECT_STREQ(predicted_metadata["age"]["label"].GetString(), "adult");

    rapidjson::Document latest_sighting;
    ASSERT_FALSE(latest_sighting.Parse(frames[4][0].reid_sighting_json.c_str()).HasParseError());
    EXPECT_EQ(latest_sighting["reid"]["embedding_vector"][0][0].GetInt(), 4);
    EXPECT_DOUBLE_EQ(latest_sighting["reid"]["confidence"].GetDouble(), 0.5);
}

// Test that confidence is preserved end-to-end through the tracker pipeline:
// toTrackerInputs() -> RobotVision tracker -> convert_tracks() -> Track::confidence.
//
// Uses max_unreliable_time_s = 0.0 so tracks become reliable on first observation.
TEST_F(TrackingWorkerTest, Tracking_Confidence_PreservedThroughTracker) {
    std::vector<Track> all_published_tracks;
    std::mutex mtx;
    std::condition_variable cv;
    int callback_count = 0;
    const int kChunksToSend = 3;

    PublishCallback callback = [&](const std::string&, const std::string&, const std::string&,
                                   const std::string&, const std::vector<Track>& tracks) {
        std::lock_guard lock(mtx);
        all_published_tracks.insert(all_published_tracks.end(), tracks.begin(), tracks.end());
        callback_count++;
        cv.notify_one();
    };

    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;

    TrackingScope scope{"scene-1", "person"};
    TrackingWorker worker(scope, "Test Scene", 10, callback, config, cameras_);

    const double expected_confidence = 0.91;

    for (int i = 0; i < kChunksToSend; ++i) {
        Chunk chunk;
        chunk.scene_id = "scene-1";
        chunk.category = "person";
        chunk.chunk_time = std::chrono::steady_clock::now();

        DetectionBatch batch;
        batch.camera_id = "cam-1";
        batch.timestamp_iso = std::format("2026-01-27T12:00:{:02d}.000Z", i);

        Detection det;
        det.id = 1;
        det.bounding_box_px = cv::Rect2f(100.0f, 200.0f, 50.0f, 100.0f);
        det.confidence = expected_confidence;
        batch.detections.push_back(std::move(det));

        chunk.camera_batches.push_back(std::move(batch));
        worker.try_enqueue(std::move(chunk));
    }

    {
        std::unique_lock lock(mtx);
        ASSERT_TRUE(cv.wait_for(lock, std::chrono::seconds(2),
                                [&] { return callback_count >= kChunksToSend; }))
            << "Timed out waiting for " << kChunksToSend << " publish callbacks";
    }

    ASSERT_GT(all_published_tracks.size(), 0u)
        << "No reliable tracks published - confidence passthrough cannot be verified";

    for (const auto& track : all_published_tracks) {
        ASSERT_TRUE(track.confidence.has_value())
            << "Track " << track.id << " is missing confidence";
        EXPECT_NEAR(*track.confidence, expected_confidence, 1e-9)
            << "Track " << track.id << " has wrong confidence";
    }
}

// The worker's ObjectClassConfig reaches its CoordinateTransformer: the same bbox publishes a
// different world position under TYPE_2 than under the default TYPE_1.
TEST_F(TrackingWorkerTest, Tracking_ObjectClassShiftTypeChangesPublishedPosition) {
    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;

    const auto first_track_position = [&](const ObjectClassConfig& object_class) {
        std::mutex mtx;
        std::condition_variable cv;
        std::optional<std::array<double, 3>> position;

        PublishCallback callback = [&](const std::string&, const std::string&, const std::string&,
                                       const std::string&, const std::vector<Track>& tracks) {
            std::lock_guard lock(mtx);
            if (!position && !tracks.empty()) {
                position = tracks.front().translation;
                cv.notify_one();
            }
        };

        TrackingScope scope{"scene-1", "plane"};
        TrackingWorker worker(scope, "Test Scene", 10, callback, config, cameras_, object_class);

        for (int i = 0; i < 3; ++i) {
            Chunk chunk;
            chunk.scene_id = "scene-1";
            chunk.category = "plane";
            chunk.chunk_time = std::chrono::steady_clock::now();

            DetectionBatch batch;
            batch.camera_id = "cam-1";
            batch.timestamp_iso = std::format("2026-01-27T12:00:{:02d}.000Z", i);
            batch.detections.push_back(
                Detection{.id = 1, .bounding_box_px = cv::Rect2f(600.0f, 400.0f, 80.0f, 200.0f)});
            chunk.camera_batches.push_back(std::move(batch));
            worker.try_enqueue(std::move(chunk));
        }

        std::unique_lock lock(mtx);
        EXPECT_TRUE(cv.wait_for(lock, std::chrono::seconds(2), [&] {
            return position.has_value();
        })) << "No reliable track published";
        return position.value_or(std::array<double, 3>{});
    };

    const auto type1 = first_track_position({});
    const auto type2 =
        first_track_position(ObjectClassConfig{.shift_type = ObjectClassConfig::kShiftType2});

    EXPECT_GT(std::hypot(type2[0] - type1[0], type2[1] - type1[1]), 0.1)
        << "TYPE_2 object class should change the processed track position";
}

// Pixel detections carry no orientation, so a turning track must not publish the Kalman yaw
// that the CTRV model integrates from the estimated turn rate.
TEST_F(TrackingWorkerTest, Tracking_CameraOnlyTurningTrack_PublishesIdentityRotation) {
    constexpr int kChunksToSend = 20;
    constexpr auto kFramePeriod = std::chrono::microseconds(66'667);
    constexpr double kRadiusPx = 250.0;
    constexpr double kRadPerFrame = 2.0 * std::numbers::pi / 30.0; // one turn per 2 s @ 15 FPS

    int callback_count = 0;
    size_t published_tracks = 0;
    double max_abs_yaw = 0.0;

    // Only the worker thread writes these; they are read after its destructor joins.
    PublishCallback callback = [&](const std::string&, const std::string&, const std::string&,
                                   const std::string&, const std::vector<Track>& tracks) {
        for (const auto& track : tracks) {
            const double yaw = 2.0 * std::atan2(track.rotation[2], track.rotation[3]);
            max_abs_yaw =
                std::max(max_abs_yaw, std::abs(std::remainder(yaw, 2.0 * std::numbers::pi)));
        }
        published_tracks += tracks.size();
        callback_count++;
    };

    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;

    {
        TrackingWorker worker({"scene-1", "person"}, "Test Scene", kChunksToSend, callback, config,
                              cameras_);

        for (int i = 0; i < kChunksToSend; ++i) {
            const double angle = kRadPerFrame * i;
            const auto foot_x = static_cast<float>(640.0 + kRadiusPx * std::cos(angle));
            const auto foot_y = static_cast<float>(360.0 + kRadiusPx * std::sin(angle));

            Chunk chunk;
            chunk.scene_id = "scene-1";
            chunk.category = "person";
            chunk.chunk_time = std::chrono::steady_clock::now();

            DetectionBatch batch;
            batch.camera_id = "cam-1";
            batch.timestamp = std::chrono::system_clock::time_point{} + i * kFramePeriod;
            batch.timestamp_iso = "2026-01-27T12:00:00.000Z";
            batch.detections.push_back(Detection{
                .id = 1,
                .bounding_box_px = cv::Rect2f(foot_x - 20.0f, foot_y - 80.0f, 40.0f, 80.0f)});
            chunk.camera_batches.push_back(std::move(batch));
            ASSERT_TRUE(worker.try_enqueue(std::move(chunk)));
        }
    } // Destructor processes every queued chunk before joining.

    ASSERT_EQ(callback_count, kChunksToSend);
    ASSERT_GT(published_tracks, 0u) << "No reliable tracks published";
    EXPECT_LT(max_abs_yaw, 1e-6) << "Camera-only track published yaw of " << max_abs_yaw
                                 << " rad (expected identity rotation)";
}

TEST_F(TrackingWorkerTest, Tracking_StationaryRotated3DTrack_PublishesDetectorYaw) {
    constexpr int kFrames = 10;
    constexpr auto kFramePeriod = std::chrono::microseconds(66'667);
    constexpr double kDetectorYaw = 0.8;

    auto cameras = make_test_cameras();
    cameras.at("cam-1").extrinsics.translation = {0.0, 0.0, 0.0};
    cameras.at("cam-1").extrinsics.rotation = {0.0, 0.0, 0.0};

    std::optional<Track> published_track;
    PublishCallback callback = [&](const std::string&, const std::string&, const std::string&,
                                   const std::string&, const std::vector<Track>& tracks) {
        if (!tracks.empty()) {
            published_track = tracks.front();
        }
    };

    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;
    {
        TrackingWorker worker({"scene-1", "vehicle"}, "Test Scene", kFrames, callback, config,
                              cameras);
        for (int frame = 0; frame < kFrames; ++frame) {
            Chunk chunk;
            chunk.scene_id = "scene-1";
            chunk.category = "vehicle";
            chunk.chunk_time = std::chrono::steady_clock::now();

            DetectionBatch batch;
            batch.camera_id = "cam-1";
            batch.timestamp = std::chrono::system_clock::time_point{} + frame * kFramePeriod;
            batch.timestamp_iso = "2026-01-27T12:00:00.000Z";
            batch.detections.push_back(
                Detection{.id = 1,
                          .translation = std::array<double, 3>{1.0, 2.0, 3.0},
                          .size = std::array<double, 3>{4.0, 2.0, 1.0},
                          .rotation = std::array<double, 4>{0.0, 0.0, std::sin(kDetectorYaw / 2.0),
                                                            std::cos(kDetectorYaw / 2.0)}});
            chunk.camera_batches.push_back(std::move(batch));
            ASSERT_TRUE(worker.try_enqueue(std::move(chunk)));
        }
    }

    ASSERT_TRUE(published_track.has_value()) << "No reliable 3D track published";
    EXPECT_LT(std::hypot(published_track->velocity[0], published_track->velocity[1]), 0.1);
    const double yaw = 2.0 * std::atan2(published_track->rotation[2], published_track->rotation[3]);
    EXPECT_NEAR(yaw, kDetectorYaw, 1e-3);
}

TEST_F(TrackingWorkerTest, Tracking_Mixed2DAnd3DMeasurementsPublishSingleTrackWith3DYaw) {
    constexpr int kFrames = 10;
    constexpr auto kFramePeriod = std::chrono::microseconds(66'667);
    constexpr double kDetectorYaw = 0.8;

    auto cameras = make_test_cameras();
    cameras.at("cam-1").extrinsics.translation = {0.0, 0.0, 3.0};
    cameras.at("cam-1").extrinsics.rotation = {180.0, 0.0, 0.0};
    Camera second_camera = cameras.at("cam-1");
    second_camera.uid = "cam-2";
    cameras.emplace("cam-2", std::move(second_camera));

    std::vector<Track> published_tracks;
    PublishCallback callback = [&](const std::string&, const std::string&, const std::string&,
                                   const std::string&, const std::vector<Track>& tracks) {
        if (!tracks.empty()) {
            published_tracks = tracks;
        }
    };

    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;
    {
        TrackingWorker worker({"scene-1", "vehicle"}, "Test Scene", kFrames, callback, config,
                              cameras);
        for (int frame = 0; frame < kFrames; ++frame) {
            Chunk chunk;
            chunk.scene_id = "scene-1";
            chunk.category = "vehicle";
            chunk.chunk_time = std::chrono::steady_clock::now();
            const auto timestamp = std::chrono::system_clock::time_point{} + frame * kFramePeriod;

            DetectionBatch pixel_batch;
            pixel_batch.camera_id = "cam-1";
            pixel_batch.timestamp = timestamp;
            pixel_batch.timestamp_iso = "2026-01-27T12:00:00.000Z";
            pixel_batch.detections.push_back(
                Detection{.id = 1, .bounding_box_px = cv::Rect2f(600.0f, 280.0f, 80.0f, 80.0f)});
            chunk.camera_batches.push_back(std::move(pixel_batch));

            DetectionBatch sensor_batch;
            sensor_batch.camera_id = "cam-2";
            sensor_batch.timestamp = timestamp;
            sensor_batch.timestamp_iso = "2026-01-27T12:00:00.000Z";
            sensor_batch.detections.push_back(
                Detection{.id = 2,
                          .translation = std::array<double, 3>{0.0, 0.0, 3.0},
                          .size = std::array<double, 3>{1.0, 1.0, 1.0},
                          .rotation = std::array<double, 4>{0.0, 0.0, -std::sin(kDetectorYaw / 2.0),
                                                            std::cos(kDetectorYaw / 2.0)}});
            chunk.camera_batches.push_back(std::move(sensor_batch));
            ASSERT_TRUE(worker.try_enqueue(std::move(chunk)));
        }
    }

    ASSERT_EQ(published_tracks.size(), 1u);
    const double yaw = 2.0 * std::atan2(published_tracks.front().rotation[2],
                                        published_tracks.front().rotation[3]);
    EXPECT_NEAR(yaw, kDetectorYaw, 1e-3);
}

TEST_F(TrackingWorkerTest, Tracking_StackedFloor3DDetectionsFromTwoCamerasPublishSeparateTracks) {
    // Same XY, 3 m apart in z: birth clustering must use XYZ because both detections carry measured
    // z.
    constexpr int kFrames = 10;
    constexpr auto kFramePeriod = std::chrono::microseconds(66'667);

    auto cameras = make_test_cameras();
    cameras.at("cam-1").extrinsics.translation = {0.0, 0.0, 0.0};
    cameras.at("cam-1").extrinsics.rotation = {0.0, 0.0, 0.0};
    Camera second_camera = cameras.at("cam-1");
    second_camera.uid = "cam-2";
    cameras.emplace("cam-2", std::move(second_camera));

    std::vector<Track> published_tracks;
    PublishCallback callback = [&](const std::string&, const std::string&, const std::string&,
                                   const std::string&, const std::vector<Track>& tracks) {
        if (!tracks.empty()) {
            published_tracks = tracks;
        }
    };

    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;
    {
        TrackingWorker worker({"scene-1", "person"}, "Test Scene", kFrames, callback, config,
                              cameras);
        for (int frame = 0; frame < kFrames; ++frame) {
            Chunk chunk;
            chunk.scene_id = "scene-1";
            chunk.category = "person";
            chunk.chunk_time = std::chrono::steady_clock::now();
            const auto timestamp = std::chrono::system_clock::time_point{} + frame * kFramePeriod;

            for (const auto& [camera_id, z] : {std::pair{"cam-1", 0.9}, std::pair{"cam-2", 3.9}}) {
                DetectionBatch batch;
                batch.camera_id = camera_id;
                batch.timestamp = timestamp;
                batch.timestamp_iso = "2026-01-27T12:00:00.000Z";
                batch.detections.push_back(
                    Detection{.id = 1,
                              .translation = std::array<double, 3>{1.0, 2.0, z},
                              .size = std::array<double, 3>{0.5, 0.5, 1.8}});
                chunk.camera_batches.push_back(std::move(batch));
            }
            ASSERT_TRUE(worker.try_enqueue(std::move(chunk)));
        }
    }

    ASSERT_EQ(published_tracks.size(), 2u) << "stacked 3D detections must not fuse into one track";
    std::array<double, 2> heights = {published_tracks[0].translation[2],
                                     published_tracks[1].translation[2]};
    std::ranges::sort(heights);
    EXPECT_NEAR(heights[0], 0.9, 0.05);
    EXPECT_NEAR(heights[1], 3.9, 0.05);
}

TEST_F(TrackingWorkerTest, Tracking_Climbing3DDetectionPublishesHeightAndVerticalVelocity) {
    constexpr int kFrames = 45;
    constexpr double kFrameSeconds = 1.0 / 15.0;
    constexpr double kClimbRate = 0.5; // m/s

    auto cameras = make_test_cameras();
    cameras.at("cam-1").extrinsics.translation = {0.0, 0.0, 0.0};
    cameras.at("cam-1").extrinsics.rotation = {0.0, 0.0, 0.0};

    std::optional<Track> published_track;
    PublishCallback callback = [&](const std::string&, const std::string&, const std::string&,
                                   const std::string&, const std::vector<Track>& tracks) {
        if (!tracks.empty()) {
            published_track = tracks.front();
        }
    };

    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;
    double last_z = 0.0;
    {
        TrackingWorker worker({"scene-1", "drone"}, "Test Scene", kFrames, callback, config,
                              cameras);
        for (int frame = 0; frame < kFrames; ++frame) {
            const double t = frame * kFrameSeconds;
            last_z = 1.0 + kClimbRate * t;

            Chunk chunk;
            chunk.scene_id = "scene-1";
            chunk.category = "drone";
            chunk.chunk_time = std::chrono::steady_clock::now();

            DetectionBatch batch;
            batch.camera_id = "cam-1";
            batch.timestamp = std::chrono::system_clock::time_point{} +
                              std::chrono::duration_cast<std::chrono::system_clock::duration>(
                                  std::chrono::duration<double>(t));
            batch.timestamp_iso = "2026-01-27T12:00:00.000Z";
            batch.detections.push_back(
                Detection{.id = 1,
                          .translation = std::array<double, 3>{1.0, 2.0, last_z},
                          .size = std::array<double, 3>{0.5, 0.5, 0.3}});
            chunk.camera_batches.push_back(std::move(batch));
            ASSERT_TRUE(worker.try_enqueue(std::move(chunk)));
        }
    }

    ASSERT_TRUE(published_track.has_value()) << "No reliable 3D track published";
    EXPECT_NEAR(published_track->translation[2], last_z, 0.2);
    EXPECT_NEAR(published_track->velocity[2], kClimbRate, 0.2);
    EXPECT_LT(std::hypot(published_track->velocity[0], published_track->velocity[1]), 0.1);
    // Filter yaw rate about world Z only; ωx and ωy stay 0.
    EXPECT_EQ(published_track->angular_velocity[0], 0.0);
    EXPECT_EQ(published_track->angular_velocity[1], 0.0);
}

TEST_F(TrackingWorkerTest, Tracking_RotationFromVelocityEnabled_PublishesVelocityHeading) {
    constexpr int kChunksToSend = 30;
    constexpr auto kFramePeriod = std::chrono::microseconds(66'667);
    constexpr float kStepPx = 20.0f;
    constexpr float kFootY = 600.0f;

    std::optional<Track> last_track;

    // Only the worker thread writes this; it is read after the destructor joins.
    PublishCallback callback = [&](const std::string&, const std::string&, const std::string&,
                                   const std::string&, const std::vector<Track>& tracks) {
        if (!tracks.empty()) {
            last_track = tracks.front();
        }
    };

    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;

    {
        TrackingWorker worker({"scene-1", "vehicle"}, "Test Scene", kChunksToSend, callback, config,
                              cameras_, ObjectClassConfig{.rotation_from_velocity = true});

        for (int i = 0; i < kChunksToSend; ++i) {
            const float foot_x = 1000.0f - kStepPx * static_cast<float>(i);

            Chunk chunk;
            chunk.scene_id = "scene-1";
            chunk.category = "vehicle";
            chunk.chunk_time = std::chrono::steady_clock::now();

            DetectionBatch batch;
            batch.camera_id = "cam-1";
            batch.timestamp = std::chrono::system_clock::time_point{} + i * kFramePeriod;
            batch.timestamp_iso = "2026-01-27T12:00:00.000Z";
            batch.detections.push_back(Detection{
                .id = 1,
                .bounding_box_px = cv::Rect2f(foot_x - 20.0f, kFootY - 80.0f, 40.0f, 80.0f)});
            chunk.camera_batches.push_back(std::move(batch));
            ASSERT_TRUE(worker.try_enqueue(std::move(chunk)));
        }
    }

    ASSERT_TRUE(last_track.has_value()) << "No reliable tracks published";
    const double vx = last_track->velocity[0];
    const double vy = last_track->velocity[1];
    ASSERT_GT(std::hypot(vx, vy), kRotationSpeedThresholdOn) << "Track never exceeded on-speed";

    const double yaw = 2.0 * std::atan2(last_track->rotation[2], last_track->rotation[3]);
    EXPECT_NEAR(std::remainder(yaw - std::atan2(vy, vx), 2.0 * std::numbers::pi), 0.0, 1e-9);
    EXPECT_GT(std::abs(yaw), 0.5) << "Heading along -X should not be identity rotation";
}

// Test camera geometry: foot_y=600 projects to world y≈11.5 m, foot_y=700 to y≈8 m (>2 m apart).
constexpr float kMovingFootY = 600.0f;
constexpr float kStaticFootY = 700.0f;
constexpr double kTrackSplitWorldY = 9.75;
constexpr std::array<double, 4> kIdentityRotation = {0.0, 0.0, 0.0, 1.0};

double published_yaw(const Track& track) {
    return 2.0 * std::atan2(track.rotation[2], track.rotation[3]);
}

const Track* find_track(const std::vector<Track>& tracks, bool moving) {
    const auto it = std::ranges::find_if(tracks, [moving](const Track& t) {
        return (t.translation[1] > kTrackSplitWorldY) == moving;
    });
    return it == tracks.end() ? nullptr : &*it;
}

// Runs a rotation-enabled worker over per-frame foot points; returns tracks published per frame.
std::vector<std::vector<Track>>
run_rotation_worker(const std::unordered_map<std::string, Camera>& cameras,
                    const std::vector<std::vector<cv::Point2f>>& feet_per_frame) {
    constexpr auto kFramePeriod = std::chrono::microseconds(66'667);
    std::vector<std::vector<Track>> published;

    // Only the worker thread writes this; it is read after the destructor joins.
    PublishCallback callback = [&](const std::string&, const std::string&, const std::string&,
                                   const std::string&, const std::vector<Track>& tracks) {
        published.push_back(tracks);
    };

    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;
    {
        TrackingWorker worker({"scene-1", "vehicle"}, "Test Scene",
                              static_cast<int>(feet_per_frame.size()), callback, config, cameras,
                              ObjectClassConfig{.rotation_from_velocity = true});
        for (size_t i = 0; i < feet_per_frame.size(); ++i) {
            Chunk chunk;
            chunk.scene_id = "scene-1";
            chunk.category = "vehicle";
            chunk.chunk_time = std::chrono::steady_clock::now();

            DetectionBatch batch;
            batch.camera_id = "cam-1";
            batch.timestamp =
                std::chrono::system_clock::time_point{} + static_cast<int>(i) * kFramePeriod;
            batch.timestamp_iso = "2026-01-27T12:00:00.000Z";
            for (size_t k = 0; k < feet_per_frame[i].size(); ++k) {
                const auto& foot = feet_per_frame[i][k];
                batch.detections.push_back(Detection{
                    .id = static_cast<int32_t>(k + 1),
                    .bounding_box_px = cv::Rect2f(foot.x - 20.0f, foot.y - 80.0f, 40.0f, 80.0f)});
            }
            chunk.camera_batches.push_back(std::move(batch));
            EXPECT_TRUE(worker.try_enqueue(std::move(chunk)));
        }
    }
    return published;
}

TEST_F(TrackingWorkerTest, Tracking_RotationFromVelocity_TracksKeepSeparateState) {
    constexpr int kFrames = 30;
    std::vector<std::vector<cv::Point2f>> feet(kFrames);
    for (int i = 0; i < kFrames; ++i) {
        feet[i] = {{1000.0f - 20.0f * static_cast<float>(i), kMovingFootY}, {640.0f, kStaticFootY}};
    }

    const auto published = run_rotation_worker(cameras_, feet);

    ASSERT_EQ(published.size(), static_cast<size_t>(kFrames));
    const auto& last = published.back();
    const Track* moving = find_track(last, true);
    const Track* stationary = find_track(last, false);
    ASSERT_NE(moving, nullptr);
    ASSERT_NE(stationary, nullptr);

    ASSERT_GT(std::hypot(moving->velocity[0], moving->velocity[1]), kRotationSpeedThresholdOn);
    EXPECT_GT(std::abs(published_yaw(*moving)), 2.5) << "Moving track should head along -X";
    EXPECT_LT(std::hypot(stationary->velocity[0], stationary->velocity[1]),
              kRotationSpeedThresholdOff);
    EXPECT_EQ(stationary->rotation, kIdentityRotation)
        << "Stationary track must not inherit the moving track's heading";
}

TEST_F(TrackingWorkerTest, Tracking_RotationFromVelocity_NewTrackStartsFromIdentity) {
    constexpr int kFrames = 30;
    constexpr int kNewTrackFrame = 20;
    std::vector<std::vector<cv::Point2f>> feet(kFrames);
    for (int i = 0; i < kFrames; ++i) {
        feet[i] = {{1000.0f - 20.0f * static_cast<float>(i), kMovingFootY}};
        if (i >= kNewTrackFrame) {
            feet[i].push_back({640.0f, kStaticFootY});
        }
    }

    const auto published = run_rotation_worker(cameras_, feet);

    ASSERT_EQ(published.size(), static_cast<size_t>(kFrames));
    const auto& frame = published[kNewTrackFrame];
    const Track* existing = find_track(frame, true);
    const Track* fresh = find_track(frame, false);
    ASSERT_NE(existing, nullptr);
    ASSERT_NE(fresh, nullptr) << "New track should be published on its first frame";

    EXPECT_NE(existing->rotation, kIdentityRotation)
        << "Existing track should already publish a velocity heading";
    EXPECT_EQ(fresh->rotation, kIdentityRotation) << "New track must start from identity";
    EXPECT_NE(fresh->id, existing->id);
}

// -----------------------------------------------------------------
// Multi-camera metadata fusion tests
//
// These regression tests verify per-field fusion, confidence-based winner
// selection, latest-camera fallback, and clearing across subsequent chunks.
//
// Camera setup: both cameras share identical extrinsics (same position,
// same orientation, looking straight down). The same pixel bounding box
// therefore projects to the exact same world coordinate, so the Hungarian
// matcher always assigns both cameras' detections to one shared track.
// -----------------------------------------------------------------

// Two-camera map: cam-1 and cam-2 at identical positions so the same pixel
// bbox projects to the same world point, guaranteeing both detections merge
// into one track.
std::unordered_map<std::string, Camera> make_two_cameras() {
    auto cameras = make_test_cameras(); // cam-1 already configured
    Camera cam2;
    cam2.uid = "cam-2";
    cam2.name = "Test Camera 2";
    cam2.intrinsics = {905.0, 905.0, 640.0, 360.0, {0.0, 0.0, 0.0, 0.0}};
    cam2.extrinsics.translation = {0.0, 0.0, 3.0}; // identical to cam-1
    cam2.extrinsics.rotation = {-90.0, 0.0, 0.0};
    cam2.extrinsics.scale = {1.0, 1.0, 1.0};
    cameras["cam-2"] = cam2;
    return cameras;
}

// Helper: build a single-detection batch for a given camera.
// receive_time_offset_ms offsets the receive_time from now so that
// chunk sorting (earliest first) is deterministic.
DetectionBatch make_batch(const std::string& camera_id, int chunk_index, int receive_time_offset_ms,
                          const std::string& metadata_json,
                          std::optional<double> confidence = std::nullopt) {
    DetectionBatch batch;
    batch.camera_id = camera_id;
    batch.receive_time =
        std::chrono::steady_clock::now() + std::chrono::milliseconds(receive_time_offset_ms);
    batch.timestamp_iso =
        std::format("2026-01-27T12:00:{:02d}.{:03d}Z", chunk_index, receive_time_offset_ms);
    Detection det;
    det.bounding_box_px = cv::Rect2f(100.0f, 200.0f, 50.0f, 100.0f);
    rapidjson::Document metadata;
    metadata.Parse(metadata_json.c_str());
    parse_detection_metadata(metadata, det);
    det.confidence = confidence;
    batch.detections.push_back(std::move(det));
    return batch;
}

// ReID winner's embedding and provenance stay linked; other fields fuse independently.

TEST_F(TrackingWorkerTest, Tracking_MultiCamera_ReidProvenanceMatchesWinningDetection) {
    std::vector<Track> tracks;
    std::mutex mutex;
    std::condition_variable cv;
    int callbacks = 0;
    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;
    TrackingWorker worker(
        {"scene-1", "person"}, "Scene", 10,
        [&](const std::string&, const std::string&, const std::string&, const std::string&,
            const std::vector<Track>& published) {
            std::lock_guard lock(mutex);
            tracks.insert(tracks.end(), published.begin(), published.end());
            ++callbacks;
            cv.notify_one();
        },
        config, make_two_cameras());

    for (int i = 0; i < 4; ++i) {
        Chunk chunk;
        chunk.scene_id = "scene-1";
        chunk.category = "person";
        chunk.camera_batches.push_back(make_batch(
            "cam-1", i, 0,
            R"({"reid":{"embedding_vector":[[1,0]],"confidence":0.9},"gender":{"label":"female","confidence":0.9}})"));
        chunk.camera_batches.push_back(make_batch(
            "cam-2", i, 1,
            R"({"reid":{"embedding_vector":[[2,0]],"confidence":0.7},"age":{"label":"adult"}})"));
        ASSERT_TRUE(worker.try_enqueue(std::move(chunk)));
        std::unique_lock lock(mutex);
        ASSERT_TRUE(cv.wait_for(lock, std::chrono::seconds(3), [&] { return callbacks > i; }));
    }

    ASSERT_FALSE(tracks.empty());
    rapidjson::Document metadata;
    ASSERT_FALSE(metadata.Parse(tracks.back().metadata_json.c_str()).HasParseError());
    EXPECT_FALSE(metadata.HasMember("reid"));
    rapidjson::Document sighting;
    ASSERT_FALSE(sighting.Parse(tracks.back().reid_sighting_json.c_str()).HasParseError());
    EXPECT_EQ(sighting["reid"]["embedding_vector"][0][0].GetInt(), 1);
    EXPECT_STREQ(sighting["camera_id"].GetString(), "cam-1");
    EXPECT_STREQ(sighting["timestamp"].GetString(), "2026-01-27T12:00:03.000Z");
    EXPECT_DOUBLE_EQ(sighting["bounding_box_px"]["width"].GetDouble(), 50.0);
    EXPECT_STREQ(metadata["gender"]["label"].GetString(), "female");
    EXPECT_STREQ(metadata["age"]["label"].GetString(), "adult");
}

// Scenario 1 - higher confidence wins over lower confidence for the same field.
//
// cam-1 (earlier receive_time, processed first): gender=female  confidence=0.9  <- should WIN
// cam-2 (later  receive_time, processed last) : gender=male     confidence=0.7
//
// Expected behaviour: "female" wins (highest confidence)
TEST_F(TrackingWorkerTest, Tracking_MultiCamera_HigherConfidenceMetadataWins) {
    std::vector<Track> all_tracks;
    std::mutex mtx;
    std::condition_variable cv;
    int callback_count = 0;
    const int kChunksToSend = 4;

    PublishCallback callback = [&](const std::string&, const std::string&, const std::string&,
                                   const std::string&, const std::vector<Track>& tracks) {
        std::lock_guard lock(mtx);
        all_tracks.insert(all_tracks.end(), tracks.begin(), tracks.end());
        callback_count++;
        cv.notify_one();
    };

    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0; // tracks become reliable immediately

    TrackingWorker worker({"scene-1", "person"}, "Test Scene", 10, callback, config,
                          make_two_cameras());

    const std::string meta_high =
        R"({"gender":{"label":"female","confidence":0.9,"model_name":"m1"}})";
    const std::string meta_low =
        R"({"gender":{"label":"male","confidence":0.7,"model_name":"m1"}})";

    for (int i = 0; i < kChunksToSend; ++i) {
        Chunk chunk;
        chunk.scene_id = "scene-1";
        chunk.category = "person";
        chunk.chunk_time = std::chrono::steady_clock::now();
        // cam-1 offset=0 (earlier), cam-2 offset=1 (later) -> cam-2 is last after sort
        chunk.camera_batches.push_back(make_batch("cam-1", i, 0, meta_high));
        chunk.camera_batches.push_back(make_batch("cam-2", i, 1, meta_low));
        worker.try_enqueue(std::move(chunk));
    }

    {
        std::unique_lock lock(mtx);
        ASSERT_TRUE(cv.wait_for(lock, std::chrono::seconds(3),
                                [&] { return callback_count >= kChunksToSend; }));
    }
    ASSERT_FALSE(all_tracks.empty()) << "No reliable tracks published";

    for (const auto& track : all_tracks) {
        if (track.metadata_json.empty())
            continue; // skip heartbeat frames with no detections
        EXPECT_NE(track.metadata_json.find("female"), std::string::npos)
            << "Higher-confidence 'female' should win. Got: " << track.metadata_json;
        EXPECT_EQ(track.metadata_json.find("\"male\""), std::string::npos)
            << "Lower-confidence 'male' should be absent. Got: " << track.metadata_json;
    }
}

// Scenario 2 - disjoint fields from different cameras must all survive in the merged output.
//
// cam-1: plate number only
// cam-2: gender only
//
// Expected behaviour: Track.metadata_json contains both "plate" and "gender"
TEST_F(TrackingWorkerTest, Tracking_MultiCamera_DisjointMetadataFieldsMerged) {
    std::vector<Track> all_tracks;
    std::mutex mtx;
    std::condition_variable cv;
    int callback_count = 0;
    const int kChunksToSend = 4;

    PublishCallback callback = [&](const std::string&, const std::string&, const std::string&,
                                   const std::string&, const std::vector<Track>& tracks) {
        std::lock_guard lock(mtx);
        all_tracks.insert(all_tracks.end(), tracks.begin(), tracks.end());
        callback_count++;
        cv.notify_one();
    };

    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;

    TrackingWorker worker({"scene-1", "vehicle"}, "Test Scene", 10, callback, config,
                          make_two_cameras());

    const std::string meta_plate = R"({"plate":{"label":"XYZ-789","model_name":"lpr"}})";
    const std::string meta_gender =
        R"({"gender":{"label":"female","confidence":0.85,"model_name":"m1"}})";

    for (int i = 0; i < kChunksToSend; ++i) {
        Chunk chunk;
        chunk.scene_id = "scene-1";
        chunk.category = "vehicle";
        chunk.chunk_time = std::chrono::steady_clock::now();
        chunk.camera_batches.push_back(make_batch("cam-1", i, 0, meta_plate));
        chunk.camera_batches.push_back(make_batch("cam-2", i, 1, meta_gender));
        worker.try_enqueue(std::move(chunk));
    }

    {
        std::unique_lock lock(mtx);
        ASSERT_TRUE(cv.wait_for(lock, std::chrono::seconds(3),
                                [&] { return callback_count >= kChunksToSend; }));
    }
    ASSERT_FALSE(all_tracks.empty()) << "No reliable tracks published";

    for (const auto& track : all_tracks) {
        if (track.metadata_json.empty())
            continue;
        EXPECT_NE(track.metadata_json.find("plate"), std::string::npos)
            << "cam-1's 'plate' field should survive merge. Got: " << track.metadata_json;
        EXPECT_NE(track.metadata_json.find("gender"), std::string::npos)
            << "cam-2's 'gender' field should survive merge. Got: " << track.metadata_json;
    }
}

// Scenario 3 - when no camera provides a confidence score, the latest camera
// chunk (highest receive_time) wins for a contested field.
//
// cam-1 (earlier): age=adult   no confidence
// cam-2 (later)  : age=senior  no confidence  <- should WIN (latest)
//
// "senior" wins because cam-2 is last in the sorted batch.
// This is the correct fallback, so this test documents and locks in the rule.
TEST_F(TrackingWorkerTest, Tracking_MultiCamera_FallbackToLatestCameraWhenNoConfidence) {
    std::vector<Track> all_tracks;
    std::mutex mtx;
    std::condition_variable cv;
    int callback_count = 0;
    const int kChunksToSend = 4;

    PublishCallback callback = [&](const std::string&, const std::string&, const std::string&,
                                   const std::string&, const std::vector<Track>& tracks) {
        std::lock_guard lock(mtx);
        all_tracks.insert(all_tracks.end(), tracks.begin(), tracks.end());
        callback_count++;
        cv.notify_one();
    };

    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;

    TrackingWorker worker({"scene-1", "person"}, "Test Scene", 10, callback, config,
                          make_two_cameras());

    const std::string meta_earlier = R"({"age":{"label":"adult","model_name":"m1"}})";
    const std::string meta_later = R"({"age":{"label":"senior","model_name":"m1"}})";

    for (int i = 0; i < kChunksToSend; ++i) {
        Chunk chunk;
        chunk.scene_id = "scene-1";
        chunk.category = "person";
        chunk.chunk_time = std::chrono::steady_clock::now();
        chunk.camera_batches.push_back(make_batch("cam-1", i, 0, meta_earlier)); // earlier
        chunk.camera_batches.push_back(make_batch("cam-2", i, 1, meta_later));   // later
        worker.try_enqueue(std::move(chunk));
    }

    {
        std::unique_lock lock(mtx);
        ASSERT_TRUE(cv.wait_for(lock, std::chrono::seconds(3),
                                [&] { return callback_count >= kChunksToSend; }));
    }
    ASSERT_FALSE(all_tracks.empty()) << "No reliable tracks published";

    for (const auto& track : all_tracks) {
        if (track.metadata_json.empty())
            continue;
        EXPECT_NE(track.metadata_json.find("senior"), std::string::npos)
            << "Latest-camera fallback should pick 'senior'. Got: " << track.metadata_json;
        EXPECT_EQ(track.metadata_json.find("adult"), std::string::npos)
            << "'adult' from earlier camera should be absent. Got: " << track.metadata_json;
    }
}

// Scenario 4 - result must be deterministic: whether the higher-confidence value comes from the
// earlier or later camera batch must not change the winner when confidence values differ.
//
// Run A: cam-1 (high conf=0.9 female, earlier) then cam-2 (low conf=0.7 male, later)
// Run B: cam-1 (low  conf=0.7 male,  earlier) then cam-2 (high conf=0.9 female, later)
//
// Both runs must produce "female" as the winner.
TEST_F(TrackingWorkerTest, Tracking_MultiCamera_WinnerIsDeterministicRegardlessOfCameraOrder) {
    const std::string meta_high =
        R"({"gender":{"label":"female","confidence":0.9,"model_name":"m1"}})";
    const std::string meta_low =
        R"({"gender":{"label":"male","confidence":0.7,"model_name":"m1"}})";

    auto run_with_order = [&](bool high_conf_camera_is_first) -> std::string {
        std::vector<Track> all_tracks;
        std::mutex mtx;
        std::condition_variable cv;
        int callback_count = 0;
        const int kChunksToSend = 4;

        PublishCallback callback = [&](const std::string&, const std::string&, const std::string&,
                                       const std::string&, const std::vector<Track>& tracks) {
            std::lock_guard lock(mtx);
            all_tracks.insert(all_tracks.end(), tracks.begin(), tracks.end());
            callback_count++;
            cv.notify_one();
        };

        TrackingConfig config = make_test_tracking_config();
        config.max_unreliable_time_s = 0.0;

        TrackingWorker worker({"scene-1", "person"}, "Test Scene", 10, callback, config,
                              make_two_cameras());

        for (int i = 0; i < kChunksToSend; ++i) {
            Chunk chunk;
            chunk.scene_id = "scene-1";
            chunk.category = "person";
            chunk.chunk_time = std::chrono::steady_clock::now();
            if (high_conf_camera_is_first) {
                chunk.camera_batches.push_back(make_batch("cam-1", i, 0, meta_high)); // first
                chunk.camera_batches.push_back(make_batch("cam-2", i, 1, meta_low));  // last
            } else {
                chunk.camera_batches.push_back(make_batch("cam-1", i, 0, meta_low));  // first
                chunk.camera_batches.push_back(make_batch("cam-2", i, 1, meta_high)); // last
            }
            worker.try_enqueue(std::move(chunk));
        }

        {
            std::unique_lock lock(mtx);
            EXPECT_TRUE(cv.wait_for(lock, std::chrono::seconds(3),
                                    [&] { return callback_count >= kChunksToSend; }));
        }

        // Return the last non-empty metadata seen
        for (auto it = all_tracks.rbegin(); it != all_tracks.rend(); ++it) {
            if (!it->metadata_json.empty())
                return it->metadata_json;
        }
        return {};
    };

    const std::string result_a = run_with_order(true);  // high-conf camera first
    const std::string result_b = run_with_order(false); // high-conf camera last

    ASSERT_FALSE(result_a.empty()) << "No metadata in run A";
    ASSERT_FALSE(result_b.empty()) << "No metadata in run B";

    EXPECT_NE(result_a.find("female"), std::string::npos)
        << "Run A (high-conf first): 'female' should win. Got: " << result_a;
    EXPECT_NE(result_b.find("female"), std::string::npos)
        << "Run B (high-conf last): 'female' should still win. Got: " << result_b;
}

TEST_F(TrackingWorkerTest, Tracking_MetadataMaximumPersistsAcrossChunks) {
    std::vector<std::vector<Track>> published_tracks;
    std::mutex mtx;
    std::condition_variable cv;

    PublishCallback callback = [&](const std::string&, const std::string&, const std::string&,
                                   const std::string&, const std::vector<Track>& tracks) {
        std::lock_guard lock(mtx);
        published_tracks.push_back(tracks);
        cv.notify_one();
    };

    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;
    TrackingWorker worker({"scene-1", "person"}, "Test Scene", 10, callback, config,
                          make_two_cameras());

    Chunk fused_chunk;
    fused_chunk.scene_id = "scene-1";
    fused_chunk.category = "person";
    fused_chunk.chunk_time = std::chrono::steady_clock::now();
    fused_chunk.camera_batches.push_back(
        make_batch("cam-1", 0, 0, R"({"plate":{"label":"XYZ-789","confidence":0.8}})"));
    fused_chunk.camera_batches.push_back(
        make_batch("cam-2", 0, 1, R"({"gender":{"label":"female","confidence":0.9}})"));
    worker.try_enqueue(std::move(fused_chunk));

    Chunk single_camera_chunk;
    single_camera_chunk.scene_id = "scene-1";
    single_camera_chunk.category = "person";
    single_camera_chunk.chunk_time = std::chrono::steady_clock::now();
    single_camera_chunk.camera_batches.push_back(
        make_batch("cam-2", 1, 1, R"({"gender":{"label":"male","confidence":0.7}})"));
    worker.try_enqueue(std::move(single_camera_chunk));

    {
        std::unique_lock lock(mtx);
        ASSERT_TRUE(cv.wait_for(lock, std::chrono::seconds(3),
                                [&] { return published_tracks.size() >= 2; }));
    }

    ASSERT_FALSE(published_tracks.back().empty());
    const auto& metadata = published_tracks.back().front().metadata_json;
    EXPECT_NE(metadata.find("plate"), std::string::npos);
    EXPECT_NE(metadata.find("XYZ-789"), std::string::npos);
    EXPECT_NE(metadata.find("female"), std::string::npos);
    EXPECT_NE(metadata.find("0.9"), std::string::npos);
    EXPECT_EQ(metadata.find(R"("label":"male")"), std::string::npos);
}

TEST_F(TrackingWorkerTest, AssociationConfigSelectsDistanceType) {
    TrackingConfig config = make_test_tracking_config();
    config.association.method = AssociationMethod::PositionMahalanobis;
    config.association.gate_probability = 0.99;
    config.association.max_radius_m = 10.0;

    PublishCallback callback = [](const std::string&, const std::string&, const std::string&,
                                  const std::string&, const std::vector<Track>&) {};
    TrackingScope scope{"scene-1", "person"};
    TrackingWorker worker(scope, "Test Scene", 2, callback, config, cameras_);

    EXPECT_EQ(worker.associationConfig().method, AssociationMethod::PositionMahalanobis);
    EXPECT_EQ(worker.associationConfig().distanceType(),
              rv::tracking::DistanceType::PositionMahalanobis);
    EXPECT_NEAR(worker.associationConfig().costThreshold(), rv::chi2Threshold(0.99, 3), 1e-6);
    EXPECT_DOUBLE_EQ(worker.associationConfig().max_radius_m, 10.0);
}

TEST_F(TrackingWorkerTest, AssociationConfigDefaultsToPositionMahalanobis) {
    TrackingConfig config = make_test_tracking_config();
    PublishCallback callback = [](const std::string&, const std::string&, const std::string&,
                                  const std::string&, const std::vector<Track>&) {};
    TrackingScope scope{"scene-1", "person"};
    TrackingWorker worker(scope, "Test Scene", 2, callback, config, cameras_);

    EXPECT_EQ(worker.associationConfig().method, AssociationMethod::PositionMahalanobis);
    EXPECT_EQ(worker.associationConfig().distanceType(),
              rv::tracking::DistanceType::PositionMahalanobis);
    EXPECT_NEAR(worker.associationConfig().costThreshold(), rv::chi2Threshold(0.99, 3), 1e-6);
    EXPECT_DOUBLE_EQ(worker.associationConfig().max_radius_m, 10.0);
}

// Filter settings

std::uint64_t bits(double value) {
    return std::bit_cast<std::uint64_t>(value);
}

TEST(BuildTrackerConfigTest, DefaultsAreTheProductionConstantsBitForBit) {
    const auto config = build_tracker_config(TrackingConfig{});
    EXPECT_EQ(bits(config.mDefaultProcessNoise), bits(rv::tracking::kProductionProcessNoise));
    EXPECT_EQ(bits(config.mDefaultMeasurementNoise),
              bits(rv::tracking::kProductionMeasurementNoise));
    EXPECT_EQ(bits(config.mInitStateCovariance),
              bits(rv::tracking::kProductionInitStateCovariance));
    EXPECT_EQ(config.mMotionModels, rv::tracking::kProductionMotionModels);
}

TEST(BuildTrackerConfigTest, TakesTheConfiguredFilterValuesAndKeepsTheLifecycle) {
    TrackingConfig tracking;
    tracking.filter = {
        .process_noise = 2e-4, .base_measurement_noise = 0.5, .init_state_covariance = 16.0};
    tracking.max_unreliable_time_s = 2.0;
    tracking.non_measurement_time_dynamic_s = 0.7;
    tracking.non_measurement_time_static_s = 1.7;

    const auto config = build_tracker_config(tracking);

    EXPECT_EQ(config.mDefaultProcessNoise, 2e-4);
    EXPECT_EQ(config.mDefaultMeasurementNoise, 0.5);
    EXPECT_EQ(config.mInitStateCovariance, 16.0);
    EXPECT_EQ(config.mMotionModels, rv::tracking::kProductionMotionModels);
    EXPECT_EQ(config.mMaxUnreliableTime, 2.0);
    EXPECT_EQ(config.mNonMeasurementTimeDynamic, 0.7);
    EXPECT_EQ(config.mNonMeasurementTimeStatic, 1.7);
}

// Processor whose geometry comes from a callback, standing in for any ObservationProcessor.
class CallbackProcessor final : public ObservationProcessor {
public:
    using ProcessFn = std::function<std::vector<std::optional<ProcessedObservations>>(
        std::span<const DetectionBatch>)>;

    explicit CallbackProcessor(ProcessFn process_fn) : process_fn_(std::move(process_fn)) {}

    std::vector<std::optional<ProcessedObservations>>
    process(std::span<const DetectionBatch> batches) override {
        return process_fn_(batches);
    }

private:
    ProcessFn process_fn_;
};

// Publishes every chunk's tracks; waits until `count` chunks have been published.
class PublishedFrames {
public:
    PublishCallback callback() {
        return [this](const std::string&, const std::string&, const std::string&,
                      const std::string&, const std::vector<Track>& tracks) {
            std::lock_guard lock(mutex_);
            frames_.push_back(tracks);
            cv_.notify_one();
        };
    }

    std::vector<std::vector<Track>> wait_for(size_t count) {
        std::unique_lock lock(mutex_);
        cv_.wait_for(lock, std::chrono::seconds(3), [&] { return frames_.size() >= count; });
        return frames_;
    }

private:
    std::mutex mutex_;
    std::condition_variable cv_;
    std::vector<std::vector<Track>> frames_;
};

Chunk make_chunk(int index, std::vector<DetectionBatch> batches) {
    Chunk chunk;
    chunk.scene_id = "scene-1";
    chunk.category = "person";
    chunk.chunk_time = std::chrono::steady_clock::now();
    for (auto& batch : batches) {
        batch.timestamp_iso = std::format("2026-01-27T12:00:00.{:03d}Z", index * 67);
        batch.timestamp =
            std::chrono::system_clock::time_point(std::chrono::milliseconds(1000 + index * 67));
    }
    chunk.camera_batches = std::move(batches);
    return chunk;
}

DetectionBatch make_batch(const std::string& camera_id, std::vector<std::string> names) {
    DetectionBatch batch;
    batch.camera_id = camera_id;
    for (size_t i = 0; i < names.size(); ++i) {
        Detection detection{.id = static_cast<int32_t>(i), .bounding_box_px = {10, 20, 50, 100}};
        detection.metadata_json = R"({"name":")" + names[i] + R"("})";
        batch.detections.push_back(std::move(detection));
    }
    return batch;
}

TEST_F(TrackingWorkerTest, InjectedProcessor_TracksOnlyDetectionsWithGeometry) {
    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;
    PublishedFrames published;
    // cam-1: the first detection has no geometry; cam-2 cannot be processed at all.
    auto processor =
        std::make_unique<CallbackProcessor>([](std::span<const DetectionBatch> batches) {
            std::vector<std::optional<ProcessedObservations>> processed;
            for (const auto& batch : batches) {
                if (batch.camera_id != "cam-1") {
                    processed.emplace_back();
                    continue;
                }
                rv::tracking::TrackedObject geometry;
                geometry.x = 5.0;
                geometry.y = 6.0;
                geometry.length = geometry.width = 0.5;
                geometry.height = 1.7;
                processed.emplace_back(
                    ProcessedObservations{{rv::tracking::TrackedObject{}, geometry}, {0, 1}});
            }
            return processed;
        });
    TrackingWorker worker({"scene-1", "person"}, "Test Scene", 10, published.callback(), config,
                          std::move(processor), false, ZReference::FootprintBase);

    constexpr int kChunks = 3;
    for (int i = 0; i < kChunks; ++i) {
        ASSERT_TRUE(worker.try_enqueue(make_chunk(
            i, {make_batch("cam-1", {"dropped", "kept"}), make_batch("cam-2", {"skipped"})})));
    }

    const auto frames = published.wait_for(kChunks);
    ASSERT_EQ(frames.size(), static_cast<size_t>(kChunks));
    for (const auto& tracks : frames) {
        ASSERT_EQ(tracks.size(), 1u);
        EXPECT_NEAR(tracks[0].translation[0], 5.0, 1e-6);
        EXPECT_NEAR(tracks[0].translation[1], 6.0, 1e-6);
        EXPECT_NE(tracks[0].metadata_json.find("kept"), std::string::npos);
    }
}

TEST_F(TrackingWorkerTest, InjectedProcessor_MismatchedResultsAreSkipped) {
    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;
    PublishedFrames published;
    int call = 0;
    // First chunk: no result per batch; second chunk: no result per detection.
    auto processor =
        std::make_unique<CallbackProcessor>([&call](std::span<const DetectionBatch> batches) {
            std::vector<std::optional<ProcessedObservations>> processed;
            if (call++ > 0) {
                processed.resize(batches.size(), ProcessedObservations{});
            }
            return processed;
        });
    TrackingWorker worker({"scene-1", "person"}, "Test Scene", 10, published.callback(), config,
                          std::move(processor), false, ZReference::FootprintBase);

    ASSERT_TRUE(worker.try_enqueue(make_chunk(0, {make_batch("cam-1", {"a"})})));
    ASSERT_TRUE(worker.try_enqueue(make_chunk(1, {make_batch("cam-1", {"a"})})));

    const auto frames = published.wait_for(2);
    ASSERT_EQ(frames.size(), 2u);
    EXPECT_TRUE(frames[0].empty());
    EXPECT_TRUE(frames[1].empty());
    EXPECT_EQ(get_processed_count_wait(worker, 2), 2);
}

TEST_F(TrackingWorkerTest, InjectedProcessor_InvalidMeasurementNoiseDropsOnlyThatDetection) {
    // Adapted from 26f24812f: track() drops a detection with an invalid R and tracks the others of
    // the chunk, and the worker keeps processing chunks.
    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;
    PublishedFrames published;
    int call = 0;
    auto processor =
        std::make_unique<CallbackProcessor>([&call](std::span<const DetectionBatch> batches) {
            std::vector<std::optional<ProcessedObservations>> processed;
            for ([[maybe_unused]] const auto& batch : batches) {
                rv::tracking::TrackedObject bad;
                bad.x = 5.0;
                bad.y = 6.0;
                bad.length = bad.width = 0.5;
                bad.height = 1.7;
                rv::tracking::TrackedObject ok = bad;
                ok.x = 9.0;
                if (call == 0) {
                    bad.measurementNoiseCov =
                        rv::tracking::TrackedObject::MeasurementMatrix::zeros();
                }
                processed.emplace_back(ProcessedObservations{{bad, ok}, {1, 1}});
            }
            ++call;
            return processed;
        });
    TrackingWorker worker({"scene-1", "person"}, "Test Scene", 10, published.callback(), config,
                          std::move(processor), false, ZReference::FootprintBase);

    ASSERT_TRUE(worker.try_enqueue(make_chunk(0, {make_batch("cam-1", {"bad-r", "ok"})})));
    ASSERT_TRUE(worker.try_enqueue(make_chunk(1, {make_batch("cam-1", {"bad-r", "ok"})})));

    const auto frames = published.wait_for(2);
    ASSERT_EQ(frames.size(), 2u);
    ASSERT_EQ(frames[0].size(), 1u) << "only the detection with an invalid R is dropped";
    EXPECT_NEAR(frames[0][0].translation[0], 9.0, 1e-6);
    EXPECT_NE(frames[0][0].metadata_json.find("\"ok\""), std::string::npos);
    EXPECT_EQ(frames[1].size(), 2u) << "the next chunk tracks both detections";
    EXPECT_EQ(get_processed_count_wait(worker, 2), 2);
}

TEST_F(TrackingWorkerTest, InjectedProcessor_ExceptionDropsTheChunkAndKeepsTheWorker) {
    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;
    PublishedFrames published;
    int call = 0;
    auto processor =
        std::make_unique<CallbackProcessor>([&call](std::span<const DetectionBatch> batches) {
            if (call++ == 0) {
                throw std::runtime_error("processor failed");
            }
            std::vector<std::optional<ProcessedObservations>> processed;
            for ([[maybe_unused]] const auto& batch : batches) {
                rv::tracking::TrackedObject geometry;
                geometry.x = 5.0;
                geometry.y = 6.0;
                geometry.length = geometry.width = 0.5;
                geometry.height = 1.7;
                processed.emplace_back(ProcessedObservations{{geometry}, {1}});
            }
            return processed;
        });
    TrackingWorker worker({"scene-1", "person"}, "Test Scene", 10, published.callback(), config,
                          std::move(processor), false, ZReference::FootprintBase);

    ASSERT_TRUE(worker.try_enqueue(make_chunk(0, {make_batch("cam-1", {"a"})})));
    ASSERT_TRUE(worker.try_enqueue(make_chunk(1, {make_batch("cam-1", {"a"})})));

    EXPECT_EQ(get_processed_count_wait(worker, 1), 1);
    const auto frames = published.wait_for(1);
    ASSERT_EQ(frames.size(), 1u) << "the failed chunk is not published";
    ASSERT_EQ(frames[0].size(), 1u);
    EXPECT_NEAR(frames[0][0].translation[0], 5.0, 1e-6);
    EXPECT_EQ(worker.dropped_count(), 1);
}

TEST_F(TrackingWorkerTest, InjectedProcessor_NullIsRejected) {
    PublishCallback callback = [](const std::string&, const std::string&, const std::string&,
                                  const std::string&, const std::vector<Track>&) {};
    EXPECT_THROW(TrackingWorker({"scene-1", "person"}, "Test Scene", 2, callback, tracking_config_,
                                std::unique_ptr<ObservationProcessor>{}, false,
                                ZReference::FootprintBase),
                 std::invalid_argument);
}

// -----------------------------------------------------------------
// z reference: legacy mode publishes robot_vision z as is; centre-of-mass mode feeds unmeasured
// z raised by half the height and publishes the footprint base.
// -----------------------------------------------------------------

constexpr int kZReferenceChunks = 20;

// Ends below the horizon of the test camera (cy = 360), so it projects to a nearby ground point.
const cv::Rect2f kGroundBox(600.0f, 420.0f, 55.0f, 150.0f);

Detection groundBoxDetection() {
    return Detection{.id = 1, .bounding_box_px = kGroundBox};
}

// World z 0.9 is the centre of a 1.8 m tall object.
Detection centreTranslationDetection() {
    return Detection{.id = 1,
                     .translation = std::array<double, 3>{1.0, 2.0, 0.9},
                     .size = std::array<double, 3>{0.5, 0.5, 1.8}};
}

// Sensor translations are world positions.
std::unordered_map<std::string, Camera> make_identity_pose_cameras() {
    auto cameras = make_test_cameras();
    cameras.at("cam-1").extrinsics.translation = {0.0, 0.0, 0.0};
    cameras.at("cam-1").extrinsics.rotation = {0.0, 0.0, 0.0};
    return cameras;
}

// Remote-style measurement: centre z 0.85 of a 1.7 m tall object moving along x.
std::unique_ptr<ObservationProcessor> make_centre_measurement_processor() {
    return std::make_unique<CallbackProcessor>(
        [step = 0](std::span<const DetectionBatch> batches) mutable {
            std::vector<std::optional<ProcessedObservations>> processed;
            for (const auto& batch : batches) {
                ProcessedObservations geometry{
                    std::vector<rv::tracking::TrackedObject>(batch.detections.size()),
                    std::vector<uint8_t>(batch.detections.size(), 1)};
                for (auto& object : geometry.objects) {
                    object.x = 5.0 + 0.1 * step;
                    object.y = 6.0;
                    object.z = 0.85;
                    object.length = object.width = 0.5;
                    object.height = 1.7;
                    object.z_measured = true;
                }
                processed.emplace_back(std::move(geometry));
            }
            ++step;
            return processed;
        });
}

// Feeds kZReferenceChunks cam-1 frames of `detection`; returns the tracks of the last frame.
std::vector<Track> track_last_frame(TrackingWorker& worker, PublishedFrames& published,
                                    const Detection& detection) {
    for (int i = 0; i < kZReferenceChunks; ++i) {
        DetectionBatch batch;
        batch.camera_id = "cam-1";
        batch.detections.push_back(detection);
        EXPECT_TRUE(worker.try_enqueue(make_chunk(i, {std::move(batch)})));
    }
    const auto frames = published.wait_for(kZReferenceChunks);
    return frames.size() == static_cast<size_t>(kZReferenceChunks) ? frames.back()
                                                                   : std::vector<Track>{};
}

TEST_F(TrackingWorkerTest, Legacy_PublishesTrackerZUnchanged) {
    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;

    PublishedFrames box_frames;
    TrackingWorker box_worker({"scene-1", "person"}, "Test Scene", kZReferenceChunks,
                              box_frames.callback(), config, cameras_);
    const auto box_tracks = track_last_frame(box_worker, box_frames, groundBoxDetection());
    ASSERT_EQ(box_tracks.size(), 1u);
    EXPECT_NEAR(box_tracks[0].translation[2], 0.0, 1e-9);

    PublishedFrames translation_frames;
    TrackingWorker translation_worker({"scene-1", "person"}, "Test Scene", kZReferenceChunks,
                                      translation_frames.callback(), config,
                                      make_identity_pose_cameras());
    const auto translation_tracks =
        track_last_frame(translation_worker, translation_frames, centreTranslationDetection());
    ASSERT_EQ(translation_tracks.size(), 1u);
    EXPECT_NEAR(translation_tracks[0].translation[2], 0.9, 1e-9);
}

TEST_F(TrackingWorkerTest, CentreOfMass_PixelBoxPublishedAtBase) {
    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;
    PublishedFrames published;
    TrackingWorker worker({"scene-1", "person"}, "Test Scene", kZReferenceChunks,
                          published.callback(), config,
                          std::make_unique<CameraModelProcessor>(cameras_, ObjectClassConfig{}),
                          false, ZReference::CentreOfMass);

    const auto tracks = track_last_frame(worker, published, groundBoxDetection());

    ASSERT_EQ(tracks.size(), 1u);
    EXPECT_NEAR(tracks[0].translation[2], 0.0, 1e-9);
}

TEST_F(TrackingWorkerTest, CentreOfMass_TranslationTreatedAsCentre) {
    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;
    PublishedFrames published;
    TrackingWorker worker(
        {"scene-1", "person"}, "Test Scene", kZReferenceChunks, published.callback(), config,
        std::make_unique<CameraModelProcessor>(make_identity_pose_cameras(), ObjectClassConfig{}),
        false, ZReference::CentreOfMass);

    const auto tracks = track_last_frame(worker, published, centreTranslationDetection());

    ASSERT_EQ(tracks.size(), 1u);
    EXPECT_NEAR(tracks[0].translation[2], 0.0, 1e-9);
}

TEST_F(TrackingWorkerTest, CentreOfMass_RemoteMeasurementAtCentre) {
    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;
    auto run = [&](ZReference z_reference) {
        PublishedFrames published;
        TrackingWorker worker({"scene-1", "person"}, "Test Scene", kZReferenceChunks,
                              published.callback(), config, make_centre_measurement_processor(),
                              false, z_reference);
        return track_last_frame(worker, published, groundBoxDetection());
    };

    const auto legacy = run(ZReference::FootprintBase);
    const auto centre = run(ZReference::CentreOfMass);

    ASSERT_EQ(legacy.size(), 1u);
    ASSERT_EQ(centre.size(), 1u);
    EXPECT_NEAR(legacy[0].translation[2], 0.85, 1e-9);
    EXPECT_NEAR(centre[0].translation[2], 0.0, 1e-9);
    EXPECT_EQ(centre[0].translation[0], legacy[0].translation[0]);
    EXPECT_EQ(centre[0].translation[1], legacy[0].translation[1]);
    EXPECT_EQ(centre[0].velocity, legacy[0].velocity);
    EXPECT_EQ(centre[0].size, legacy[0].size);
    EXPECT_GT(centre[0].velocity[0], 1.0) << "the object moves along x";
}

// -----------------------------------------------------------------
// Track uncertainty: published only in centre-of-mass (experimental) mode.
// -----------------------------------------------------------------

Detection rotatedCentreTranslationDetection() {
    constexpr double kYaw = 0.8;
    return Detection{
        .id = 1,
        .translation = std::array<double, 3>{1.0, 2.0, 0.9},
        .size = std::array<double, 3>{0.5, 0.5, 1.8},
        .rotation = std::array<double, 4>{0.0, 0.0, std::sin(kYaw / 2.0), std::cos(kYaw / 2.0)}};
}

TEST_F(TrackingWorkerTest, Legacy_PublishesNoUncertainty) {
    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;
    PublishedFrames published;
    TrackingWorker worker({"scene-1", "person"}, "Test Scene", kZReferenceChunks,
                          published.callback(), config, cameras_);

    const auto tracks = track_last_frame(worker, published, groundBoxDetection());

    ASSERT_EQ(tracks.size(), 1u);
    EXPECT_FALSE(tracks[0].uncertainty.has_value());
}

TEST_F(TrackingWorkerTest, CentreOfMass_PlanarTrackPublishesZeroZRelatedUncertainty) {
    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;
    PublishedFrames published;
    TrackingWorker worker({"scene-1", "person"}, "Test Scene", kZReferenceChunks,
                          published.callback(), config,
                          std::make_unique<CameraModelProcessor>(cameras_, ObjectClassConfig{}),
                          false, ZReference::CentreOfMass);

    const auto tracks = track_last_frame(worker, published, groundBoxDetection());

    ASSERT_EQ(tracks.size(), 1u);
    ASSERT_TRUE(tracks[0].uncertainty.has_value());
    const auto& uncertainty = *tracks[0].uncertainty;
    ASSERT_TRUE(uncertainty.translation.has_value());
    ASSERT_TRUE(uncertainty.velocity.has_value());
    ASSERT_TRUE(uncertainty.size.has_value());
    EXPECT_GT((*uncertainty.translation)[0], 0.0);
    EXPECT_GT((*uncertainty.translation)[4], 0.0);
    for (const int i : {2, 5, 6, 7, 8}) {
        EXPECT_EQ((*uncertainty.translation)[i], 0.0) << i;
        EXPECT_EQ((*uncertainty.velocity)[i], 0.0) << i;
    }
    EXPECT_GT((*uncertainty.size)[0], 0.0);
    EXPECT_EQ(tracks[0].angular_velocity[0], 0.0);
    EXPECT_EQ(tracks[0].angular_velocity[1], 0.0);
}

TEST_F(TrackingWorkerTest, CentreOfMass_MeasuredZTrackPublishesTheFullUncertainty) {
    TrackingConfig config = make_test_tracking_config();
    config.max_unreliable_time_s = 0.0;
    PublishedFrames published;
    TrackingWorker worker(
        {"scene-1", "person"}, "Test Scene", kZReferenceChunks, published.callback(), config,
        std::make_unique<CameraModelProcessor>(make_identity_pose_cameras(), ObjectClassConfig{}),
        false, ZReference::CentreOfMass);

    const auto tracks = track_last_frame(worker, published, rotatedCentreTranslationDetection());

    ASSERT_EQ(tracks.size(), 1u);
    ASSERT_TRUE(tracks[0].uncertainty.has_value());
    const auto& uncertainty = *tracks[0].uncertainty;
    ASSERT_TRUE(uncertainty.translation.has_value());
    EXPECT_GT((*uncertainty.translation)[8], 0.0) << "z variance of a measured-z track";
    ASSERT_TRUE(uncertainty.velocity.has_value());
    EXPECT_GT((*uncertainty.velocity)[8], 0.0);
    EXPECT_EQ(tracks[0].angular_velocity[0], 0.0);
    EXPECT_EQ(tracks[0].angular_velocity[1], 0.0);
}

// ----- Child scene tracks ---------------------------------------------------------------------

Track make_child_track(const std::string& id, double x) {
    Track track{};
    track.id = id;
    track.category = "person";
    track.translation = {x, 0.0, 0.0};
    track.size = {0.5, 0.5, 1.8};
    track.rotation = {0.0, 0.0, 0.0, 1.0};
    return track;
}

TrackBatch make_child_batch(const std::string& publisher, bool retrack, std::vector<Track> tracks,
                            std::chrono::steady_clock::time_point at) {
    TrackBatch batch;
    batch.publisher_id = publisher;
    batch.retrack = retrack;
    batch.receive_time = at;
    batch.tracks = std::move(tracks);
    return batch;
}

Chunk make_child_chunk(std::chrono::steady_clock::time_point at, std::vector<TrackBatch> batches) {
    Chunk chunk;
    chunk.scene_id = "scene-1";
    chunk.category = "person";
    chunk.chunk_time = at;
    chunk.track_batches = std::move(batches);
    return chunk;
}

class ChildTracksTest : public TrackingWorkerTest {
protected:
    void SetUp() override {
        TrackingWorkerTest::SetUp();
        Metrics::reset();
        auto [exporter, data] = test::make_in_memory_exporter();
        metric_data_ = data;
        ServiceConfig config;
        config.observability.metrics.enabled = true;
        config.observability.metrics.export_interval_s = 1;
        Telemetry::init(config, std::move(exporter));
    }

    void TearDown() override {
        Telemetry::shutdown();
        Metrics::reset();
        TrackingWorkerTest::TearDown();
    }

    /// Value of tracker.mqtt.dropped for `reason`; flushes telemetry, so call once at the end.
    int64_t droppedWith(const std::string& reason) {
        Telemetry::shutdown();
        int64_t total = 0;
        for (const auto& [attributes, point] : metric_data_->Get(kMeterName, kMetricMqttDropped)) {
            const auto found = attributes.find(kAttrReason);
            if (found == attributes.end() || std::get<std::string>(found->second) != reason) {
                continue;
            }
            if (const auto* sum = std::get_if<opentelemetry::sdk::metrics::SumPointData>(&point)) {
                total += std::get<int64_t>(sum->value_);
            }
        }
        return total;
    }

    std::shared_ptr<test::LatestInMemoryMetricData> metric_data_;
    void send(TrackingWorker& worker, Chunk chunk) {
        const int expected = worker.processed_count() + 1;
        ASSERT_TRUE(worker.try_enqueue(std::move(chunk)));
        ASSERT_EQ(get_processed_count_wait(worker, expected), expected);
    }

    PublishedFrames published_;
    TrackingScope scope_{"scene-1", "person"};
    std::chrono::steady_clock::time_point t0_ = std::chrono::steady_clock::now();
};

TEST_F(ChildTracksTest, RetrackFalse_KeepsChildIdAndMovesIntoParentFrame) {
    TrackingWorker worker(scope_, "Parent", 2, published_.callback(), tracking_config_, cameras_);
    auto batch = make_child_batch("child-1", false, {make_child_track("child-id", 1.0)}, t0_);
    batch.transform.translation = {10.0, 0.0, 0.0};

    send(worker, make_child_chunk(t0_, {std::move(batch)}));

    const auto frames = published_.wait_for(1);
    ASSERT_EQ(frames[0].size(), 1u);
    EXPECT_EQ(frames[0][0].id, "child-id");
    EXPECT_NEAR(frames[0][0].translation[0], 11.0, 1e-9);
    EXPECT_TRUE(worker.holds_tracks());
}

TEST_F(ChildTracksTest, RetrackTrue_AssignsParentIdThatStaysWithTheChildTrack) {
    TrackingWorker worker(scope_, "Parent", 2, published_.callback(), tracking_config_, cameras_);

    send(worker,
         make_child_chunk(
             t0_, {make_child_batch("child-1", true, {make_child_track("child-id", 1.0)}, t0_)}));
    send(worker,
         make_child_chunk(
             t0_, {make_child_batch("child-1", true, {make_child_track("child-id", 1.1)}, t0_)}));

    const auto frames = published_.wait_for(2);
    ASSERT_EQ(frames[0].size(), 1u);
    ASSERT_EQ(frames[1].size(), 1u);
    EXPECT_NE(frames[0][0].id, "child-id");
    EXPECT_EQ(frames[0][0].id, frames[1][0].id);
}

TEST_F(ChildTracksTest, HeldTracksAreRepublishedUntilTheHoldTimeEnds) {
    tracking_config_.max_unreliable_time_s = 1.0;
    TrackingWorker worker(scope_, "Parent", 2, published_.callback(), tracking_config_, cameras_);

    send(worker, make_child_chunk(
                     t0_, {make_child_batch("child-1", false, {make_child_track("a", 0.0)}, t0_)}));
    send(worker, make_child_chunk(t0_ + std::chrono::milliseconds(500), {}));
    send(worker, make_child_chunk(t0_ + std::chrono::seconds(2), {}));

    const auto frames = published_.wait_for(3);
    EXPECT_EQ(frames[1].size(), 1u);
    EXPECT_TRUE(frames[2].empty());
    EXPECT_FALSE(worker.holds_tracks());
}

TEST_F(ChildTracksTest, EmptyBatchClearsThePublisher) {
    TrackingWorker worker(scope_, "Parent", 2, published_.callback(), tracking_config_, cameras_);

    send(worker, make_child_chunk(
                     t0_, {make_child_batch("child-1", false, {make_child_track("a", 0.0)}, t0_)}));
    send(worker, make_child_chunk(t0_, {make_child_batch("child-1", false, {}, t0_)}));

    const auto frames = published_.wait_for(2);
    EXPECT_EQ(frames[0].size(), 1u);
    EXPECT_TRUE(frames[1].empty());
    EXPECT_FALSE(worker.holds_tracks());
}

// Order is explicit: the scope's own tracks first, then child sets by ascending publisher ID.
TEST_F(ChildTracksTest, SameIdFromTwoPublishersKeepsTheLowestPublisherIdAndCountsTheDrop) {
    TrackingWorker worker(scope_, "Parent", 2, published_.callback(), tracking_config_, cameras_);

    send(worker,
         make_child_chunk(
             t0_, {make_child_batch("child-b", false, {make_child_track("same", 5.0)}, t0_),
                   make_child_batch("child-a", false, {make_child_track("same", 1.0)}, t0_)}));

    const auto frames = published_.wait_for(1);
    ASSERT_EQ(frames[0].size(), 1u);
    EXPECT_NEAR(frames[0][0].translation[0], 1.0, 1e-9);
    EXPECT_EQ(droppedWith(kReasonDroppedDuplicateTrackId), 1);
}

TEST_F(ChildTracksTest, DistinctIdsFromTwoPublishersDropNothing) {
    TrackingWorker worker(scope_, "Parent", 2, published_.callback(), tracking_config_, cameras_);

    send(worker,
         make_child_chunk(
             t0_, {make_child_batch("child-a", false, {make_child_track("one", 1.0)}, t0_),
                   make_child_batch("child-b", false, {make_child_track("two", 5.0)}, t0_)}));

    EXPECT_EQ(published_.wait_for(1)[0].size(), 2u);
    EXPECT_EQ(droppedWith(kReasonDroppedDuplicateTrackId), 0);
}

TEST_F(ChildTracksTest, PublishersAreHeldIndependently) {
    TrackingWorker worker(scope_, "Parent", 2, published_.callback(), tracking_config_, cameras_);

    send(worker, make_child_chunk(
                     t0_, {make_child_batch("child-1", false, {make_child_track("a", 0.0)}, t0_)}));
    send(worker, make_child_chunk(
                     t0_, {make_child_batch("child-2", false, {make_child_track("b", 3.0)}, t0_)}));

    const auto frames = published_.wait_for(2);
    EXPECT_EQ(frames[1].size(), 2u);
}

} // namespace
} // namespace tracker
