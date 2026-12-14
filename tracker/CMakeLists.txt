# SPDX-FileCopyrightText: 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
# This file is licensed under Apache 2.0 License.

cmake_minimum_required(VERSION 3.21)

#####################################################################
# Version from version.txt
#####################################################################

file(READ "${CMAKE_CURRENT_SOURCE_DIR}/../version.txt" VERSION_CONTENT)
string(STRIP "${VERSION_CONTENT}" SCENESCAPE_VERSION)

# Extract major.minor.patch (strip any suffix like -dev)
string(REGEX MATCH "^[0-9]+\\.[0-9]+\\.[0-9]+" VERSION_SEMVER "${SCENESCAPE_VERSION}")

# Git commit hash: passed via -DGIT_COMMIT at configure time
set(GIT_COMMIT "" CACHE STRING "Git commit hash")
message(STATUS "Tracker version: ${SCENESCAPE_VERSION} (commit: ${GIT_COMMIT})")

#####################################################################
# Project
#####################################################################

project(tracker VERSION ${VERSION_SEMVER} LANGUAGES CXX)

set(TRACKER_CXX_STANDARD 20 CACHE STRING "C++ standard for Tracker targets")
option(BUILD_TESTS "Build unit tests" OFF)
option(BUILD_RV_TESTS "Build RobotVision unit tests" OFF)

# Enable coverage for debug builds
if(CMAKE_BUILD_TYPE STREQUAL "Debug")
  set(CMAKE_CXX_FLAGS_DEBUG "${CMAKE_CXX_FLAGS_DEBUG} --coverage -fprofile-arcs -ftest-coverage -fprofile-update=atomic")
  set(CMAKE_EXE_LINKER_FLAGS_DEBUG "${CMAKE_EXE_LINKER_FLAGS_DEBUG} --coverage")
endif()

#####################################################################
# Conan dependencies
#####################################################################

# Find Conan-installed packages
find_package(quill REQUIRED)
find_package(CLI11 REQUIRED)
find_package(httplib REQUIRED)
find_package(RapidJSON REQUIRED)
find_package(PahoMqttCpp REQUIRED)
find_package(OpenSSL REQUIRED)
find_package(opentelemetry-cpp REQUIRED)
find_package(protobuf REQUIRED)
find_package(gRPC REQUIRED)

#####################################################################
# System-provided packages
#####################################################################

find_package(OpenMP REQUIRED)

#####################################################################
# RobotVision integration
#####################################################################

# Configure robot_vision subproject options: no Python or benchmarks; tests only with BUILD_RV_TESTS.
set(BUILD_PYTHON_BINDINGS OFF CACHE BOOL "Disable Python bindings in robot_vision" FORCE)
set(BUILD_TESTING ${BUILD_RV_TESTS} CACHE BOOL "Build tests in robot_vision" FORCE)
set(BUILD_BENCHMARKS OFF CACHE BOOL "Disable benchmarks in robot_vision" FORCE)

# Add robot_vision as a subdirectory (relative to scenescape root).
add_subdirectory(
  ${CMAKE_CURRENT_LIST_DIR}/../controller/src/robot_vision
  ${CMAKE_BINARY_DIR}/robot_vision
)

#####################################################################
# Observation processor gRPC contract (observation_processor/proto/observation_processor.proto)
#####################################################################

# Generated code is a separate library: the tracker's strict warning flags do not apply to it,
# and its headers are system includes for the targets that use it.
set(TRACKER_PROTO_DIR ${CMAKE_CURRENT_LIST_DIR}/../observation_processor/proto)
set(TRACKER_PROTO_OUT_DIR ${CMAKE_CURRENT_BINARY_DIR}/generated)
file(MAKE_DIRECTORY ${TRACKER_PROTO_OUT_DIR})

add_library(tracker_observation_processor_proto STATIC
  ${TRACKER_PROTO_DIR}/observation_processor.proto)
protobuf_generate(
  TARGET tracker_observation_processor_proto
  LANGUAGE cpp
  IMPORT_DIRS ${TRACKER_PROTO_DIR}
  PROTOC_OUT_DIR ${TRACKER_PROTO_OUT_DIR}
)
protobuf_generate(
  TARGET tracker_observation_processor_proto
  LANGUAGE grpc
  GENERATE_EXTENSIONS .grpc.pb.h .grpc.pb.cc
  PLUGIN "protoc-gen-grpc=$<TARGET_FILE:gRPC::grpc_cpp_plugin>"
  IMPORT_DIRS ${TRACKER_PROTO_DIR}
  PROTOC_OUT_DIR ${TRACKER_PROTO_OUT_DIR}
)
set_property(TARGET tracker_observation_processor_proto PROPERTY CXX_STANDARD ${TRACKER_CXX_STANDARD})
target_include_directories(tracker_observation_processor_proto SYSTEM PUBLIC ${TRACKER_PROTO_OUT_DIR})
target_link_libraries(tracker_observation_processor_proto PUBLIC grpc::grpc protobuf::libprotobuf)

#####################################################################
# Executable
#####################################################################

set(PROJECT_SOURCE_LIST
  ${CMAKE_CURRENT_SOURCE_DIR}/src/main.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/logger.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/cli.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/config_loader.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/scene_loader.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/api_scene_loader.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/manager_rest_client.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/object_class.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/coordinate_transformer.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/observation_processor.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/remote_observation_processor.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/grpc_observation_processor_client.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/reid_sighting.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/healthcheck_server.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/healthcheck_command.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/mqtt_client.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/message_handler.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/scene_registry.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/time_chunk_buffer.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/time_chunk_scheduler.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/tracking_worker.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/track_publisher.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/proxy_utils.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/time_utils.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/topic_utils.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/telemetry.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/metrics.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/observability_context.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/positioning_assignments.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/positioning_consumer.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/positioning_pose.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/positioning_pose_parser.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/positioning_registry.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/positioning_shadow.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/positioning_sources.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/positioning_time.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/ptz_config.cpp
  ${CMAKE_CURRENT_SOURCE_DIR}/src/ptz_dwell.cpp
)

add_executable(${PROJECT_NAME}
  ${PROJECT_SOURCE_LIST}
)

set_property(TARGET ${PROJECT_NAME} PROPERTY CXX_STANDARD ${TRACKER_CXX_STANDARD})
set_property(TARGET ${PROJECT_NAME} PROPERTY CXX_STANDARD_REQUIRED ON)
set_property(TARGET ${PROJECT_NAME} PROPERTY CXX_EXTENSIONS OFF)

target_include_directories(${PROJECT_NAME}
  PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/inc
)

# Apply strict compiler flags only to the tracker target
include(CheckCXXCompilerFlag)
check_cxx_compiler_flag("-fcf-protection=full" COMPILER_SUPPORTS_CF_PROTECTION)

target_compile_options(${PROJECT_NAME}
  PRIVATE
    -Wall -Wextra -Werror -Wconversion -Wimplicit-fallthrough
    -Wno-missing-field-initializers
    $<$<BOOL:${COMPILER_SUPPORTS_CF_PROTECTION}>:-fcf-protection=full>
)

# Treat RobotVision headers as system includes to suppress third-party warnings
if(TARGET RobotVision)
  get_target_property(_rv_inc RobotVision INTERFACE_INCLUDE_DIRECTORIES)
  if(_rv_inc)
    target_include_directories(${PROJECT_NAME} SYSTEM PRIVATE ${_rv_inc})
  endif()
endif()

# Inject version info as compile definitions
target_compile_definitions(${PROJECT_NAME}
  PRIVATE
    TRACKER_SERVICE_NAME="${PROJECT_NAME}"
    TRACKER_SERVICE_VERSION="${SCENESCAPE_VERSION}"
    TRACKER_GIT_COMMIT="${GIT_COMMIT}"
)

target_link_libraries(${PROJECT_NAME}
  PRIVATE
    scenescape::security_options
    RobotVision
    OpenMP::OpenMP_CXX
    quill::quill
    CLI11::CLI11
    httplib::httplib
    rapidjson
    PahoMqttCpp::paho-mqttpp3-static
    OpenSSL::SSL
    OpenSSL::Crypto
    opentelemetry-cpp::opentelemetry-cpp
    grpc::grpc
    tracker_observation_processor_proto
)

#####################################################################
# Unit Tests
#####################################################################

if(BUILD_TESTS)
  enable_testing()
  add_subdirectory(test/unit)
endif()
