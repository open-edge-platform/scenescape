// SPDX-FileCopyrightText: 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

// -----------------------------------------------------------------------------
// Environment variable names for runtime configuration overrides.
//
// These constants provide a single source of truth for environment variable
// names used to override configuration file values at runtime.
// -----------------------------------------------------------------------------

namespace tracker::env {

/// trace|debug|info|warn|error
constexpr const char* LOG_LEVEL = "TRACKER_LOG_LEVEL";

/// 1024-65535
constexpr const char* HEALTHCHECK_PORT = "TRACKER_HEALTHCHECK_PORT";

constexpr const char* MQTT_HOST = "TRACKER_MQTT_HOST";

/// 1-65535
constexpr const char* MQTT_PORT = "TRACKER_MQTT_PORT";

/// true|false
constexpr const char* MQTT_INSECURE = "TRACKER_MQTT_INSECURE";

constexpr const char* MQTT_TLS_CA_CERT = "TRACKER_MQTT_TLS_CA_CERT";

constexpr const char* MQTT_TLS_CLIENT_CERT = "TRACKER_MQTT_TLS_CLIENT_CERT";

constexpr const char* MQTT_TLS_CLIENT_KEY = "TRACKER_MQTT_TLS_CLIENT_KEY";

/// true|false
constexpr const char* MQTT_TLS_VERIFY_SERVER = "TRACKER_MQTT_TLS_VERIFY_SERVER";

/// true|false
constexpr const char* MQTT_SCHEMA_VALIDATION = "TRACKER_MQTT_SCHEMA_VALIDATION";

// Tracking overrides

/// seconds, >= 0
constexpr const char* MAX_LAG_S = "TRACKER_MAX_LAG_S";

/// 1-60 FPS
constexpr const char* TIME_CHUNKING_RATE_FPS = "TRACKER_TIME_CHUNKING_RATE_FPS";

/// >= 1
constexpr const char* MAX_WORKERS = "TRACKER_MAX_WORKERS";

/// seconds, >= 0 - RobotVision tracker parameter
constexpr const char* MAX_UNRELIABLE_TIME_S = "TRACKER_MAX_UNRELIABLE_TIME_S";

/// seconds, >= 0 - RobotVision tracker parameter
constexpr const char* NON_MEASUREMENT_TIME_DYNAMIC_S = "TRACKER_NON_MEASUREMENT_TIME_DYNAMIC_S";

/// seconds, >= 0 - RobotVision tracker parameter
constexpr const char* NON_MEASUREMENT_TIME_STATIC_S = "TRACKER_NON_MEASUREMENT_TIME_STATIC_S";

/// euclidean|position_mahalanobis
constexpr const char* ASSOCIATION_METHOD = "TRACKER_ASSOCIATION_METHOD";

/// (0, 1) - chi-squared gate probability for position Mahalanobis
constexpr const char* ASSOCIATION_GATE_PROBABILITY = "TRACKER_ASSOCIATION_GATE_PROBABILITY";

/// meters - Euclidean threshold or Mahalanobis ceiling
constexpr const char* ASSOCIATION_MAX_RADIUS_M = "TRACKER_ASSOCIATION_MAX_RADIUS_M";
// Observation processor overrides (experimental)
/// true|false - use the observation processor service when its host and port are set
constexpr const char* EXPERIMENTAL_OBSERVATION_PROCESSOR =
    "TRACKER_EXPERIMENTAL_OBSERVATION_PROCESSOR";
/// auto|full|frustum_only
constexpr const char* OBSERVATION_PROCESSOR_MODE = "TRACKER_OBSERVATION_PROCESSOR_MODE";
constexpr const char* OBSERVATION_PROCESSOR_HOST = "TRACKER_OBSERVATION_PROCESSOR_HOST";
/// 1-65535
constexpr const char* OBSERVATION_PROCESSOR_PORT = "TRACKER_OBSERVATION_PROCESSOR_PORT";
/// true|false - plaintext channel instead of TLS
constexpr const char* OBSERVATION_PROCESSOR_INSECURE = "TRACKER_OBSERVATION_PROCESSOR_INSECURE";
/// Path to PEM CA certificates for TLS
constexpr const char* OBSERVATION_PROCESSOR_CA_CERT = "TRACKER_OBSERVATION_PROCESSOR_CA_CERT";
/// milliseconds, 1-100 - deadline for the calls of one chunk
constexpr const char* OBSERVATION_PROCESSOR_TIMEOUT_MS = "TRACKER_OBSERVATION_PROCESSOR_TIMEOUT_MS";

/// meters, >= 0 - Euclidean radius that groups new detections of different cameras
constexpr const char* ASSOCIATION_BIRTH_CLUSTER_RADIUS_M =
    "TRACKER_ASSOCIATION_BIRTH_CLUSTER_RADIUS_M";

/// > 0 - Kalman filter process noise scale q
constexpr const char* FILTER_PROCESS_NOISE = "TRACKER_FILTER_PROCESS_NOISE";

/// > 0 - Kalman filter measurement noise r (default R of detections without their own)
constexpr const char* FILTER_BASE_MEASUREMENT_NOISE = "TRACKER_FILTER_BASE_MEASUREMENT_NOISE";

/// > 0 - Kalman filter initial velocity variance P0
constexpr const char* FILTER_INIT_STATE_COVARIANCE = "TRACKER_FILTER_INIT_STATE_COVARIANCE";

// NTP overrides

/// NTP server hostname or IP for clock offset correction (empty = disabled)
constexpr const char* NTP_SERVER = "TRACKER_NTP_SERVER";

/// seconds, >= 60
constexpr const char* NTP_SYNC_INTERVAL_S = "TRACKER_NTP_SYNC_INTERVAL_S";

// Manager API overrides

/// Manager API base URL
constexpr const char* MANAGER_URL = "TRACKER_MANAGER_URL";

/// Path to JSON auth file {user, password}
constexpr const char* MANAGER_AUTH_PATH = "TRACKER_MANAGER_AUTH_PATH";

/// Path to CA certificate for HTTPS verification
constexpr const char* MANAGER_CA_CERT_PATH = "TRACKER_MANAGER_CA_CERT_PATH";

// Scenes overrides

/// "file"|"api"
constexpr const char* SCENES_SOURCE = "TRACKER_SCENES_SOURCE";

constexpr const char* SCENES_FILE_PATH = "TRACKER_SCENES_FILE_PATH";

// Observability overrides

/// OTLP gRPC endpoint (e.g., localhost:4317)
constexpr const char* OTLP_ENDPOINT = "TRACKER_OTLP_ENDPOINT";

/// true|false
constexpr const char* METRICS_ENABLED = "TRACKER_METRICS_ENABLED";

/// true|false
constexpr const char* TRACING_ENABLED = "TRACKER_TRACING_ENABLED";

/// seconds, >= 1
constexpr const char* METRICS_EXPORT_INTERVAL_S = "TRACKER_METRICS_EXPORT_INTERVAL_S";

/// seconds, >= 1
constexpr const char* TRACING_EXPORT_INTERVAL_S = "TRACKER_TRACING_EXPORT_INTERVAL_S";

// PTZ PoseContext consumption overrides

/// true|false (mutually exclusive with PTZ_SHADOW_MODE)
constexpr const char* PTZ_ENABLED = "TRACKER_PTZ_ENABLED";

/// true|false (mutually exclusive with PTZ_ENABLED)
constexpr const char* PTZ_SHADOW_MODE = "TRACKER_PTZ_SHADOW_MODE";

/// seconds, finite, > 0
constexpr const char* PTZ_MAX_POSE_AGE_S = "TRACKER_PTZ_MAX_POSE_AGE_S";

/// seconds, finite, > 0
constexpr const char* PTZ_MAX_CLOCK_OFFSET_S = "TRACKER_PTZ_MAX_CLOCK_OFFSET_S";

/// seconds, finite, > 0
constexpr const char* PTZ_MAX_DETECTION_PIPELINE_LATENCY_S =
    "TRACKER_PTZ_MAX_DETECTION_PIPELINE_LATENCY_S";

/// seconds, finite, >= 0
constexpr const char* PTZ_MAX_DETECTION_TIMESTAMP_UNCERTAINTY_S =
    "TRACKER_PTZ_MAX_DETECTION_TIMESTAMP_UNCERTAINTY_S";

/// Path of the source_id -> resolver_id assignment manifest
constexpr const char* PTZ_ASSIGNMENTS_PATH = "TRACKER_PTZ_ASSIGNMENTS_PATH";

/// 1-128 characters of [A-Za-z0-9._-]
constexpr const char* PTZ_SHADOW_RUN_ID = "TRACKER_PTZ_SHADOW_RUN_ID";

/// integer >= 1
constexpr const char* PTZ_SHADOW_SAMPLE_EVERY_N = "TRACKER_PTZ_SHADOW_SAMPLE_EVERY_N";

/// true|false
constexpr const char* PTZ_SHADOW_PER_DECISION = "TRACKER_PTZ_SHADOW_PER_DECISION";

} // namespace tracker::env
