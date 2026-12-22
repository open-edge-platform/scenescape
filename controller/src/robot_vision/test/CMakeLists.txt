# SPDX-FileCopyrightText: (C) 2019 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
# This file is licensed under Apache 2.0 License.

#####################################################################
# robot vision tests
#####################################################################
set(EXEC_NAME RobotVisionTests)

set(TEST_SOURCES
  main.cpp
  AssociationScenarioTests.cpp
  MetadataFusionTests.cpp
  MotionScenarioTests.cpp
  MultiCameraFusionTests.cpp
  MultiModelKalmanEstimatorTests.cpp
  MultipleObjectTrackerTests.cpp
  ObjectMatchingTests.cpp
  OrientationFusionTests.cpp
  ScenarioRecorderTests.cpp
  TrackedObjectTests.cpp
  UnscentedKalmanFilterTests.cpp
  YawEstimationTests.cpp
)

# ReplayScenarioTests reads JSON with RapidJSON (header-only): the rapidjson target of the Tracker Service build, or
# the headers in RAPIDJSON_INCLUDE_DIR. Without either the replay test is not built.
if(NOT TARGET rapidjson)
  find_path(RAPIDJSON_INCLUDE_DIR rapidjson/document.h)
endif()
if(TARGET rapidjson OR RAPIDJSON_INCLUDE_DIR)
  list(APPEND TEST_SOURCES ReplayScenarioTests.cpp)
else()
  message(STATUS "RapidJSON not found: ReplayScenarioTests not built (set RAPIDJSON_INCLUDE_DIR)")
endif()

add_executable(${EXEC_NAME} ${TEST_SOURCES})

target_compile_options(${EXEC_NAME} PRIVATE -fno-access-control)

target_include_directories(${EXEC_NAME}
  PRIVATE
  ${PROJECT_SOURCE_DIR}/include
)

target_link_libraries(${EXEC_NAME}
  PRIVATE
  ${PROJECT_NAME}
  scenescape::security_options
  GTest::gtest_main
)

if(TARGET rapidjson)
  target_link_libraries(${EXEC_NAME} PRIVATE rapidjson)
elseif(RAPIDJSON_INCLUDE_DIR)
  target_include_directories(${EXEC_NAME} SYSTEM PRIVATE ${RAPIDJSON_INCLUDE_DIR})
endif()
add_test(NAME ${EXEC_NAME} COMMAND ${EXEC_NAME})
