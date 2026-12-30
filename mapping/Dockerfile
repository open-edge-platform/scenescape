# SPDX-FileCopyrightText: (C) 2025 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

ARG RUNTIME_OS_IMAGE=python:3.14-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0

# =========================
# STAGE 1: MODEL BUILDER STAGE
# =========================
FROM intel/scenescape-common-base AS mapping-builder

ENV DEBIAN_FRONTEND=noninteractive
ARG MODEL_TYPE=mapanything
ENV MODEL_TYPE=${MODEL_TYPE}

WORKDIR /tmp

# Copy the patch files
COPY mapping/0001-Run-it-on-CPU.patch /tmp/
COPY mapping/mapanything-runtime-dependencies.patch mapping/vggt-runtime-dependencies.patch /tmp/
COPY mapping/uniception-runtime-dependencies.patch /tmp/

# Model source is fetched on the host by `make vendor-deps` (see mapping/Makefile) into
# .vendor/model, keyed off MODEL_TYPE, to avoid GitHub's unauthenticated-download rate limiting.
COPY mapping/.vendor/model /tmp/vendor-model
RUN if [ "$MODEL_TYPE" = "mapanything" ]; then \
        cp -r /tmp/vendor-model ./map-anything && \
        cd ./map-anything && git apply /tmp/mapanything-runtime-dependencies.patch; \
    elif [ "$MODEL_TYPE" = "vggt" ]; then \
        cp -r /tmp/vendor-model ./vggt && \
        cd ./vggt && git apply /tmp/0001-Run-it-on-CPU.patch && \
        git apply /tmp/vggt-runtime-dependencies.patch; \
    else \
        echo "Invalid MODEL_TYPE: $MODEL_TYPE. Must be 'mapanything' or 'vggt'" && exit 1; \
    fi && \
    rm -rf /tmp/vendor-model

# Patch the pinned source rather than bypassing dependency checks on an installed wheel.
RUN if [ "$MODEL_TYPE" = "mapanything" ]; then \
        curl --fail --location --retry 3 \
            https://files.pythonhosted.org/packages/9c/c1/ddba9a8b165cdf0294229e2110af0360a6dcea2a54f48551505f54fd76a8/uniception-0.1.6.tar.gz \
            -o /tmp/uniception.tar.gz && \
        echo "ef92120fe1949d7af57b9bf01eed2051a143801b346b0fb19580a6be4191d11f  /tmp/uniception.tar.gz" | sha256sum -c - && \
        mkdir /tmp/uniception && \
        tar -xzf /tmp/uniception.tar.gz --strip-components=1 -C /tmp/uniception && \
        cd /tmp/uniception && git apply /tmp/uniception-runtime-dependencies.patch && \
        rm /tmp/uniception.tar.gz; \
    fi

# =========================
# STAGE 2: RUNTIME STAGE
# =========================
FROM ${RUNTIME_OS_IMAGE} AS mapping-runtime

# Label image with description and metadata
LABEL org.opencontainers.image.description="Scenescape's 3D Mapping Service"
LABEL org.opencontainers.image.vendor="Intel Corporation"
LABEL org.opencontainers.image.licenses="Apache-2.0"
LABEL org.opencontainers.image.source="https://github.com/open-edge-platform/scenescape"
LABEL org.opencontainers.image.documentation="https://github.com/open-edge-platform/scenescape/blob/main/docs/user-guide/microservices/mapping-service/mapping-service.md"

ARG USER_ID=1001
ARG GROUP_ID=1001
ARG MODEL_TYPE=mapanything
ENV MODEL_TYPE=${MODEL_TYPE}
ENV DEBIAN_FRONTEND=noninteractive
ENV WSUSER=scenescape
ENV SCENESCAPE_HOME=/home/$WSUSER/Scenescape

# Update and upgrade base OS packages
RUN apt update && apt upgrade -y

# Install system dependencies, create user, and setup directories in one layer
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ffmpeg \
    git \
    libsm6 \
    libxext6 \
    libxrender-dev \
    libglib2.0-0 \
    libegl1 \
    libgl1-mesa-dri \
    libgl1 \
    libgomp1 \
    libusb-1.0-0 \
    && rm -rf /var/lib/apt/lists/* \
    # Create user
    && groupadd -g $GROUP_ID $WSUSER \
    && useradd -u $USER_ID -g $GROUP_ID -m -s /bin/bash $WSUSER \
    && usermod -a -G video,users $WSUSER \
    && chmod a+rX /home/$WSUSER \
    # Create directories
    && mkdir -p /workspace/model_weights $SCENESCAPE_HOME/outputs /workspace/.cache/torch /workspace/.cache/huggingface \
    && chmod -R 1777 /workspace

# Install a hash-pinned pip that fixes the CVEs in the pip 24.0 shipped with the base image
COPY scene_common/requirements-pip.txt /tmp/requirements-pip.txt
RUN pip3 install --no-cache-dir --require-hashes -r /tmp/requirements-pip.txt \
    && rm -f /tmp/requirements-pip.txt

# Copy service files and requirements
COPY mapping/src $SCENESCAPE_HOME/
COPY mapping/requirements_api.txt $SCENESCAPE_HOME/
COPY mapping/requirements_mapanything.txt $SCENESCAPE_HOME/
COPY mapping/requirements_vggt.txt $SCENESCAPE_HOME/
COPY mapping/tools/*.py /usr/local/bin/

# Copy compiled packages from builder
COPY --chown=$WSUSER:$WSUSER --from=mapping-builder \
    /usr/local/lib/python3.14/site-packages/fast_geometry \
    /usr/local/lib/python3.14/site-packages/fast_geometry
COPY --chown=$WSUSER:$WSUSER --from=mapping-builder \
    /usr/local/lib/python3.14/site-packages/scene_common \
    /usr/local/lib/python3.14/site-packages/scene_common

# Copy the selected model directory based on MODEL_TYPE
COPY --from=mapping-builder /tmp/ /tmp/models/
RUN if [ "$MODEL_TYPE" = "mapanything" ]; then \
        mv /tmp/models/map-anything /workspace/map-anything && \
        mv /tmp/models/uniception /workspace/uniception && rm -rf /tmp/models/vggt; \
    elif [ "$MODEL_TYPE" = "vggt" ]; then \
        mv /tmp/models/vggt /workspace/vggt && rm -rf /tmp/models/map-anything; \
    fi && \
    rm -rf /tmp/models

# Install all Python dependencies in one layer
RUN if [ "$MODEL_TYPE" = "mapanything" ]; then \
        cd /workspace/map-anything && \
        pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cpu \
            -r $SCENESCAPE_HOME/requirements_api.txt \
            -r $SCENESCAPE_HOME/requirements_mapanything.txt /workspace/uniception -e . && \
        rm -rf /workspace/uniception; \
    elif [ "$MODEL_TYPE" = "vggt" ]; then \
        cd /workspace/vggt && \
        pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cpu \
            -r $SCENESCAPE_HOME/requirements_api.txt \
            -r $SCENESCAPE_HOME/requirements_vggt.txt -e .; \
    else \
        echo "Invalid MODEL_TYPE: $MODEL_TYPE. Must be 'mapanything' or 'vggt'" >&2; \
        exit 1; \
    fi && \
    pip check && \
    rm -rf /usr/local/lib/python3.14/site-packages/torch/test \
           /usr/local/lib/python3.14/site-packages/torch/share \
           /usr/local/lib/python3.14/site-packages/torchvision/test && \
    chown -R $WSUSER:$WSUSER $SCENESCAPE_HOME /workspace

# Create startup script
RUN cat <<'EOF' > /usr/local/bin/startup.sh
#!/bin/bash
set -e

# Set cache environment variables to use user directory
export TORCH_HOME=/workspace/.cache/torch
export HF_HOME=/workspace/.cache/huggingface
export TRANSFORMERS_CACHE=/workspace/.cache/huggingface
export TORCHINDUCTOR_CACHE_DIR=/workspace/.cache/torch/inductor

if [ "$SKIP_MODEL_DOWNLOAD" != "1" ]; then
    echo "Checking 3D mapping models..."
    python3 /usr/local/bin/ondemand_model_loader.py
fi

if [ "$DEV_MODE" = "true" ] || [ "$DEV_MODE" = "1" ] || [ "$DEVELOPMENT" = "true" ]; then
    echo "Starting in DEVELOPMENT mode with ${MODEL_TYPE} model..."
    exec python ${MODEL_TYPE}_service.py --dev-mode
else
    echo "Starting in PRODUCTION mode with TLS and ${MODEL_TYPE} model..."
    [ -d "/run/secrets/certs" ] || echo "WARNING: TLS certificates directory not found at /run/secrets/certs"
    exec python ${MODEL_TYPE}_service.py
fi
EOF
RUN chmod +x /usr/local/bin/startup.sh

WORKDIR $SCENESCAPE_HOME
USER $WSUSER
EXPOSE 8444

ENTRYPOINT ["/usr/local/bin/startup.sh"]

# =========================
# STAGE 3: TEST STAGE
# =========================
FROM mapping-runtime AS mapping-test

USER root

# Install test dependencies and copy test files
COPY mapping/tests/requirements-test.txt /tmp/
RUN pip install --no-cache-dir -r /tmp/requirements-test.txt \
    && rm /tmp/requirements-test.txt

COPY --chown=$WSUSER:$WSUSER mapping/tests $SCENESCAPE_HOME/tests

USER $WSUSER

CMD ["python", "-m", "pytest", "/home/scenescape/Scenescape/tests", "-v"]
