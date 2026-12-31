# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#
# Builds only the pinned Embree of ../embree.cmake, with the same options. Its install prefix,
# <build dir>/embree (lib/ and include/), goes to the library build as OC_EMBREE_PREFIX; the
# Observation Processor image does this in its own Docker stage, which stays cached until this
# directory changes.

cmake_minimum_required(VERSION 3.24)
project(oc_embree LANGUAGES C CXX)

find_package(Threads REQUIRED)
include(${CMAKE_CURRENT_LIST_DIR}/../embree.cmake)
