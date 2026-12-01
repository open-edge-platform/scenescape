#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""UI tests for the staged tripwire removal gestures on the scene page.

Double right-click and the Tripwires-tab "Select Area" + Backspace both remove tripwires
from the canvas only; nothing reaches the database until "Save Regions and Tripwires".
"""

import json

import pytest
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

import tests.ui.common_ui_test_utils as common
from scene_common.rest_client import RESTClient
from tests.ui.browser import Browser, By
from tests.utils.profiles import FULL_STACK
from tests.utils.spec import FuncTestSpec, AUTH_CONTROLLER

SCENESCAPE_SPEC = FuncTestSpec(
  profile=FULL_STACK,
  auth=AUTH_CONTROLLER,
)

KEPT_NAME = "Tripwire_to_Keep"
REMOVED_NAME = "Tripwire_to_Remove"
UI_WAIT_S = 10
SELECTION_MARGIN_PX = 40


def _authenticated_rest(params):
  rest = RESTClient(params['resturl'], rootcert=params['rootcert'])
  assert rest.authenticate(params['user'], params['password'])
  return rest


def _open_scene_tripwires_tab(browser):
  assert common.navigate_to_scene(browser, common.TEST_SCENE_NAME)
  browser.find_element(By.ID, "tripwires-tab").click()
  # Move controls out of the way of the canvas
  browser.execute_script(
    "var c = document.getElementById('scene-controls'); if (c) c.removeAttribute('id');")


def _seed_two_tripwires(browser, rest, scene_uid, types=None):
  """Create a tripwire in the lower-left and one in the upper-right of the map, through REST."""
  types = types or {}
  scale = float(browser.find_element(By.ID, "scale").get_attribute("value"))
  svg = browser.find_element(By.ID, "svgout")
  width_m, height_m = svg.size['width'] / scale, svg.size['height'] / scale

  uids = {}
  for name, x_ratio, y_ratio in ((KEPT_NAME, 0.75, 0.75), (REMOVED_NAME, 0.25, 0.25)):
    result = rest.createTripwire({
      "name": name,
      "scene": scene_uid,
      "tripwire_type": types.get(name, ""),
      "points": [[width_m * (x_ratio - 0.1), height_m * y_ratio],
                 [width_m * (x_ratio + 0.1), height_m * y_ratio]],
    })
    assert not result.errors, f"Could not create {name}: {result.errors}"
    uids[name] = result['uid']
  return uids


def _rest_tripwire_names(rest, scene_uid):
  return sorted(t['name'] for t in rest.getTripwires({'scene': scene_uid})['results'])


def _staged_tripwire_uids(browser):
  """Tripwire uuids in the hidden field that the form submits on save."""
  return [t['uuid'] for t in json.loads(browser.find_element(By.ID, "tripwires").get_attribute("value"))]


def _canvas_has_tripwire(browser, uid):
  return bool(browser.find_elements(By.ID, f"tripwire_{uid}"))


def _form_has_tripwire(browser, uid):
  return bool(browser.find_elements(By.ID, f"form-tripwire_{uid}"))


def _reload_with_seeded_tripwires(browser, params, rest, scene_uid, types=None):
  assert common.check_page_login(browser, params)
  _open_scene_tripwires_tab(browser)
  uids = _seed_two_tripwires(browser, rest, scene_uid, types)
  _open_scene_tripwires_tab(browser)
  for uid in uids.values():
    WebDriverWait(browser, UI_WAIT_S).until(lambda b, u=uid: _canvas_has_tripwire(b, u))
  return uids


def _drag_selection_around(browser, uid):
  """Drag a box on the map, with the Tripwires-tab Select Area tool, around one horizontal tripwire."""
  browser.find_element(By.ID, "select-tripwire-area").click()
  point_0 = browser.find_element(By.CSS_SELECTOR, f"#tripwire_{uid} .point_0")
  point_1 = browser.find_element(By.CSS_SELECTOR, f"#tripwire_{uid} .point_1")
  centers = [(r['x'] + r['width'] / 2, r['y'] + r['height'] / 2) for r in (point_0.rect, point_1.rect)]
  left = min(c[0] for c in centers) - SELECTION_MARGIN_PX
  top = min(c[1] for c in centers) - SELECTION_MARGIN_PX
  right = max(c[0] for c in centers) + SELECTION_MARGIN_PX
  bottom = max(c[1] for c in centers) + SELECTION_MARGIN_PX
  origin = (point_0.rect['x'] + point_0.rect['width'] / 2, point_0.rect['y'] + point_0.rect['height'] / 2)

  browser.actionChains() \
    .move_to_element(point_0) \
    .move_by_offset(int(left - origin[0]), int(top - origin[1])) \
    .click_and_hold() \
    .move_by_offset(int(right - left), int(bottom - top)) \
    .release() \
    .perform()


def _press_backspace_on_page(browser):
  browser.actionChains().send_keys(Keys.BACKSPACE).perform()


@pytest.mark.test_name("NEX-T99901")
def test_double_right_click_removes_tripwire_without_saving(demo_scene, params, result_recorder):
  """Double right-click only stages the removal: the database keeps the tripwire until Save."""
  rest = _authenticated_rest(params)
  browser = Browser()
  try:
    uids = _reload_with_seeded_tripwires(browser, params, rest, demo_scene)
    removed_uid, kept_uid = uids[REMOVED_NAME], uids[KEPT_NAME]

    endpoint = browser.find_element(By.CSS_SELECTOR, f"#tripwire_{removed_uid} .point_0")
    browser.actionChains().context_click(endpoint).context_click(endpoint).perform()

    WebDriverWait(browser, UI_WAIT_S).until(lambda b: not _canvas_has_tripwire(b, removed_uid))
    assert not _form_has_tripwire(browser, removed_uid)
    assert _canvas_has_tripwire(browser, kept_uid)
    assert _staged_tripwire_uids(browser) == [kept_uid]
    # Nothing was submitted: the other staged edits are not saved behind the user's back
    assert _rest_tripwire_names(rest, demo_scene) == sorted([KEPT_NAME, REMOVED_NAME])

    browser.find_element(By.ID, "save-trips").click()
    WebDriverWait(browser, UI_WAIT_S).until(
      lambda b: _rest_tripwire_names(rest, demo_scene) == [KEPT_NAME])

    result_recorder.success()
  finally:
    browser.quit()


@pytest.mark.test_name("NEX-T99902")
def test_select_area_backspace_removes_only_touching_tripwires(demo_scene, params, result_recorder):
  """Backspace on the Tripwires tab removes the tripwires touching its own selection, staged."""
  rest = _authenticated_rest(params)
  browser = Browser()
  try:
    uids = _reload_with_seeded_tripwires(browser, params, rest, demo_scene)
    removed_uid, kept_uid = uids[REMOVED_NAME], uids[KEPT_NAME]

    _drag_selection_around(browser, removed_uid)
    _press_backspace_on_page(browser)

    alert = WebDriverWait(browser, UI_WAIT_S).until(EC.alert_is_present())
    assert "tripwire" in alert.text.lower()
    alert.accept()

    WebDriverWait(browser, UI_WAIT_S).until(lambda b: not _canvas_has_tripwire(b, removed_uid))
    assert not _form_has_tripwire(browser, removed_uid)
    assert _canvas_has_tripwire(browser, kept_uid)
    assert _staged_tripwire_uids(browser) == [kept_uid]
    # Staged, not saved
    assert _rest_tripwire_names(rest, demo_scene) == sorted([KEPT_NAME, REMOVED_NAME])
    # The selection is consumed by the deletion: a second Backspace does nothing
    _press_backspace_on_page(browser)
    assert _canvas_has_tripwire(browser, kept_uid)

    result_recorder.success()
  finally:
    browser.quit()


@pytest.mark.test_name("NEX-T99903")
def test_select_area_backspace_respects_text_fields_and_cancel(demo_scene, params, result_recorder):
  """Backspace in a text field is not hijacked, and cancelling the confirm keeps every tripwire."""
  rest = _authenticated_rest(params)
  browser = Browser()
  try:
    uids = _reload_with_seeded_tripwires(browser, params, rest, demo_scene)
    removed_uid, kept_uid = uids[REMOVED_NAME], uids[KEPT_NAME]

    _drag_selection_around(browser, removed_uid)
    title_input = browser.find_element(
      By.CSS_SELECTOR, f"#form-tripwire_{removed_uid} input.tripwire-title")
    title_input.click()
    title_input.send_keys(Keys.BACKSPACE)

    assert not EC.alert_is_present()(browser), "Backspace in a text field must not delete tripwires"
    assert title_input.get_attribute("value") == REMOVED_NAME[:-1]
    assert _canvas_has_tripwire(browser, removed_uid)

    # Focus back on the page: the selection is still active, but the confirm is declined
    browser.find_element(By.ID, "svgout").click()
    _drag_selection_around(browser, removed_uid)
    _press_backspace_on_page(browser)
    WebDriverWait(browser, UI_WAIT_S).until(EC.alert_is_present()).dismiss()

    assert _canvas_has_tripwire(browser, removed_uid)
    assert _canvas_has_tripwire(browser, kept_uid)
    assert sorted(_staged_tripwire_uids(browser)) == sorted([removed_uid, kept_uid])

    result_recorder.success()
  finally:
    browser.quit()


@pytest.mark.test_name("NEX-T99904")
def test_hidden_tripwire_group_is_deleted_on_save(demo_scene, params, result_recorder):
  """Deliberate: unlike ROIs, tripwires in a hidden type group are deleted by the next save."""
  rest = _authenticated_rest(params)
  browser = Browser()
  try:
    types = {KEPT_NAME: "keep_group", REMOVED_NAME: "hidden_group"}
    uids = _reload_with_seeded_tripwires(browser, params, rest, demo_scene, types)
    hidden_uid, kept_uid = uids[REMOVED_NAME], uids[KEPT_NAME]

    group_box = browser.find_element(
      By.XPATH,
      f"//div[contains(@class, 'tripwire-group-box')][.//div[@for='tripwire_{hidden_uid}']]")
    group_box.find_element(By.CLASS_NAME, "tripwire-group-toggle").click()

    # Hiding only stages the change: the hidden tripwire is left out of the next save
    assert _staged_tripwire_uids(browser) == [kept_uid]
    assert _rest_tripwire_names(rest, demo_scene) == sorted([KEPT_NAME, REMOVED_NAME])

    browser.find_element(By.ID, "save-trips").click()
    WebDriverWait(browser, UI_WAIT_S).until(
      lambda b: _rest_tripwire_names(rest, demo_scene) == [KEPT_NAME])

    result_recorder.success()
  finally:
    browser.quit()
