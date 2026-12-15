# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import re

import pytest
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

import tests.ui.common_ui_test_utils as common
from tests.ui import UserInterfaceTest
from tests.utils.log import get_logger
from tests.utils.profiles import FULL_STACK
from tests.utils.spec import FuncTestSpec

log = get_logger(__name__)

SCENESCAPE_SPEC = FuncTestSpec(
  profile=FULL_STACK,
  require_password=True, auth="",
)

PAGE_WAIT_SEC = 100
# Fractions of the viewport stage used for the drag gestures.
DRAG_START = (0.3, 0.3)
DRAG_END = (0.6, 0.6)
AREA_BAR_NOTE_RE = re.compile(r"^Area [\d.]+ m × [\d.]+ m · (\d+) selected$")
OSM_ITEM_LABEL = "Suggest ROIs from OSM"


class SinglePaneOsmFlowsUserInterfaceTest(UserInterfaceTest):
  BROWSER_WEBGL = True

  def __init__(self, testName, request, scene_id):
    super().__init__(testName, request, None)
    self.scene_id = scene_id

  def open_single_pane(self):
    """! Opens the single-pane scene workspace for the test scene. Caller must be logged in."""
    common.navigate_directly_to_page(self.browser, f"/{self.scene_id}/")
    WebDriverWait(self.browser, PAGE_WAIT_SEC).until(
      EC.presence_of_element_located((By.CSS_SELECTOR, ".ss-viewport-stage canvas")))
    WebDriverWait(self.browser, PAGE_WAIT_SEC).until(
      lambda b: b.execute_script("return Boolean(window.__ssViewport)"))

  def viewport_state(self):
    """! Snapshot of the viewport store the single-pane UI reads from."""
    return self.browser.execute_script(
      "const s = window.__ssViewport.getState();"
      "return {"
      "  activeTool: s.activeTool,"
      "  area: s.areaSelection,"
      "  selectedCount: s.selectedIds.length,"
      "};")

  def select_tool_from_rail(self):
    """! Clicks the Select area tool on the tool rail (matched by its aria-label)."""
    button = WebDriverWait(self.browser, PAGE_WAIT_SEC).until(
      EC.element_to_be_clickable((
        By.XPATH,
        "//button[contains(@class,'ss-tool-btn') and @aria-label='Select area']",
      )))
    button.click()
    WebDriverWait(self.browser, PAGE_WAIT_SEC).until(
      lambda b: self.viewport_state()["activeTool"] == "select")

  def visible_stage_point(self, stage, fraction):
    """! Viewport (CSS px) point at a fraction of the stage's on-screen part.

    The stage is scrolled into view first, so the point is inside the window
    even when the stage is taller than the window.
    """
    self.browser.execute_script("arguments[0].scrollIntoView({block: 'center'});", stage)
    return self.browser.execute_script(
      "const r = arguments[0].getBoundingClientRect();"
      "const left = Math.max(r.left, 0), top = Math.max(r.top, 0);"
      "const right = Math.min(r.right, window.innerWidth);"
      "const bottom = Math.min(r.bottom, window.innerHeight);"
      "return [left + (right - left) * arguments[1], top + (bottom - top) * arguments[2]];",
      stage, fraction[0], fraction[1])

  def drag_select_box(self):
    """! Drags a Select-tool box across the visible middle of the viewport stage."""
    stage = self.browser.find_element(By.CSS_SELECTOR, ".ss-viewport-stage")
    sx, sy = (int(v) for v in self.visible_stage_point(stage, DRAG_START))
    ex, ey = (int(v) for v in self.visible_stage_point(stage, DRAG_END))
    chain = ActionChains(self.browser)
    # Absolute viewport coordinates; move_to_element_with_offset is center-relative.
    chain.w3c_actions.pointer_action.move_to_location(sx, sy)
    chain.click_and_hold().move_by_offset(ex - sx, ey - sy).release().perform()

  def click_empty_viewport(self):
    """! Plain click (no drag) in the visible viewport, used to clear the selection."""
    stage = self.browser.find_element(By.CSS_SELECTOR, ".ss-viewport-stage")
    x, y = (int(v) for v in self.visible_stage_point(stage, DRAG_START))
    chain = ActionChains(self.browser)
    chain.w3c_actions.pointer_action.move_to_location(x, y)
    chain.click().perform()

  def area_bar(self):
    return self.browser.find_elements(
      By.CSS_SELECTOR, "div.ss-area-bar[role='region'][aria-label='Selected area']")

  def wait_for_area_bar(self):
    return WebDriverWait(self.browser, PAGE_WAIT_SEC).until(
      lambda b: self.area_bar() or False)[0]

  def check_select_area_local(self, result_recorder):
    assert self.login(), "Failed to log in to the web UI"
    self.open_single_pane()

    log.info("1. Choose the Select tool from the tool rail.")
    self.select_tool_from_rail()

    log.info("2. Drag a box across the viewport.")
    self.drag_select_box()
    bar = self.wait_for_area_bar()
    note = bar.find_element(By.CSS_SELECTOR, ".ss-area-bar-note").text
    match = AREA_BAR_NOTE_RE.match(note)
    assert match, f"Area bar note has unexpected text: {note!r}"
    state = self.viewport_state()
    assert state["area"] and state["area"]["kind"] == "local", (
      f"Expected a local area selection, got {state['area']!r}")
    assert int(match.group(1)) == state["selectedCount"], (
      f"Bar reports {match.group(1)} selected; store has {state['selectedCount']}")
    buttons = [b.text for b in bar.find_elements(By.TAG_NAME, "button")]
    assert buttons == ["Cancel"], (
      f"A local area offers no OSM suggest action; buttons were {buttons!r}")
    log.info(f"Area bar shows: {note}")

    log.info("3. Cancel clears the box and the bar.")
    bar.find_element(By.XPATH, ".//button[text()='Cancel']").click()
    WebDriverWait(self.browser, PAGE_WAIT_SEC).until(lambda b: not self.area_bar())
    assert self.viewport_state()["area"] is None, "Cancel left an area selection"

    log.info("4. Escape clears a new box.")
    self.drag_select_box()
    self.wait_for_area_bar()
    self.browser.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)
    WebDriverWait(self.browser, PAGE_WAIT_SEC).until(lambda b: not self.area_bar())
    assert self.viewport_state()["area"] is None, "Escape left an area selection"

    log.info("5. A plain click without a drag selects nothing and shows no bar.")
    # Escape returns the tool to Live, so re-select the Select tool first.
    self.select_tool_from_rail()
    self.click_empty_viewport()
    assert not self.area_bar(), "A plain click should not create an area bar"
    assert self.viewport_state()["area"] is None, "A plain click created an area selection"

    result_recorder.success()
    return

  def check_generate_osm_disabled(self, result_recorder):
    assert self.login(), "Failed to log in to the web UI"
    self.open_single_pane()

    log.info("1. Open the Generate flyout on the tool rail.")
    trigger = WebDriverWait(self.browser, PAGE_WAIT_SEC).until(
      EC.presence_of_element_located((By.CSS_SELECTOR, ".ss-gen-trigger")))
    ActionChains(self.browser).move_to_element(trigger).perform()
    item = WebDriverWait(self.browser, PAGE_WAIT_SEC).until(
      EC.visibility_of_element_located((
        By.XPATH,
        f"//button[@role='menuitem' and contains(., '{OSM_ITEM_LABEL}')]",
      )))

    log.info("2. The OSM item is disabled on a scene without a geo transform.")
    assert item.get_attribute("aria-disabled") == "true", (
      "Suggest ROIs from OSM should be disabled on a non-geospatial scene")
    reason = item.get_attribute("title")
    assert reason and reason != OSM_ITEM_LABEL, (
      f"Disabled item should show its reason as a tooltip, got {reason!r}")
    log.info(f"Disabled reason: {reason}")

    result_recorder.success()
    return


@common.mock_display
@pytest.mark.test_name("NEX-T31989")
def test_single_pane_select_area_local(demo_scene, request, result_recorder):
  """! Select-tool area on the single-pane UI selects a local box, and Cancel and Escape clear it.
  @param    demo_scene             Created Demo scene UID.
  @param    request                List of test parameters.
  @param    result_recorder        Fixture for recording the test result.
  @return   None.
  """
  log.info("Executing: NEX-T31989")
  test = SinglePaneOsmFlowsUserInterfaceTest("NEX-T31989", request, demo_scene)
  try:
    test.check_select_area_local(result_recorder)
  finally:
    browser = getattr(test, "browser", None)
    if browser is not None:
      browser.quit()


@common.mock_display
@pytest.mark.test_name("NEX-T31990")
def test_single_pane_generate_osm_disabled_non_geo(demo_scene, request, result_recorder):
  """! Generate > Suggest ROIs from OSM is disabled with a reason on a non-geospatial scene.
  @param    demo_scene             Created Demo scene UID.
  @param    request                List of test parameters.
  @param    result_recorder        Fixture for recording the test result.
  @return   None.
  """
  log.info("Executing: NEX-T31990")
  test = SinglePaneOsmFlowsUserInterfaceTest("NEX-T31990", request, demo_scene)
  try:
    test.check_generate_osm_disabled(result_recorder)
  finally:
    browser = getattr(test, "browser", None)
    if browser is not None:
      browser.quit()
