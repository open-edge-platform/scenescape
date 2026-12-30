#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Smoke test: the Node-RED sample application builds and starts.

Only startup is verified (image builds, Node-RED loads the bundled flows and
serves its dashboard). Dashboard behavior and message handling are not tested;
the sample is a functionality of its own. A bare MQTT broker is started next to
it so the flows' MQTT node has an endpoint, without the rest of the stack.
"""

import os
import uuid
from http import HTTPStatus

import pytest
import requests
from python_on_whales import DockerClient

from tests.utils.compose_env import override_compose_env
from tests.utils.containers import wait_for_services
from tests.utils.profiles import COMPOSE, DLS, WaitConfig

COMPOSE_FILES = (
  f"{DLS}/compose.broker.yml",
  "sample_data/sample_app/compose.app.yml",
  f"{COMPOSE}/compose.sample-app.yml",
)
NODERED_PORT = "1880/tcp"
REQUEST_TIMEOUT_S = 10


@pytest.fixture(scope="module")
def sample_app(repo_root, secrets_dir, tmp_path_factory):
  """Build and start the sample application next to a bare MQTT broker."""
  project_name = f"test-{uuid.uuid4().hex[:4]}-sample-app"
  env_file = tmp_path_factory.mktemp("sample_app") / ".env"
  env_file.write_text(
    f"SECRETSDIR={secrets_dir}\n"
    f"UID={os.getuid()}\n"
    f"GID={os.getgid()}\n"
  )
  # An exported VERSION would take precedence over --env-file and could make
  # the build overwrite a deployment image; use a per-run tag instead.
  restore_version = override_compose_env("VERSION", project_name)
  docker = DockerClient(
    compose_files=[os.path.join(repo_root, f) for f in COMPOSE_FILES],
    compose_project_name=project_name,
    compose_project_directory=repo_root,
    compose_env_files=[str(env_file)],
  )

  try:
    docker.compose.up(detach=True, build=True, quiet=True)
    wait_for_services(docker, project_name, {
      "broker": WaitConfig(log_pattern=r"mosquitto version .* running", timeout=60),
      "nodered": WaitConfig(log_pattern="Started flows", timeout=120),
    })
    container = docker.container.inspect(f"{project_name}-nodered-1")
    host_port = container.network_settings.ports[NODERED_PORT][0]["HostPort"]
    yield f"http://127.0.0.1:{host_port}"
  finally:
    # No SCENESCAPE_SPEC, so the shared test logging is not set up; print the
    # logs so pytest captures them with the test output.
    try:
      print(f"Sample app logs:\n{docker.compose.logs(tail='50', no_log_prefix=True)}")
    except Exception as exc:
      print(f"Could not collect sample app logs: {exc}")
    try:
      docker.compose.down(remove_orphans=True, volumes=True)
      docker.image.remove(f"scenescape-sample-app:{project_name}", force=True)
    finally:
      restore_version()


@pytest.mark.basic_acceptance
@pytest.mark.test_name("NEX-T32201")
def test_sample_app_starts(sample_app, result_recorder):
  """
  ## Name
  Sample Application Builds And Starts

  ## Objective
  Verify that the Node-RED sample application image builds and the application starts and serves its dashboard, without exercising any of its functionality.

  ## Labels
  - Functional

  ## Steps
  1. Build the sample application image and start it next to a bare MQTT broker
  2. Wait until the broker is running and Node-RED logs that the flows have started
  3. Request the dashboard page from the published port and verify it responds with HTTP 200
  """
  response = requests.get(f"{sample_app}/dashboard", timeout=REQUEST_TIMEOUT_S)
  assert response.status_code == HTTPStatus.OK, (
    f"Sample app dashboard returned HTTP {response.status_code}"
  )

  result_recorder.success()
