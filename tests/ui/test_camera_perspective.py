#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2022 - 2025 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import random
import time
from tests.ui.browser import Browser, By
import tests.ui.common_ui_test_utils as common
from tests.utils.log import get_logger
from tests.utils.spec import FuncTestSpec
from tests.utils.profiles import FULL_STACK
import pytest
log = get_logger(__name__)

SCENESCAPE_SPEC = FuncTestSpec(
  profile=FULL_STACK,
  require_password=True, auth="",
)

TEST_WAIT_TIME = 5


def reset_perspective(browser):
  """! Resets the points defining the camera calibration.
  @param    browser       Object wrapping the Selenium driver.
  @ return  BOOL      Boolean representing a successful reset.
  """
  try:
    common.enter_calibrate_workspace(browser)
    browser.find_element(By.ID, "reset_points").click()
    time.sleep(TEST_WAIT_TIME)
    browser.execute_script(
      "const b=document.querySelector('[name=calibrate_save]'); if (b) b.click();"
    )
    log.info("Perspective has been reset!")
    return True
  except Exception as e:
    log.info(f"Error while Resetting Perspective: {e}")
    return False


@pytest.mark.test_name("NEX-T10410")
def test_cam_perspective_main(demo_scene, params, record_xml_attribute):
  """! Checks that the camera calibration can be reset.
  @param    params                  Dict of test parameters.
  @param    record_xml_attribute    Pytest fixture recording the test name.
  @return   exit_code               Indicates test success or failure.
  """
  TEST_NAME = "NEX-T10410"
  exit_code = 1
  logged_in = False
  changed_perspective = False
  verified_perspective_change = False
  perspective_reset = False
  postreset_saved_perspective = False
  browser = None
  try:
    log.info("Executing: " + TEST_NAME)
    browser = Browser()
    logged_in = common.check_page_login(browser, params)
    assert common.navigate_to_scene(browser, common.TEST_SCENE_NAME)

    common.camera_calibrate_link(browser).click()
    log.info("Resetting Perspective...")
    perspective_reset = reset_perspective(browser)

    common.navigate_directly_to_page(browser, f"/{common.TEST_SCENE_ID}/")
    common.camera_calibrate_link(browser).click()
    time.sleep(TEST_WAIT_TIME)

    log.info('Get temporary calibration coorinates after reset.')
    cam_values_reset_temp = common.get_calibration_points(browser, 'camera', False)
    map_values_reset_temp = common.get_calibration_points(browser, 'map', False)

    log.info('Get saved calibration coorinates after reset.')
    cam_values_reset_saved = common.get_calibration_points(browser, 'camera')
    map_values_reset_saved = common.get_calibration_points(browser, 'map')

    log.info('Validate if postreset temporary perspective match postreset saved perspective.')
    postreset_saved_perspective = (cam_values_reset_temp == cam_values_reset_saved) and \
                                  (map_values_reset_temp == map_values_reset_saved)
    log.info('Validate if postreset saved perspective match inintial perspective.')
  finally:
    if browser is not None:
      browser.quit()
    # Split the condition into two parts to avoid having more than 5 boolean expressions in one if statement
    validation = logged_in and perspective_reset and postreset_saved_perspective
    if validation:
      exit_code = 0
    common.record_test_result(TEST_NAME, exit_code)

  assert exit_code == 0
