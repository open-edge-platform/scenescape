# SPDX-FileCopyrightText: (C) 2025 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

# ---------------------------
# Stage 1: Build RESTler and Python deps
# ---------------------------
FROM mcr.microsoft.com/dotnet/sdk:8.0@sha256:1b955f179b02df4f0eb5fadedaa898cbe44d620a64aab52eec72c8e91d1355b5 AS builder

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

# Fix upstream coverage lookup for sequences with multiple prerequisites.
RUN python3 - <<'PY'
from pathlib import Path

path = Path("src/driver/SpecCoverage.fs")
source = path.read_text()
replacements = (
    ('Seq.take idx |> String.concat ""', 'Seq.take idx |> String.concat "_"'),
    ('sprintf "%s%s" firstRendering prefixRendering',
     'if String.IsNullOrEmpty prefixRendering then firstRendering '
     'else sprintf "%s__%s" firstRendering prefixRendering'),
)
for old, new in replacements:
    if source.count(old) == 1:
        source = source.replace(old, new, 1)
    elif source.count(old) != 0 or source.count(new) != 1:
        raise RuntimeError("RESTler coverage source changed; review rendering-ID compatibility fix")
path.write_text(source)

path = Path("src/driver/Program.fs")
source = path.read_text()
old = 'logFiles |> Array.iter (fun filePath -> File.Copy(filePath, taskWorkingDirectory ++ Path.GetFileName(filePath)))'
new = '''logFiles |> Array.iter (fun filePath ->
                let targetPath = taskWorkingDirectory ++ Path.GetFileName(filePath)
                let targetPath =
                    if File.Exists targetPath then
                        taskWorkingDirectory ++ (sprintf "%s-driver%s"
                            (Path.GetFileNameWithoutExtension filePath)
                            (Path.GetExtension filePath))
                    else targetPath
                File.Copy(filePath, targetPath))'''
if source.count(old) == 1:
    source = source.replace(old, new, 1)
elif source.count(old) != 0 or source.count(new) != 1:
    raise RuntimeError("RESTler log-copy source changed; review collision handling")
path.write_text(source)
PY

# Build RESTler output into /build
RUN python3 build-restler.py --dest_dir /build

# Byte-compile Python files
RUN python3 -m compileall -b /build/engine

# ---------------------------
# Stage 2: Runtime
# ---------------------------
FROM mcr.microsoft.com/dotnet/runtime:8.0@sha256:21b0f8ba67bef2f121781d17a8e21956aeaa2d8da8e4b5db0da1ea8f91e2b6a1 AS runtime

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
