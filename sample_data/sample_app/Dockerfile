# SPDX-FileCopyrightText: (C) 2025 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

FROM nodered/node-red@sha256:00fffe22270e5d7428240f1ba249dcb5ef7559e2744ffe0878d6d5eb94d032c8

# Pre-install required nodes
COPY package.json package-lock.json /data/
RUN cd /data && npm ci
COPY --chown=node-red:node-red flows/flows.json /data/flows.json

USER node-red
