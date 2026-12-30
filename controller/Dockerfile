# SPDX-FileCopyrightText: (C) 2021 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

ARG RUNTIME_OS_IMAGE=python:3.14-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0

# -------------- Controller Builder Stage --------------
FROM intel/scenescape-common-base AS scenescape-controller-builder

USER root
ENV DEBIAN_FRONTEND=noninteractive
SHELL ["/bin/bash", "-o", "pipefail", "-c"]

RUN : \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        libopencv-dev \
        python3-venv \
    && rm -rf /var/lib/apt/lists/*

# Build robot vision package
# numpy is already pinned to 2.3.5 in scenescape-common-base (via scene_common/requirements.txt)
# ensuring ABI compatibility for all C extensions compiled here and in the base image.
COPY ./controller/src/robot_vision /tmp/robot_vision
RUN pip3 install --no-cache-dir scikit-build-core \
    && export OpenCV_DIR="/usr/lib/x86_64-linux-gnu/cmake/opencv4" \
    && cd /tmp/robot_vision \
    && pip3 install --no-cache-dir --no-build-isolation . \
    && rm -rf /tmp/robot_vision

# Build main controller package
COPY ./controller/src/controller /tmp/controller/controller
COPY ./controller/src/setup.py /tmp/controller/setup.py
COPY ./reid/src/reid /tmp/controller/reid
RUN pip3 install --no-cache-dir build \
    && cd /tmp/controller \
    && python3 -m build --wheel \
    && pip3 install --no-cache-dir ./dist/*.whl -vvv \
    && cp -r reid /usr/local/lib/python3.14/site-packages/reid \
    && cd \
    && rm -rf /tmp/controller

# Generate the observation processor gRPC stubs (package scenescape_api). This grpcio-tools emits
# protobuf 5.29 gencode, which the pinned runtime (grpcio and protobuf below) accepts.
COPY ./observation_processor/proto /tmp/observation_processor/proto
RUN pip3 install --no-cache-dir grpcio-tools==1.71.2 \
    && python3 -m grpc_tools.protoc \
        -Iscenescape_api/observation_processor/v1=/tmp/observation_processor/proto \
        --python_out=/usr/local/lib/python3.14/site-packages \
        --grpc_python_out=/usr/local/lib/python3.14/site-packages \
        scenescape_api/observation_processor/v1/observation_processor.proto \
    && rm -rf /tmp/observation_processor

# -------------- Controller Runtime Stage --------------
FROM ${RUNTIME_OS_IMAGE} AS scenescape-controller-runtime

# Label image with description and metadata
LABEL org.opencontainers.image.description="Scenescape's Scene Controller Service"
LABEL org.opencontainers.image.vendor="Intel Corporation"
LABEL org.opencontainers.image.licenses="Apache-2.0"
LABEL org.opencontainers.image.source="https://github.com/open-edge-platform/scenescape"
LABEL org.opencontainers.image.documentation="https://github.com/open-edge-platform/scenescape/blob/main/docs/user-guide/microservices/controller/controller.md"

ARG USER_ID=1001
ARG GROUP_ID=1001
ARG CERTDOMAIN=scenescape.intel.com
# Base python image exports PYTHON_VERSION as a full semver (e.g. 3.14.1).
# Use PY_LIB_DIR for site-packages paths copied from the builder stage.
ARG PY_LIB_DIR=python3.14
ENV WSUSER=scenescape
ENV SCENESCAPE_HOME=/home/$WSUSER/Scenescape
ENV DEBIAN_FRONTEND=noninteractive
SHELL ["/bin/bash", "-o", "pipefail", "-c"]

USER root

# Update and upgrade base OS packages
RUN apt update && apt upgrade -y

RUN : \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        gosu \
        libegl1 \
        libgl1 \
        libopencv-contrib410 \
        libopencv-stitching410 \
        libusb-1.0-0 \
        netbase \
        sudo \
    && rm -rf /usr/lib/x86_64-linux-gnu/libLLVM* \
    && rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/*

RUN : \
    # delete ubuntu user if exists
    && userdel -f -r ubuntu || true \
    # create scenescape user
    && groupadd -g ${GROUP_ID} $WSUSER \
    && useradd -r -m -u ${USER_ID} -g ${GROUP_ID} -s /bin/bash $WSUSER \
    && usermod -a -G video,users $WSUSER \
    && eval WSHOME=~$WSUSER \
    && chmod a+rX "${WSHOME}"

# Install a hash-pinned pip that fixes the CVEs in the pip 24.0 shipped with the base image
COPY scene_common/requirements-pip.txt /tmp/requirements-pip.txt
RUN pip3 install --break-system-packages --no-cache-dir --require-hashes -r /tmp/requirements-pip.txt \
    && rm -f /tmp/requirements-pip.txt

# install only required runtime dependencies
COPY controller/requirements-runtime.txt /tmp
RUN : \
    && pip3 install --break-system-packages --upgrade --no-cache-dir -r /tmp/requirements-runtime.txt \
    && rm -rf /tmp/requirements-runtime.txt

# WORKAROUND: Force upgrade protobuf to a secure version, even though vdms pins an older version.
# This may break vdms if it is not compatible with newer protobuf, but is required to fix CVE-2025-4565.
# Remove this when vdms supports a secure protobuf version. Pinned: the observation processor stubs
# are verified against this runtime.
RUN pip3 install --break-system-packages --upgrade --no-cache-dir 'protobuf==7.36.2'

# copy installed scenescape packages from the previous stages
COPY --chown=$WSUSER:$WSUSER --from=scenescape-controller-builder /usr/local/lib/${PY_LIB_DIR}/site-packages/fast_geometry /usr/local/lib/${PY_LIB_DIR}/site-packages/fast_geometry
COPY --chown=$WSUSER:$WSUSER --from=scenescape-controller-builder /usr/local/lib/${PY_LIB_DIR}/site-packages/scene_common /usr/local/lib/${PY_LIB_DIR}/site-packages/scene_common
COPY --chown=$WSUSER:$WSUSER --from=scenescape-controller-builder /usr/local/lib/${PY_LIB_DIR}/site-packages/controller /usr/local/lib/${PY_LIB_DIR}/site-packages/controller
COPY --chown=$WSUSER:$WSUSER --from=scenescape-controller-builder /usr/local/lib/${PY_LIB_DIR}/site-packages/reid /usr/local/lib/${PY_LIB_DIR}/site-packages/reid
COPY --chown=$WSUSER:$WSUSER --from=scenescape-controller-builder /usr/local/lib/${PY_LIB_DIR}/site-packages/scenescape_api /usr/local/lib/${PY_LIB_DIR}/site-packages/scenescape_api
COPY --chown=$WSUSER:$WSUSER --from=scenescape-controller-builder /usr/local/lib/${PY_LIB_DIR}/site-packages/robot_vision /usr/local/lib/${PY_LIB_DIR}/site-packages/robot_vision

COPY --chown=$WSUSER:$WSUSER ./controller/src/schema/metadata.schema.json $SCENESCAPE_HOME/schema/metadata.schema.json
COPY --chown=$WSUSER:$WSUSER ./tracker/schema/scene-data.schema.json $SCENESCAPE_HOME/tracker/schema/scene-data.schema.json
COPY --chown=$WSUSER:$WSUSER ./controller/config/tracker-config.json $SCENESCAPE_HOME/tracker-config.json
COPY --chown=$WSUSER:$WSUSER ./controller/config/reid-config.json $SCENESCAPE_HOME/reid-config.json
COPY --chown=$WSUSER:$WSUSER ./controller/config/pose-adjustment-route.json $SCENESCAPE_HOME/pose-adjustment-route.json
COPY --chown=$WSUSER:$WSUSER ./controller/config/ptz-consumer-config.json $SCENESCAPE_HOME/ptz-consumer-config.json
COPY --chown=$WSUSER:$WSUSER ./deployment/positioning-assignments.json $SCENESCAPE_HOME/positioning-assignments.json
COPY --chown=$WSUSER:$WSUSER --from=scenescape-controller-builder /tmp/tools/waitforbroker $SCENESCAPE_HOME/tools/waitforbroker
COPY --chown=$WSUSER:$WSUSER ./controller/src/controller-cmd $SCENESCAPE_HOME/controller-cmd

USER $USER_ID:$GROUP_ID
HEALTHCHECK CMD true
ENTRYPOINT ["/home/scenescape/Scenescape/controller-cmd"]

# ---------- Controller Test Stage ------------------
# This stage is meant to be used for test execution (not for final runtime)
FROM scenescape-controller-runtime AS scenescape-controller-test
ENV DEBIAN_FRONTEND=noninteractive

WORKDIR /workspace

# Install Python test dependencies as root
USER root
RUN pip3 install --break-system-packages --upgrade --no-cache-dir coverage==7.9.2 pytest==8.4.1 psutil plyfile==1.0.3


RUN : \
    ; eval WSHOME=~$WSUSER \
    ;

# Execute tests as the scenescape user
USER $USER_ID:$GROUP_ID

# ENTRYPOINT runs all arguments as a single, properly quoted command.
# This pattern allows the container to execute any command passed at runtime (e.g., via docker run or a wrapper script),
# preserving spaces and special characters. The -- makes all following arguments available as $@, and exec "$@" runs them as a command.
ENTRYPOINT ["/bin/bash", "-c", "exec \"$@\"", "--"]
