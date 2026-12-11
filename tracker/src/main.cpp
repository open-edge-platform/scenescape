// SPDX-FileCopyrightText: 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include <atomic>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstdlib>
#include <iostream>
#include <memory>
#include <thread>

#include "cli.hpp"
#include "config_loader.hpp"
#include "grpc_observation_processor_client.hpp"
#include "healthcheck_command.hpp"
#include "healthcheck_server.hpp"
#include "logger.hpp"
#include "message_handler.hpp"
#include "mqtt_client.hpp"
#include "object_class.hpp"
#include "positioning_assignments.hpp"
#include "positioning_consumer.hpp"
#include "positioning_time.hpp"
#include "ptz_dwell.hpp"
#include "remote_observation_processor.hpp"
#include "scene_loader.hpp"
#include "scene_registry.hpp"
#include "telemetry.hpp"
#include "time_chunk_buffer.hpp"
#include "time_chunk_scheduler.hpp"
#include "time_utils.hpp"
#include "track_publisher.hpp"

/// Exit code for scene update restart (non-zero triggers Docker restart: on-failure)
constexpr int EXIT_SCENE_UPDATE_RESTART = 99;

/// Shutdown reason codes for g_shutdown_requested
enum ShutdownReason : int {
    RUNNING = 0,      ///< Service is running normally
    SIGNAL = 1,       ///< SIGTERM/SIGINT received
    SCENE_UPDATE = 2, ///< Scene config changed, restart to reload
};

namespace {
volatile std::sig_atomic_t g_shutdown_requested = ShutdownReason::RUNNING;
std::atomic<bool> g_liveness{false};
std::atomic<bool> g_readiness{false};
std::shared_ptr<tracker::MqttClient> g_mqtt_client;

void signal_handler(int /*signal*/) {
    g_shutdown_requested = ShutdownReason::SIGNAL;
}

/**
 * @brief Build the PTZ consumer when either PTZ mode is on; null when off.
 * @throws std::runtime_error when the assignment manifest or PTZ schemas are unusable
 */
std::shared_ptr<tracker::positioning::PoseConsumer>
create_ptz_consumer(const tracker::ServiceConfig& config, const std::vector<tracker::Scene>& scenes,
                    const tracker::ObjectClassMap& object_classes,
                    const std::filesystem::path& schema_dir, tracker::NtpClock& ntp_clock) {
    using namespace tracker::positioning;
    const auto& ptz = config.ptz;
    if (ptz.mode() == tracker::PtzMode::Off) {
        return nullptr;
    }
    const double max_offset_s = ptz.max_clock_offset_s.value_or(0.0);
    PoseClock clock = [&ntp_clock, max_offset_s]() {
        return PoseClockReading{toNs(ntp_clock.now()),
                                ntp_clock.synced() && std::abs(ntp_clock.offset()) <= max_offset_s};
    };
    const auto sources = positionedSources(scenes, loadAssignments(ptz.assignments_path));
    // PTZ is the only source type: its cameras are admitted by the dwell contract.
    const AdmissionPolicyFactory make_policy = [dwell = tracker::ptz::dwellConfigFrom(ptz)](
                                                   const PositionedSource& source) {
        return std::make_unique<tracker::ptz::DwellTracker>(source.source_id, *source.resolver_id,
                                                            dwell, source.expected_frame_id,
                                                            source.expected_calibration_version);
    };
    auto registry = std::make_unique<PoseRegistry>(sources, make_policy,
                                                   PoseMessageParser(schema_dir), std::move(clock));
    std::unique_ptr<DecisionRecorder> recorder;
    if (ptz.shadow.per_decision) {
        recorder = std::make_unique<ShadowRecorder>(ptz.shadow.run_id, ptz.shadow.sample_every_n);
    } else {
        recorder = std::make_unique<SummaryRecorder>(ptz.shadow.sample_every_n);
    }
    LOG_INFO("PTZ pose consumption: {} mode ({} assigned sources, run_id={})", toString(ptz.mode()),
             registry->poseSourceIds().size(), ptz.shadow.run_id);
    return std::make_shared<PoseConsumer>(ptz.mode(), std::move(registry), std::move(recorder),
                                          sources, object_classes);
}

void update_readiness() {
    if (g_mqtt_client) {
        g_readiness = g_mqtt_client->isConnected() && g_mqtt_client->isSubscribed();
    } else {
        g_readiness = false;
    }
}
} // namespace

int main(int argc, char* argv[]) {
    // Parse command-line arguments (bootstrap only)
    auto cli_config = tracker::parse_cli_args(argc, argv);

    // Handle healthcheck subcommand
    if (cli_config.mode == tracker::CliConfig::Mode::Healthcheck) {
        return tracker::run_healthcheck_command(cli_config.healthcheck_endpoint,
                                                cli_config.healthcheck_port);
    }

    // Load and validate service configuration from JSON file
    tracker::ServiceConfig config;
    try {
        config = tracker::load_config(cli_config.config_path, cli_config.schema_path);
    } catch (const std::exception& e) {
        std::cerr << "Configuration error: " << e.what() << "\n";
        return 1;
    }

    // Main service mode - initialize logger
    tracker::Logger::init(config.observability.logging.level);

    // Initialize OpenTelemetry SDK (metrics and/or tracing based on config)
    tracker::Telemetry::init(config);

    // Setup signal handlers for graceful shutdown
    std::signal(SIGTERM, signal_handler);
    std::signal(SIGINT, signal_handler);

    LOG_INFO("Tracker service starting");

    // Start healthcheck server
    tracker::HealthcheckServer health_server(config.infrastructure.tracker.healthcheck.port,
                                             g_liveness, g_readiness);
    health_server.start();

    // Mark service as live (process is running)
    g_liveness = true;

    // Load scenes using appropriate loader based on config
    std::vector<tracker::Scene> scenes;
    tracker::ObjectClassMap object_classes;
    try {
        auto scene_loader = tracker::create_scene_loader(
            config.scenes, cli_config.config_path.parent_path(), config.infrastructure.manager,
            cli_config.schema_path.parent_path());
        scenes = scene_loader->load();
        object_classes = scene_loader->objectClasses();
    } catch (const std::exception& e) {
        LOG_ERROR("Failed to load scenes: {}", e.what());
        return 1;
    }

    // Initialize scene registry from loaded scenes
    tracker::SceneRegistry scene_registry;
    if (!scenes.empty()) {
        try {
            scene_registry.register_scenes(scenes);
            LOG_INFO("Loaded {} scenes with {} cameras", scene_registry.scene_count(),
                     scene_registry.camera_count());
        } catch (const tracker::DuplicateCameraError& e) {
            LOG_ERROR("Scene configuration error: {}", e.what());
            return 1;
        } catch (const std::exception& e) {
            LOG_ERROR("Failed to register scenes: {}", e.what());
            return 1;
        }
    }

    // Initialize MQTT client
    g_mqtt_client = std::make_shared<tracker::MqttClient>(config.infrastructure.mqtt);

    // Initialize time chunk buffer and tracking pipeline
    tracker::TimeChunkBuffer chunk_buffer;

    // Optionally start NTP clock synchronization
    tracker::NtpClock ntp_clock;
    tracker::ClockFn clock_fn = tracker::makeSystemClock();
    if (config.infrastructure.ntp.has_value()) {
        const auto& ntp_cfg = *config.infrastructure.ntp;
        LOG_INFO("NTP clock sync enabled (server={}, interval={}s)", ntp_cfg.server,
                 ntp_cfg.sync_interval_s);
        ntp_clock.start(ntp_cfg.server, ntp_cfg.sync_interval_s);
        clock_fn = ntp_clock.asClockFn();
    }

    // Initialize track publisher
    auto track_publisher = std::make_shared<tracker::TrackPublisher>(g_mqtt_client);

    // Create publish callback for workers
    tracker::PublishCallback publish_callback =
        [track_publisher](const std::string& scene_id, const std::string& scene_name,
                          const std::string& category, const std::string& timestamp,
                          const std::vector<tracker::Track>& tracks) {
            track_publisher->publish(scene_id, scene_name, category, timestamp, tracks);
        };

    std::shared_ptr<tracker::positioning::PoseConsumer> ptz_consumer;
    try {
        ptz_consumer = create_ptz_consumer(config, scenes, object_classes,
                                           cli_config.schema_path.parent_path(), ntp_clock);
    } catch (const std::exception& e) {
        LOG_ERROR("PTZ pose consumption configuration error: {}", e.what());
        return 1;
    }

    // Experimental observation processor replaces local processing only when enabled and configured
    auto processor_factory = tracker::makeObservationProcessorFactory(
        config, tracker::connectObservationProcessorService);

    // Initialize time chunk scheduler with workers
    auto scheduler = std::make_unique<tracker::TimeChunkScheduler>(
        chunk_buffer, scene_registry, config.tracking, publish_callback, clock_fn,
        std::move(object_classes), std::move(processor_factory));

    // Initialize message handler with buffer integration
    auto message_handler = std::make_unique<tracker::MessageHandler>(
        g_mqtt_client, scene_registry, chunk_buffer, config.tracking,
        config.infrastructure.tracker.schema_validation, cli_config.schema_path.parent_path(),
        clock_fn, ptz_consumer);

    // In dynamic mode (API source), enable database update notifications.
    // On receiving any database change (scene create/update/delete, camera change, etc.),
    // the handler triggers graceful shutdown. Docker restart policy restarts the service,
    // which re-fetches all scenes from the API.
    if (config.scenes.source == tracker::SceneSource::Api) {
        message_handler->enableDynamicMode(
            []() { g_shutdown_requested = ShutdownReason::SCENE_UPDATE; });
    }

    // Connect to MQTT broker.
    // Sync failures (broker unreachable) throw immediately.
    // Async failures (auth, protocol) set exitCode() and are caught in the main loop.
    try {
        g_mqtt_client->connect();
    } catch (const std::exception& e) {
        LOG_ERROR("MQTT connection failed: {}", e.what());
        return g_mqtt_client->exitCode();
    }

    // Start scheduler before message handler (ready to receive)
    scheduler->start();

    // Start message handler (subscribes to topics)
    message_handler->start();

    LOG_INFO("Tracker service running (chunking @ {}fps, max_workers={})",
             config.tracking.time_chunking_rate_fps, config.tracking.max_workers);

    // Main loop - update readiness based on MQTT state
    while (!g_shutdown_requested && g_mqtt_client->exitCode() < 0) {
        update_readiness();
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
    }

    // Determine exit code: async connect failure, database update restart, or graceful shutdown
    int exit_code = 0;
    if (g_mqtt_client->exitCode() >= 0) {
        exit_code = g_mqtt_client->exitCode();
        LOG_ERROR("MQTT connect failure — exiting with code {}", exit_code);
    } else if (g_shutdown_requested == ShutdownReason::SCENE_UPDATE) {
        exit_code = EXIT_SCENE_UPDATE_RESTART;
        LOG_INFO(
            "Tracker service shutting down gracefully for database update restart (exit code {})",
            exit_code);
    } else {
        LOG_INFO("Tracker service shutting down gracefully");
    }

    // Flush logs to ensure shutdown message is visible
    if (auto* logger = tracker::Logger::get()) {
        logger->flush_log();
    }

    // Stop accepting new messages
    g_readiness = false;

    // Stop message handler first (stops pushing to buffer)
    message_handler->stop();
    message_handler.reset();

    // Stop scheduler (sends sentinels to workers, waits for them to finish)
    scheduler->stop();
    scheduler.reset();

    // Clear the publish callback to release its captured shared_ptr to track_publisher
    // This is necessary because std::function captures by value
    publish_callback = nullptr;

    // Reset track publisher to release its reference to MQTT client
    // This must happen BEFORE g_mqtt_client.reset() and Logger::shutdown()
    // to ensure MqttClient::disconnect() logging works correctly
    track_publisher.reset();

    // Reset MQTT client BEFORE logger shutdown to ensure disconnect logs work
    g_mqtt_client.reset();

    // Flush and shut down OpenTelemetry SDK before logger
    tracker::Telemetry::shutdown();

    // Stop NTP clock sync thread before logger shutdown to prevent logging after shutdown
    ntp_clock.stop();

    // Stop healthcheck server
    g_liveness = false;
    health_server.stop();

    // Shutdown logger last
    tracker::Logger::shutdown();
    return exit_code;
}
