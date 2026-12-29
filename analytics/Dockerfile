# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

# NOTE: No robot_vision build stage — the analytics service does not use the
# C++ tracking extension.  AnalyticsScene and AnalyticsService are designed
# to be importable without robot_vision present.

ARG RUNTIME_OS_IMAGE=python:3.14-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0

# -------------- Analytics Builder Stage --------------
FROM intel/scenescape-common-base AS scenescape-analytics-builder

USER root
ENV DEBIAN_FRONTEND=noninteractive

# Build analytics package
COPY ./analytics/src/analytics /tmp/analytics/analytics
COPY ./analytics/src/setup.py /tmp/analytics/setup.py
RUN pip3 install --no-cache-dir build \
    && cd /tmp/analytics \
    && python3 -m build --wheel \
    && pip3 install --no-cache-dir ./dist/*.whl -vvv \
    && cd \
    && rm -rf /tmp/analytics

# -------------- Analytics Runtime Stage --------------
FROM ${RUNTIME_OS_IMAGE} AS scenescape-analytics-runtime

LABEL org.opencontainers.image.description="Scenescape Analytics Service"
LABEL org.opencontainers.image.vendor="Intel Corporation"
LABEL org.opencontainers.image.licenses="Apache-2.0"
LABEL org.opencontainers.image.source="https://github.com/open-edge-platform/scenescape"

ARG USER_ID=1001
ARG GROUP_ID=1001
ARG CERTDOMAIN=scenescape.intel.com
ARG PYTHON_VERSION=3.14

ENV PYTHON_VERSION=${PYTHON_VERSION}
ENV WSUSER=scenescape
ENV SCENESCAPE_HOME=/home/$WSUSER/Scenescape
ENV DEBIAN_FRONTEND=noninteractive
SHELL ["/bin/bash", "-o", "pipefail", "-c"]

USER root

RUN apt update && apt upgrade -y \
    && apt-get install -y --no-install-recommends \
        gosu \
        libegl1 \
        libgl1 \
        libgomp1 \
        libidn2-0 \
        libusb-1.0-0 \
        netbase \
        sudo \
    && rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/*

RUN : \
    && userdel -f -r ubuntu || true \
    && groupadd -g ${GROUP_ID} $WSUSER \
    && useradd -r -m -u ${USER_ID} -g ${GROUP_ID} -s /bin/bash $WSUSER \
    && usermod -a -G video,users $WSUSER \
    && eval WSHOME=~$WSUSER \
    && chmod a+rX "${WSHOME}"

# Install a hash-pinned pip that fixes the CVEs in the pip 24.0 shipped with the base image
COPY scene_common/requirements-pip.txt /tmp/requirements-pip.txt
RUN pip3 install --break-system-packages --no-cache-dir --require-hashes -r /tmp/requirements-pip.txt \
    && rm -f /tmp/requirements-pip.txt

COPY analytics/requirements-runtime.txt /tmp
RUN pip3 install --break-system-packages --upgrade --no-cache-dir -r /tmp/requirements-runtime.txt \
    && rm -rf /tmp/requirements-runtime.txt

# Copy installed packages from builder
COPY --chown=$WSUSER:$WSUSER --from=scenescape-analytics-builder /usr/local/lib/python${PYTHON_VERSION}/site-packages/fast_geometry /usr/local/lib/python${PYTHON_VERSION}/site-packages/fast_geometry
COPY --chown=$WSUSER:$WSUSER --from=scenescape-analytics-builder /usr/local/lib/python${PYTHON_VERSION}/site-packages/scene_common /usr/local/lib/python${PYTHON_VERSION}/site-packages/scene_common
COPY --chown=$WSUSER:$WSUSER --from=scenescape-analytics-builder /usr/local/lib/python${PYTHON_VERSION}/site-packages/analytics /usr/local/lib/python${PYTHON_VERSION}/site-packages/analytics

# Schema file consumed by the analytics service at startup
COPY --chown=$WSUSER:$WSUSER ./controller/src/schema/metadata.schema.json $SCENESCAPE_HOME/schema/metadata.schema.json
COPY --chown=$WSUSER:$WSUSER ./tracker/schema/scene-data.schema.json $SCENESCAPE_HOME/tracker/schema/scene-data.schema.json
COPY --chown=$WSUSER:$WSUSER ./analytics/schema/regulated-scene.schema.json $SCENESCAPE_HOME/analytics/schema/regulated-scene.schema.json
COPY --chown=$WSUSER:$WSUSER --from=scenescape-analytics-builder /tmp/tools/waitforbroker $SCENESCAPE_HOME/tools/waitforbroker
COPY --chown=$WSUSER:$WSUSER ./analytics/src/analytics-cmd $SCENESCAPE_HOME/analytics-cmd

USER $USER_ID:$GROUP_ID
HEALTHCHECK CMD true
ENTRYPOINT ["/home/scenescape/Scenescape/analytics-cmd"]

# -------------- Analytics Test Stage --------------
FROM scenescape-analytics-runtime AS scenescape-analytics-test
