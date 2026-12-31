# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#
# _observation_conditioning_cpp: the pybind11 extension behind observation_conditioning._native
# (design §5.6). It embeds the core (static archive), so the wheel holds one self-contained
# module; only its PyInit symbol is exported, which keeps the bundled Embree out of the dynamic
# symbol table next to Open3D's.

find_package(Python 3.10 REQUIRED COMPONENTS Interpreter Development.Module)
find_package(pybind11 3.0 CONFIG REQUIRED)

pybind11_add_module(_observation_conditioning_cpp bindings.cpp)
target_compile_options(_observation_conditioning_cpp PRIVATE ${OC_WARNING_FLAGS})
target_compile_definitions(_observation_conditioning_cpp PRIVATE OC_VERSION="${PROJECT_VERSION}")
target_link_libraries(_observation_conditioning_cpp PRIVATE oc_static)
target_link_options(_observation_conditioning_cpp PRIVATE
  -Wl,--version-script=${CMAKE_CURRENT_SOURCE_DIR}/extension.map)
set_property(TARGET _observation_conditioning_cpp APPEND PROPERTY
  LINK_DEPENDS ${CMAKE_CURRENT_SOURCE_DIR}/extension.map)

if(SKBUILD)
  install(TARGETS _observation_conditioning_cpp LIBRARY DESTINATION observation_conditioning)
else()
  # Development builds put the module next to the package sources, as frustum_gaussian does
  # (gitignored); the ABI tag in its name keeps builds for different interpreters apart.
  set_target_properties(_observation_conditioning_cpp PROPERTIES
    LIBRARY_OUTPUT_DIRECTORY ${CMAKE_CURRENT_SOURCE_DIR}/../../python/observation_conditioning)
endif()
