# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run a functional test on the Scene Controller stack and on the C++ Tracker stack."""

import pytest

from tests.utils.profiles import FULL_STACK, FULL_STACK_TRACKER
from tests.utils.spec import AUTH_CONTROLLER, FuncTestSpec

_STACKS = pytest.mark.parametrize('_env_matrix_setup', [
  pytest.param(FuncTestSpec(profile=FULL_STACK, auth=AUTH_CONTROLLER), id='scene-controller'),
  pytest.param(FuncTestSpec(profile=FULL_STACK_TRACKER, auth=AUTH_CONTROLLER), id='cpp-tracker'),
], indirect=True)


def on_controller_and_tracker(test):
  """Decorator parametrizing *test* over both stacks."""
  return pytest.mark.usefixtures('_env_matrix_setup')(_STACKS(test))
