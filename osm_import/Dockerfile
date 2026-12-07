# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

# Pinned by digest; the importer image is built on demand by `make install-osm` and is not published.
FROM python:3.12-slim@sha256:57cd7c3a7a273101a6485ba99423ee568157882804b1124b4dd04266317710de

ARG USER_ID=1000
ARG GROUP_ID=1000

WORKDIR /app

# pyosmium links the system libexpat, which python:slim does not ship.
# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install -y --no-install-recommends libexpat1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements-runtime.txt ./
# --no-deps: every needed package is pinned; osmium's `requests` is only used by its replication helpers, which we do not import.
RUN pip3 install --no-cache-dir --no-deps --only-binary=:all: --require-hashes -r requirements-runtime.txt

RUN groupadd -g ${GROUP_ID} osmimport \
    && useradd -m -u ${USER_ID} -g ${GROUP_ID} -s /usr/sbin/nologin osmimport

COPY src/osm_import.py ./

USER ${USER_ID}:${GROUP_ID}
ENTRYPOINT ["python3", "/app/osm_import.py"]
