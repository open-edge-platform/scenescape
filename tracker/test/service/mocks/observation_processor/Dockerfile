# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

# Mock observation processor service for tracker service tests. The contract is mounted at runtime
# (/protos/observation_processor.proto) and loaded with grpc.protos_and_services().
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

RUN pip install --no-cache-dir grpcio==1.76.0 grpcio-tools==1.76.0

COPY mock_observation_processor.py /app/mock_observation_processor.py

USER 10001
CMD ["python", "/app/mock_observation_processor.py"]
