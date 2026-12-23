# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#
# Embree for observation_conditioning (design §5.7, decision D5). Provides the target `oc_embree`.
#
# BUNDLED (default): the pinned Embree 4.3.3 release that Open3D 0.19 bundles, built from source
# with Open3D's options (static, internal tasking, triangle geometry, no ISPC or tutorials) and
# hidden symbols. Open3D's Linux x86 build has AVX and AVX2 kernels; this one also has SSE4.2 and
# AVX-512, selected at runtime. Internal tasking keeps a second TBB out of the process.
# OC_EMBREE_PREFIX reuses a BUNDLED build made earlier by the standalone project cmake/embree (the
# Observation Processor image builds it in its own Docker stage, so source changes do not rebuild
# Embree); it comes from this file, so the options are the same.
# SYSTEM: find_package(embree 4), for local development only; parity is not guaranteed.

set(OC_EMBREE_SOURCE "BUNDLED" CACHE STRING "Embree source: BUNDLED (pinned 4.3.3 build) or SYSTEM")
set_property(CACHE OC_EMBREE_SOURCE PROPERTY STRINGS BUNDLED SYSTEM)
set(OC_EMBREE_PREFIX "" CACHE PATH
    "Install prefix of a BUNDLED Embree built by cmake/embree (lib/, include/); empty builds it here")

add_library(oc_embree INTERFACE)

if(OC_EMBREE_SOURCE STREQUAL "SYSTEM")
  find_package(embree 4 REQUIRED CONFIG)
  target_link_libraries(oc_embree INTERFACE embree)
  message(WARNING "observation_conditioning: system Embree ${embree_VERSION}; parity with Open3D is not guaranteed")
  return()
endif()

set(_oc_embree_version 4.3.3)
# Link order as Open3D's: the core libraries, then the ISA kernels in increasing order.
set(_oc_embree_libs embree4 simd lexers sys math tasking embree_sse42 embree_avx embree_avx2 embree_avx512)

if(OC_EMBREE_PREFIX)
  set(_oc_embree_prefix "${OC_EMBREE_PREFIX}")
  foreach(_lib IN LISTS _oc_embree_libs)
    if(NOT EXISTS "${_oc_embree_prefix}/lib/${CMAKE_STATIC_LIBRARY_PREFIX}${_lib}${CMAKE_STATIC_LIBRARY_SUFFIX}")
      message(FATAL_ERROR "OC_EMBREE_PREFIX=${OC_EMBREE_PREFIX} has no ${_lib} library (build it with cmake/embree)")
    endif()
  endforeach()
  if(NOT IS_DIRECTORY "${_oc_embree_prefix}/lib/cmake/embree-${_oc_embree_version}")
    message(FATAL_ERROR "OC_EMBREE_PREFIX=${OC_EMBREE_PREFIX} is not Embree ${_oc_embree_version}")
  endif()
  message(STATUS "observation_conditioning: prebuilt Embree ${_oc_embree_version} in ${_oc_embree_prefix}")
else()
  include(ExternalProject)
  set(OC_EMBREE_URL "https://github.com/embree/embree/archive/refs/tags/v${_oc_embree_version}.tar.gz"
      CACHE STRING "Embree ${_oc_embree_version} source tarball (URL or local path)")
  set(OC_EMBREE_DOWNLOAD_DIR "${CMAKE_BINARY_DIR}/_downloads" CACHE PATH "Embree tarball cache")
  set(_oc_embree_sha256 8a3bc3c3e21aa209d9861a28f8ba93b2f82ed0dc93341dddac09f1f03c36ef2d)  # as Open3D 0.19

  set(_oc_embree_prefix "${CMAKE_BINARY_DIR}/embree")
  set(_oc_embree_byproducts "")
  foreach(_lib IN LISTS _oc_embree_libs)
    list(APPEND _oc_embree_byproducts "${_oc_embree_prefix}/lib/${CMAKE_STATIC_LIBRARY_PREFIX}${_lib}${CMAKE_STATIC_LIBRARY_SUFFIX}")
  endforeach()

  # Embree 4.3.3's CMake predates CMake 4, which needs an explicit compatibility floor.
  set(_oc_embree_policy "")
  if(CMAKE_VERSION VERSION_GREATER_EQUAL 4.0)
    set(_oc_embree_policy -DCMAKE_POLICY_VERSION_MINIMUM=3.5)
  endif()

  ExternalProject_Add(oc_embree_build
    PREFIX "${_oc_embree_prefix}"
    INSTALL_DIR "${_oc_embree_prefix}"
    URL "${OC_EMBREE_URL}"
    URL_HASH SHA256=${_oc_embree_sha256}
    DOWNLOAD_DIR "${OC_EMBREE_DOWNLOAD_DIR}"
    DOWNLOAD_EXTRACT_TIMESTAMP ON
    UPDATE_COMMAND ""
    CMAKE_ARGS
      -DCMAKE_INSTALL_PREFIX=<INSTALL_DIR>
      -DCMAKE_INSTALL_LIBDIR=lib
      -DCMAKE_BUILD_TYPE=Release
      -DCMAKE_C_COMPILER=${CMAKE_C_COMPILER}
      -DCMAKE_CXX_COMPILER=${CMAKE_CXX_COMPILER}
      -DCMAKE_POSITION_INDEPENDENT_CODE=ON
      -DCMAKE_C_VISIBILITY_PRESET=hidden
      -DCMAKE_CXX_VISIBILITY_PRESET=hidden
      -DCMAKE_VISIBILITY_INLINES_HIDDEN=ON
      ${_oc_embree_policy}
      -DEMBREE_STATIC_LIB=ON
      -DEMBREE_TASKING_SYSTEM=INTERNAL
      -DEMBREE_ISPC_SUPPORT=OFF
      -DEMBREE_TUTORIALS=OFF
      -DEMBREE_GEOMETRY_CURVE=OFF
      -DEMBREE_GEOMETRY_GRID=OFF
      -DEMBREE_GEOMETRY_INSTANCE=OFF
      -DEMBREE_GEOMETRY_QUAD=OFF
      -DEMBREE_GEOMETRY_SUBDIVISION=OFF
      -DEMBREE_MAX_ISA=NONE
      -DEMBREE_ISA_SSE2=OFF
      -DEMBREE_ISA_SSE42=ON
      -DEMBREE_ISA_AVX=ON
      -DEMBREE_ISA_AVX2=ON
      -DEMBREE_ISA_AVX512=ON
    BUILD_BYPRODUCTS ${_oc_embree_byproducts}
  )
  file(MAKE_DIRECTORY "${_oc_embree_prefix}/include")
endif()

set(_oc_embree_targets "")
foreach(_lib IN LISTS _oc_embree_libs)
  add_library(oc_embree_${_lib} STATIC IMPORTED GLOBAL)
  set_target_properties(oc_embree_${_lib} PROPERTIES IMPORTED_LOCATION
    "${_oc_embree_prefix}/lib/${CMAKE_STATIC_LIBRARY_PREFIX}${_lib}${CMAKE_STATIC_LIBRARY_SUFFIX}")
  if(TARGET oc_embree_build)
    add_dependencies(oc_embree_${_lib} oc_embree_build)
  endif()
  list(APPEND _oc_embree_targets oc_embree_${_lib})
endforeach()
list(JOIN _oc_embree_targets "," _oc_embree_group)

target_include_directories(oc_embree SYSTEM INTERFACE "${_oc_embree_prefix}/include")
# The static libraries reference each other; one rescanned link group resolves the cycles.
target_link_libraries(oc_embree INTERFACE "$<LINK_GROUP:RESCAN,${_oc_embree_group}>"
                      Threads::Threads ${CMAKE_DL_LIBS})
if(TARGET oc_embree_build)
  add_dependencies(oc_embree oc_embree_build)
endif()
