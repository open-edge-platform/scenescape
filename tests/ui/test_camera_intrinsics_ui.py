#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2022 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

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

def enter_and_validate_parameters(browser, button_id, initial_value, step):
  """! Enters camera intrinsic and distortion parameters into the web UI.
  @param    browser             Object wrapping the Selenium driver.
  @param    button_id           ID of the Save Camera button.
  @param    initial_value       Initial value for camera parameters values.
  @param    step                Step size to increment from the initial value.
  @return   BOOL                Boolean representing successfully entering the camera parameters.
  """
  camera1_element_id = (
    f'a.snapshot-image[topic="{common.CAMERA_TOPIC_PREFIX}{common.TEST_CAMERA_ID}"]')
  assert common.wait_for_elements(browser, camera1_element_id, findBy=By.CSS_SELECTOR)
  assert common.click_when_clickable(browser, (By.CSS_SELECTOR, camera1_element_id)), (
    f"Timed out waiting for camera link {camera1_element_id!r} to become clickable."
  )

  # Enter parameters
  assert common.wait_for_elements(browser, "id_intrinsics_fx", findBy=By.ID)
  parameter_elems = browser.find_elements(By.CSS_SELECTOR, "[id^=id_intrinsics], [id^=id_distortion]")
  expected_values = {}
  value = initial_value
  for elem in parameter_elems:
    field_id = elem.get_attribute("id")
    if field_id in {"id_intrinsics_cx", "id_intrinsics_cy"}:
      continue
    readonly = elem.get_attribute("readonly")
    disabled = elem.get_attribute("disabled")
    if readonly or disabled:
      continue
    formatted_value = "{:.1f}".format(value)
    elem.clear()
    elem.send_keys(formatted_value)
    expected_values[field_id] = formatted_value
    value += step

  log.info("Saving changes...")
  assert common.click_when_clickable(browser, (By.ID, button_id)), (
    f"Timed out waiting for button {button_id!r} to become clickable."
  )

  assert common.wait_for_elements(browser, camera1_element_id, findBy=By.CSS_SELECTOR)
  assert common.click_when_clickable(browser, (By.CSS_SELECTOR, camera1_element_id)), (
    f"Timed out waiting for camera link {camera1_element_id!r} to become clickable."
  )

  # Validate parameters
  assert common.wait_for_elements(browser, "id_intrinsics_fx", findBy=By.ID)
  for field_id, expected_value in expected_values.items():
    current_value = browser.find_element(By.ID, field_id).get_attribute("value")
    assert current_value == expected_value, (
      f"{field_id} did not persist: expected {expected_value}, got {current_value}"
    )

  resolution = browser.find_element(By.ID, "detected_resolution").get_attribute("value")
  width, height = (float(dimension.strip()) for dimension in resolution.lower().split("x", 1))
  for field_id, expected_center in (
    ("id_intrinsics_cx", width / 2),
    ("id_intrinsics_cy", height / 2),
  ):
    current_center = float(browser.find_element(By.ID, field_id).get_attribute("value"))
    assert current_center == pytest.approx(expected_center), (
      f"{field_id} should be centered for image resolution {resolution}, "
      f"got {current_center}"
    )
  return True

@pytest.mark.test_name("NEX-T10415")
def test_camera_intrinsics_main(demo_scene, params, record_xml_attribute):
  """! Checks that the camera parameters in the web UI can be updated and
  that they persist after saving, for both Camera Save buttons.
  @param    params                  Dict of test parameters.
  @param    record_xml_attribute    Pytest fixture recording the test name.
  @return   exit_code               Indicates test success or failure.
  """
  TEST_NAME = "NEX-T10415"
  exit_code = 1

  browser = None
  try:
    log.info("Executing: " + TEST_NAME)
    browser = Browser()
    assert common.check_page_login(browser, params)
    buttons = {
      "top_save": 5,
      "bottom_save": 10
    }
    for button_id, initial_value in buttons.items():
      log.info(f"Entering parameters, clicking {button_id} button, and validating parameters...")
      assert common.navigate_to_scene(browser, common.TEST_SCENE_NAME)
      assert enter_and_validate_parameters(browser, button_id, initial_value, 5)

    exit_code = 0

  finally:
    if browser is not None:
      browser.close()
    common.record_test_result(TEST_NAME, exit_code)

  assert exit_code == 0
  return
