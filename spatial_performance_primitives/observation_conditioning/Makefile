# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

# Test environments (design §5.9):
#   make venv               pinned Python venv for fast local iteration
#   make test-container     build the reference test container (common-base: GCC 12, Python 3.11)
#   make test-in-container  run `make test` inside the container (authoritative)
#   make test               C++ build (pinned Embree source build) with the Python extension, then
#                           the library and Observation Processor suites once per backend, and gtest
#   make build-python       install the package with the native extension (wheel) into $(PYTHON)
#   make build-extension    only the extension, next to the sources, for $(PYTHON) (no gtest needed)

PYTHON ?= python3
VENV ?= .venv
VERSION ?= $(shell cat ../../version.txt 2>/dev/null)
BASE_IMAGE ?= intel/scenescape-common-base:$(VERSION)
TEST_IMAGE ?= intel/scenescape-observation-conditioning-test:$(VERSION)
# Import root of the Python package.
OC_PYTHONPATH ?= $(abspath python)
REPO_ROOT := $(abspath ../..)
BASELINE_DIR := tests/data
CMAKE ?= cmake
CTEST ?= ctest
CONAN ?= conan
USE_CONAN ?= 0
CPP_BUILD_DIR ?= build-tests
CPP_BUILD_TYPE ?= RelWithDebInfo
COVERAGE_BUILD_DIR ?= build-coverage
GCOVR ?= gcovr
CPP_COVERAGE_LINE_MIN ?= 90
CPP_COVERAGE_BRANCH_MIN ?= 50
PYTHON_COVERAGE_MIN ?= 90
CMAKE_GENERATOR_ARGS ?= $(if $(shell command -v ninja),-G Ninja,)
JOBS ?= $(shell nproc)
# Backends the Python suites run with (OBSERVATION_CONDITIONING_BACKEND, design §5.6). The native
# one needs the extension, which build-cpp puts next to the package sources for $(PYTHON).
BACKENDS ?= python native
OC_BUILD_PYTHON ?= $(if $(filter native,$(BACKENDS)),ON,OFF)
PYTHON_INTERPRETER_ARGS = -DPython_EXECUTABLE=$(shell command -v $(PYTHON)) \
  -Dpybind11_DIR=$(shell $(PYTHON) -m pybind11 --cmakedir)
PYTHON_EXTENSION_ARGS = -DOC_BUILD_PYTHON=$(OC_BUILD_PYTHON) \
  $(if $(filter ON,$(OC_BUILD_PYTHON)),$(PYTHON_INTERPRETER_ARGS))
NATIVE_BUILD = $(if $(filter native,$(BACKENDS)),build-cpp)
# Install prefix of a prebuilt pinned Embree (cpp/cmake/embree, as the Observation Processor image
# builds it); empty builds Embree in each build tree.
OC_EMBREE_PREFIX ?=
EMBREE_ARGS = $(if $(OC_EMBREE_PREFIX),-DOC_EMBREE_PREFIX=$(OC_EMBREE_PREFIX))
# Wheel builds keep their CMake tree here, so a reinstall does not rebuild Embree.
WHEEL_BUILD_DIR ?= build-wheel
EXTENSION_BUILD_DIR ?= build-extension
# Reference numerics (design §5.9): NumPy's float64 `@` runs through OpenBLAS, whose kernel is
# chosen per CPU (FMA or not), and NumPy dispatches some float64 math to AVX-512 on Xeon. Both
# change the MVP's last bits, so the bit-exact baseline checks and the baseline generator pin
# them to what every x86-64-v3 host runs. Benchmarks must not use these settings.
NPY_AVX512 := AVX512F AVX512CD AVX512_KNL AVX512_KNM AVX512_SKX AVX512_CLX AVX512_CNL AVX512_ICL AVX512_SPR
REFERENCE_NUMERICS_ENV := OPENBLAS_CORETYPE=Haswell OPENBLAS_NUM_THREADS=1 \
  NPY_DISABLE_CPU_FEATURES="$(NPY_AVX512)"
WITH_PYTHONPATH = PYTHONPATH="$(OC_PYTHONPATH)$${PYTHONPATH:+:$$PYTHONPATH}"
SERVICE_TESTS := $(REPO_ROOT)/tests/sscape_tests/observation_processor
PYTHON_COVERAGE_FILE ?= $(abspath $(CPP_BUILD_DIR))/.coverage

.PHONY: venv test-container test-in-container test test-python test-service configure-cpp build-cpp \
	test-cpp coverage-cpp coverage-cpp-in-container coverage-python coverage-python-in-container \
	build-python build-extension baseline-original baseline-original-in-container truncnorm-grid \
	truncnorm-grid-in-container

venv: $(VENV)/.stamp

$(VENV)/.stamp: tests/requirements.txt
	$(PYTHON) -m venv $(VENV)
	$(VENV)/bin/pip install --no-cache-dir -r tests/requirements.txt
	touch $@

test-container:
	docker build -f $(CURDIR)/Dockerfile.test \
	  --build-arg BASE_IMAGE=$(BASE_IMAGE) \
	  --build-arg http_proxy=$(http_proxy) --build-arg https_proxy=$(https_proxy) \
	  --build-arg no_proxy=$(no_proxy) \
	  -t $(TEST_IMAGE) $(REPO_ROOT)

# The whole repository is mounted: tests read the terrain dataset and the MVP sources. The C++
# build uses its own directory (container toolchain); the proxy reaches the Embree download.
test-in-container: test-container
	$(RUN_IN_CONTAINER) make test

define RUN_IN_CONTAINER
docker run --rm --user $(shell id -u):$(shell id -g) \
  -v $(REPO_ROOT):/work -w /work/spatial_performance_primitives/observation_conditioning \
  -e OC_PYTHONPATH=/work/spatial_performance_primitives/observation_conditioning/python -e OC_BASELINE_STRICT=1 -e HOME=/tmp \
  -e CPP_BUILD_DIR=build-container -e COVERAGE_BUILD_DIR=build-container-coverage \
  -e http_proxy -e https_proxy -e no_proxy $(TEST_IMAGE)
endef

test: test-python test-service test-cpp

# The library suite once per backend: the API tests use the selected backend, the parity tests
# compare the native one with the baseline and the reference (design §5.9).
test-python: $(NATIVE_BUILD)
	for backend in $(BACKENDS); do \
	  echo "== library suite, $$backend backend"; \
	  OBSERVATION_CONDITIONING_BACKEND=$$backend $(REFERENCE_NUMERICS_ENV) $(WITH_PYTHONPATH) \
	    $(PYTHON) -m pytest tests -q || exit 1; \
	done

# Observation Processor service unit suite once per backend (it uses the package through its
# public API). The Controller-side client test needs Controller dependencies and is not part of
# this suite.
test-service: $(NATIVE_BUILD)
	for backend in $(BACKENDS); do \
	  echo "== service suite, $$backend backend"; \
	  OBSERVATION_CONDITIONING_BACKEND=$$backend $(PYTHON) -m pytest $(SERVICE_TESTS) \
	    --ignore=$(SERVICE_TESTS)/test_observation_processor_client.py \
	    --rootdir=$(REPO_ROOT)/tests -q -p no:cacheprovider || exit 1; \
	done

# Python coverage gate (design §5.9) over the library suite of every backend.
coverage-python: $(NATIVE_BUILD)
	rm -f $(PYTHON_COVERAGE_FILE)
	for backend in $(BACKENDS); do \
	  COVERAGE_FILE=$(PYTHON_COVERAGE_FILE) OBSERVATION_CONDITIONING_BACKEND=$$backend \
	    $(REFERENCE_NUMERICS_ENV) $(WITH_PYTHONPATH) $(PYTHON) -m pytest tests -q \
	    --cov=observation_conditioning --cov-append --cov-report= || exit 1; \
	done
	COVERAGE_FILE=$(PYTHON_COVERAGE_FILE) $(PYTHON) -m coverage report --show-missing \
	  --fail-under=$(PYTHON_COVERAGE_MIN)

coverage-python-in-container: test-container
	$(RUN_IN_CONTAINER) make coverage-python

# Test dependencies come from system packages (the container); USE_CONAN=1 installs them with
# conan instead (conanfile.txt), as frustum_gaussian does.
configure-cpp:
ifeq ($(USE_CONAN),1)
	$(CONAN) install . --output-folder=$(CPP_BUILD_DIR) --build=missing -s build_type=$(CPP_BUILD_TYPE)
endif
	$(CMAKE) -S cpp -B $(CPP_BUILD_DIR) -DCMAKE_BUILD_TYPE=$(CPP_BUILD_TYPE) -DOC_BUILD_TESTS=ON \
	  $(PYTHON_EXTENSION_ARGS) $(EMBREE_ARGS) $(CMAKE_GENERATOR_ARGS) \
	  $(if $(filter 1,$(USE_CONAN)),-DCMAKE_TOOLCHAIN_FILE=$(abspath $(CPP_BUILD_DIR))/conan_toolchain.cmake)

build-cpp: configure-cpp
	$(CMAKE) --build $(CPP_BUILD_DIR) --parallel $(JOBS)

test-cpp: build-cpp
	$(CTEST) --test-dir $(CPP_BUILD_DIR) --output-on-failure --parallel $(JOBS)

# C++ coverage gates (design §5.9). TBB threads update the gcov counters concurrently, so they
# are atomic (-fprofile-update=atomic); otherwise gcov reports negative hit counts and fails.
# Profiles are cleared before the build too: gtest discovery runs the rebuilt tests, which would
# otherwise collide with the previous build's profiles.
coverage-cpp:
	$(CMAKE) -S cpp -B $(COVERAGE_BUILD_DIR) -DCMAKE_BUILD_TYPE=Debug -DOC_BUILD_TESTS=ON $(CMAKE_GENERATOR_ARGS) \
	  "-DCMAKE_CXX_FLAGS=--coverage -fprofile-update=atomic" -DCMAKE_EXE_LINKER_FLAGS=--coverage \
	  -DCMAKE_SHARED_LINKER_FLAGS=--coverage
	find $(COVERAGE_BUILD_DIR) -name '*.gcda' -delete
	$(CMAKE) --build $(COVERAGE_BUILD_DIR) --parallel $(JOBS)
	find $(COVERAGE_BUILD_DIR) -name '*.gcda' -delete
	$(CTEST) --test-dir $(COVERAGE_BUILD_DIR) --output-on-failure --parallel $(JOBS)
	$(GCOVR) -r cpp $(COVERAGE_BUILD_DIR) --filter cpp/src --filter cpp/include --exclude-throw-branches \
	  --print-summary --fail-under-line $(CPP_COVERAGE_LINE_MIN) --fail-under-branch $(CPP_COVERAGE_BRANCH_MIN)

coverage-cpp-in-container: test-container
	$(RUN_IN_CONTAINER) make coverage-cpp

# Install the package (Python sources and the native extension, built by scikit-build-core from
# pyproject.toml) into $(PYTHON)'s environment, as frustum_gaussian's `make build`.
build-python:
	$(PYTHON) -m pip install . --config-settings=build-dir=$(WHEEL_BUILD_DIR)/{wheel_tag} \
	  $(if $(OC_EMBREE_PREFIX),--config-settings=cmake.define.OC_EMBREE_PREFIX=$(OC_EMBREE_PREFIX))

# Only the extension (Release, no gtest), next to the package sources for $(PYTHON): for a venv
# that runs the Python suites from the sources, such as the repository test venv (root Makefile,
# setup-pytest). Needs CMake, a compiler, oneTBB and pybind11 in $(PYTHON).
build-extension:
	$(CMAKE) -S cpp -B $(EXTENSION_BUILD_DIR) -DCMAKE_BUILD_TYPE=Release -DOC_BUILD_TESTS=OFF \
	  -DOC_BUILD_PYTHON=ON $(PYTHON_INTERPRETER_ARGS) $(EMBREE_ARGS) $(CMAKE_GENERATOR_ARGS)
	$(CMAKE) --build $(EXTENSION_BUILD_DIR) --parallel $(JOBS)

# Regenerate the frozen baseline from the original MVP (run in the container).
baseline-original:
	$(REFERENCE_NUMERICS_ENV) $(WITH_PYTHONPATH) \
	  $(PYTHON) tests/tools/generate_baseline.py --out $(BASELINE_DIR)/mvp-original.ocb

baseline-original-in-container: test-container
	$(RUN_IN_CONTAINER) make baseline-original

# SciPy truncated-normal grid read by the C++ truncnorm test (run in the container).
truncnorm-grid:
	$(REFERENCE_NUMERICS_ENV) $(WITH_PYTHONPATH) \
	  $(PYTHON) tests/tools/generate_truncnorm_grid.py --out $(BASELINE_DIR)/truncnorm-grid.ocb

truncnorm-grid-in-container: test-container
	$(RUN_IN_CONTAINER) make truncnorm-grid
