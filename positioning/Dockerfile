# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

ARG RUNTIME_OS_IMAGE=python:3.11-slim-bookworm@sha256:239247b4474bd06f64928957080b8b3f0e6b889288c1d1c9cbe77ad489628254

FROM intel/scenescape-common-base AS scenescape-positioning-builder

FROM ${RUNTIME_OS_IMAGE} AS scenescape-positioning-runtime

LABEL org.opencontainers.image.description="Scenescape Positioning Service"
LABEL org.opencontainers.image.vendor="Intel Corporation"
LABEL org.opencontainers.image.licenses="Apache-2.0"

ARG USER_ID=1001
ARG GROUP_ID=1001
ENV WSUSER=scenescape
ENV PYTHONPATH=/app

RUN apt update && apt upgrade -y \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g ${GROUP_ID} $WSUSER \
    && useradd -r -m -u ${USER_ID} -g ${GROUP_ID} -s /bin/bash $WSUSER

# Install a hash-pinned pip that fixes the CVEs in the pip 24.0 shipped with the base image
COPY scene_common/requirements-pip.txt /tmp/requirements-pip.txt
RUN pip3 install --no-cache-dir --require-hashes -r /tmp/requirements-pip.txt \
    && rm -f /tmp/requirements-pip.txt

COPY positioning/requirements-runtime.txt /tmp/requirements-runtime.txt
RUN pip install --no-cache-dir --require-hashes -r /tmp/requirements-runtime.txt \
    && rm -f /tmp/requirements-runtime.txt

COPY --from=scenescape-positioning-builder \
    /usr/local/lib/python3.11/site-packages/scene_common \
    /usr/local/lib/python3.11/site-packages/scene_common
COPY --from=scenescape-positioning-builder \
    /usr/local/lib/python3.11/site-packages/fast_geometry \
    /usr/local/lib/python3.11/site-packages/fast_geometry
COPY --chown=$USER_ID:$GROUP_ID positioning/src /app
COPY --chown=$USER_ID:$GROUP_ID positioning/config /app/config
COPY --chown=$USER_ID:$GROUP_ID deployment/positioning-assignments.json \
    /app/deployment/positioning-assignments.json

USER $USER_ID:$GROUP_ID
HEALTHCHECK --interval=10s --timeout=3s --retries=3 \
    CMD python3 -c "import os,sys; sys.exit(0 if os.path.exists('/tmp/positioning-ready') else 1)"
ENTRYPOINT ["python3", "/app/positioning_service.py"]

FROM scenescape-positioning-runtime AS scenescape-positioning-test
COPY --chown=$USER_ID:$GROUP_ID tests/sscape_tests/positioning /app/tests
ENTRYPOINT []
CMD ["python3", "-m", "unittest", "discover", "-s", "/app/tests"]
