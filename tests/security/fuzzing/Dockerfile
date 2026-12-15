# SPDX-FileCopyrightText: (C) 2025 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

# ---------------------------
# Stage 1: Build RESTler and Python deps
# ---------------------------
FROM mcr.microsoft.com/dotnet/sdk:10.0@sha256:8e275ae10c1e25bad09a33afd15ae38a96fb8c7b7183b3a158a35d58e4dd46da AS builder

# Install Python and pip (using the .NET SDK image's underlying Debian)
RUN apt-get update && \
apt-get install -y --no-install-recommends \
    python3 \
    curl \
    jq && \
rm -rf /var/lib/apt/lists/*

# Copy app and RESTler code
COPY src ./src
COPY restler ./restler
COPY build-restler.py .

# Build RESTler output into /build
RUN python3 build-restler.py --dest_dir /build

# Byte-compile Python files
RUN python3 -m compileall -b /build/engine

# ---------------------------
# Stage 2: Runtime
# ---------------------------
FROM mcr.microsoft.com/dotnet/runtime:10.0@sha256:fd9f0ef6eebba5a6b277dc9bdc035f0e026b01cd76b7f31ebb589fae2ed552b6 AS runtime

# Install CA certs and Python (since RESTler needs Python)
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
    ca-certificates \
    python3 \
    curl \
    jq && \
rm -rf /var/lib/apt/lists/*

COPY scenescape-ca.pem /usr/local/share/ca-certificates/scenescape-ca.crt

RUN update-ca-certificates

# Copy only the compiled RESTler build output
COPY --from=builder /build /RESTler
