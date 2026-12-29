# SPDX-FileCopyrightText: (C) 2021 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

ARG RUNTIME_OS_IMAGE=python:3.14-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0

# -------------- Common Base Stage --------------
FROM ${RUNTIME_OS_IMAGE} AS scenescape-common-base

# We use root for runtime init. The command in ENTRYPOINT will drop to an unprivileged user.
# hadolint ignore=DL3002
USER root
ENV DEBIAN_FRONTEND=noninteractive
SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# Update and upgrade base OS packages
RUN apt update && apt upgrade -y

# install common build dependencies
RUN : \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        # Keep package list in alphabetical order
        cmake \
        curl \
        g++ \
        git \
        libeigen3-dev \
        libgtest-dev \
        make \
        # needed by fast_geometry
        pkg-config \
        pybind11-dev \
        # needed by fast_geometry
        python3-scipy \
    && rm -rf /var/lib/apt/lists/*

# Install a hash-pinned pip that fixes the CVEs in the pip 24.0 shipped with the base image
COPY ./scene_common/requirements-pip.txt /tmp/requirements-pip.txt
RUN pip3 install --no-cache-dir --require-hashes -r /tmp/requirements-pip.txt \
    && rm -f /tmp/requirements-pip.txt

# Install python dependencies
COPY ./scene_common/requirements.txt /tmp/scene_common_requirements.txt
RUN pip3 install --no-cache-dir -r /tmp/scene_common_requirements.txt \
    && rm /tmp/scene_common_requirements.txt

# Install scene-common dependencies
COPY ./scene_common/src /tmp/scene_common
RUN : \
    && cd /tmp/scene_common \
    && pip3 install --no-cache-dir pybind11 \
    && pip3 install --no-cache-dir . \
    && make -C fast_geometry clean \
    && make -C fast_geometry -j $(nproc) all install \
    && cd .. \
    && rm -rf scene_common

COPY ./tools/waitforbroker /tmp/tools/waitforbroker
