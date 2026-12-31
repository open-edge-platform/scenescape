# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

ARG RUNTIME_OS_IMAGE=python:3.14-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0

# The pinned Embree of observation_conditioning (cpp/cmake/embree), in its own stage: it is rebuilt
# only when its CMake files change, not with every library change.
FROM intel/scenescape-common-base AS scenescape-observation-conditioning-embree
COPY spatial_performance_primitives/observation_conditioning/cpp/cmake /tmp/oc-cmake
RUN curl -fsSL -o /tmp/embree-4.3.3.tar.gz https://github.com/embree/embree/archive/refs/tags/v4.3.3.tar.gz \
    && cmake -S /tmp/oc-cmake/embree -B /tmp/oc-embree -DCMAKE_BUILD_TYPE=Release \
       -DOC_EMBREE_URL=/tmp/embree-4.3.3.tar.gz \
    && cmake --build /tmp/oc-embree --parallel "$(nproc)" \
    && mkdir -p /opt/oc-embree \
    && mv /tmp/oc-embree/embree/lib /tmp/oc-embree/embree/include /opt/oc-embree/ \
    && rm -rf /tmp/oc-cmake /tmp/oc-embree /tmp/embree-4.3.3.tar.gz

FROM intel/scenescape-common-base AS scenescape-observation-processor-builder

# TBB headers for the frustum-gaussian and observation-conditioning C++ extensions
# (common-base already has cmake, g++, Eigen and pybind11).
RUN apt-get update \
    && apt-get install -y --no-install-recommends libtbb-dev \
    && rm -rf /var/lib/apt/lists/*

# All Python dependencies are installed into a relocatable venv in this stage;
# the runtime stage only copies the finished venv.
RUN python3 -m venv /opt/venv
# The venv starts with the pip bundled with Python 3.11; replace it with the hash-pinned
# pip that fixes the CVEs in that version.
COPY scene_common/requirements-pip.txt /tmp/requirements-pip.txt
RUN /opt/venv/bin/pip install --no-cache-dir --require-hashes -r /tmp/requirements-pip.txt \
    && rm -f /tmp/requirements-pip.txt
COPY observation_processor/requirements-runtime.txt /tmp/
RUN /opt/venv/bin/pip install --no-cache-dir -r /tmp/requirements-runtime.txt \
    && rm -f /tmp/requirements-runtime.txt

# Build and install the frustum-gaussian wheel (C++/TBB kernel) into the venv.
COPY spatial_performance_primitives/frustum_gaussian /tmp/frustum_gaussian
RUN make -C /tmp/frustum_gaussian build PYTHON=/opt/venv/bin/python \
    && rm -rf /tmp/frustum_gaussian

# Build and install the observation-conditioning wheel (Python package with the C++ extension,
# which embeds Embree) into the venv, then check that the native backend loads.
COPY --from=scenescape-observation-conditioning-embree /opt/oc-embree /opt/oc-embree
COPY spatial_performance_primitives/frustum_gaussian/cpp/include \
     /tmp/spp/frustum_gaussian/cpp/include
COPY spatial_performance_primitives/observation_conditioning/.gitignore \
     spatial_performance_primitives/observation_conditioning/Makefile \
     spatial_performance_primitives/observation_conditioning/pyproject.toml \
     spatial_performance_primitives/observation_conditioning/README.md \
     /tmp/spp/observation_conditioning/
COPY spatial_performance_primitives/observation_conditioning/cpp /tmp/spp/observation_conditioning/cpp
COPY spatial_performance_primitives/observation_conditioning/python /tmp/spp/observation_conditioning/python
RUN PIP_NO_CACHE_DIR=1 make -C /tmp/spp/observation_conditioning build-python \
       PYTHON=/opt/venv/bin/python OC_EMBREE_PREFIX=/opt/oc-embree \
    && OBSERVATION_CONDITIONING_BACKEND=native /opt/venv/bin/python -c \
       "import observation_conditioning as oc; print('observation_conditioning backend:', oc.backend())" \
    && rm -rf /tmp/spp

# scene_common and fast_geometry come pre-installed in common-base system site-packages.
RUN cp -r /usr/local/lib/python3.14/site-packages/scene_common \
    /opt/venv/lib/python3.14/site-packages/scene_common \
    && cp -r /usr/local/lib/python3.14/site-packages/fast_geometry \
       /opt/venv/lib/python3.14/site-packages/fast_geometry

FROM ${RUNTIME_OS_IMAGE} AS scenescape-observation-processor-runtime

LABEL org.opencontainers.image.description="Scenescape Observation Processor Service"
LABEL org.opencontainers.image.vendor="Intel Corporation"
LABEL org.opencontainers.image.licenses="Apache-2.0"
LABEL org.opencontainers.image.source="https://github.com/open-edge-platform/scenescape"

ARG USER_ID=1001
ARG GROUP_ID=1001
ENV WSUSER=scenescape
ENV SCENESCAPE_HOME=/home/$WSUSER/Scenescape
ENV PYTHONDONTWRITEBYTECODE=1

# Hash-pinned pip that fixes the CVEs in the pip 24.0 shipped with the base image
COPY scene_common/requirements-pip.txt /tmp/requirements-pip.txt
RUN pip3 install --no-cache-dir --require-hashes -r /tmp/requirements-pip.txt \
    && rm -f /tmp/requirements-pip.txt

ENV PATH="/opt/venv/bin:$PATH"
# The image always has the native observation_conditioning extension, so a broken one fails at
# startup instead of falling back; OBSERVATION_CONDITIONING_BACKEND=python is the rollback.
ENV OBSERVATION_CONDITIONING_BACKEND=native

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# ca-certificates: Manager REST over TLS; libgl1 + libgomp1: open3d runtime;
# libtbb12: frustum-gaussian C++ kernel
RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        libegl1 \
        libgl1 \
        libgomp1 \
        libidn2-0 \
        libtbb12 \
        libusb-1.0-0 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g ${GROUP_ID} $WSUSER \
    && useradd -r -m -u ${USER_ID} -g ${GROUP_ID} -s /bin/bash $WSUSER

COPY --from=scenescape-observation-processor-builder /opt/venv /opt/venv
COPY --chown=${USER_ID}:${GROUP_ID} observation_processor/src /app

USER ${USER_ID}:${GROUP_ID}
WORKDIR /app
HEALTHCHECK CMD python3 -m observation_processor.healthcheck
ENTRYPOINT ["python3", "-m", "observation_processor.server"]
