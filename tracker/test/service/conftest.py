#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""
Pytest configuration and fixtures for tracker service tests.
"""

import uuid
import pytest
from pathlib import Path
from python_on_whales import DockerClient
from waiting import wait

from utils.certs import generate_test_certificates
from utils.docker import is_tracker_ready, get_container_logs, wait_for_readiness


@pytest.fixture(scope="function")
def tls_certs(tmp_path):
  """
  Generate test TLS certificates in a temp directory.

  The compose.yml uses secrets configured via env vars
  pointing to these certificate files. This fixture is shared by
  both TLS and non-TLS tests - non-TLS tests need valid files for
  Docker Compose secrets even though the certs won't be used.
  """
  certs = generate_test_certificates(tmp_path / "certs")
  yield certs
  # Cleanup handled by tmp_path fixture


@pytest.fixture(scope="function")
def tracker_service(tls_certs):
  """
  Fixture that starts tracker service with broker and OTEL collector.

  Used for tests that need a fully running service (e.g., shutdown tests).

  Yields:
      dict: Contains 'containers' and 'docker' client
  """
  service_dir = Path(__file__).parent
  compose_file = service_dir / "compose.yml"

  project_name = f"tracker-test-{uuid.uuid4().hex[:8]}"

  env_file = tls_certs.temp_dir / ".env"
  env_file.write_text(
      f"TLS_CA_CERT_FILE={tls_certs.ca.cert_path}\n"
      f"TLS_SERVER_CERT_FILE={tls_certs.server.cert_path}\n"
      f"TLS_SERVER_KEY_FILE={tls_certs.server.key_path}\n"
      f"TLS_CLIENT_CERT_FILE={tls_certs.client.cert_path}\n"
      f"TLS_CLIENT_KEY_FILE={tls_certs.client.key_path}\n"
      f"TRACKER_MQTT_INSECURE=true\n"
      f"TRACKER_SCENES_SOURCE=file\n"
  )

  docker = DockerClient(
      compose_files=[compose_file],
      compose_project_name=project_name,
      compose_project_directory=str(service_dir),
      compose_env_files=[str(env_file)],
  )

  try:
    print(f"\nStarting test environment: {project_name}")
    docker.compose.up(detach=True, wait=True)

    yield {"containers": docker.compose.ps(), "docker": docker}

  finally:
    print(f"\nCleaning up: {project_name}")
    docker.compose.down(remove_orphans=True, volumes=True)


@pytest.fixture(scope="function")
def tracker_service_delayed_broker(tls_certs):
  """
  Fixture that starts services, immediately stops broker, for delayed broker testing.

  Used to test that tracker can connect to a broker that starts after
  the tracker (delayed broker availability).

  Yields:
      dict: Contains 'docker' client (broker stopped after initial startup)
  """
  service_dir = Path(__file__).parent
  compose_file = service_dir / "compose.yml"

  project_name = f"tracker-delayed-{uuid.uuid4().hex[:8]}"

  # Write .env file in temp directory
  env_file = tls_certs.temp_dir / ".env"
  env_file.write_text(
      f"TLS_CA_CERT_FILE={tls_certs.ca.cert_path}\n"
      f"TLS_SERVER_CERT_FILE={tls_certs.server.cert_path}\n"
      f"TLS_SERVER_KEY_FILE={tls_certs.server.key_path}\n"
      f"TLS_CLIENT_CERT_FILE={tls_certs.client.cert_path}\n"
      f"TLS_CLIENT_KEY_FILE={tls_certs.client.key_path}\n"
      f"TRACKER_MQTT_INSECURE=true\n"
      f"TRACKER_SCENES_SOURCE=file\n"
  )

  docker = DockerClient(
      compose_files=[compose_file],
      compose_project_name=project_name,
      compose_project_directory=str(service_dir),
      compose_env_files=[str(env_file)],
  )

  try:
    print(f"\nStarting test environment: {project_name}")
    # Start all services (broker needed for tracker to start due to depends_on)
    docker.compose.up(detach=True, wait=False)

    # Wait for tracker container to exist before stopping broker
    def tracker_container_exists():
      try:
        containers = docker.compose.ps()
        return any("-tracker-" in c.name for c in containers)
      except Exception:
        return False

    wait(tracker_container_exists, timeout_seconds=10, sleep_seconds=0.2)
    print("Stopping broker to simulate delayed availability...")
    docker.compose.stop(services=["broker"])

    yield {"docker": docker}

  finally:
    print(f"\nCleaning up: {project_name}")
    docker.compose.down(remove_orphans=True, volumes=True)


@pytest.fixture(scope="function")
def tracker_service_otel(tls_certs):
  """
  Fixture that starts tracker with OpenTelemetry metrics and tracing enabled.

  Uses short export intervals so the OTLP exporter connects to the
  collector quickly, making log-based assertions feasible within the
  test timeout.

  Yields:
      dict: Contains 'containers' and 'docker' client
  """
  service_dir = Path(__file__).parent
  compose_file = service_dir / "compose.yml"

  project_name = f"tracker-otel-{uuid.uuid4().hex[:8]}"

  env_file = tls_certs.temp_dir / ".env"
  env_file.write_text(
      f"TLS_CA_CERT_FILE={tls_certs.ca.cert_path}\n"
      f"TLS_SERVER_CERT_FILE={tls_certs.server.cert_path}\n"
      f"TLS_SERVER_KEY_FILE={tls_certs.server.key_path}\n"
      f"TLS_CLIENT_CERT_FILE={tls_certs.client.cert_path}\n"
      f"TLS_CLIENT_KEY_FILE={tls_certs.client.key_path}\n"
      f"TRACKER_MQTT_INSECURE=true\n"
      f"TRACKER_SCENES_SOURCE=file\n"
      f"TRACKER_METRICS_ENABLED=true\n"
      f"TRACKER_TRACING_ENABLED=true\n"
      f"TRACKER_OTLP_ENDPOINT=otel-collector:4317\n"
      f"TRACKER_METRICS_EXPORT_INTERVAL_S=5\n"
      f"TRACKER_TRACING_EXPORT_INTERVAL_S=2\n"
  )

  docker = DockerClient(
      compose_files=[compose_file],
      compose_project_name=project_name,
      compose_project_directory=str(service_dir),
      compose_env_files=[str(env_file)],
  )

  try:
    print(f"\nStarting OTel test environment: {project_name}")
    docker.compose.up(detach=True, wait=True)

    yield {"containers": docker.compose.ps(), "docker": docker}

  finally:
    print(f"\nCleaning up: {project_name}")
    docker.compose.down(remove_orphans=True, volumes=True)


@pytest.fixture(scope="function")
def tls_tracker_service_with_fusion_scene(tls_certs):
  """Tracker service with dual-camera identical-extrinsics scene for fusion tests.

  Uses a custom scene where both cameras have identical positions/orientations,
  guaranteeing same pixel bbox projects to same world location for multi-camera
  matching and fusion testing.

  The fusion scene is provided via docker-compose volume mount at /test-fixtures/.
  """
  service_dir = Path(__file__).parent
  compose_path = service_dir / "compose.yml"
  project_name = f"tracker-fusion-{uuid.uuid4().hex[:8]}"

  env_file = tls_certs.temp_dir / ".env"
  env_file.write_text(
      f"TLS_CA_CERT_FILE={tls_certs.ca.cert_path}\n"
      f"TLS_SERVER_CERT_FILE={tls_certs.server.cert_path}\n"
      f"TLS_SERVER_KEY_FILE={tls_certs.server.key_path}\n"
      f"TLS_CLIENT_CERT_FILE={tls_certs.client.cert_path}\n"
      f"TLS_CLIENT_KEY_FILE={tls_certs.client.key_path}\n"
      f"TRACKER_MQTT_PORT=8883\n"
      f"TRACKER_MQTT_INSECURE=false\n"
      f"TRACKER_MQTT_TLS_CA_CERT=/run/secrets/ca_cert\n"
      f"TRACKER_MQTT_TLS_CLIENT_CERT=/run/secrets/client_cert\n"
      f"TRACKER_MQTT_TLS_CLIENT_KEY=/run/secrets/client_key\n"
      f"TRACKER_SCENES_SOURCE=file\n"
      f"TRACKER_SCENES_FILE_PATH=/test-fixtures/fusion-test-scene.json\n"
  )

  docker = DockerClient(
      compose_files=[compose_path, str(service_dir / "compose.override.yml")],
      compose_project_name=project_name,
      compose_project_directory=str(service_dir),
      compose_env_files=[str(env_file)],
  )

  try:
    print(f"\nStarting fusion test environment: {project_name}")
    docker.compose.up(detach=True, wait=False)

    try:
      wait_for_readiness(docker, timeout=30)
    except Exception:
      print("\nTracker failed to become ready. Logs:")
      print("--- Tracker logs ---")
      print(get_container_logs(docker, "tracker"))
      print("--- Broker logs ---")
      print(get_container_logs(docker, "broker"))
      raise

    yield {"docker": docker, "certs": tls_certs}

  finally:
    print(f"\nCleaning up fusion environment: {project_name}")
    docker.compose.down(remove_orphans=True, volumes=True)


@pytest.fixture(scope="function")
def tracker_service_api(tls_certs):
  """
  Fixture that starts tracker with mock Manager API for dynamic scene loading.

  Uses the 'api' compose profile to activate mock-manager service and
  env var overrides to reconfigure tracker for API source mode.
  Tests the full API loading path:
  auth file -> POST /api/v1/auth -> GET /api/v1/scenes -> transform -> validate -> parse.

  Yields:
      dict: Contains 'docker' client
  """
  service_dir = Path(__file__).parent
  compose_file = service_dir / "compose.yml"

  project_name = f"tracker-api-{uuid.uuid4().hex[:8]}"

  env_file = tls_certs.temp_dir / ".env"
  env_file.write_text(
      f"TLS_CA_CERT_FILE={tls_certs.ca.cert_path}\n"
      f"TLS_SERVER_CERT_FILE={tls_certs.server.cert_path}\n"
      f"TLS_SERVER_KEY_FILE={tls_certs.server.key_path}\n"
      f"TLS_CLIENT_CERT_FILE={tls_certs.client.cert_path}\n"
      f"TLS_CLIENT_KEY_FILE={tls_certs.client.key_path}\n"
      f"TRACKER_SCENES_SOURCE=api\n"
      f"TRACKER_MANAGER_URL=http://mock-manager:8000\n"
      f"TRACKER_MANAGER_AUTH_PATH=/run/secrets/mock-auth\n"
  )

  docker = DockerClient(
      compose_files=[compose_file],
      compose_project_name=project_name,
      compose_project_directory=str(service_dir),
      compose_env_files=[str(env_file)],
      compose_profiles=["api"],
  )

  try:
    print(f"\nStarting API test environment: {project_name}")
    docker.compose.up(services=["mock-manager"], detach=True, wait=True)
    docker.compose.up(detach=True, wait=False)

    try:
      wait_for_readiness(docker, timeout=30)
    except Exception:
      print("\nTracker failed to become ready in API mode. Logs:")
      print("--- Tracker logs ---")
      print(get_container_logs(docker, "tracker"))
      print("--- Mock Manager logs ---")
      print(get_container_logs(docker, "mock-manager"))
      raise

    yield {"docker": docker}

  finally:
    print(f"\nCleaning up: {project_name}")
    docker.compose.down(remove_orphans=True, volumes=True)


@pytest.fixture(scope="function")
def tracker_service_hierarchy(tls_certs):
  """
  Fixture that starts tracker with a mock Manager serving a camera-less parent scene
  and two linked child scenes (one with retrack=false, one remote with retrack=true).

  Yields:
      dict: Contains 'docker' client
  """
  service_dir = Path(__file__).parent
  compose_file = service_dir / "compose.yml"

  project_name = f"tracker-hier-{uuid.uuid4().hex[:8]}"

  env_file = tls_certs.temp_dir / ".env"
  env_file.write_text(
      f"TLS_CA_CERT_FILE={tls_certs.ca.cert_path}\n"
      f"TLS_SERVER_CERT_FILE={tls_certs.server.cert_path}\n"
      f"TLS_SERVER_KEY_FILE={tls_certs.server.key_path}\n"
      f"TLS_CLIENT_CERT_FILE={tls_certs.client.cert_path}\n"
      f"TLS_CLIENT_KEY_FILE={tls_certs.client.key_path}\n"
      f"TRACKER_SCENES_SOURCE=api\n"
      f"TRACKER_MANAGER_URL=http://mock-manager:8000\n"
      f"TRACKER_MANAGER_AUTH_PATH=/run/secrets/mock-auth\n"
      f"MOCK_SCENES_FILE={service_dir / 'fixtures' / 'hierarchy-scenes-api.json'}\n"
      f"MOCK_CHILD_SCENES_FILE="
      f"{service_dir / 'fixtures' / 'hierarchy-child-scenes-api.json'}\n"
  )

  docker = DockerClient(
      compose_files=[compose_file],
      compose_project_name=project_name,
      compose_project_directory=str(service_dir),
      compose_env_files=[str(env_file)],
      compose_profiles=["api"],
  )

  try:
    print(f"\nStarting hierarchy test environment: {project_name}")
    docker.compose.up(services=["mock-manager"], detach=True, wait=True)
    docker.compose.up(detach=True, wait=False)

    try:
      wait_for_readiness(docker, timeout=30)
    except Exception:
      print("\nTracker failed to become ready in hierarchy mode. Logs:")
      print("--- Tracker logs ---")
      print(get_container_logs(docker, "tracker"))
      print("--- Mock Manager logs ---")
      print(get_container_logs(docker, "mock-manager"))
      raise

    yield {"docker": docker}

  finally:
    print(f"\nCleaning up: {project_name}")
    docker.compose.down(remove_orphans=True, volumes=True)
