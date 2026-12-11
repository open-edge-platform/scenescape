#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run one black-box test against both tracking stacks.

``both_stacks`` wraps the ``_env_matrix_setup`` parametrization used by
``test_track_annotation.py``: the same test body runs once with the Scene
Controller profile and once with its C++ Tracker variant. The parity state of
the Tracker case is a single argument next to the test, so it can be flipped
to ``"required"`` by the change that delivers the feature.
"""

import pytest

from tests.utils.profiles import PROFILE_REGISTRY, tracker_variant
from tests.utils.spec import AUTH_CONTROLLER, FuncTestSpec

CONTROLLER_ID = "scene-controller"
TRACKER_ID = "cpp-tracker"

REQUIRED = "required"
XFAIL_PREFIX = "xfail:"
SKIP_PREFIX = "skip:"


def tracker_marks(tracker):
  """Translate a parity state into pytest marks for the Tracker case.

  @param    tracker   ``"required"``, ``"xfail:<phase>"`` or ``"skip:<reason>"``.
  @return             Tuple of pytest marks.
  """
  if tracker == REQUIRED:
    return ()
  if tracker.startswith(XFAIL_PREFIX) and tracker[len(XFAIL_PREFIX):]:
    phase = tracker[len(XFAIL_PREFIX):]
    # Strict: an unexpected pass fails the lane, so the feature change that
    # delivers the behaviour must flip the test to "required".
    return (pytest.mark.xfail(
      strict=True, reason=f"C++ Tracker hierarchy parity: not before {phase}"),)
  if tracker.startswith(SKIP_PREFIX) and tracker[len(SKIP_PREFIX):]:
    return (pytest.mark.skip(reason=tracker[len(SKIP_PREFIX):]),)
  raise ValueError(
    f"Invalid tracker state {tracker!r}: use 'required', 'xfail:<phase>' or 'skip:<reason>'")


def tracker_profile_for(controller_profile):
  """Return the registered Tracker variant of *controller_profile*."""
  name = f"{controller_profile.name}_tracker"
  return PROFILE_REGISTRY.get(name) or tracker_variant(controller_profile)


def both_stacks(controller_profile, tracker=REQUIRED, auth=AUTH_CONTROLLER,
                tracker_profile=None, **spec_kwargs):
  """Parametrize a test over the Scene Controller and C++ Tracker stacks.

  @param    controller_profile  ServiceProfile that runs the Scene Controller.
  @param    tracker             Parity state of the Tracker case; see tracker_marks.
  @param    auth                Credentials file the test authenticates with.
  @param    tracker_profile     ServiceProfile for the Tracker case; derived from
                                *controller_profile* when omitted.
  @param    spec_kwargs         Further FuncTestSpec fields, shared by both cases.
  @return                       A ``pytest.mark.parametrize`` decorator.
  """
  marks = tracker_marks(tracker)
  tracker_profile = tracker_profile or tracker_profile_for(controller_profile)
  return pytest.mark.parametrize("_env_matrix_setup", [
    pytest.param(
      FuncTestSpec(profile=controller_profile, auth=auth, **spec_kwargs),
      id=CONTROLLER_ID),
    pytest.param(
      FuncTestSpec(profile=tracker_profile, auth=auth, **spec_kwargs),
      id=TRACKER_ID, marks=marks),
  ], indirect=True)
