#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2022 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import os
import re
import sys
import logging
from pathlib import Path

import pytest
from scene_common.rest_client import RESTClient
from tests.functional.functional import demo_sweep_locations

repo_root = Path(__file__).resolve().parents[2]
if str(repo_root) not in sys.path:
  sys.path.insert(0, str(repo_root))

logger = logging.getLogger(__name__)

DEMO_SCENE_NAME = "Demo"


@pytest.fixture
def obj_location(request):
  """! Moving object locations used in test_roi_mqtt.py.
  @return   location    Object location.
  """
  return demo_sweep_locations()

@pytest.fixture
def objData():
  """! Moving object data used in test_roi_mqtt.py
  @return   location    Object data.
  """
  jdata = {
    "id": "camera1",
    "objects": {},
    "rate": 9.8
  }
  obj = {
    "id": 1,
    "category": "person",
    "bounding_box": {
      "x": 0.56,
      "y": 0.0,
      "width": 0.24,
      "height": 0.49
    }
  }
  jdata['objects']['person'] = [obj]
  return jdata

@pytest.fixture(scope="function")
def rest(params):
  client = RESTClient(params['resturl'], rootcert=params['rootcert'])
  res = client.authenticate(params['user'], params['password'])
  assert res, (
    f"REST authentication against {params['resturl']} failed: "
    f"status={res.statusCode}, errors={res.errors}"
  )
  return client

@pytest.fixture(scope="function")
def hierarchy(request, params, rest, scene_factory):
  """Scenes, links, recorders and feeds of a hierarchy test, cleaned up afterwards."""
  from tests.functional.common_hierarchy import Hierarchy
  prefix = re.sub(r"[^a-z0-9]+", "-", request.node.name.lower()).strip("-")[:60]
  harness = Hierarchy(params, rest, scene_factory, prefix)
  yield harness
  harness.close()

@pytest.fixture(scope="function")
def scene_uid(demo_scene):
  """UID of the demo scene, created fresh for the test by demo_scene."""
  return demo_scene

@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
  if not config.option.file_or_dir:
    return
  file_name = Path(config.option.file_or_dir[0]).stem
  config.option.htmlpath = os.getcwd() + '/tests/functional/reports/test_reports/' + file_name + ".html"

def pytest_runtest_makereport(item, call):
  if call.when == "call":
    if hasattr(item, 'callspec') and 'test_name' in item.callspec.params:
      test_name = item.callspec.params['test_name']
      item._nodeid = f"{item.nodeid}\n {test_name}"

@pytest.fixture(scope="function")
def _env_matrix_setup(request):
  """Override of root no-op fixture for functional tests.

  When --env-profiles is used, pytest_generate_tests parametrizes this
  fixture with a profile-specific FuncTestSpec.
  This fixture then injects the spec into the node before scenescape_env
  reads it, so Docker Compose starts the correct profile.
  """
  if hasattr(request, 'param'):
    request.node._scenescape_spec = request.param
    if request.param.test_name:
      request.node._scenescape_test_name = request.param.test_name


@pytest.fixture
def hierarchy_env(_env_matrix_setup, scenescape_env, request):
  """Provide parent/child1/child2 params for reid_hier_* multi-controller profiles.

  Optionally depends on ``_env_matrix_setup`` so per-test FuncTestSpec
  parametrization (different REID_HIER_* profiles) is applied before the
  compose stack starts.
  """
  from tests.functional.hierarchy_ports import hierarchy_params
  ports = scenescape_env.hierarchy_ports
  assert ports, (
    "hierarchy_env requires a reid_hier_* ServiceProfile that allocates hierarchy_ports")
  secrets = scenescape_env.secrets_dir
  supass = scenescape_env.supass
  return {
    "ports": ports,
    "parent": hierarchy_params(secrets, supass, ports, "parent"),
    "child1": hierarchy_params(secrets, supass, ports, "child1"),
    "child2": hierarchy_params(secrets, supass, ports, "child2"),
    "env": scenescape_env,
  }


def pytest_generate_tests(metafunc):
  """Parametrize tests across profiles supplied via --env-profiles.

  Only activates when the --env-profiles CLI option is provided

  Tests run once per profile, each with a distinct Docker Compose environment.
  Profile names must match entries in tests.utils.profiles.PROFILE_REGISTRY.
  """
  spec = getattr(metafunc.module, 'SCENESCAPE_SPEC', None)
  if spec is None:
    return

  env_profiles_arg = metafunc.config.getoption("env_profiles", default=None)
  if not env_profiles_arg:
    return

  from dataclasses import replace
  from tests.utils.profiles import PROFILE_REGISTRY

  profile_names = [name.strip() for name in env_profiles_arg.split(",") if name.strip()]
  unknown = [n for n in profile_names if n not in PROFILE_REGISTRY]
  if unknown:
    raise ValueError(
      f"Unknown profile(s) in --env-profiles: {', '.join(unknown)}. "
      f"Valid profiles: {', '.join(sorted(PROFILE_REGISTRY))}"
    )

  # SCENESCAPE_ENV_MATRIX: dict mapping profile name -> NEX ID for allowed profiles.
  # Tests not declaring it run against all requested profiles.
  matrix = getattr(metafunc.module, 'SCENESCAPE_ENV_MATRIX', None)

  params = []
  for profile_name in profile_names:
    profile = PROFILE_REGISTRY[profile_name]
    if matrix is not None and profile_name not in matrix:
      # Profile not supported by this test — parametrize as skipped so it
      # appears in the report but no environment is targeted.
      params.append(pytest.param(
        replace(spec, profile=profile),
        marks=pytest.mark.skip(reason=f"Test not designed for profile '{profile_name}'"),
      ))
    else:
      nex_id = matrix[profile_name] if matrix is not None else ""
      params.append(replace(spec, profile=profile, test_name=nex_id))

  if '_env_matrix_setup' not in metafunc.fixturenames:
    metafunc.fixturenames.append('_env_matrix_setup')

  metafunc.parametrize(
    "_env_matrix_setup",
    params,
    ids=profile_names,
    indirect=True,
  )
