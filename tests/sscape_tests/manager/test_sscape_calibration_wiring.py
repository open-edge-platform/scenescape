# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Guard the sscape.js hooks that feed calibration-page features.

The calibration modules (calibration.js, cameracalibrate.js) hold the PTZ and
registration-retry logic, but sscape.js owns the MQTT subscription and button
handlers that reach them. Losing a hook disables the feature without any module
test failing, so the wiring is asserted here.
"""

import re
from pathlib import Path

SSCAPE_JS = (Path(__file__).resolve().parents[3] / "manager" / "backend" /
             "manager" / "static" / "js" / "sscape.js").read_text()


def _autocalibrate_handler():
  start = SSCAPE_JS.index('$("#auto-autocalibration").on("click"')
  return SSCAPE_JS[start:SSCAPE_JS.index("function plotSingleton", start)]


def test_ptz_pose_topic_is_subscribed_for_ptz_cameras():
  assert re.search(
    r'#ptz_calibration_version"\)\.val\(\)\)\s*\{\s*client\.subscribe\(\s*APP_NAME \+ POSITIONING_POSE',
    SSCAPE_JS)


def test_ptz_pose_messages_reach_the_calibration_view():
  assert re.search(
    r'topic\.includes\(POSITIONING_POSE\)\)\s*\{\s*updateCalibrationPTZPose\(msg\)',
    SSCAPE_JS)


def test_non_ptz_camera_is_not_subscribed_unconditionally():
  assert "client.subscribe(APP_NAME + POSITIONING_POSE" not in re.sub(
    r'if \(\$\("#ptz_calibration_version"\)\.val\(\)\) \{.*?\}', "", SSCAPE_JS,
    flags=re.S)


def test_autocalibrate_retries_registration_before_calibrating():
  handler = _autocalibrate_handler()
  assert handler.index("registrationRetry") < handler.index(
    "registerAutoCameraCalibration") < handler.index("startCameraCalibration")


def test_autocalibrate_refuses_while_ptz_is_away_from_home():
  handler = _autocalibrate_handler()
  guard = handler.index("isPTZAwayFromHome()")
  assert guard < handler.index("btn.disabled = true")
  assert "alert(PTZ_AWAY_MESSAGE)" in handler[guard:]
