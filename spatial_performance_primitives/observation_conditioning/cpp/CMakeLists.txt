# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#
# observation_conditioning C++ library (design docs/design/observation-conditioning-cpp.md).

cmake_minimum_required(VERSION 3.24)  # LINK_GROUP for the static Embree libraries
project(observation_conditioning VERSION 0.1.0 LANGUAGES C CXX)

set(OC_CXX_STANDARD 20 CACHE STRING "C++ standard (20 minimum)")
set(CMAKE_CXX_STANDARD ${OC_CXX_STANDARD})
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)

option(OC_BUILD_TESTS "Build the gtest suites" ON)
option(OC_BUILD_PYTHON "Build the Python extension _observation_conditioning_cpp (pybind11)" OFF)
option(OC_NATIVE_ARCH "Optimise for the build host CPU (non-portable binaries)" OFF)
set(OC_FG_INCLUDE_DIR "${CMAKE_CURRENT_SOURCE_DIR}/../../frustum_gaussian/cpp/include"
    CACHE PATH "frustum_gaussian public headers (types only, no link dependency)")

if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
  set(CMAKE_BUILD_TYPE Release CACHE STRING "Build type" FORCE)
endif()

find_package(Threads REQUIRED)
find_package(TBB 2021 REQUIRED)
include(cmake/embree.cmake)

# Numerics (design §5.5): IEEE semantics, no contraction into FMA, so results are the same for
# every compiler and host; the ISA comes only from Embree's runtime dispatch.
set(OC_NUMERIC_FLAGS -fno-fast-math -ffp-contract=off)
if(CMAKE_CXX_COMPILER_ID STREQUAL "IntelLLVM")
  list(APPEND OC_NUMERIC_FLAGS -fp-model=precise)  # icpx defaults to the fast model
endif()
set(OC_WARNING_FLAGS -Wall -Wextra -Wpedantic -Wshadow -Wconversion -Wno-sign-conversion)

# All sources are compiled once into an object library: the shared library is the C++ product; the
# static archive gives the tests access to the internal (hidden) detail:: functions, and the Python
# extension embeds it, so the wheel holds one self-contained module.
add_library(oc_objects OBJECT
  src/amodal_reasoner.cpp
  src/camera.cpp
  src/depth_map.cpp
  src/device.cpp
  src/scene_geometry.cpp
  src/detail/stages.cpp
  src/detail/truncnorm.cpp
  third_party/xsf/normal_cdf.cpp
)
target_include_directories(oc_objects SYSTEM PUBLIC $<BUILD_INTERFACE:${OC_FG_INCLUDE_DIR}>)
target_include_directories(oc_objects
  PUBLIC
    $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
  PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/src
    ${CMAKE_CURRENT_SOURCE_DIR}/third_party)
target_compile_options(oc_objects PRIVATE ${OC_NUMERIC_FLAGS} ${OC_WARNING_FLAGS})
target_link_libraries(oc_objects PUBLIC TBB::tbb PRIVATE oc_embree)
set_target_properties(oc_objects PROPERTIES CXX_VISIBILITY_PRESET hidden VISIBILITY_INLINES_HIDDEN ON)
if(OC_NATIVE_ARCH)
  target_compile_options(oc_objects PRIVATE -march=native)
endif()

add_library(observation_conditioning_core SHARED $<TARGET_OBJECTS:oc_objects>)
add_library(oc::observation_conditioning ALIAS observation_conditioning_core)
target_include_directories(observation_conditioning_core PUBLIC
  $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>)
target_include_directories(observation_conditioning_core SYSTEM PUBLIC $<BUILD_INTERFACE:${OC_FG_INCLUDE_DIR}>)
target_link_libraries(observation_conditioning_core PRIVATE TBB::tbb oc_embree)
# Embree stays private: its symbols are neither exported nor re-exported from the static archives,
# so it cannot clash with Open3D's own Embree in one Python process (design §5.7).
target_link_options(observation_conditioning_core PRIVATE -Wl,--exclude-libs,ALL -Wl,--no-undefined)
set_target_properties(observation_conditioning_core PROPERTIES
  CXX_VISIBILITY_PRESET hidden VISIBILITY_INLINES_HIDDEN ON
  VERSION ${PROJECT_VERSION} SOVERSION ${PROJECT_VERSION_MAJOR})

add_library(oc_static STATIC $<TARGET_OBJECTS:oc_objects>)
target_include_directories(oc_static PUBLIC
  ${CMAKE_CURRENT_SOURCE_DIR}/include ${CMAKE_CURRENT_SOURCE_DIR}/src ${CMAKE_CURRENT_SOURCE_DIR}/third_party)
target_include_directories(oc_static SYSTEM PUBLIC ${OC_FG_INCLUDE_DIR})
target_link_libraries(oc_static PUBLIC TBB::tbb oc_embree)

if(OC_BUILD_PYTHON OR SKBUILD)
  add_subdirectory(python)
endif()

if(OC_BUILD_TESTS AND NOT SKBUILD)
  enable_testing()
  add_subdirectory(tests)
endif()
