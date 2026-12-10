// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include "config_loader.hpp"
#include "coordinate_transformer.hpp"
#include "object_class.hpp"
#include "positioning_registry.hpp"
#include "positioning_shadow.hpp"
#include "scene_loader.hpp"
#include "tracking_types.hpp"

#include <chrono>
#include <memory>
#include <mutex>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>

namespace tracker::positioning {

inline constexpr const char* kPositioningTopicPrefix = "scenescape/positioning/";

/// How a positioned camera's detection message continues after the admission gate.
enum class GateAction {
    Static,  ///< Not a decision that changes tracking (shadow mode)
    Gated,   ///< Rejected: buffered as a detection-less heartbeat; tracks keep aging
    Project, ///< Admitted: buffered with the admitting pose
};

/// Outcome of PoseConsumer::gate().
struct GateResult {
    GateAction action = GateAction::Static;
    PoseSnapshotPtr pose; ///< Admitting pose (Project only)
};

/// @brief Mode label used in metrics, logs, and shadow records. @return Static string
[[nodiscard]] const char* toString(PtzMode mode);

/**
 * @brief Tracker side of the PoseContext contract.
 *
 * Owns the pose registry and the decision recorder. All entry points run on the MQTT
 * callback thread and never block or queue: a detection is admitted or rejected at once.
 * Enforcing mode gates batches; shadow mode only observes and records, computing the
 * candidate projection for sampled admitted decisions here so that tracking workers and
 * MOT are never involved.
 */
class PoseConsumer {
public:
    /**
     * @param mode Enforce gates batches; Shadow only observes and records
     * @param registry Pose registry; owned by the consumer
     * @param recorder Decision recorder; may be null
     * @param sources Positioned cameras (they give the home poses and shadow projections)
     * @param object_classes Per-category projection settings for shadow residuals
     */
    PoseConsumer(PtzMode mode, std::unique_ptr<PoseRegistry> registry,
                 std::unique_ptr<DecisionRecorder> recorder,
                 const std::vector<PositionedSource>& sources, ObjectClassMap object_classes = {});

    /// @brief Configured mode.
    [[nodiscard]] PtzMode mode() const { return mode_; }

    /// @brief Whether @p camera_id is a positioned camera that goes through the admission gate.
    [[nodiscard]] bool isPositioned(const std::string& camera_id) const {
        return registry_->isPositioned(camera_id);
    }

    /**
     * @brief Apply the admission contract to one positioned camera message.
     *
     * The observation time is the message's acquisition timestamp (ns precision); the
     * parsed @p acquisition_time is used only when the text cannot be parsed exactly.
     *
     * @param scene Scene of the camera
     * @param camera_id Positioned camera UID
     * @param message Parsed detection message
     * @param acquisition_time Parsed message timestamp
     * @return What the message handler does with the batch
     */
    [[nodiscard]] GateResult gate(const Scene& scene, const std::string& camera_id,
                                  const CameraMessage& message,
                                  std::chrono::system_clock::time_point acquisition_time);

    /**
     * @brief Route a scenescape/positioning/{pose,status}/... message to the registry.
     * @param topic Full MQTT topic
     * @param payload Raw payload (untrusted)
     */
    void onPositioningMessage(std::string_view topic, std::string_view payload);

    /// Pose topics of the assigned sources and status topics of their resolvers.
    [[nodiscard]] std::vector<std::string> subscriptionTopics() const;

    /**
     * @brief Candidate versus static projection of a message's detections (bounded).
     * @param camera_id Positioned camera UID
     * @param message Parsed detection message
     * @param candidate Pose to compare with the static (home) pose
     */
    [[nodiscard]] ShadowDetections residuals(const std::string& camera_id,
                                             const CameraMessage& message,
                                             const PoseView& candidate) const;

private:
    const CoordinateTransformer* staticTransformer(const std::string& camera_id,
                                                   const std::string& category) const;

    PtzMode mode_;
    std::unique_ptr<PoseRegistry> registry_;
    std::unique_ptr<DecisionRecorder> recorder_;
    ObjectClassMap object_classes_;
    std::unordered_map<std::string, Camera> cameras_;      ///< Positioned cameras by id
    std::unordered_map<std::string, PoseView> home_poses_; ///< Static pose by camera id
    mutable std::mutex transformers_mutex_;
    mutable std::unordered_map<std::string, CoordinateTransformer> transformers_;
};

} // namespace tracker::positioning
