# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

find_package(GTest REQUIRED)
include(GoogleTest)

set(OC_PACKAGE_DIR "${CMAKE_CURRENT_SOURCE_DIR}/../..")

# Unit, stage and corpus regression suites; linked to the static archive for detail:: access.
add_executable(oc_tests
  support/fixtures.cpp
  support/ocb.cpp
  camera_test.cpp
  concurrency_test.cpp
  constants_test.cpp
  corpus_test.cpp
  depth_map_test.cpp
  geometry_test.cpp
  reasoner_test.cpp
  stages_test.cpp
  truncnorm_test.cpp
)
target_include_directories(oc_tests PRIVATE ${CMAKE_CURRENT_SOURCE_DIR})
target_compile_options(oc_tests PRIVATE ${OC_NUMERIC_FLAGS} ${OC_WARNING_FLAGS})
target_compile_definitions(oc_tests PRIVATE
  OC_TEST_DATA_DIR="${OC_PACKAGE_DIR}/tests/data"
  OC_PYTHON_PACKAGE_DIR="${OC_PACKAGE_DIR}/python/observation_conditioning")
target_link_libraries(oc_tests PRIVATE oc_static GTest::gtest_main)
gtest_discover_tests(oc_tests DISCOVERY_TIMEOUT 60)

# The shipped shared library: public API only, and no Embree symbol in its dynamic table.
add_executable(oc_shared_api_test shared_api_test.cpp)
target_compile_options(oc_shared_api_test PRIVATE ${OC_WARNING_FLAGS})
target_link_libraries(oc_shared_api_test PRIVATE observation_conditioning_core GTest::gtest_main)
gtest_discover_tests(oc_shared_api_test)
add_test(NAME oc_shared_library_hides_embree
  COMMAND ${CMAKE_COMMAND} -DLIBRARY=$<TARGET_FILE:observation_conditioning_core> -DNM=${CMAKE_NM}
          -P ${CMAKE_CURRENT_SOURCE_DIR}/check_exports.cmake)
