// SPDX-FileCopyrightText: 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include "message_handler.hpp"
#include "json_utils.hpp"
#include "logger.hpp"
#include "metrics.hpp"
#include "observability_context.hpp"
#include "reid_sighting.hpp"
#include "time_utils.hpp"
#include "topic_utils.hpp"

#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <format>
#include <fstream>
#include <string_view>

#include <rapidjson/document.h>
#include <rapidjson/istreamwrapper.h>
#include <rapidjson/pointer.h>
#include <rapidjson/schema.h>
#include <rapidjson/stringbuffer.h>
#include <rapidjson/writer.h>

namespace tracker {

namespace {

// Schema file names
constexpr const char* CAMERA_SCHEMA_FILE = "camera-data.schema.json";
constexpr const char* SCENE_SCHEMA_FILE = "scene-data.schema.json";

// Static JSON Pointers for thread-safe, zero-overhead field extraction (RFC 6901)
// These are initialized once at program startup, avoiding per-call path parsing
static const rapidjson::Pointer PTR_ID("/id");
static const rapidjson::Pointer PTR_TIMESTAMP("/timestamp");
static const rapidjson::Pointer PTR_OBJECTS("/objects");
static const rapidjson::Pointer PTR_BBOX("/bounding_box_px");
static const rapidjson::Pointer PTR_BBOX_X("/bounding_box_px/x");
static const rapidjson::Pointer PTR_BBOX_Y("/bounding_box_px/y");
static const rapidjson::Pointer PTR_BBOX_WIDTH("/bounding_box_px/width");
static const rapidjson::Pointer PTR_BBOX_HEIGHT("/bounding_box_px/height");

template <size_t N>
std::optional<std::array<double, N>> parseNumericArray(const rapidjson::Value& value) {
    if (!value.IsArray() || value.Size() != N) {
        return std::nullopt;
    }

    std::array<double, N> result{};
    for (size_t i = 0; i < N; ++i) {
        const auto index = static_cast<rapidjson::SizeType>(i);
        if (!value[index].IsNumber()) {
            return std::nullopt;
        }
        result[i] = value[index].GetDouble();
        if (!std::isfinite(result[i])) {
            return std::nullopt;
        }
    }
    return result;
}

} // namespace

MessageHandler::MessageHandler(std::shared_ptr<IMqttClient> mqtt_client,
                               const SceneRegistry& scene_registry, TimeChunkBuffer& buffer,
                               const TrackingConfig& tracking_config, bool schema_validation,
                               const std::filesystem::path& schema_dir, ClockFn clock_fn)
    : mqtt_client_(std::move(mqtt_client)), scene_registry_(scene_registry), buffer_(buffer),
      tracking_config_(tracking_config), schema_validation_(schema_validation),
      clock_fn_(std::move(clock_fn)) {
    if (schema_validation_) {
        auto camera_schema_path = schema_dir / CAMERA_SCHEMA_FILE;
        auto scene_schema_path = schema_dir / SCENE_SCHEMA_FILE;

        camera_schema_ = loadSchema(camera_schema_path);
        scene_schema_ = loadSchema(scene_schema_path);

        if (!camera_schema_) {
            LOG_WARN("Failed to load camera schema from {}, validation disabled for input",
                     camera_schema_path.string());
        }
        if (!scene_schema_) {
            LOG_WARN("Failed to load scene schema from {}, validation disabled for output",
                     scene_schema_path.string());
        }

        if (camera_schema_ && scene_schema_) {
            LOG_INFO("Schema validation enabled for MQTT messages");
        }
    } else {
        LOG_INFO("Schema validation disabled for MQTT messages");
    }
}

std::unique_ptr<rapidjson::SchemaDocument>
MessageHandler::loadSchema(const std::filesystem::path& schema_path) {
    std::ifstream ifs(schema_path);
    if (!ifs.is_open()) {
        LOG_ERROR("Failed to open schema file: {}", schema_path.string());
        return nullptr;
    }

    rapidjson::IStreamWrapper isw(ifs);
    rapidjson::Document schema_doc;
    schema_doc.ParseStream(isw);

    if (schema_doc.HasParseError()) {
        LOG_ERROR("Failed to parse schema file: {} at offset {}", schema_path.string(),
                  schema_doc.GetErrorOffset());
        return nullptr;
    }

    return std::make_unique<rapidjson::SchemaDocument>(schema_doc);
}

void MessageHandler::enableDynamicMode(ShutdownCallback callback) {
    dynamic_mode_ = true;
    shutdown_callback_ = std::move(callback);
    LOG_INFO_ENTRY(LogEntry("Dynamic mode enabled - will subscribe to database update topic")
                       .component("mqtt"));
}

void MessageHandler::start() {
    // Set up message callback with topic-based routing
    mqtt_client_->setMessageCallback([this](const std::string& topic, const std::string& payload) {
        routeMessage(topic, payload);
    });

    // In dynamic mode, subscribe to database update topic for config change notifications
    if (dynamic_mode_) {
        mqtt_client_->subscribe(TOPIC_DATABASE_UPDATE);
        LOG_INFO_ENTRY(LogEntry("Queued database update subscription")
                           .component("mqtt")
                           .operation(TOPIC_DATABASE_UPDATE));
    }

    // Subscribe to each linked child scene's track topic (validate UIDs against topic injection)
    const auto child_ids = scene_registry_.get_all_child_ids();
    for (const auto& child_id : child_ids) {
        if (!isValidTopicSegment(child_id)) {
            LOG_ERROR_ENTRY(
                LogEntry("Child scene ID contains invalid characters for MQTT topic, skipping")
                    .component("mqtt")
                    .domain({.camera_id = child_id})
                    .error({.type = "validation_error",
                            .message =
                                "UID must contain only alphanumeric, hyphen, underscore, dot"}));
            continue;
        }
        mqtt_client_->subscribe(std::format(TOPIC_EXTERNAL_SUBSCRIBE_PATTERN, child_id));
    }
    if (!child_ids.empty()) {
        LOG_INFO_ENTRY(LogEntry("Queued child scene subscriptions")
                           .component("mqtt")
                           .operation(std::format("{} child scenes", child_ids.size())));
    }

    // Subscribe to each registered camera's topic
    auto camera_ids = scene_registry_.get_all_camera_ids();
    if (camera_ids.empty()) {
        LOG_WARN_ENTRY(
            LogEntry("No cameras registered - not subscribing to camera topics").component("mqtt"));
        return;
    }

    // Subscribe to all camera topics (validate UIDs to prevent MQTT topic injection)
    for (const auto& camera_id : camera_ids) {
        if (!isValidTopicSegment(camera_id)) {
            LOG_ERROR_ENTRY(
                LogEntry("Camera ID contains invalid characters for MQTT topic, skipping")
                    .component("mqtt")
                    .domain({.camera_id = camera_id})
                    .error({.type = "validation_error",
                            .message =
                                "UID must contain only alphanumeric, hyphen, underscore, dot"}));
            continue;
        }
        auto topic = std::format(TOPIC_CAMERA_SUBSCRIBE_PATTERN, camera_id);
        mqtt_client_->subscribe(topic);
    }

    // Log subscription summary (individual topics logged at DEBUG in MqttClient)
    LOG_INFO_ENTRY(LogEntry("Queued camera subscriptions")
                       .component("mqtt")
                       .operation(std::format("{} cameras", camera_ids.size())));
}

void MessageHandler::stop() {
    LOG_INFO("MessageHandler stopping (received: {}, buffered: {}, rejected: {}, lagged: {})",
             received_count_.load(), buffered_count_.load(), rejected_count_.load(),
             lagged_count_.load());

    // Unsubscribe from child scene topics (skip invalid UIDs - same validation as start())
    for (const auto& child_id : scene_registry_.get_all_child_ids()) {
        if (isValidTopicSegment(child_id)) {
            mqtt_client_->unsubscribe(std::format(TOPIC_EXTERNAL_SUBSCRIBE_PATTERN, child_id));
        }
    }

    // Unsubscribe from all camera topics (skip invalid UIDs - same validation as start())
    auto camera_ids = scene_registry_.get_all_camera_ids();
    for (const auto& camera_id : camera_ids) {
        if (!isValidTopicSegment(camera_id)) {
            continue; // Already logged at start(), no need to log again
        }
        auto topic = std::format(TOPIC_CAMERA_SUBSCRIBE_PATTERN, camera_id);
        mqtt_client_->unsubscribe(topic);
    }

    // Unsubscribe from database update topic (dynamic mode)
    if (dynamic_mode_) {
        mqtt_client_->unsubscribe(TOPIC_DATABASE_UPDATE);
    }

    mqtt_client_->setMessageCallback(nullptr);
}

void MessageHandler::routeMessage(const std::string& topic, const std::string& payload) {
    if (dynamic_mode_ && topic == TOPIC_DATABASE_UPDATE) {
        handleDatabaseUpdateMessage(topic, payload);
    } else if (topic.starts_with(TOPIC_EXTERNAL_PREFIX)) {
        handleExternalMessage(topic, payload);
    } else {
        handleCameraMessage(topic, payload);
    }
}

void MessageHandler::handleDatabaseUpdateMessage(const std::string& topic,
                                                 [[maybe_unused]] const std::string& payload) {
    LOG_INFO_ENTRY(LogEntry("Database update received, triggering restart")
                       .component("message_handler")
                       .mqtt({.topic = topic, .direction = "subscribe"}));

    if (shutdown_callback_) {
        shutdown_callback_();
    } else {
        LOG_WARN("Database update received but no shutdown callback registered");
    }
}

void MessageHandler::handleCameraMessage(const std::string& topic, const std::string& payload) {
    ObservabilityContext obs_ctx;
    obs_ctx.captureReceiveTime();
    received_count_++;

    std::string_view camera_id_view = extractCameraId(topic);
    if (camera_id_view.empty()) {
        LOG_WARN("Failed to extract camera_id from topic: {}", topic);
        rejected_count_++;
        obs_ctx.abort(kReasonRejectedParse);
        return;
    }
    std::string camera_id{camera_id_view}; // Single allocation for valid IDs only
    obs_ctx.camera_id = camera_id;

    LOG_DEBUG_ENTRY(LogEntry("Received detection")
                        .component("message_handler")
                        .domain({.camera_id = camera_id}));

    // Parse and optionally validate the camera message
    auto message = parseCameraMessage(payload);
    if (!message) {
        LOG_WARN_ENTRY(LogEntry("Failed to parse camera message")
                           .component("message_handler")
                           .domain({.camera_id = camera_id})
                           .error({.type = "parse_error",
                                   .message = "Invalid JSON or schema validation failed"}));
        rejected_count_++;
        obs_ctx.abort(kReasonRejectedSchema);
        return;
    }

    obs_ctx.captureParseTime();

    // Log parsed message details (only compute total_detections if debug logging is enabled)
    if (Logger::should_log_debug()) {
        size_t total_detections = 0;
        for (const auto& [category, detections] : message->objects) {
            total_detections += detections.size();
        }
        LOG_DEBUG("Parsed message: camera={}, timestamp={}, detections={}", message->id,
                  message->timestamp, total_detections);
    }
    LOG_DEBUG_ENTRY(LogEntry("Parsed camera message")
                        .component("message_handler")
                        .domain({.camera_id = message->id}));

    // Look up scene for this camera
    const Scene* scene = scene_registry_.find_scene_for_camera(camera_id);
    if (!scene) {
        LOG_WARN_ENTRY(
            LogEntry("Unknown camera not registered to any scene, dropping message")
                .component("message_handler")
                .domain({.camera_id = camera_id})
                .error({.type = "unknown_camera", .message = "Camera not in scene registry"}));
        rejected_count_++;
        obs_ctx.abort(kReasonRejectedUnknownTopic);
        return;
    }

    // Parse timestamp once (reused for lag check and batch storage)
    auto msg_time = parseTimestamp(message->timestamp);
    if (!msg_time) {
        LOG_WARN("Failed to parse timestamp '{}' from camera '{}', dropping", message->timestamp,
                 camera_id);
        rejected_count_++;
        obs_ctx.abort(kReasonRejectedParse);
        return;
    }

    // Check for lag
    if (isMessageLagged(*msg_time)) {
        LOG_WARN_ENTRY(
            LogEntry("Dropping lagged message")
                .component("message_handler")
                .domain({.camera_id = camera_id, .scene_id = scene->uid})
                .error({.type = "fell_behind", .message = "Message timestamp exceeds max_lag_s"}));
        lagged_count_++;
        obs_ctx.abort(kReasonRejectedLag);
        return;
    }

    obs_ctx.scene_id = scene->uid;

    // Push detections to buffer for each active scope in this scene.
    // Active scopes are accumulated as new (scene, category) pairs are seen in messages.
    // Empty batches (no detections) are created for scopes not present in the current message,
    // allowing the Kalman filter to advance time-steps and age out stale tracks.
    auto receive_time = std::chrono::steady_clock::now();

    // Under lock: validate new categories, update active_scopes_, collect scene's active scopes.
    std::vector<TrackingScope> scene_scopes;
    {
        std::lock_guard<std::mutex> lock(categories_mutex_);
        for (const auto& [category, _] : message->objects) {
            auto [it, is_new] = validated_categories_.insert(category);
            if (is_new && !isValidTopicSegment(category)) {
                validated_categories_.erase(it);
                LOG_ERROR_ENTRY(
                    LogEntry("Category contains invalid characters for MQTT topic, skipping")
                        .component("message_handler")
                        .domain({.scene_id = scene->uid, .object_category = category})
                        .error({.type = "validation_error",
                                .message = "Category must contain only alphanumeric, hyphen, "
                                           "underscore, dot"}));
                continue;
            }
            active_scopes_.insert(TrackingScope{scene->uid, category});
        }
        for (const auto& scope : active_scopes_) {
            if (scope.scene_id == scene->uid) {
                scene_scopes.push_back(scope);
            }
        }
    } // Lock released before buffer operations

    for (const auto& scope : scene_scopes) {
        const auto& category = scope.category;

        DetectionBatch batch;
        batch.camera_id = camera_id;
        batch.receive_time = receive_time;
        batch.timestamp_iso = message->timestamp;
        batch.timestamp = *msg_time;
        batch.obs_ctx = obs_ctx; // Copy obs_ctx to allow reuse in next loop iteration
        batch.obs_ctx.captureBufferTime();
        batch.obs_ctx.category = category;

        // Use detections from the message if present; empty batch otherwise (enables track aging).
        auto det_it = message->objects.find(category);
        if (det_it != message->objects.end()) {
            batch.detections = std::move(det_it->second);
        }

        buffer_.add(scope, camera_id, std::move(batch));
        buffered_count_++;

        LOG_DEBUG_ENTRY(
            LogEntry("Buffered detections")
                .component("message_handler")
                .domain(
                    {.camera_id = camera_id, .scene_id = scene->uid, .object_category = category}));
    }

    // Record message accepted
    Metrics::inc_messages({{kAttrScene, std::string(scene->uid)},
                           {kAttrCameraId, camera_id},
                           {kAttrReason, kReasonAccepted}});
}

void MessageHandler::handleExternalMessage(const std::string& topic, const std::string& payload) {
    ObservabilityContext obs_ctx;
    obs_ctx.captureReceiveTime();
    received_count_++;

    // Topic format: scenescape/external/{publisher_id}/{thing_type}
    constexpr size_t prefix_len = std::char_traits<char>::length(TOPIC_EXTERNAL_PREFIX);
    const auto rest = std::string_view{topic}.substr(prefix_len);
    const auto slash = rest.find('/');
    if (slash == std::string_view::npos || slash == 0 || slash + 1 >= rest.size() ||
        rest.find('/', slash + 1) != std::string_view::npos) {
        LOG_WARN("Failed to extract publisher_id and category from topic: {}", topic);
        rejected_count_++;
        obs_ctx.abort(kReasonRejectedParse);
        return;
    }
    const std::string publisher_id{rest.substr(0, slash)};
    const std::string category{rest.substr(slash + 1)};
    obs_ctx.camera_id = publisher_id;

    // Only linked children are track sources; anything else on external/ is not for this service.
    const auto binding = scene_registry_.find_child_link(publisher_id);
    if (!binding) {
        LOG_DEBUG("Ignoring message from unlinked publisher '{}'", publisher_id);
        rejected_count_++;
        obs_ctx.abort(kReasonRejectedUnknownTopic);
        return;
    }
    const std::string& scene_id = binding->parent->uid;
    obs_ctx.scene_id = scene_id;

    if (!isValidTopicSegment(category)) {
        LOG_ERROR_ENTRY(LogEntry("Category contains invalid characters for MQTT topic, skipping")
                            .component("message_handler")
                            .domain({.scene_id = scene_id, .object_category = category})
                            .error({.type = "validation_error",
                                    .message = "Category must contain only alphanumeric, hyphen, "
                                               "underscore, dot"}));
        rejected_count_++;
        obs_ctx.abort(kReasonRejectedInvalidCategory);
        return;
    }
    obs_ctx.category = category;

    rapidjson::Document doc;
    doc.Parse(payload.c_str());
    if (doc.HasParseError() ||
        (schema_validation_ && scene_schema_ && !validateJson(doc, scene_schema_.get()))) {
        LOG_WARN_ENTRY(LogEntry("Failed to parse child scene message")
                           .component("message_handler")
                           .domain({.camera_id = publisher_id, .scene_id = scene_id})
                           .error({.type = "parse_error",
                                   .message = "Invalid JSON or schema validation failed"}));
        rejected_count_++;
        obs_ctx.abort(kReasonRejectedSchema);
        return;
    }
    obs_ctx.captureParseTime();

    const auto* timestamp_val = PTR_TIMESTAMP.Get(doc);
    const auto msg_time = timestamp_val && timestamp_val->IsString()
                              ? parseTimestamp(timestamp_val->GetString())
                              : std::nullopt;
    if (!msg_time) {
        LOG_WARN("Missing or invalid timestamp in message from child scene '{}', dropping",
                 publisher_id);
        rejected_count_++;
        obs_ctx.abort(kReasonRejectedParse);
        return;
    }

    if (isMessageLagged(*msg_time)) {
        LOG_WARN_ENTRY(
            LogEntry("Dropping lagged message")
                .component("message_handler")
                .domain({.camera_id = publisher_id, .scene_id = scene_id})
                .error({.type = "fell_behind", .message = "Message timestamp exceeds max_lag_s"}));
        lagged_count_++;
        obs_ctx.abort(kReasonRejectedLag);
        return;
    }

    const TrackingScope scope{scene_id, category};
    {
        std::lock_guard<std::mutex> lock(categories_mutex_);
        validated_categories_.insert(category);
        active_scopes_.insert(scope);
    }

    TrackBatch batch;
    batch.publisher_id = publisher_id;
    batch.retrack = binding->link->retrack;
    batch.transform = binding->link->transform;
    batch.receive_time = std::chrono::steady_clock::now();
    batch.timestamp_iso = timestamp_val->GetString();
    batch.timestamp = *msg_time;
    batch.tracks = parseExternalTracks(doc, category);
    batch.obs_ctx = obs_ctx;
    batch.obs_ctx.captureBufferTime();

    buffer_.add_tracks(scope, publisher_id, std::move(batch));
    buffered_count_++;

    Metrics::inc_messages(
        {{kAttrScene, scene_id}, {kAttrCameraId, publisher_id}, {kAttrReason, kReasonAccepted}});
}

std::vector<Track> MessageHandler::parseExternalTracks(const rapidjson::Document& doc,
                                                       const std::string& category) {
    static const rapidjson::Value kNullValue;
    const auto member = [](const rapidjson::Value& parent,
                           const char* name) -> const rapidjson::Value& {
        if (!parent.IsObject()) {
            return kNullValue;
        }
        const auto it = parent.FindMember(name);
        return it != parent.MemberEnd() ? it->value : kNullValue;
    };

    std::vector<Track> tracks;
    const auto* objects = PTR_OBJECTS.Get(doc);
    if (!objects || !objects->IsArray()) {
        return tracks;
    }
    tracks.reserve(objects->Size());

    for (const auto& obj : objects->GetArray()) {
        const auto& id = member(obj, "id");
        const auto translation = parseNumericArray<3>(member(obj, "translation"));
        const auto velocity = parseNumericArray<3>(member(obj, "velocity"));
        const auto size = parseNumericArray<3>(member(obj, "size"));
        auto rotation = parseNumericArray<4>(member(obj, "rotation"));
        if (!id.IsString() || id.GetStringLength() == 0 || !translation || !velocity || !size ||
            !rotation ||
            !std::all_of(size->begin(), size->end(), [](double value) { return value >= 0.0; })) {
            LOG_WARN("Skipping child scene object with missing or invalid fields");
            continue;
        }

        Track track{};
        track.id = id.GetString();
        track.category = category;
        track.translation = *translation;
        track.velocity = *velocity;
        track.size = *size;
        track.rotation = *rotation;

        if (const auto& angular_velocity = member(obj, "angular_velocity");
            !angular_velocity.IsNull()) {
            const auto parsed = parseNumericArray<3>(angular_velocity);
            if (!parsed) {
                LOG_WARN("Skipping child scene object with invalid angular_velocity");
                continue;
            }
            track.angular_velocity = *parsed;
        }

        if (const auto& confidence = member(obj, "confidence"); confidence.IsNumber() &&
                                                                confidence.GetDouble() >= 0.0 &&
                                                                confidence.GetDouble() <= 1.0) {
            track.confidence = confidence.GetDouble();
        }

        if (const auto& metadata = member(obj, "metadata"); metadata.IsObject()) {
            rapidjson::Document copy;
            copy.CopyFrom(metadata, copy.GetAllocator());
            copy.RemoveMember("reid");
            if (!copy.ObjectEmpty()) {
                track.metadata_json = detail::to_json_string(copy);
            }
        }

        if (const auto& uncertainty = member(obj, "uncertainty"); uncertainty.IsObject()) {
            TrackUncertainty parsed;
            parsed.translation = parseNumericArray<9>(member(uncertainty, "translation"));
            parsed.velocity = parseNumericArray<9>(member(uncertainty, "velocity"));
            parsed.size = parseNumericArray<9>(member(uncertainty, "size"));
            if (parsed.translation || parsed.velocity || parsed.size) {
                track.uncertainty = parsed;
            }
        }

        tracks.push_back(std::move(track));
    }
    return tracks;
}

std::string_view MessageHandler::extractCameraId(const std::string& topic) {
    // Topic format: scenescape/data/camera/{camera_id}
    constexpr size_t prefix_len = std::char_traits<char>::length(TOPIC_CAMERA_PREFIX);

    if (topic.size() <= prefix_len) {
        return "";
    }

    if (topic.compare(0, prefix_len, TOPIC_CAMERA_PREFIX) != 0) {
        return "";
    }

    return std::string_view{topic}.substr(prefix_len);
}

std::optional<CameraMessage> MessageHandler::parseCameraMessage(const std::string& payload) {
    rapidjson::Document doc;
    doc.Parse(payload.c_str());

    if (doc.HasParseError()) {
        LOG_WARN("JSON parse error at offset {}: error code {}", doc.GetErrorOffset(),
                 static_cast<int>(doc.GetParseError()));
        return std::nullopt;
    }

    // Validate against schema if enabled
    if (schema_validation_ && camera_schema_) {
        if (!validateJson(doc, camera_schema_.get())) {
            return std::nullopt;
        }
    }

    // Extract required fields using JSON Pointers (thread-safe static const pointers)
    CameraMessage message;

    const auto* id_val = PTR_ID.Get(doc);
    if (!id_val || !id_val->IsString()) {
        LOG_WARN("Missing or invalid '/id' field in camera message");
        return std::nullopt;
    }
    message.id = id_val->GetString();

    const auto* timestamp_val = PTR_TIMESTAMP.Get(doc);
    if (!timestamp_val || !timestamp_val->IsString()) {
        LOG_WARN("Missing or invalid '/timestamp' field in camera message");
        return std::nullopt;
    }
    message.timestamp = timestamp_val->GetString();

    const auto* objects_val = PTR_OBJECTS.Get(doc);
    if (!objects_val || !objects_val->IsObject()) {
        LOG_WARN("Missing or invalid '/objects' field in camera message");
        return std::nullopt;
    }

    // Parse objects by category
    for (auto it = objects_val->MemberBegin(); it != objects_val->MemberEnd(); ++it) {
        std::string category = it->name.GetString();

        if (!it->value.IsArray()) {
            LOG_WARN("Invalid detections array for category: {}", category);
            continue;
        }

        const auto& det_array = it->value.GetArray();
        std::vector<Detection> detections;
        detections.reserve(det_array.Size());
        for (const auto& det : det_array) {
            if (!det.IsObject()) {
                continue;
            }

            Detection detection;

            // Optional id field - use direct access since it's a single optional field
            if (det.HasMember("id") && det["id"].IsInt()) {
                detection.id = det["id"].GetInt();
            }

            const bool has_bbox = det.HasMember("bounding_box_px");
            const bool has_translation = det.HasMember("translation");
            const bool has_size = det.HasMember("size");
            if ((has_bbox && (has_translation || has_size)) ||
                (!has_bbox && !(has_translation && has_size))) {
                LOG_WARN("Detection must contain either bounding_box_px or translation and size");
                continue;
            }

            if (has_bbox) {
                // Required bounding_box_px - use JSON Pointers for nested field extraction
                const auto* bbox_x = PTR_BBOX_X.Get(det);
                const auto* bbox_y = PTR_BBOX_Y.Get(det);
                const auto* bbox_width = PTR_BBOX_WIDTH.Get(det);
                const auto* bbox_height = PTR_BBOX_HEIGHT.Get(det);

                if (!bbox_x || !bbox_y || !bbox_width || !bbox_height) {
                    LOG_WARN("Missing or invalid bounding_box_px fields in detection");
                    continue;
                }
                // Note: Type checking (IsNumber) omitted - schema validation ensures correct types
                detection.bounding_box_px =
                    cv::Rect2f(static_cast<float>(bbox_x->GetDouble()),
                               static_cast<float>(bbox_y->GetDouble()),
                               static_cast<float>(bbox_width->GetDouble()),
                               static_cast<float>(bbox_height->GetDouble()));
            } else {
                auto translation = parseNumericArray<3>(det["translation"]);
                auto size = parseNumericArray<3>(det["size"]);
                if (!translation || !size ||
                    !std::all_of(size->begin(), size->end(),
                                 [](double value) { return value > 0.0; })) {
                    LOG_WARN("Invalid translation or size fields in detection");
                    continue;
                }
                detection.translation = *translation;
                detection.size = *size;
            }

            if (det.HasMember("rotation")) {
                auto rotation = parseNumericArray<4>(det["rotation"]);
                if (!rotation || !std::all_of(rotation->begin(), rotation->end(), [](double value) {
                        return value >= -1.0 && value <= 1.0;
                    })) {
                    LOG_WARN("Invalid rotation quaternion in detection");
                    continue;
                }
                const double norm = std::hypot(std::hypot((*rotation)[0], (*rotation)[1]),
                                               std::hypot((*rotation)[2], (*rotation)[3]));
                if (norm > 1e-12) {
                    detection.rotation = *rotation;
                }
            }

            if (det.HasMember("metadata") && det["metadata"].IsObject()) {
                parse_detection_metadata(det["metadata"], detection);
            }

            // Optional confidence score
            if (det.HasMember("confidence") && det["confidence"].IsNumber()) {
                detection.confidence = det["confidence"].GetDouble();
            }

            detections.push_back(std::move(detection));
        }

        message.objects[category] = std::move(detections);
    }

    return message;
}

bool MessageHandler::validateJson(const rapidjson::Document& doc,
                                  const rapidjson::SchemaDocument* schema) const {
    rapidjson::SchemaValidator validator(*schema);
    if (!doc.Accept(validator)) {
        rapidjson::StringBuffer schema_sb;
        rapidjson::StringBuffer doc_sb;
        validator.GetInvalidSchemaPointer().StringifyUriFragment(schema_sb);
        validator.GetInvalidDocumentPointer().StringifyUriFragment(doc_sb);
        LOG_WARN(
            "Schema validation failed: document path '{}' violated schema at '{}', keyword: {}",
            doc_sb.GetString(), schema_sb.GetString(), validator.GetInvalidSchemaKeyword());
        return false;
    }
    return true;
}

bool MessageHandler::isMessageLagged(std::chrono::system_clock::time_point msg_time) const {
    auto now = clock_fn_();
    auto lag = std::chrono::duration<double>(now - msg_time).count();
    if (lag > tracking_config_.max_lag_s) {
        LOG_DEBUG("Message lag check: lag={:.3f}s, max_lag={:.3f}s", lag,
                  tracking_config_.max_lag_s);
        return true;
    }
    return false;
}

} // namespace tracker
