#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2022 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import os
import re
import cv2
import json
import time
import base64
import random
import filecmp
import tempfile
import functools
import requests
import numpy as np

from PIL import Image
from io import BytesIO
from typing import Dict
from urllib.parse import urlparse
from pyvirtualdisplay import Display
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from selenium.webdriver.support.ui import Select, WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import ElementClickInterceptedException, TimeoutException
from skimage.metrics import structural_similarity as ssim

from tests.common_test_utils import record_test_result
from tests.ui.browser import Browser, By, NoSuchElementException

# FIXME - APP_PROPER_NAME is not the right way to validate correct page load
APP_PROPER_NAME = 'Scenescape'
# from manager.settings import APP_PROPER_NAME

TEST_SCENE_NAME = "Demo"
TEST_SCENE_ID = "3bc091c7-e449-46a0-9540-29c499bca18c"
TEST_CAMERA_ID = "camera1"
TEST_MEDIA_PATH = os.path.dirname(os.path.realpath(__file__)) + "/test_media/"

CAMERA_TOPIC_PREFIX = "scenescape/cmd/camera/"


def camera_calibrate_selector(sensor_id=TEST_CAMERA_ID):
  """! Return the CSS selector of the calibration anchor of camera *sensor_id*.
  The React camera strip (ControlTabEntities) exposes the topic as data-topic.
  @param    sensor_id   Sensor id of the camera, as shown on the scene page.
  @return   str         CSS selector matching the camera's calibration link.
  """
  return f'a.snapshot-image[data-topic="{CAMERA_TOPIC_PREFIX}{sensor_id}"]'

def camera_calibrate_link(browser, sensor_id=TEST_CAMERA_ID):
  """! Return the calibration anchor of the camera called *sensor_id*.
  @param    browser     Object wrapping the Selenium driver.
  @param    sensor_id   Sensor id of the camera, as shown on the scene page.
  @return   WebElement  The calibration link for that camera.
  """
  return browser.find_element(By.CSS_SELECTOR, camera_calibrate_selector(sensor_id))


def camera_calibrate_url(browser, sensor_id=TEST_CAMERA_ID):
  """! Return the calibration page path of the camera called *sensor_id*.
  @param    browser     Object wrapping the Selenium driver.
  @param    sensor_id   Sensor id of the camera, as shown on the scene page.
  @return   str         Path of the camera's calibration page.
  """
  href = camera_calibrate_link(browser, sensor_id).get_attribute("href")
  return urlparse(href).path

# SSIM threshold for image comparison (0 to 1 scale, where 1.0 means identical images)
# Values above 0.95 typically indicate very similar images
DEFAULT_IMAGE_SSIM_THRESHOLD = 0.95

# Constants values to indicate the height, length and the upper left point of
# the triangular sensor for the function create_triangle_sensor()
DEFAULT_SENSOR_TRIANGLE_HEIGHT = 600
DEFAULT_SENSOR_TRIANGLE_LENGTH = 800
DEFAULT_SENSOR_TRIANGLE_UPPER_LEFT_POINT = (-400, -300)
BROWSER_WAIT = 5
OBJECT_LIBRARY_WAIT = 30
ASSET_SHEET_FORM_ID = "ss-asset-sheet-form"
CALIBRATE_IFRAME = (
  By.CSS_SELECTOR,
  'iframe[title="Point calibrator"], .ss-workspace-cal-preview-frame iframe',
)
OPEN_MENU_BTN = (By.CSS_SELECTOR, "[data-ss-open-menu]")


def click_nav_link(browser, link_id, timeout=None):
  """! Click a hard-contract nav id, expanding the 3D Open menu when needed.

  On the workspace shell, Scenes / Cameras / Sensors live under the viewport
  Open dropdown (`[data-ss-open-menu]`). Browse pages still expose the same
  ids on the top navbar.
  @param    browser                    Object wrapping the Selenium driver.
  @param    link_id                    DOM id (e.g. nav-scenes).
  @param    timeout                    Optional wait seconds.
  @return   None
  """
  wait = WebDriverWait(browser, timeout if timeout is not None else BROWSER_WAIT)
  wait.until(EC.presence_of_element_located((By.ID, link_id)))
  link = browser.find_element(By.ID, link_id)
  if link.is_displayed():
    wait.until(EC.element_to_be_clickable((By.ID, link_id))).click()
    return
  open_btns = browser.find_elements(*OPEN_MENU_BTN)
  if open_btns:
    open_btns[0].click()
  wait.until(EC.element_to_be_clickable((By.ID, link_id))).click()


def enter_calibrate_workspace(browser, timeout=15):
  """Switch into the React calibrate iframe when the 3D workspace is embedded."""
  try:
    if browser.find_elements(By.ID, "camera_img_canvas"):
      return True
  except Exception:
    pass
  browser.switch_to.default_content()
  wait = WebDriverWait(browser, timeout)
  try:
    iframe = wait.until(EC.presence_of_element_located(CALIBRATE_IFRAME))
    wait.until(
      lambda drv: drv.execute_script(
        """
        const f = document.querySelector(
          'iframe[title="Point calibrator"], .ss-workspace-cal-preview-frame iframe'
        );
        try {
          return !!(f && f.contentDocument
            && f.contentDocument.getElementById('camera_img_canvas'));
        } catch (err) {
          return false;
        }
        """
      )
    )
    browser.switch_to.frame(iframe)
    return True
  except Exception as exc:
    print(f"enter_calibrate_workspace: {exc}")
    try:
      return bool(browser.find_elements(By.ID, "camera_img_canvas"))
    except Exception:
      return False

def leave_calibrate_workspace(browser):
  """Return Selenium to the parent document after iframe work."""
  try:
    browser.switch_to.default_content()
  except Exception:
    pass
CALIBRATION_READY_WAIT = 20

def click_when_clickable(browser, locator, timeout_s=10):
  """Click an element after ensuring it is interactable and not obscured."""
  try:
    element = WebDriverWait(browser, timeout_s).until(
      EC.element_to_be_clickable(locator)
    )
  except TimeoutException:
    return False

  # Keep fixed overlays from intercepting clicks near viewport edges.
  browser.execute_script(
    "arguments[0].scrollIntoView({block: 'center', inline: 'nearest'});",
    element,
  )

  try:
    element.click()
  except ElementClickInterceptedException:
    browser.execute_script("arguments[0].click();", element)

  return True

def check_page_login(browser, params):
  """! Logs into the Scenescape web UI.
  @param    browser                    Object wrapping the Selenium driver.
  @param    params                     Dict of test parameters.
  @return   bool                       Boolean representing success.
  """
  logged_in = False
  if browser.getPage(params['weburl'], APP_PROPER_NAME):
    print("Logging in")
    logged_in = browser.login(params['user'], params['password'], params['weburl'])
    print("Logged in: ", logged_in)
  return logged_in

def object_library_row(browser, object_name):
  """! Finds the Object Library table row cell holding the given asset name.
  @param    browser                    Object wrapping the Selenium driver.
  @param    object_name                Class of the tracked Object.
  @return   list                       Matching <td> elements (empty when absent).
  """
  return browser.find_elements(
    By.XPATH, "//td[normalize-space(text())='{0}']".format(object_name))

def set_react_input_value(browser, element, value):
  """! Sets a React-controlled input's value so that onChange still fires.
  @param    browser                    Object wrapping the Selenium driver.
  @param    element                    The input web element.
  @param    value                      Value to assign.
  @return   None
  """
  browser.execute_script("""
    const el = arguments[0];
    const proto = Object.getPrototypeOf(el);
    const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
    setter.call(el, arguments[1]);
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    """, element, value)

def create_object_library(browser, object_name, tracking_radius=None,
                          mark_color=None, model_file=None):
  """! Adds an Object to the Object Library.
  @param    browser                    Object wrapping the Selenium driver.
  @param    object_name                Class of the tracked Object.
  @param    tracking_radius            Tracking radius (meters).
  @param    mark_color                 Mark Color used for representation.
  @param    model_file                 Path to file to upload.
  @return   bool                       Boolean representing success.
  """
  wait = WebDriverWait(browser, OBJECT_LIBRARY_WAIT)
  # Object Library lives in the scene/home Library drawer; the admin list at
  # /asset/list/ remains for CRUD tests (navbar link removed as redundant).
  parsed = urlparse(browser.current_url)
  browser.get(f"{parsed.scheme}://{parsed.netloc}/asset/list/")
  wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, ".ss-admin-list")))
  if object_library_row(browser, object_name):
    print("3D object already exists, deleting it before proceeding ...")
    if not delete_object_library(browser, object_name):
      return False
  # The create form is a React drawer opened by the "+ New Object" link, not a
  # separate /asset/create/ page (list-sheets-main.tsx intercepts the click).
  wait.until(EC.element_to_be_clickable((By.ID, "new-asset"))).click()
  wait.until(EC.visibility_of_element_located((By.ID, "ss-asset-name"))).send_keys(object_name)
  if tracking_radius:
    field = browser.find_element(By.ID, "ss-asset-track-r")
    field.clear()
    field.send_keys(tracking_radius)
  if mark_color:
    # <input type="color"> ignores send_keys; set it through React's value setter.
    set_react_input_value(browser, browser.find_element(By.ID, "ss-asset-color"), mark_color)
  if model_file:
    browser.find_element(By.ID, "ss-asset-glb").send_keys(model_file)
  browser.find_element(
    By.CSS_SELECTOR, 'button[type="submit"][form="{0}"]'.format(ASSET_SHEET_FORM_ID)).click()
  # AssetSheet reloads the list page on a successful save (onSaved={reload}).
  try:
    wait.until(lambda drv: bool(object_library_row(drv, object_name)))
  except TimeoutException:
    return False
  print('Object Library asset "{0}" created!'.format(object_name))
  return True

def delete_object_library(browser, object_name):
  """! Deletes an Object from the Object Library.
  @param    browser                    Object wrapping the Selenium driver.
  @param    object_name                Name of the Object.
  @return   bool                       Boolean representing success.
  """
  wait = WebDriverWait(browser, OBJECT_LIBRARY_WAIT)
  parsed = urlparse(browser.current_url)
  browser.get(f"{parsed.scheme}://{parsed.netloc}/asset/list/")
  wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, ".ss-admin-list")))
  browser.find_element(
    By.XPATH,
    "//td[normalize-space(text())='{0}']/parent::tr//i[contains(@class, 'bi-trash')]"
    "/parent::a".format(object_name)).click()
  wait.until(EC.element_to_be_clickable(
    (By.CSS_SELECTOR, ".ss-confirm-dialog .ss-btn--danger-solid"))).click()
  try:
    wait.until_not(lambda drv: bool(object_library_row(drv, object_name)))
  except TimeoutException:
    return False
  print('Object Library asset "{0}" deleted!'.format(object_name))
  return True

def wait_ss_drawer_closed(browser, timeout=None):
  """! Wait until the React drawer backdrop is gone.
  @param    browser                    Object wrapping the Selenium driver.
  @param    timeout                    Optional wait seconds (defaults to BROWSER_WAIT).
  @return   None
  """
  wait = WebDriverWait(browser, timeout if timeout is not None else BROWSER_WAIT)
  wait.until(EC.invisibility_of_element_located((By.CSS_SELECTOR, ".ss-drawer-backdrop")))


def submit_ss_drawer(browser, timeout=None):
  """! Click the primary submit button of the open React drawer.
  Every sheet passes its submit button to `Drawer`'s `actions` slot, which
  renders into `.ss-drawer-header-actions` -- `.ss-drawer-footer` is never used.
  @param    browser                    Object wrapping the Selenium driver.
  @param    timeout                    Optional wait seconds (defaults to BROWSER_WAIT).
  @return   None
  """
  wait = WebDriverWait(browser, timeout if timeout is not None else BROWSER_WAIT)
  wait.until(EC.element_to_be_clickable(
    (By.CSS_SELECTOR, ".ss-drawer-header-actions .ss-btn--primary"))).click()


def confirm_ss_dialog(browser, label="Delete"):
  """! Confirm an in-page React ConfirmDialog (ss-confirm).
  @param    browser                    Object wrapping the Selenium driver.
  @param    label                      Confirm button label (default Delete).
  @return   None
  """
  wait = WebDriverWait(browser, BROWSER_WAIT)
  xpath = (
    "//div[contains(@class,'ss-confirm-footer')]"
    f"//button[normalize-space()='{label}']"
  )
  wait.until(EC.element_to_be_clickable((By.XPATH, xpath))).click()


def delete_scene(browser, scene_name, timeout=30):
  """! Delete named Scenescape scene.
  @param    browser                    Object wrapping the Selenium driver.
  @param    scene_name                 Name of the scene to be deleted.
  @param    timeout                    Seconds to wait for the deletion to complete.
  @return   bool                       Boolean representing success.
  """
  wait = WebDriverWait(browser, timeout)
  # A drawer left open by an earlier step would swallow the nav click.
  wait_ss_drawer_closed(browser, timeout=timeout)
  browser.find_element(By.ID, "nav-scenes").click()
  cards = wait.until(
    lambda b: [c for c in b.find_elements(By.CSS_SELECTOR, '.card[name]')
              if c.get_attribute("name") == scene_name] or False)
  # Scene cards carry the name attribute; the delete anchor is keyed by scene id.
  cards[-1].find_element(By.XPATH, ".//a[starts-with(@id, 'scene-delete-')]").click()
  confirm_ss_dialog(browser, "Delete")
  try:
    wait.until(EC.invisibility_of_element_located((By.CSS_SELECTOR, ".ss-confirm")))
    wait.until(
      lambda b: not [c for c in b.find_elements(By.CSS_SELECTOR, '.card[name]')
                    if c.get_attribute("name") == scene_name])
  except TimeoutException:
    print(f"Error while deleting scene: {scene_name!r} still present after {timeout}s")
    return False
  print(scene_name + " deleted")
  return True

def take_screenshot(browser, element, path):
  """! Function to take a screenshot of the requested element.
  @param    browser                    The browser used in the test.
  @param    element                    Element to screen shot.
  @param    path                       Path used to save the screenshot.
  @return   screenshot                 Base64 encoded screenshot.
  """
  #Adding viewport-adjustment snip to handle out of bounds error
  # minimum window size required: {'width': 1550, 'height': 838}
  min_viewport_width = 1920
  min_viewport_height = 1080
  viewport_dimensions = browser.execute_script("return [window.innerWidth, window.innerHeight];")
  viewport_width = viewport_dimensions[0]
  viewport_height = viewport_dimensions[1]
  if viewport_width < min_viewport_width or viewport_height < min_viewport_height:
    browser.setViewportSize( min_viewport_width, min_viewport_height )
    print("Viewport size set to:", browser.execute_script("return [window.innerWidth, window.innerHeight];"))
  return element.screenshot(path)

def read_images(img_array, file_path):
  """! Function to read array of images.
  @param    img_array                  Array to store images.
  @param    file_path                  Array of paths to read.
  @return   array                      Updated array of images.
  """
  for file in file_path:
    image = cv2.imread(file)
    img_array.append(image)
  return img_array

def add_child_scene(browser, parent, child):
  """! Function to link child scene to parent scene
  @param    parent                  The name of the parent scene.
  @param    child                   The name of the child scene.
  @return   bool                    Boolean representing success.
  """
  click_nav_link(browser, "nav-scenes")
  if child not in browser.page_source or parent \
    not in browser.page_source:
    print("scenes {} and {} do not exist!".format(child, parent))
    return False

  parent = "scene-manage-{}".format(parent)
  browser.find_element(By.ID, parent).click()
  browser.find_element(By.ID, "ss-tab-children").click()
  browser.find_element(By.ID, "new-child").click()
  select = Select(browser.find_element(By.ID, "id_child"))
  select.select_by_visible_text(child)
  browser.find_element(By.ID, "add-child-scene").click()
  return True

def update_child_scene(browser, parent, child, transform):
  """! Function to update child scene with pose information
  @param    parent                  The name of the parent scene.
  @param    child                   The name of the child scene.
  @return   transform               Euler angle transform with pose information.
  @return   bool                    Boolean representing success.
  """
  click_nav_link(browser, "nav-scenes")
  if child not in browser.page_source or parent \
    not in browser.page_source:
    print("scenes {} and {} do not exist!".format(child, parent))
    return False

  parent = "scene-manage-{}".format(parent)
  browser.find_element(By.ID, parent).click()
  browser.find_element(By.ID, "ss-tab-children").click()
  update_element = "child-update-{}".format(child)
  browser.find_element(By.ID, update_element).click()
  select = Select(browser.find_element(By.ID, "id_transform_type"))
  select.select_by_visible_text(transform['transform'])

  for id in range(1, 4):
    translation_field = browser.find_element(By.ID, "id_transform{}".format(id))
    translation_field.clear()
    translation_field.send_keys(transform['pose']['translation'][id - 1])

  for id in range(4, 7):
    rotation_field = browser.find_element(By.ID, "id_transform{}".format(id))
    rotation_field.clear()
    rotation_field.send_keys(transform['pose']['rotation'][id - 4])

  scale = browser.find_element(By.ID, "id_transform7")
  scale.clear()
  scale.send_keys(transform['pose']['scale'][0])
  browser.find_element(By.ID, "update-child").click()
  return True

def delete_child_scene(browser, parent, child):
  """! Function to delete link child from parent scene
  @param    parent                  The name of the parent scene.
  @param    child                   The name of the child scene.
  @return   bool                    Boolean representing success.
  """
  click_nav_link(browser, "nav-scenes")
  if child not in browser.page_source or parent \
    not in browser.page_source:
    print("scenes {} and {} do not exist!".format(child, parent))
    return False

  parent = "scene-manage-{}".format(parent)
  browser.find_element(By.ID, parent).click()
  browser.find_element(By.ID, "ss-tab-children").click()
  delete_element = "child-delete-{}".format(child)
  browser.find_element(By.ID, delete_element).click()
  confirm_delete_element = "confirm-delete"
  browser.find_element(By.ID, confirm_delete_element).click()
  return True

def create_scene(browser, scene_name, scale, map_image):
  """! Create a Scenescape scene.
  @param    browser                    Object wrapping the Selenium driver.
  @param    scene_name                 Name of the scene to be created.
  @param    scale                      Scale of the scene map relative to reality in pixels per meter.
  @param    map_image                  Path to the scene map.
  @return   bool                       Boolean representing success.
  """
  wait = WebDriverWait(browser, BROWSER_WAIT)
  browser.find_element(By.ID, "nav-scenes").click()
  try:
    wait.until(EC.presence_of_element_located(
      (By.CSS_SELECTOR, ".ss-scene-gallery, .ss-scene-gallery-empty")))
  except TimeoutException:
    pass
  if scene_name in browser.page_source:
    print("Scene already exists, deleting it before proceeding ...")
    if not delete_scene(browser, scene_name):
      return False

  wait.until(EC.element_to_be_clickable((By.ID, "new_scene"))).click()
  wait.until(EC.visibility_of_element_located((By.ID, "ss-scene-name")))
  name_field = browser.find_element(By.ID, "ss-scene-name")
  name_field.clear()
  name_field.send_keys(scene_name)
  scale_field = browser.find_element(By.ID, "ss-scene-scale")
  scale_field.clear()
  scale_field.send_keys(str(scale))
  browser.find_element(By.ID, "ss-scene-map").send_keys(map_image)
  submit_ss_drawer(browser)
  wait_ss_drawer_closed(browser, timeout=30)
  click_nav_link(browser, "nav-scenes", timeout=30)
  nav_wait = WebDriverWait(browser, 30)
  nav_wait.until(
    EC.presence_of_element_located((By.CSS_SELECTOR, ".ss-scene-gallery"))
  )
  nav_wait.until(EC.presence_of_element_located((By.NAME, scene_name)))
  return True

def inject_json(input_text, browser, element, form_id):
  """! Inject ROI/tripwire JSON into hidden fields and persist via React REST.
  @param    input_text                 Serialized json object.
  @param    browser                    Object wrapping the Selenium driver.
  @param    element                    Hidden input id (`id_rois` or `tripwires`).
  @param    form_id                    Unused (kept for call-site compatibility).
  @return   None
  """
  _ = form_id
  browser.execute_script(
    "var e=document.getElementById('id_rois'); if(e){e.type='text';}"
  )
  browser.execute_script(
    "var e=document.getElementById('tripwires'); if(e){e.type='text';}"
  )
  # Fire-and-forget: preferHidden persist reloads the page (same as old form POST).
  marker = browser.find_element(By.ID, "ss-scene-detail-root")
  browser.execute_script(
    """
    const elId = arguments[0];
    const text = arguments[1];
    const el = document.getElementById(elId);
    if (el) { el.value = text; }
    if (typeof window.ssPersistGeometry !== 'function') {
      throw new Error('ssPersistGeometry is not mounted');
    }
    window.ssPersistGeometry({ preferHidden: true });
    """,
    element,
    input_text,
  )
  wait = WebDriverWait(browser, 30)
  wait.until(EC.staleness_of(marker))
  wait.until(EC.presence_of_element_located((By.ID, "ss-scene-detail-root")))
  wait.until(
    lambda d: d.execute_script(
      "return typeof window.ssPersistGeometry === 'function'"
    )
  )
  return

def create_tripwire_by_ratio(browser, tripwire_name, x_ratio):
  """! This function creates a tripwire by filling in the tripwire
  form and submitting it directly.
  @param    browser                    Object wrapping the Selenium driver.
  @param    tripwire_name              Name of the created tripwire.
  @param    x_ratio                    Ratio of scene width.
  @return   points                     List of tripwire points.
  """
  # Unhide hidden fields so Selenium can access them
  browser.execute_script("document.getElementById('scale').type='text'")
  browser.execute_script("document.getElementById('tripwires').type='text'")
  # Move controls out of the way
  browser.execute_script("document.getElementById('scene-controls').removeAttribute('id')")

  scale_field = browser.find_element(By.ID, "scale")
  scale = float(scale_field.get_attribute("value"))

  # Create tripwire across the center point (origin is bottom left in meters)
  svg = browser.find_element(By.ID, "svgout")
  cx = svg.size['width'] / (2 * scale)
  cy = svg.size['height'] / (2 * scale)
  form_id = '"roi-form"'

  tripwires = []
  points = []
  dx = cx * x_ratio
  points.append([ cx - dx, cy ])
  points.append([ cx + dx, cy ])
  tripwires.append({"title": tripwire_name, "points": points})
  tripwires_text = json.dumps(tripwires)

  inject_json(tripwires_text, browser, "tripwires", form_id)
  time.sleep(2)
  return points

def create_tripwire(browser, tw_name):
  """! Creates a tripwire in the scene.
  @param    browser                    Object wrapping the Selenium driver.
  @param    tw_name                    Name of the tripwire to be created.
  @return   bool                       Boolean representing success.
  """
  tripwire_points = None
  try:
    browser.find_element(By.ID, "ss-tab-tripwires").click()
    print("Clicked on the 'Tripwires' tab")
    wait = WebDriverWait(browser, BROWSER_WAIT)
    wait.until(EC.element_to_be_clickable((By.ID, "new-tripwire"))).click()
    wait.until(EC.element_to_be_clickable((By.ID, "svgout"))).click()
    print("Tripwire Appeared")

    tripwire = browser.find_element(By.ID,"tripwire_0")
    points_0 = browser.find_elements(By.CLASS_NAME,"point_0")
    points_1 = browser.find_elements(By.CLASS_NAME,"point_1")
    point_0 = points_0[-1]
    point_1 = points_1[-1]
    action = browser.actionChains()
    action.drag_and_drop_by_offset(point_0,-400,0).perform()
    action.drag_and_drop_by_offset(point_1,400,0).perform()

    tripwires = browser.find_element(By.ID, "tripwires")
    tripwire_points = tripwires.get_attribute('value')
    tripwire_points = json.loads(tripwire_points)[0]['points']
    tripwire_points[0] = [float(point) for point in tripwire_points[0]]
    tripwire_points[1] = [float(point) for point in tripwire_points[1]]

    tripwire_titles = browser.find_elements(By.CSS_SELECTOR,".card-body .tripwire-title")
    tripwire_name = tripwire_titles[-1]
    tripwire_name.click()
    tripwire_name.clear()
    tripwire_name.send_keys(tw_name)
    print("Updated name of the tripwire to ", tw_name)
    browser.find_element(By.ID,"save-trips").click()
    print("clicked 'Save' (tripwires)")
    return tripwire_points
  except Exception as e:
    print("Failed creating and saving new tripwire!!!, error: ", e)
  return tripwire_points

def modify_tripwire(browser):
  """! Modifies a tripwire in the scene.
  @param    browser                    Object wrapping the Selenium driver.
  @return   bool                       Boolean representing success.
  """
  def _clamp_drag_x(handle, requested_dx):
    """Return an in-viewport horizontal drag delta for a tripwire handle."""
    viewport = browser.execute_script("return [window.innerWidth, window.innerHeight];")
    viewport_width = int(viewport[0])
    handle_rect = handle.rect
    handle_center_x = float(handle_rect["x"]) + (float(handle_rect["width"]) / 2)

    # Keep a small margin from window edges to avoid MoveTargetOutOfBounds.
    edge_margin = 10.0
    max_left_dx = edge_margin - handle_center_x
    max_right_dx = (viewport_width - edge_margin) - handle_center_x
    safe_dx = max(min(float(requested_dx), max_right_dx), max_left_dx)

    # If there is no room in the requested direction, take a small step opposite.
    if abs(safe_dx) < 5:
      if requested_dx >= 0 and max_left_dx <= -5:
        safe_dx = max(-50.0, max_left_dx)
      elif requested_dx < 0 and max_right_dx >= 5:
        safe_dx = min(50.0, max_right_dx)

    return int(round(safe_dx))

  try:
    wait = WebDriverWait(browser, BROWSER_WAIT)
    wait.until(EC.element_to_be_clickable((By.ID, "ss-tab-tripwires"))).click()
    wait.until(EC.visibility_of_all_elements_located((By.CLASS_NAME, "point_0")))
    wait.until(EC.visibility_of_all_elements_located((By.CLASS_NAME, "point_1")))

    # creating a long horizontal tripwire
    points_0 = browser.find_elements(By.CLASS_NAME, "point_0")
    points_1 = browser.find_elements(By.CLASS_NAME, "point_1")
    point_0 = points_0[-1]
    point_1 = points_1[-1]

    action = browser.actionChains()
    drag_0_x = _clamp_drag_x(point_0, -100)
    action.drag_and_drop_by_offset(point_0, drag_0_x, 0).perform()

    # Re-fetch handle after first drag to avoid stale geometry/position.
    point_1 = browser.find_elements(By.CLASS_NAME, "point_1")[-1]
    drag_1_x = _clamp_drag_x(point_1, 200)
    action.drag_and_drop_by_offset(point_1, drag_1_x, 0).perform()
    print("Moved the ends of tripwire")

    browser.find_element(By.ID,"save-trips").click()
    print("clicked 'Save' (tripwires)")

  except Exception as e:
    print("Failed modifying tripwire!, error: ", e)
    return False
  return True

def delete_tripwire(browser, tw_uuid):
  browser.find_element(By.ID, "ss-tab-tripwires").click()
  print("Click on the 'Tripwires' tab")
  browser.find_element(By.ID, f"form-tripwire_{tw_uuid}").find_element(By.CLASS_NAME, "tripwire-remove").click()
  browser.switch_to.alert.accept()
  print("Tripwire deleted!")
  return

def verify_tripwire_persistence(browser, tw_name):
  """! Checks that tripwire name is in the scene tripwire tab.
  @param    browser                    Object wrapping the Selenium driver.
  @param    tw_name                    Name of the tripwire to be created.
  @return   bool                       Boolean representing success.
  """
  try:
    browser.find_element(By.ID, "ss-tab-tripwires").click()
    print("Verifying persistence of tripwire after saving...")
    tripwire_titles = browser.find_elements(By.CSS_SELECTOR,".card-body .tripwire-title")
    if not tripwire_titles:
      print(f"No tripwires were found!")
      return False
    tripwire_name = tripwire_titles[-1]
    if tripwire_name.get_attribute('value') != tw_name:
      print(f"Expected name: {tw_name} - Returned name: {tripwire_name.get_attribute('value')}")
      return False
    print(f"Tripwire '{tw_name}' is persistent")
    return True
  except Exception as e:
    print("Error in verifying tripwire persistence", e)
  return False

def move_tripwire(browser):
  """! Moves tripwire randomly.
  @param    browser                    Object wrapping the Selenium driver.
  @return   bool                       Boolean representing success.
  """
  try:
    tripwire = browser.find_element(By.ID,"tripwire_0")
    if tripwire == None:
      return False
    points_0 = browser.find_elements(By.CLASS_NAME,"point_0")
    points_1 = browser.find_elements(By.CLASS_NAME,"point_1")
    point_0 = points_0[-1]
    point_1 = points_1[-1]

    action = browser.actionChains()
    action.drag_and_drop_by_offset(point_0,0,random.randint(30,80)).perform()
    action.drag_and_drop_by_offset(point_1,random.randint(30,80),0).perform()
    print("Moved the ends of tripwire")
    return True
  except Exception as e:
    print("Error in moving tripwire:",e)
  return False

def change_cam_calibration(browser, cam_view_x, map_view_x, save_calibration=True):
  """
  Changes the camera calibration by updating the camera and map view positions.

  This function uses the calibration runtime when available. If runtime is not
  available (for example when WebGL context creation fails), it falls back to
  updating the transform form data directly before saving.

  Args:
    browser (selenium.webdriver): The Selenium WebDriver instance controlling the browser.
    cam_view_x (float): The new x-coordinate for the camera calibration point.
    map_view_x (float): The new x-coordinate for the map view position.
    save_calibration (bool, optional): Whether to save the calibration changes. Defaults to True.

  Returns:
    bool: True if calibration was changed successfully, False otherwise.
  """

  camera_calibrate_link(browser).click()
  wait = WebDriverWait(browser, BROWSER_WAIT)
  enter_calibrate_workspace(browser)
  calibration_ready_script = """
    const calibration = window.camera_calibration;
    if (!calibration || !calibration.camCanvas || !calibration.viewport) {
      return {
        ready: false,
        hasCalibration: false,
        camPointCount: 0,
        mapPointCount: 0,
      };
    }

    let camPoints = calibration.camCanvas.getCalibrationPoints?.() || {};
    // Unscaled world meters — same units addCalibrationPoint / save expect.
    let mapPoints = calibration.viewport.getCalibrationPoints?.() || {};

    // Fallback for environments where init callbacks run but initial points are
    // not populated before tests interact with the page.
    if (
      Object.keys(camPoints).length === 0 &&
      Object.keys(mapPoints).length === 0 &&
      typeof calibration.addInitialCalibrationPoints === "function"
    ) {
      const transformsValue = document.getElementById('initial-id_transforms')?.value || document.getElementById('id_transforms')?.value;
      const transformType = document.getElementById('id_transform_type')?.value;
      if (transformsValue && transformType) {
        calibration.addInitialCalibrationPoints(transformsValue.split(','), transformType);
        camPoints = calibration.camCanvas.getCalibrationPoints?.() || {};
        mapPoints = calibration.viewport.getCalibrationPoints?.() || {};
      }
    }

    return {
      ready: Object.keys(camPoints).length >= 4 && Object.keys(mapPoints).length >= 4,
      hasCalibration: true,
      camPointCount: Object.keys(camPoints).length,
      mapPointCount: Object.keys(mapPoints).length,
    };
  """

  calibration_state = browser.execute_script(calibration_ready_script)
  if not calibration_state.get("ready"):
    # The viewport is created only after page images load; it never appears without WebGL.
    try:
      WebDriverWait(browser, CALIBRATION_READY_WAIT).until(
        lambda drv: drv.execute_script(calibration_ready_script)["ready"])
    except Exception:
      pass
    calibration_state = browser.execute_script(calibration_ready_script)

  if not calibration_state.get("ready"):
    transforms_value = browser.execute_script(
      """
      return (
        document.getElementById('id_transforms')?.value ||
        document.getElementById('initial-id_transforms')?.value ||
        ''
      );
      """
    )
    transforms_list = [
      float(v) for v in transforms_value.split(",") if v.strip() != ""
    ]
    if len(transforms_list) < 10:
      print(f"Calibration did not initialize with points: {calibration_state}")
      return False

    if len(transforms_list) % 5 == 0:
      split_point = (len(transforms_list) // 5) * 2
    else:
      split_point = len(transforms_list) // 2

    transforms_list[0] = float(cam_view_x)
    transforms_list[split_point] = float(map_view_x)
    updated_transforms = ",".join(str(v) for v in transforms_list)
    browser.execute_script(
      """
      const transforms = arguments[0];
      const field = document.getElementById('id_transforms');
      if (field) {
        field.value = transforms;
      }
      """,
      updated_transforms,
    )

    print(
      "Calibration runtime unavailable, using form-transform fallback: "
      f"{calibration_state}"
    )
    if save_calibration:
      calibration_form = browser.find_element(By.ID, "calibration_form")
      browser.execute_script(
        "const b=document.querySelector('[name=calibrate_save]'); if (b) b.click();"
      )
      wait.until(EC.staleness_of(calibration_form))
      leave_calibrate_workspace(browser)
      print("clicked 'Save Calibration' (fallback mode)")
    else:
      print("It has been chosen not to save the calibration changes.")
    return True

  cam_points = browser.execute_script(
    "return Object.values(window.camera_calibration.camCanvas.getCalibrationPoints());"
  )
  # Unscaled world meters — must match addCalibrationPoint / form save units.
  # getCalibrationPoints(true) multiplies by sceneScale and corrupts round-trips.
  map_points = browser.execute_script(
    "return Object.values(window.camera_calibration.viewport.getCalibrationPoints());"
  )
  if not cam_points or not map_points:
    return False

  cam_points[0][0] = cam_view_x
  map_points[0][0] = map_view_x

  browser.execute_script(
    """
    const cameraPoints = arguments[0];
    const mapPoints = arguments[1];
    const calibration = window.camera_calibration;
    // Reset fit state / rejection set so Save is not gated on a stale result.
    if (typeof calibration.clearCalibrationPoints === "function") {
      calibration.clearCalibrationPoints();
    } else {
      calibration.camCanvas.clearCalibrationPoints();
      calibration.viewport.clearCalibrationPoints();
    }
    cameraPoints.forEach(([x, y]) => calibration.camCanvas.addCalibrationPoint(x, y));
    mapPoints.forEach(([x, y, z]) => calibration.viewport.addCalibrationPoint(x, y, z));
    calibration.camCanvas.drawImage();
    if (typeof calibration.calculateCalibrationIntrinsics === "function") {
      calibration.calculateCalibrationIntrinsics();
    }
    """,
    cam_points,
    map_points,
  )

  print("Changed the Camera Perspective")
  if save_calibration:
    # Wait for the refit so Save is not blocked by pending/stale/failed state.
    try:
      wait.until(
        lambda drv: drv.execute_script(
          "const s = window.camera_calibration?.calibrationFitState;"
          "return s === 'ready' || s === 'idle';"
        )
      )
    except Exception:
      fit_state = browser.execute_script(
        "return window.camera_calibration?.calibrationFitState;"
      )
      print(f"Calibration fit did not become ready before save (state={fit_state})")
      return False
    calibration_form = browser.find_element(By.ID, "calibration_form")
    browser.execute_script(
      "const b=document.querySelector('[name=calibrate_save]'); if (b) b.click();"
    )
    wait.until(EC.staleness_of(calibration_form))
    leave_calibrate_workspace(browser)
    print("clicked 'Save Calibration'")
  else:
    print("It has been chosen not to save the calibration changes.")
  return True

def render_calibration_preview(browser, transforms_type='initial-id_transforms'):
  """Render deterministic calibration markers for screenshot comparison."""
  try:
    enter_calibrate_workspace(browser)
    browser.execute_script(
      """
      const transformsId = arguments[0];
      const raw = document.getElementById(transformsId)?.value || '';
      const values = raw.split(',').map((v) => parseFloat(v)).filter((v) => Number.isFinite(v));
      if (!values.length) {
        return false;
      }

      const split = values.length % 5 === 0 ? (values.length / 5) * 2 : values.length / 2;
      const camVals = values.slice(0, split);
      const mapVals = values.slice(split);
      const mapStride = values.length % 5 === 0 ? 3 : 2;

      const camPoints = [];
      for (let i = 0; i + 1 < camVals.length; i += 2) {
        camPoints.push([camVals[i], camVals[i + 1]]);
      }

      const mapPoints = [];
      for (let i = 0; i + 1 < mapVals.length; i += mapStride) {
        mapPoints.push([mapVals[i], mapVals[i + 1]]);
      }

      function draw(canvasId, points, color, markerLabel) {
        const canvas = document.getElementById(canvasId);
        if (!canvas) {
          return;
        }

        const signature = points.length ? Number(points[0][0]) : 0;
        const hue = Math.abs(Math.round(signature * 37)) % 360;
        canvas.style.outline = `3px solid hsl(${hue}, 90%, 45%)`;
        canvas.style.outlineOffset = '-3px';

        const ctx = canvas.getContext('2d');
        if (!ctx) {
          return;
        }

        const w = canvas.width || canvas.clientWidth;
        const h = canvas.height || canvas.clientHeight;
        if (!w || !h) {
          return;
        }

        // Paint deterministic content so screenshot comparisons are stable
        // when live video frames change over time.
        ctx.save();
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        ctx.globalAlpha = 1;
        ctx.fillStyle = `hsl(${hue}, 25%, 96%)`;
        ctx.fillRect(0, 0, w, h);
        ctx.restore();

        ctx.save();
        ctx.fillStyle = color;
        ctx.strokeStyle = '#000000';
        ctx.lineWidth = 1;
        ctx.font = '14px Arial';

        points.forEach((point, idx) => {
          const x = Number(point[0]);
          const y = Number(point[1]);
          if (!Number.isFinite(x) || !Number.isFinite(y)) {
            return;
          }

          const px = Math.max(6, Math.min(w - 6, x));
          const py = Math.max(6, Math.min(h - 6, y));
          ctx.beginPath();
          ctx.arc(px, py, 5, 0, Math.PI * 2);
          ctx.fill();
          ctx.stroke();
          ctx.fillText(`${markerLabel}${idx + 1}`, px + 6, py - 6);
        });

        ctx.restore();
      }

      draw('camera_img_canvas', camPoints, 'rgba(255, 80, 80, 0.9)', 'C');
      draw('map_canvas_3D', mapPoints, 'rgba(80, 150, 255, 0.9)', 'M');
      return true;
      """,
      transforms_type,
    )
    return True
  except Exception as e:
    print("Error in rendering calibration preview:", e)
  return False

def check_cam_calibration(browser, not_expected_cam=(0, 0), not_expected_map=(0, 0)):
  """! Checks whether the camera calibration has moved the points in the camera view and scene view
  to a point that differs from the passed parameter.
  @param    browser                    Object wrapping the Selenium driver.
  @param    not_expected_point         Not expected cooridinates for a saved calibration point
  @return   bool                       Boolean representing success.
  """
  try:
    camera_calibrate_link(browser).click()
    enter_calibrate_workspace(browser)
    cam_values_init = get_calibration_points(browser, 'camera')
    map_values_init = get_calibration_points(browser, 'map')
    if (cam_values_init[0] != not_expected_cam) and (map_values_init[0] != not_expected_map):
      print(f"Perspective changed to: Cam coord1: '{cam_values_init[0]}' Map coord1: '{map_values_init[0]}'")
      return True
    else:
      print("Perspective has not changed!")
  except Exception as e:
    print("Error in verifying perspective persistence: ",e)
  return False

def check_calibration_initialization(browser, expected_cam_values, expected_map_values):
  """! Checks whether the camera calibration has moved the points in the camera view and scene view
  to the point passed as expected_points parameters.
  @param    browser                    Object wrapping the Selenium driver.
  @param    expected_cam_values        Expected camera cooridinates for a saved calibration point or points
  @param    expected_map_values        Expected map cooridinates for a saved calibration point or points
  @return   bool                       Boolean representing success.
  """
  calibration = True
  try:
    camera_calibrate_link(browser).click()
    enter_calibrate_workspace(browser)
    cam_values_init = get_calibration_points(browser, 'camera')
    map_values_init = get_calibration_points(browser, 'map')
    for index in range(len(expected_cam_values)):
      if (cam_values_init[index] == expected_cam_values[index]) and (map_values_init[index] == expected_map_values[index]):
        print(f"Calibration persists: Cam coord {index}: '{cam_values_init[index]}', Map coord {index}: '{map_values_init[index]}'")
      else:
        print(f"Calibration for point {index} not as expected:")
        print(f"Cam coord {index} is: '{cam_values_init[index]}', expected: '{expected_cam_values[index]}'")
        print(f"Map coord {index} is: '{map_values_init[index]}', expected: '{expected_map_values[index]}'")
        calibration = False
  except Exception as e:
    print("Error in verifying perspective persistence: ",e)
    calibration = False
  return calibration

def get_calibration_points(browser, calibration_type, initial_transforms=True):
  """! Return initial values of calibration points for camera or map.
  @param    browser                    Object wrapping the Selenium driver.
  @param    calibration_type           String to specify 'camera' or 'map' calibration points
  @param    initial_transforms         If True: return initial calibration transform stored in database.
                                       If False: return temporary calibration changes before save.
  @return   list                       List of calibration points represented as four pairs of float x, y values.
  """
  try:
    enter_calibrate_workspace(browser)
    browser.execute_script("document.querySelectorAll('.display-none').forEach(e => {e.style.display = 'block';})")
    transforms_type = 'initial-id_transforms' if initial_transforms else 'id_transforms'
    init_id_transforms = browser.find_element(By.ID, transforms_type).get_attribute('value')
    init_id_list = init_id_transforms.strip().split(",")
    init_id_pairs = list(zip(map(float, init_id_list[::2]), map(float, init_id_list[1::2])))
    if calibration_type == 'camera':
      calibration_values_init = init_id_pairs[:4]
      print(f"Camera coordinate points: {calibration_values_init}")
    elif calibration_type == 'map':
      calibration_values_init = init_id_pairs[4:8]
      print(f"Map coordinate points: {calibration_values_init}")
    else:
      raise ValueError("Invalid calibration type specified. Use 'camera' or 'map'.")
    return calibration_values_init
  except (ValueError, Exception) as e:
    print("Error in getting camera calibration points: ", e)
  return None

def change_map_perspective(browser):
  """! Change map perspective. """
  MAP_POINT_X_OFFSET = -400
  MAP_POINT_Y_OFFSET = 0
  try:
    map_point = browser.find_element(By.ID, "scene")
    action = browser.actionChains()
    action.drag_and_drop_by_offset(map_point, MAP_POINT_X_OFFSET, MAP_POINT_Y_OFFSET).perform()
    return True
  except Exception as e:
    print("Error in changing map perspective:",e)
  return False

def validate_scene_data(browser, scene_name, scale, map_image):
  """! Checks the scene data is the same as expected.
  @param    browser                    Object wrapping the Selenium driver.
  @param    scene_name                 Name of the scene being checked.
  @param    scale                      Scale of the scene map relative to reality in pixels per meter.
  @param    map_image                  Path to the scene map.
  @return   bool                       :w
  Boolean representing success.
  """
  try:
    if scene_name in browser.page_source:
      print("Scene is accessible from the list of scenes")
      browser.find_element(By.NAME, scene_name).find_element(By.NAME, "Edit").click()
      print(browser.page_source)
      get_name = browser.find_element(By.ID, "id_name").get_attribute("value")
      get_scale = browser.find_element(By.ID, "id_scale").get_attribute("value")
      get_image_text = browser.find_element(By.CSS_SELECTOR, "#map_wrapper a").get_attribute('text')
      if get_name == scene_name and float(get_scale) == float(scale) and get_image_text.split('_')[0] in map_image:
        print("scene_name: " + get_name)
        print("scale_value: " + get_scale)
        print("map: " + get_image_text)
        return True
    return False
  except Exception as e:
    print("Exception occurred while adding additional maps: " + str(e))
  return False

def add_camera_to_scene(browser, scene_name, camera_id, camera_name):
  """! Adds a camera to the named scene.
  @param    browser                    Object wrapping the Selenium driver.
  @param    scene_name                 Name of the scene being checked.
  @param    camera_id                  ID of the camera to be added.
  @param    camera_name                Name of the camera to be added.
  @return   bool                       Boolean representing success.
  """
  wait = WebDriverWait(browser, BROWSER_WAIT)
  try:
    if scene_name in browser.page_source:
      browser.find_element(By.XPATH, "//*[text()='" + scene_name + "']/parent::*/div[2]/div/a[1]").click()
      wait.until(EC.element_to_be_clickable((By.ID, "new-camera"))).click()
      wait.until(EC.visibility_of_element_located((By.ID, "ss-cam-sensor-id")))
      browser.find_element(By.ID, "ss-cam-sensor-id").clear()
      browser.find_element(By.ID, "ss-cam-sensor-id").send_keys(camera_id)
      browser.find_element(By.ID, "ss-cam-name").clear()
      browser.find_element(By.ID, "ss-cam-name").send_keys(camera_name)
      submit_ss_drawer(browser)
      wait_ss_drawer_closed(browser, timeout=30)
      print("Camera " + camera_name + " added to scene " + scene_name)
      return True
  except Exception as e:
    print("Exception occurred while adding additional maps: " + str(e))
  return False

def delete_camera(browser, camera_name):
  """! Delete named camera from the scene.
  @param    browser                    Object wrapping the Selenium driver.
  @param    camera_name                Name of the camera to be added.
  @return   bool                       Boolean representing success.
  """
  wait = WebDriverWait(browser, BROWSER_WAIT)
  browser.find_element(By.LINK_TEXT, "Cameras").click()
  rows_to_delete = browser.find_elements(By.XPATH, "//td[text()='"+ camera_name +"']/parent::tr")
  for r in rows_to_delete:
    browser.find_element(By.XPATH, "//td[text()='"+ camera_name +"']/parent::tr//a[contains(@href,'cam/delete/')]").click()
    confirm_ss_dialog(browser, "Delete")
    wait.until(EC.element_to_be_clickable((By.LINK_TEXT, "Cameras")))
    browser.find_element(By.LINK_TEXT, "Cameras").click()

  # Page is redirected to respective scene page verify the absence of the camera in that page
  if camera_name not in browser.page_source:
    print(f"Deleted {camera_name} from Cameras page")
    return True
  print("Error while deleting camera:", camera_name)
  return False

def create_sensor(browser, sensor_id, sensor_name, scene_name=None):
  """! Creates a default sensor, optionally assigning it to a scene.
  @param    browser                    Object wrapping the Selenium driver.
  @param    sensor_id                  ID of the sensor to be added.
  @param    sensor_name                Name of the sensor to be added.
  @param    scene_name                 (Optional) Name of the scene to assign the sensor to.
  @return   None
  """
  wait = WebDriverWait(browser, BROWSER_WAIT)
  wait.until(EC.visibility_of_element_located((By.ID, "ss-sensor-id")))
  browser.find_element(By.ID, "ss-sensor-id").clear()
  browser.find_element(By.ID, "ss-sensor-id").send_keys(sensor_id)
  browser.find_element(By.ID, "ss-sensor-name").clear()
  browser.find_element(By.ID, "ss-sensor-name").send_keys(sensor_name)

  if scene_name and browser.find_elements(By.ID, "ss-sensor-scene"):
    select = Select(browser.find_element(By.ID, "ss-sensor-scene"))
    select.select_by_visible_text(scene_name)

  submit_ss_drawer(browser)
  wait_ss_drawer_closed(browser, timeout=30)
  return

def create_sensor_from_scene(browser, sensor_id, sensor_name, scene_name):
  """! From the scene page creates a default sensor covering the entire scene.
  @param    browser                    Object wrapping the Selenium driver.
  @param    sensor_id                  ID of the sensor to be added.
  @param    sensor_name                Name of the sensor to be added.
  @param    scene_name                 Name of the scene being checked.
  @return   bool                       Boolean representing success.
  """
  assert navigate_to_scene(browser, scene_name)
  wait = WebDriverWait(browser, BROWSER_WAIT)
  wait.until(EC.element_to_be_clickable((By.ID, "ss-tab-sensors"))).click()
  wait.until(EC.element_to_be_clickable((By.ID, "new-sensor"))).click()
  create_sensor(browser, sensor_id, sensor_name, scene_name)
  assert navigate_to_scene(browser, scene_name)

  # Page is redirected to respective scene page verify the presence of the sensor in that page
  if sensor_name in browser.page_source:
    print(f"Added {sensor_name} to the scene {scene_name}")
    return True
  print("Error while creating sensor:", sensor_name)
  return False

def create_sensor_from_sensors_page(browser, sensor_id, sensor_name, scene_name):
  """! From the sensor calibration page creates a default sensor covering the entire scene.
  @param    browser                    Object wrapping the Selenium driver.
  @param    sensor_id                  ID of the sensor to be added.
  @param    sensor_name                Name of the sensor to be added.
  @param    scene_name                 Name of the scene being checked.
  @return   bool                       Boolean representing success.
  """
  wait = WebDriverWait(browser, BROWSER_WAIT * 4)
  click_nav_link(browser, "nav-sensors", timeout=BROWSER_WAIT * 4)
  wait.until(EC.element_to_be_clickable((By.ID, "new-sensor"))).click()
  create_sensor(browser, sensor_id, sensor_name, scene_name)

  # Page is redirected to respective scene page verify the presence of the sensor in that page
  if sensor_name in browser.page_source:
    print(f"Added {sensor_name} to the scene {scene_name}")
    return True
  print("Error while creating sensor:", sensor_name)
  return False

def wait_sensor_calibrate_ready(browser, timeout=None):
  """! Wait until the React sensor calibrate workspace form is ready.
  @param    browser                    Object wrapping the Selenium driver.
  @param    timeout                    Optional wait seconds (defaults to BROWSER_WAIT*4).
  @return   None
  """
  wait = WebDriverWait(browser, timeout if timeout is not None else BROWSER_WAIT * 4)
  wait.until(EC.presence_of_element_located((By.ID, "ss-sensor-cal-area")))
  wait.until(EC.presence_of_element_located((By.ID, "ss-sensor-calibrate-form")))
  return

def open_sensor_calibrate_from_list(browser, sensor_name):
  """! Open sensor calibrate from the Sensors admin list Manage action.
  @param    browser                    Object wrapping the Selenium driver.
  @param    sensor_name                Display name of the sensor row.
  @return   None
  """
  wait = WebDriverWait(browser, BROWSER_WAIT * 4)
  click_nav_link(browser, "nav-sensors", timeout=BROWSER_WAIT * 4)
  wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "#ss-admin-list-root table")))
  row = wait.until(
    EC.presence_of_element_located(
      (By.XPATH, f"//td[normalize-space()='{sensor_name}']/ancestor::tr[1]")
    )
  )
  row.find_element(By.CSS_SELECTOR, "a.ss-table-action[title='Manage']").click()
  wait_sensor_calibrate_ready(browser)
  return

def set_sensor_cal_area(browser, area):
  """! Set React sensor calibrate area type (scene|circle|poly).
  @param    browser                    Object wrapping the Selenium driver.
  @param    area                       Area mode value for #ss-sensor-cal-area.
  @return   None
  """
  wait_sensor_calibrate_ready(browser)
  Select(browser.find_element(By.ID, "ss-sensor-cal-area")).select_by_value(area)
  return

def set_react_input_value(browser, element_id, value):
  """! Set a React-controlled input/textarea value and dispatch input/change.
  @param    browser                    Object wrapping the Selenium driver.
  @param    element_id                 Element id to update.
  @param    value                      String value to assign.
  @return   None
  """
  el = element_id if hasattr(element_id, "tag_name") else browser.find_element(By.ID, element_id)
  tag = (el.tag_name or "").lower()
  proto = "HTMLTextAreaElement" if tag == "textarea" else "HTMLInputElement"
  browser.execute_script(
    """
    const el = arguments[0];
    const val = String(arguments[1]);
    const proto = window[arguments[2]].prototype;
    const desc = Object.getOwnPropertyDescriptor(proto, 'value');
    if (desc && desc.set) {
      desc.set.call(el, val);
    } else {
      el.value = val;
    }
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    """,
    el,
    value,
    proto,
  )
  return

def wait_for_save_complete(browser, timeout, save_page_url):
  """! Waits for a camera save to finish after the Save button was clicked.

  Saving dispatches the form submit only after an alert ("Camera updated")
  has been dismissed and an async MQTT round trip completed, so the save is
  only done once the browser has navigated away from *save_page_url*.

  @param    browser         Object wrapping the Selenium driver.
  @param    timeout         Seconds to wait for the alert and the navigation.
  @param    save_page_url   URL of the page the Save button was clicked on.
  @return   bool            True when the save completed within *timeout*.
  """
  deadline = time.time() + timeout
  try:
    WebDriverWait(browser, max(0, deadline - time.time())).until(
      EC.alert_is_present())
    browser.switch_to.alert.accept()
  except TimeoutException:
    # Some flows save without alerting; the navigation below is the real signal.
    print("No save alert appeared; waiting for navigation instead.")
  try:
    WebDriverWait(browser, max(0, deadline - time.time())).until(
      lambda driver: driver.current_url != save_page_url)
  except TimeoutException:
    print(f"Save did not navigate away from {save_page_url!r} within {timeout}s")
    return False
  return True

def save_sensor_calibration(browser):
  """! Saves sensor calibration in the React calibrate workspace.
  @param    browser                    Object wrapping the Selenium driver.
  @return   True                       Returns True if the action is successful.
  """
  try:
    wait = WebDriverWait(browser, BROWSER_WAIT * 4)
    btn = wait.until(
      EC.element_to_be_clickable(
        (By.CSS_SELECTOR, "button[form='ss-sensor-calibrate-form']")
      )
    )
    btn.click()
    wait.until(EC.invisibility_of_element_located((By.ID, "ss-sensor-calibrate-form")))
    return True
  except Exception:
    return False

def create_circle_sensor(browser, radius=2.5):
  """! Creates a sensor that covers a circular area.
  @param    browser                    Object wrapping the Selenium driver.
  @param    radius                     Circle radius in meters. Values >= 50 are
                                       treated as legacy slider-pixel offsets (/100).
  @return   True                       Returns True if the action is successful.
  """
  radius_m = radius / 100.0 if radius >= 50 else radius
  set_sensor_cal_area(browser, "circle")
  wait = WebDriverWait(browser, BROWSER_WAIT * 4)
  wait.until(EC.presence_of_element_located((By.ID, "ss-sensor-cal-r")))
  set_react_input_value(browser, "ss-sensor-cal-r", f"{radius_m:g}")
  return save_sensor_calibration(browser)

def create_triangle_sensor(
  browser,
  triangle_height=DEFAULT_SENSOR_TRIANGLE_HEIGHT,
  triangle_length=DEFAULT_SENSOR_TRIANGLE_LENGTH,
  upper_left_point=DEFAULT_SENSOR_TRIANGLE_UPPER_LEFT_POINT,
  points=None,
):
  """! Creates a sensor that covers a triangular area.
  @param    browser                    Object wrapping the Selenium driver.
  @param    triangle_height            Legacy pixel height (ignored when points set).
  @param    triangle_length            Legacy pixel length (ignored when points set).
  @param    upper_left_point           Legacy pixel origin (ignored when points set).
  @param    points                     Optional meter points [[x,y], ...]. When omitted,
                                       uses a stable default triangle in meters.
                                       Legacy pixel kwargs are retained for call-site
                                       compatibility but are not mapped 1:1 onto the
                                       React calibrate map.
  @return   True                       Returns True if the action is successful.
  """
  _ = (triangle_height, triangle_length, upper_left_point)
  wait = WebDriverWait(browser, BROWSER_WAIT * 4)
  if points is None:
    set_sensor_cal_area(browser, "circle")
    wait.until(EC.presence_of_element_located((By.ID, "ss-sensor-cal-cx")))
    center_x = float(browser.find_element(By.ID, "ss-sensor-cal-cx").get_attribute("value") or 0)
    center_y = float(browser.find_element(By.ID, "ss-sensor-cal-cy").get_attribute("value") or 0)
    circumradius = 6.0
    points = [
      [center_x, center_y + circumradius],
      [center_x - circumradius * 0.8660254, center_y - circumradius * 0.5],
      [center_x + circumradius * 0.8660254, center_y - circumradius * 0.5],
    ]
  set_sensor_cal_area(browser, "poly")
  wait.until(EC.presence_of_element_located((By.ID, "ss-sensor-cal-pts")))
  set_react_input_value(browser, "ss-sensor-cal-pts", json.dumps(points))
  return save_sensor_calibration(browser)

def delete_sensor(browser, sensor_name):
  """! Deletes named sensor from the scene.
  @param    browser                    Object wrapping the Selenium driver.
  @param    sensor_name                Name of the sensor to be added.
  @return   bool                       Boolean representing a success.
  """
  wait = WebDriverWait(browser, BROWSER_WAIT * 4)
  click_nav_link(browser, "nav-sensors", timeout=BROWSER_WAIT * 4)
  wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "#ss-admin-list-root table")))
  row = wait.until(
    EC.presence_of_element_located(
      (By.XPATH, f"//td[normalize-space()='{sensor_name}']/ancestor::tr[1]")
    )
  )
  row.find_element(
    By.CSS_SELECTOR,
    "a.ss-table-action[href*='singleton_sensor/delete/']",
  ).click()
  confirm_ss_dialog(browser, "Delete")

  # The list re-renders after the REST delete resolves; page_source is stale
  # until the row actually leaves the DOM.
  try:
    wait.until(
      EC.invisibility_of_element_located(
        (By.XPATH, f"//td[normalize-space()='{sensor_name}']")
      )
    )
  except TimeoutException:
    print("Error while deleting sensor:", sensor_name)
    return False
  print(f"Deleted {sensor_name} from Sensors page")
  return True

def verify_sensor_list(browser, sensor_names):
  """! Navigates to sensor page via the navigation bar and checks that the
  names in sensor_names are listed on the sensor page.
  @param    browser                    Object wrapping the Selenium driver.
  @param    sensor_names               List of the sensors to be checked.
  @return   bool                       Boolean representing a success.
  """
  try:
    click_nav_link(browser, "nav-sensors")
    time.sleep(1)
    for sensor_name in sensor_names:
      browser.find_element(By.XPATH, f"//td[normalize-space()='{sensor_name}']")
    return True
  except Exception:
    return False

def verify_sensor_under_scene(browser, sensor_names):
  """! Navigates to sensor tab in the scene page and checks that the names in sensor_names are listed there.
  @param    browser                    Object wrapping the Selenium driver.
  @param    sensor_names               List of the sensors to be checked.
  @return   bool                       Boolean representing a success.
  """
  try:
    browser.find_element(By.ID, "ss-tab-sensors").click()
    time.sleep(1)
    for sensor_name in sensor_names:
      browser.find_element(By.XPATH, "//*/h5[contains(text(), '"+ sensor_name +"')]")
    return True
  except:
    return False

def create_roi_by_ratio(browser, polygon_name, x_ratio, y_ratio, sensor=False):
  """! This function creates an ROI by filling in the ROI form
  and submitting it directly.
  @param    browser                    Object wrapping the Selenium driver
  @param    polygon_name               Name of the created roi
  @param    x_ratio                    Ratio of scene width
  @param    y_ratio                    Ratio of scene height
  @return   points                     List of roi points
  """
  # Unhide hidden fields so Selenium can access them
  browser.execute_script("document.getElementById('scale').type='text'")
  browser.execute_script("document.getElementById('id_rois').type='text'")
  # Move controls out of the way
  browser.execute_script("document.getElementById('scene-controls').removeAttribute('id')")

  scale_field = browser.find_element(By.ID, "scale")
  scale = float(scale_field.get_attribute("value"))
  form_id = '"roi-form"'
  polygon_id = polygon_name

  svg = browser.find_element(By.ID, "svgout")

  # Create ROI about the center point (origin is bottom left in meters)
  cx = svg.size['width'] / (2 * scale)
  cy = svg.size['height'] / (2 * scale)

  if sensor:
    create_sensor_from_scene(browser, polygon_id, polygon_name, TEST_SCENE_NAME)
    open_sensor_tab(browser)
    open_scene_manage_sensors_tab(browser)
    dx = cx * x_ratio
    dy = cy * y_ratio
    points = [
      [cx - dx, cy + dy],
      [cx - dx, cy - dy],
      [cx + dx, cy - dy],
      [cx + dx, cy + dy],
    ]
    set_sensor_cal_area(browser, "poly")
    wait = WebDriverWait(browser, BROWSER_WAIT * 4)
    wait.until(EC.presence_of_element_located((By.ID, "ss-sensor-cal-pts")))
    set_react_input_value(browser, "ss-sensor-cal-pts", json.dumps(points))
    assert save_sensor_calibration(browser)
    time.sleep(2)
    return points

  dx = cx * x_ratio
  dy = cy * y_ratio

  rois = []
  points = []

  points.append([ cx - dx, cy + dy ])
  points.append([ cx - dx, cy - dy ])
  points.append([ cx + dx, cy - dy ])
  points.append([ cx + dx, cy + dy ])

  rois.append({"title": polygon_name, "points": points})
  rois_text = json.dumps(rois)

  inject_json(rois_text, browser, "id_rois", form_id)

  time.sleep(2)

  return points

def create_roi(browser, polygon_name, x, y, side_length = 250):
  """! This function creates triangular ROI where the first point is positioned at (x,y)
  relative to the center of element svgout which spans the scene map.
  @param    browser                    Object wrapping the Selenium driver.
  @param    polygon_name               Name of the polygon to be created.
  @param    x                          X-coordinate of the first point.
  @param    y                          Y-coordinate of the first point.
  @param    side_length                Side length of the triangle.
  @param    sensor_names               List of the sensors to be checked.
  @return   bool                       Boolean representing success.
  """
  #Adding viewport-adjustment snip to handle out of bounds error
  # minimum window size required: {'width': 1550, 'height': 838}
  roi_points = None
  min_viewport_width = 1920
  min_viewport_height = 1080
  viewport_dimensions = browser.execute_script("return [window.innerWidth, window.innerHeight];")
  viewport_width = viewport_dimensions[0]
  viewport_height = viewport_dimensions[1]
  if viewport_width < min_viewport_width or viewport_height < min_viewport_height:
    browser.setViewportSize( min_viewport_width, min_viewport_height )
    print("Viewport size set to:", browser.execute_script("return [window.innerWidth, window.innerHeight];"))

  wait = WebDriverWait(browser, BROWSER_WAIT)
  wait.until(EC.element_to_be_clickable((By.ID, "ss-tab-regions"))).click()
  wait.until(EC.element_to_be_clickable((By.ID, "new-roi"))).click()

  svg = wait.until(EC.presence_of_element_located((By.ID, "svgout")))
  action = browser.actionChains()
  action.drag_and_drop_by_offset(svg, x, y)
  action.perform()
  action.click()

  action2 = browser.actionChains()
  action2.move_by_offset(0, side_length).perform()
  time.sleep(1)
  action2.click()

  action2.move_by_offset(side_length, 0).perform()
  time.sleep(1)
  action2.click()

  action2.move_by_offset(0, -side_length).perform()
  time.sleep(1)
  action2.click()
  polygon_list = browser.find_elements(By.TAG_NAME,"polygon")

  #Get the latest polygon which was created
  polygon_points = polygon_list[-1].get_attribute("points")
  p_list = list(map(float,polygon_points.split(","))) # has the list of vertices of the polygon created

  #Get all the available vertices
  all_points = browser.find_elements(By.CLASS_NAME,"vertex")
  polygon_created = False
  for point in all_points:
    #find the origin point of the above polygon to complete the polygon which are first and the second element in the p_list
    if float(point.get_attribute("cx")) == p_list[0] and float(point.get_attribute("cy")) == p_list[1]:
      point.click()
      print(f"{polygon_name} created")
      polygon_created = True
      time.sleep(1)
      break

  polygon_name_updated = False
  roi_titles = browser.find_elements(By.CSS_SELECTOR,".card-body .roi-title")
  roi_name = roi_titles[-1]
  roi_name.click()
  roi_name.clear()
  roi_name.send_keys(polygon_name)
  #Verifying that name is updated successfully
  if roi_name.get_attribute('value') == polygon_name:
    print(f"ROI Name(Text box) updated successfully to {roi_name.get_attribute('value')}")
    polygon_name_updated = True
  else:
    print("Failed to update polygon name")

  if polygon_created and polygon_name_updated:
    roi = browser.find_element(By.ID, "id_rois")
    roi_points = roi.get_attribute('value')
    roi_points = json.loads(roi_points)[0]['points']
    roi_points[0] = [float(point) for point in roi_points[0]]
    roi_points[1] = [float(point) for point in roi_points[1]]
    roi_points[2] = [float(point) for point in roi_points[2]]

  browser.find_element(By.ID,"save-rois").click()
  print("Saved ROI successfully")

  return roi_points

def verify_roi(browser, rois_list):
  """! Function to verify if a given ROI list is present in UI.
  @param    browser                    The browser used in the test.
  @param    rois_list                  List of ROIs to verify in UI
  @return   bool                       True if all ROI is present, False if otherwise.
  """
  print("Navigating to ROI tab ...")
  browser.find_element(By.ID, "ss-tab-regions").click()
  # roi_titles are roi_names which are in the roi_list
  roi_titles = browser.find_elements(By.CSS_SELECTOR, ".card-body .roi-title")

  persistent_roi_list = []
  # get all the names of the available ROIs
  for roi in roi_titles:
    persistent_roi_list.append(roi.get_attribute('value'))
  count = 0
  for roi_name in rois_list:
    if roi_name in persistent_roi_list:
      print(f"{roi_name} is persistent")
      count += 1
    else:
      print(f"{roi_name} is NOT persistent")

  if count == len(rois_list):
    return True
  return False

def delete_roi(browser, roi):
  """! Function used to delete a given ROI.
  @param    browser                    The browser used in the test.
  @param    roi                        ROI to be deleted.
  @return   bool                       True if ROI is deleted from UI, False if otherwise.
  """
  print("Navigating to ROI tab ...")
  browser.find_element(By.ID, "ss-tab-regions").click()
  print("Deleting ...")
  roi_titles = browser.find_elements(By.CSS_SELECTOR, ".card-body .roi-title")
  roi_name = roi_titles[-1]
  time.sleep(2)

  if roi_name.get_attribute('value') == roi:
    trash_buttons = browser.find_elements(By.CSS_SELECTOR, ".card-body .roi-remove")
    remove_button = trash_buttons[-1]
    time.sleep(2)
    remove_button.click()
    print("Clicked on the trash icon")

    prompt_obj = browser.switch_to.alert
    msg = prompt_obj.text
    print("Alert message: " + msg)
    prompt_obj.accept()
    print("Clicked on the OK button to delete")
    return True
  else:
    print("Unable to delete ROI")
    return False

def create_camera(browser, camera_name, camera_id, scene_name):
  """! Creates camera from the camera list accessed via the navigation bar.
  @param    browser                    Object wrapping the Selenium driver.
  @param    camera_name                Name of the camera to be added.
  @param    camera_id                  ID of the camera to be added.
  @param    scene_name                 Name of the scene being checked.
  @return   bool                       Boolean representing success.
  """
  wait = WebDriverWait(browser, BROWSER_WAIT)
  camera_menu_xpath = "//a[@href = '/cam/list/']"
  browser.find_element(By.XPATH, camera_menu_xpath).click()

  wait.until(EC.element_to_be_clickable((By.ID, "new-camera"))).click()
  wait.until(EC.visibility_of_element_located((By.ID, "ss-cam-sensor-id")))
  browser.find_element(By.ID, "ss-cam-sensor-id").clear()
  browser.find_element(By.ID, "ss-cam-sensor-id").send_keys(camera_id)
  browser.find_element(By.ID, "ss-cam-name").clear()
  browser.find_element(By.ID, "ss-cam-name").send_keys(camera_name)
  if browser.find_elements(By.ID, "ss-cam-scene"):
    select = Select(browser.find_element(By.ID, "ss-cam-scene"))
    select.select_by_visible_text(scene_name)

  submit_ss_drawer(browser)
  wait_ss_drawer_closed(browser, timeout=30)
  wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "body")))

  if camera_name in browser.page_source:
    print(f"Added {camera_name} to the scene {scene_name}")
    return True
  print("Error while creating camera:",camera_name)
  return False

def check_db_status(browser, scene_name=None):
  """! The purpose of this function is to make sure database is
  up before running the tests. This function will return true if
  it's able to navigate to the given scene page (defaults to TEST_SCENE_NAME).
  @param    browser                    Object wrapping the Selenium driver.
  @param    scene_name                 Name of the scene to navigate to.
  @return   bool                       Boolean representing success.
  """
  return navigate_to_scene(browser, scene_name or TEST_SCENE_NAME)

def navigate_to_scene(browser, scene_name):
  """! This function navigates to the 'Scenes' page, then waits for the Scene 'scene_name'
  to become available, and navigates to it.
  @param    browser                    Object wrapping the Selenium driver.
  @param    scene_name                 Name of the scene to be navigated to.
  @return   bool                       Boolean representing success.
  """
  # This clicks on the 'Scenes' entry in the banner at the top
  scenes_xpath = "//a[@href = '/']"
  browser.find_element(By.XPATH, scenes_xpath).click()
  time.sleep(1)

  # This element is only shown when there is at least one scene available
  card_header_xpath = "//h5[@class='card-header' and text()='" + scene_name + "']"
  found = wait_for_elements(browser, card_header_xpath, text=scene_name, findBy=By.XPATH)

  if found:
    card_header_element = browser.find_element(By.XPATH, card_header_xpath)
    print( "Card Header Element: {}".format(card_header_element.text))
    card_header_element.find_element(By.XPATH, "./..//a[1]").click()
    time.sleep(1)
    scene_name_xpath = "//h2[@id='scene_name' and text()='" + scene_name + "']"
    browser.find_element(By.XPATH, scene_name_xpath)
  else:
    print( "Unable to find {} scene!".format(scene_name))
  return found

def wait_for_elements(browser, search_phrase, text=None, findBy=By.XPATH, maxWait=120, refreshPage=True):
  """! This function waits for elements to be available in the browser, for a duration of maxWait.
  @param    browser                    Object wrapping the Selenium driver.
  @param    search_phrase              Search phrase to use in locating the web element.
  @param    text                       Expected text value of the located web element.
  @params   findBy                     The type of search to use in locating the search_phrase.
  @params   maxWait                    How much time to wait for.
  @params   refreshPage                Refresh the page before checking for the element.
  @return   bool                       Boolean representing success.
  """
  startTime = time.time()
  elapsedTime = 0
  intervalSeconds = 1 # Time to wait between operations

  while elapsedTime < maxWait:
    try:
      elements = browser.find_elements(findBy, search_phrase)
      for element in elements:
        if not text or text == element.text:
          return True
      # If we didnt return, then we either got empty array
      # or desired element is not found
      raise NoSuchElementException
    except NoSuchElementException:
      if refreshPage:
        browser.refresh()
    time.sleep(intervalSeconds)
    elapsedTime = time.time() - startTime
  print( "Failed finding element with [{}]:'{}'".format(findBy, search_phrase))
  return False

def get_3d_control_folder_title(browser, object_name, max_wait=100):
  """! Wait for and return a named lil-gui 3D control folder title."""
  title_xpath = f"//div[@class='title' and normalize-space(text())='{object_name}']"
  assert wait_for_elements(
    browser, title_xpath, findBy=By.XPATH, maxWait=max_wait, refreshPage=False,
  ), f"3D control panel for '{object_name}' did not load"
  return browser.find_element(By.XPATH, title_xpath)

def expand_3d_control_folder(browser, object_name, title_element, max_wait=100):
  """! Expand a named lil-gui 3D control folder when it is collapsed."""
  folder_xpath = (
    f"//div[@class='title' and normalize-space(text())='{object_name}']"
    "/ancestor::div[contains(concat(' ', normalize-space(@class), ' '), ' lil-gui ')][1]"
  )
  folder = browser.find_element(By.XPATH, folder_xpath)
  if "closed" not in (folder.get_attribute("class") or ""):
    return

  browser.execute_script("arguments[0].click();", title_element)
  deadline = time.monotonic() + max_wait
  while time.monotonic() < deadline:
    refreshed_folders = browser.find_elements(By.XPATH, folder_xpath)
    if refreshed_folders and "closed" not in (refreshed_folders[0].get_attribute("class") or ""):
      return
    time.sleep(0.25)
  raise AssertionError(f"3D control folder for '{object_name}' did not expand in time")

def get_3d_control_input(browser, object_name, control_name, input_selector):
  """! Locate an input in a named lil-gui 3D control row."""
  xpath = (
    f"//div[@class='title' and normalize-space(text())='{object_name}']"
    "/following-sibling::div[@class='children'][1]"
    f"//div[@class='name' and normalize-space(text())='{control_name}']"
    f"/following-sibling::*[1]//input[{input_selector}]"
  )
  return browser.find_element(By.XPATH, xpath)

def set_3d_control_input_value(browser, input_element, value):
  """! Set a lil-gui input value and dispatch its input event."""
  browser.execute_script(
    "arguments[0].value = arguments[1];"
    "arguments[0].dispatchEvent(new Event('input', {bubbles: true}));",
    input_element, value,
  )

def get_3d_scene_object_state(browser, object_name):
  """! Read a named 3D scene object and its CSS2D thing label.
  labelVisible is the label's rendered DOM state, so it only follows the
  object's visibility after the CSS2DRenderer has drawn a frame.
  """
  script = """
    const testScene = window.__testScene;
    if (!testScene) return {hooksAvailable: false};
    const node = testScene.getObjectByName(arguments[0]);
    if (!node) return {hooksAvailable: true, found: false};
    const label = node.getObjectByName("thingLabel_" + arguments[0]);
    const labelElement = label ? label.element : null;
    return {
      hooksAvailable: true,
      found: true,
      visible: node.visible,
      height: node.height,
      color: node.material ? node.material.color.getHexString() : null,
      opacity: node.material ? node.material.opacity : null,
      hasLabel: !!label,
      labelVisible: labelElement
        ? (labelElement.isConnected && labelElement.style.display !== "none")
        : null,
    };
  """
  return browser.execute_script(script, object_name)

def wait_for_3d_scene_object_state(browser, object_name, predicate, timeout_seconds=30,
                                   description="the expected state"):
  """! Poll a 3D scene object until its state satisfies a predicate.
  @param    description                Expectation included in the timeout failure message.
  @return   dict                       The first state that satisfied the predicate.
  """
  deadline = time.monotonic() + timeout_seconds
  while True:
    state = get_3d_scene_object_state(browser, object_name)
    if predicate(state):
      return state
    if time.monotonic() >= deadline:
      raise AssertionError(
        f"3D object '{object_name}' did not reach {description} within "
        f"{timeout_seconds}s; last state: {state}"
      )
    time.sleep(0.25)

def wait_for_3d_control_enabled(browser, object_name, control_name="show", timeout_seconds=30):
  """! Poll until a named lil-gui checkbox control is enabled."""
  deadline = time.monotonic() + timeout_seconds
  while time.monotonic() < deadline:
    checkbox = get_3d_control_input(browser, object_name, control_name, "@type='checkbox'")
    if checkbox.is_enabled():
      return checkbox
    time.sleep(0.25)
  raise AssertionError(f"3D object '{object_name}' '{control_name}' control was not re-enabled in time")

def selenium_wait_for_elements(browser, search_phrase, timeout=20):
  """
  This function waits for elements to be available in the browser by using expected_conditions
  from selenium webdriver, for a duration specified in timeout param.
  @params     browser                  The browser being used in the test.
  @params     search_phrase            The search_element object from webdriver.
  @params     timeout                  How much time to wait for
  @returns    bool                     Boolean which is true if element loaded before timeout.
  """
  return WebDriverWait(browser, timeout).until(EC.visibility_of_element_located(search_phrase))

def create_orphan_camera(browser, camera_name, camera_id):
  """! Creates camera in a scene then deletes the scene.
  @param    browser                    Object wrapping the Selenium driver.
  @param    camera_name                Name of the camera to be added.
  @param    camera_id                  ID of the camera to be added.
  @return   bool                       Boolean representing success.
  """
  scene_name = "Selenium Camera test scene"
  scale = 1000
  map_image = os.path.join(TEST_MEDIA_PATH, "HazardZoneScene.png")

  is_scene_created = create_scene(browser, scene_name, scale, map_image)
  if not is_scene_created:
    return False
  print("Created scene ", scene_name)

  is_camera_created = create_camera(browser, camera_name, camera_id, scene_name)
  if not is_camera_created:
    return False
  print(f"Added {camera_name} ID : {camera_id} to the scene {scene_name}")

  is_scene_deleted = delete_scene(browser, scene_name)
  if not is_scene_deleted:
    return False
  print(f"Orphan camera created")
  return True

def open_sensor_tab(browser):
  """! Opens Sensor tab.
  @param    browser                    Object wrapping the Selenium driver.
  @return   True                       Returns True if the action is successful.
  """
  browser.find_element(By.ID, "ss-tab-sensors").click()
  return True

def open_scene_manage_sensors_tab(browser):
  """! Opens Manage Sensor tab from the Scene page.
  @param    browser                    Object wrapping the Selenium driver.
  @return   True                       Returns True if the action is successful.
  """
  wait = WebDriverWait(browser, BROWSER_WAIT * 4)
  wait.until(EC.element_to_be_clickable((By.ID, "ss-tab-sensors"))).click()
  wait.until(
    EC.element_to_be_clickable((By.CSS_SELECTOR, "a[id^='sensor_calibrate_']"))
  ).click()
  wait_sensor_calibrate_ready(browser)
  return True

def calculate_ssim(img1, img2):
  """! Calculate Structural Similarity Index (SSIM) between two images.

  SSIM is a perceptual metric that quantifies image quality degradation caused by
  processing such as compression or changes in the image. Unlike MSE, SSIM considers
  structural information, luminance, and contrast, making it more aligned with human
  visual perception.

  For UI testing, this function uses multi-channel SSIM to preserve color information,
  which is important for detecting visual changes in user interfaces.

  @param    img1                       The first image as a numpy array.
  @param    img2                       The second image as a numpy array.
  @return   float                      SSIM value between 0 and 1 (1 = identical images).
  """
  # Ensure images have the same shape
  if img1.shape != img2.shape:
    min_height = min(img1.shape[0], img2.shape[0])
    min_width = min(img1.shape[1], img2.shape[1])
    img1 = img1[:min_height, :min_width]
    img2 = img2[:min_height, :min_width]

  # Use multi-channel SSIM to preserve color information (important for UI testing)
  if len(img1.shape) == 3:
    # channel_axis parameter requires explicit reduction to scalar
    result = ssim(img1, img2, channel_axis=2)
    # If result is an array (per-channel SSIM), take the mean
    if isinstance(result, np.ndarray):
      return float(result.mean())
    return float(result)
  else:
    return float(ssim(img1, img2))

def mse(mat1, mat2):
  """! Mean Squared Error between two numpy arrays.

  DEPRECATED: This function is deprecated in favor of calculate_ssim() for image comparison.
  MSE is sensitive to pixel-level differences and doesn't correlate well with human perception.

  @param    mat1                       The first numpy array.
  @param    mat2                       The second numpy array.
  @return   FLOAT                      MSE between the first and second numpy array.
  """
  dmat = mat1 - mat2
  smat = np.square(dmat)
  return np.mean(smat)

def read_image(file_path):
  """! Read image from path with OpenCV
  @param    file_path                  Image file path to be read.
  @return   np.ndarray                 Image in NumPy array.
  """
  return cv2.imread(file_path)

def are_images_similar(base_image: np.ndarray, image: np.ndarray, comparison_threshold: float = DEFAULT_IMAGE_SSIM_THRESHOLD) -> bool:
  """! Compare two images using Structural Similarity Index (SSIM).

  SSIM is a perceptual metric that is more reliable than MSE for comparing images,
  as it considers structural information, luminance, and contrast. It returns a value
  between 0 and 1, where 1 indicates identical images.

  @param    base_image                 Baseline image to be compared against.
  @param    image                      Image to be compared against the baseline image.
  @param    comparison_threshold       SSIM threshold (0-1 scale, default 0.95).
                                       Values above threshold indicate similar images.
  @return   bool                       True if the SSIM between the two images is greater than
                                       the comparison threshold (i.e., images are similar).
  """
  ssim_value = calculate_ssim(base_image, image)
  print(f"SSIM between images: {ssim_value:.4f} (threshold: {comparison_threshold:.4f})")

  # Return True if images are similar (SSIM above threshold)
  if ssim_value > comparison_threshold:
    return True
  return False

def wait_for_3d_scene_rendered(browser, canvas_id: str = "scene", timeout: float = 30.0,
                               poll_interval: float = 0.5,
                               min_content_ratio: float = 0.01) -> bool:
  """! Poll the WebGL canvas until the 3D scene has actually painted content.

  Requires the renderer to be created with preserveDrawingBuffer: true so the
  drawing buffer reflects the last rendered frame.

  @param    browser                    Object wrapping the Selenium driver.
  @param    canvas_id                  DOM id of the WebGL canvas element.
  @param    timeout                    Maximum seconds to wait for the scene to render.
  @param    poll_interval              Seconds between successive checks.
  @param    min_content_ratio          Minimum fraction of non-background canvas pixels
                                       that indicates the scene has painted.
  @return   bool                       True if content was detected, False on timeout.
  """
  script = """
    const canvasId = arguments[0];
    const c = document.getElementById(canvasId);
    if (!c) return -1;
    const gl = c.getContext('webgl2') || c.getContext('webgl') || c.getContext('experimental-webgl');
    if (!gl) return -2;
    const w = c.width, h = c.height;
    if (!w || !h) return -3;
    const px = new Uint8Array(w * h * 4);
    gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, px);
    // Use a corner pixel as the background (clear) color reference.
    const br = px[0], bg = px[1], bb = px[2];
    let diff = 0;
    for (let i = 0; i < px.length; i += 4) {
      if (Math.abs(px[i] - br) > 10 || Math.abs(px[i + 1] - bg) > 10 || Math.abs(px[i + 2] - bb) > 10) {
        diff++;
      }
    }
    return diff / (w * h);
  """
  deadline = time.monotonic() + timeout
  while time.monotonic() < deadline:
    try:
      ratio = browser.execute_script(script, canvas_id)
    except Exception:
      ratio = None
    if isinstance(ratio, (int, float)) and ratio >= min_content_ratio:
      return True
    time.sleep(poll_interval)
  return False

def capture_3d_canvas(browser, canvas_id: str = "scene") -> np.ndarray:
  """! Capture the WebGL 3D canvas pixels directly via canvas.toDataURL().

  Requires the three.js renderer to be created with preserveDrawingBuffer: true so
  the drawing buffer reflects the last rendered frame.

  @param    browser                    Object wrapping the Selenium driver.
  @param    canvas_id                  DOM id of the WebGL canvas element.
  @return   np.ndarray                 Canvas image as a BGR numpy array (alpha dropped).
  """
  data_url = browser.execute_script(
    "const c = document.getElementById(arguments[0]);"
    "return c ? c.toDataURL('image/png') : null;",
    canvas_id,
  )
  if not data_url or not data_url.startswith("data:image/png;base64,"):
    raise RuntimeError(f"Could not capture canvas #{canvas_id} via toDataURL")
  raw = base64.b64decode(data_url.split(",", 1)[1])
  img = Image.open(BytesIO(raw), formats=["PNG"])
  img_array = np.asarray(img)
  # Drop alpha channel and convert RGB to BGR to match get_page_screenshot().
  img_array = img_array[:, :, 0:3]
  return img_array[:, :, ::-1]

def crop_to_common_shape(img1: np.ndarray, img2: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
  """
  Crop two images to their smallest common shape.
  """
  min_height = min(img1.shape[0], img2.shape[0])
  min_width = min(img1.shape[1], img2.shape[1])
  return img1[:min_height, :min_width], img2[:min_height, :min_width]

def get_images_similarity(base_image: np.ndarray, image: np.ndarray) -> float:
  """! Return the Structural Similarity Index (SSIM) between two images represented as numpy arrays.

  SSIM provides a perceptually meaningful measure of image similarity. Unlike MSE,
  it considers structural information, luminance, and contrast.

  @param    base_image                 Baseline image to be compared against.
  @param    image                      Image to be compared against the baseline image.
  @return   float                      The SSIM comparison result (0-1 scale).
                                       1.0 = identical images, 0.0 = completely different.
  """
  ssim_value = calculate_ssim(base_image, image)
  return ssim_value

def check_current_address(browser: Browser, expected_address: str) -> bool:
  """! Checks that the current pages URL is the same as the expected URL.
  @param    browser                    Object wrapping the Selenium driver.
  @param    expected_address           Expected current page address.
  @return   bool                       Boolean representing success.
  """
  if expected_address == urlparse(browser.current_url).path:
    return True
  return False

def navigate_directly_to_page(browser: Browser, page_path: str) -> bool:
  """! Navigates to page via a URL.
  @param    browser                    Object wrapping the Selenium driver.
  @param    page_path                  Expected path of the page.
  @return   bool                       Boolean representing success.
  """
  parsed_url = urlparse(browser.current_url)
  address = parsed_url._replace(path=page_path)
  browser.getPage(address.geturl(), APP_PROPER_NAME)
  return check_current_address(browser, page_path)

def check_filename_in_page(browser, page_path, selector_type, file):
  """! Checks that filename exists in any of the elements from element list.
  @param    browser                    Object wrapping the Selenium driver.
  @param    page_path                  Expected path of the page.
  @param    selector_type              Method used to access location.
  @param    file                       File object.
  @return   True if the filename matches with an element, False otherwise.
  """
  assert navigate_directly_to_page(browser, page_path)
  elements = browser.find_elements(selector_type, file.expected_location)

  for element in elements:
    if element.text == file.filename:
      return True

  return False

def upload_scene_file(browser, scene_name, file):
  """! Upload the scene file to a scene.
  @param    browser                    Object wrapping the Selenium driver.
  @param    scene_name                 Name of the scene to upload files.
  @param    file                       File object
  @return   bool                       Boolean representing successful upload.
  """
  wait = WebDriverWait(browser, BROWSER_WAIT)
  assert scene_name in browser.page_source
  wait.until(EC.visibility_of_element_located((By.ID, "ss-scene-map")))
  browser.find_element(By.ID, "ss-scene-map").send_keys(file.file_path)

  # Saves uploaded map via React scene sheet
  submit_ss_drawer(browser)

  page_path = f"/scene/detail/{TEST_SCENE_ID}/"
  selector_type = By.CSS_SELECTOR
  return check_filename_in_page(browser, page_path, selector_type, file)

def get_element_screenshot(element) -> np.ndarray:
  """! Uses the selenium driver to take a screenshot of an element and returns a numpy array.
  @return   img_array slice            Screenshot as a numpy array.
  """
  img_bytes_raw = element.screenshot_as_png
  img_bytes = BytesIO(img_bytes_raw)
  img = Image.open(img_bytes, formats=["PNG"])
  img_array = np.asarray(img)
  # drop alpha channel, bgr to rbg
  img_array = img_array[:, :, 0:3]
  return img_array[:, :, ::-1]

def is_within_rectangle(bl, tr, curr_point):
  """! Determines if a point lies within a rectangle or not.
  @param    bl          Bottom Left of the rectangle.
  @param    tr          Top Right of the rectangle.
  @param    curr_point  Point being check.
  @return   bool        True/False if point is in rectangle.
  """
  if (curr_point[0] > bl[0] and curr_point[0] < tr[0] and
    curr_point[1] > bl[1] and curr_point[1] < tr[1]):
    return True
  else:
    return False

def stored_file_name_matches(actual, expected) -> bool:
  """! Check a stored media name against the uploaded one.
  Django's FileSystemStorage saves "<root>_<7 random chars><ext>" when "<root><ext>"
  already exists in MEDIA_ROOT, e.g. left behind by an earlier test on the same stack.
  @param    actual                     Name or URL shown by the page.
  @param    expected                   Name or URL of the uploaded file.
  @return   bool                       True if actual is expected or its collision-renamed form.
  """
  if not actual:
    return False
  root, ext = os.path.splitext(expected)
  pattern = rf"{re.escape(root)}(_[A-Za-z0-9]{{7}})?{re.escape(ext)}"
  return re.fullmatch(pattern, actual) is not None

def find_uploaded_file_link(browser, file_name):
  """! Find the page link to an uploaded file, tolerating Django collision renames.
  @param    browser                    Object wrapping the Selenium driver.
  @param    file_name                  Name of the uploaded file.
  @return   str                        Link text of the stored file, or None if absent.
  """
  for link in browser.find_elements(By.TAG_NAME, "a"):
    if stored_file_name_matches(link.text, file_name):
      return link.text
  return None

######################################################################################
# Decorators
######################################################################################
def mock_display(func):
  """! Run func with a mock display.
  @param    func                       Function to be wrapped.
  @return   wrapper_mock_display       Wrapped function mocking a display.
  """
  @functools.wraps(func)
  def wrapper_mock_display(*args, **kwargs):
    display = Display(visible=0, size=(1920, 1080))
    display.start()
    try:
      return func(*args, **kwargs)
    finally:
      display.stop()
  return wrapper_mock_display

def scenescape_login_headed(func):
  """! Run func after logging into Scenescape.
  @param    func                       Function to be wrapped.
  @return   wrapper_scenescape_login   Wrapped function logged into Scenescape.
  """
  @functools.wraps(func)
  def wrapper_scenescape_login(*args, **kwargs):
    browser = Browser(headless=False, webgl=True)
    try:
      params = args[0]
      assert check_page_login(browser, params)
      assert check_db_status(browser)
      return func(browser, *args[1:], **kwargs)
    finally:
      browser.close()
  return wrapper_scenescape_login

######################################################################################
# Parameters
######################################################################################
@dataclass
class File():
  """! Parameters for uploading a file which is simpler than UploadParams.
  @param    file_path                  Path to uploaded file.
  @param    upload_element_id          HTML ID of upload field.
  @param    expected_location          Expected location of the uploaded files filename.
  """
  file_path: str
  upload_element_id: str
  expected_location: str

  @property
  def filename(self):
    return self.file_path.split("/")[-1]

@dataclass
class InteractionParams:
  """! Parameters for uploading a file.
  @param    file_name                  Name of uploaded file.
  @param    file_path                  Path to uploaded file.
  @param    page_path                  Address of page to upload file.
  @param    field_name                 Name of the html file upload field.
  @param    field_selector             Selection string for html upload field.
  @param    element_location           Location in page of file name once uploaded.
  @param    element_type               Type of attribute the holding the file name.
  @param    screenshot_threshold       Threshold defining screenshot difference.
  @param    debug                      Flag to run test in debug mode.
  """
  file_name: str
  file_path: str
  page_path: str
  field_name: str
  field_selector: str
  element_location: str
  element_type: str="text"
  screenshot_threshold: float=-1.0
  debug: bool=False

  _screenshots: Dict = field(default_factory=dict)
  _screenshot_count: int=0

  @property
  def screenshots(self):
    """! Return added screenshots.
    @return   _screenshots             Dictionary of added screenshots.
    """
    return self._screenshots

  @screenshots.setter
  def screenshots(self, new_shots):
    """! Set screenshots dictionary value.
    @param   new_shots                 New dictionary of screenshots.
    """
    self._screenshots = new_shots

  def add_screenshot(self, screenshot):
    """! Add screenshot to the dictionary of screenshots.
    @param    screenshot               Screenshot to be added to the screenshots dictionary.
    @return   None
    """
    self._screenshot_count += 1
    self._screenshots[self._screenshot_count] = screenshot
    return

@dataclass
class CheckInteraction:
  """! Collection of page interaction checks.
  @param    file_name_in_page          If true check that the file name is in the page.
  @param    file_on_server             If true check that the file is on the server.
  @param    screenshots_differ         If true check that screenshots differ.
  """
  file_name_in_page: bool=False
  file_on_server: bool=False
  screenshots_differ: bool=False

######################################################################################
# Page Interactions
######################################################################################
class InteractWithPage(ABC):
  """! Base class for interacting with a page. """
  def __init__(self, browser: Browser, interaction_params: InteractionParams=None):
    """! Initiate class.
    @param    browser                  Object wrapping the Selenium driver.
    @param    interaction_params       InteractionParams object.
    @return   None
    """
    self.browser = browser
    self.interaction_params = interaction_params
    # Name the server actually stored the upload under, set by check_file_uploaded_name().
    self.stored_file_name = None
    return

  @abstractmethod
  def navigate_to_page(self, expected_path: str) -> bool:
    """! Navigates to page via the web interface.
    @param    expected_path            Expected path of the page.
    @return   bool                     Boolean representing success.
    """
    raise NotImplementedError("Method not implemented.")

  def upload_file(self) -> bool:
    """! Uploads file based on the classes upload_params.
    @return   correct_address          Address of the upload page.
    """
    correct_address = self.navigate_to_page(self.interaction_params.page_path)
    self.browser.find_element(By.CSS_SELECTOR, self.interaction_params.field_selector).send_keys(self.interaction_params.file_path)
    self.browser.find_element(By.CSS_SELECTOR, self.interaction_params.field_selector).submit()
    self.browser.find_element(By.CSS_SELECTOR, "input[value=\"Save Scene Updates\"]").click()
    if correct_address:
      success_str = "Submitting upload {fname} succeeded: {fpath}".format(fname=self.interaction_params.field_name, \
                                                                          fpath=self.interaction_params.file_path)
      print(success_str)
    return correct_address

  def click_element_css_selector(self, selector: str) -> None:
    """! Clicks on html element picked out by the a CSS selector.
    @param    selector                 CSS selector picking out the element.
    @return   None.
    """
    self.browser.find_element(By.CSS_SELECTOR, selector).click()
    return

  def get_page_screenshot(self) -> np.ndarray:
    """! Uses the selenium driver to take screenshot and returns a numpy array.
    @return   img_array slice          Screenshot as a numpy array.
    """
    img_bytes_raw = self.browser.get_screenshot_as_png()
    img_bytes = BytesIO(img_bytes_raw)
    img = Image.open(img_bytes, formats=["PNG"])
    img_array = np.asarray(img)
    # drop alpha channel, bgr to rbg
    img_array = img_array[:, :, 0:3]
    return img_array[:, :, ::-1]

  def check_file_uploaded_is_on_server(self) -> bool:
    """! Check that uploaded file is on the server.
    @return   upload_success           Boolean which is true if the file is on the server.
    """
    check_str_root = "Check Uploaded File On Server: "
    upload_success = False
    stored_name = os.path.basename(self.stored_file_name or self.interaction_params.file_name)
    tmp_dir_path = tempfile.mkdtemp()
    file_output_path = os.path.join(tmp_dir_path, stored_name)
    parsed_url = urlparse(self.browser.current_url)
    file_url = parsed_url._replace(path=f"/media/{stored_name}").geturl()

    cookies = {}
    for item in self.browser.get_cookies():
      if item['name'] in ("sessionid", "csrftoken"):
        cookies[item['name']] = item['value']

    assert "sessionid" in cookies
    assert "csrftoken" in cookies

    try:
      response = requests.get(file_url, cookies=cookies, verify=False, timeout=30)
      response.raise_for_status()
      with open(file_output_path, "wb") as f:
        f.write(response.content)
    except requests.RequestException as e:
      print(check_str_root + f"Failed: file_url={file_url!r} request_error={e!r}")
      return upload_success

    tmp_files = os.listdir(tmp_dir_path)
    if (stored_name in tmp_files) and filecmp.cmp(file_output_path, self.interaction_params.file_path):
      upload_success = True
      print(check_str_root + f"Passed: file_url={file_url!r}")
    else:
      print(check_str_root + f"Failed: file_url={file_url!r} tmp_files={tmp_files} "
           f"status_code={response.status_code}")
    return upload_success

  def check_screenshots_differ(self) -> bool:
    """! Tests that screenshot 1 differs from screenshot 2 by a given SSIM threshold.
    @return   bool                     Boolean which is True if the screenshots differ enough to
                                       produce SSIM below the configured threshold.
    """
    navigate_directly_to_page(self.browser, self.interaction_params.page_path)
    time.sleep(5)

    # For 3D scene checks, compare the rendered canvas directly instead of the
    # full page so static UI chrome does not dominate SSIM.
    if self.interaction_params.page_path.startswith("/scene/detail/"):
      if not wait_for_3d_scene_rendered(self.browser):
        print("SSIM difference check: 3D canvas did not render => False")
        return False
      screenshot = capture_3d_canvas(self.browser)
    else:
      screenshot = self.get_page_screenshot()

    self.interaction_params.add_screenshot(screenshot)
    if self.interaction_params.debug:
      fname = self.interaction_params.file_name.replace(".", "_")
      fname = fname.split("/")[-1]
      cv2.imwrite("screenshot_" + fname + ".png", screenshot)

    similarity = get_images_similarity(
      self.interaction_params.screenshots[1],
      self.interaction_params.screenshots[2],
    )
    threshold = self.interaction_params.screenshot_threshold
    screenshots_differ = similarity < threshold
    print(
      f"SSIM difference check: {similarity:.4f} < {threshold:.4f} => {screenshots_differ}"
    )
    return screenshots_differ

  def check_file_uploaded_name(self) -> bool:
    """! Check that uploaded filename is in the expected html page at the expected location.
    @return   upload_success           Boolean which is true if the file name is where it is expected.
    """
    check_str_root = "Check Uploaded File Name: "
    upload_success = False
    navigate_success = navigate_directly_to_page(self.browser, self.interaction_params.page_path)
    element = self.browser.find_element(By.CSS_SELECTOR, self.interaction_params.element_location)
    page_file_name = None
    if self.interaction_params.element_type == "text":
      page_file_name = element.text
    elif self.interaction_params.element_type == "attribute":
      page_file_name = element.get_attribute("value")

    if navigate_success and stored_file_name_matches(page_file_name, self.interaction_params.file_name):
      self.stored_file_name = page_file_name
      upload_success = True
      print(check_str_root + f"Passed: page_file_name={page_file_name!r}")
    else:
      print(check_str_root + f"Failed: navigate_success={navigate_success} "
           f"page_file_name={page_file_name!r} expected={self.interaction_params.file_name!r} "
           f"current_url={self.browser.current_url!r}")
    return upload_success

  def check_successful_interaction(self, checks: CheckInteraction) -> bool:
    """! Check that the page interaction is successful using one or more checks.
    @param    checks                   The types of interaction checks to use.
    @return   passes                   Boolean which is true if the interaction passes the checks.
    """
    passes = True
    if checks.file_name_in_page:
      passes = (passes and self.check_file_uploaded_name())
      print("CHECK: file_name_in_page: ", passes)

    if checks.file_on_server:
      passes = (passes and self.check_file_uploaded_is_on_server())
      print("CHECK: file_on_server: ", passes)

    if checks.screenshots_differ:
      passes = (passes and self.check_screenshots_differ())
      print("CHECK: screenshots_differ: ", passes)
    print()
    return passes

############################################################################

class InteractWith3DScene(InteractWithPage):
  """! Class for interacting with the 3d scene page. """

  def __init__(self, browser: Browser, interaction_params: InteractionParams=None):
    """! Initiate class.
    @param    browser                  Object wrapping the Selenium driver.
    @param    interaction_params       InteractionParams object.
    @return   None
    """
    InteractWithPage.__init__(self, browser, interaction_params)
    return

  def navigate_to_page(self, expected_path: str) -> bool:
    """! Place holder to satisfy the abstract method. """
    return False

  def get_3D_scene_screenshot(self) -> np.ndarray:
    """! Capture the rendered 3D canvas of the current scene.
    @return   screenshot               Numpy array of the canvas pixels.
    """
    navigate_directly_to_page(self.browser, f"/scene/detail/{TEST_SCENE_ID}/")
    # Same settle/render/capture sequence as check_screenshots_differ() so SSIM compares like with like.
    time.sleep(5)
    assert wait_for_3d_scene_rendered(self.browser), "3D canvas did not render for the baseline"
    return capture_3d_canvas(self.browser)

  def hide_stats(self) -> bool:
    """! Hides the stats graph so that the graph doesn't affect the MSE during screenshot tests.
    @return   bool                     Boolean representing success.
    """
    self.browser.execute_script("document.getElementsByClassName('stats')[0].style.display = 'none';")
    return True

  def hide_control_panels(self) -> bool:
    """! Hides the 3D scene and camera control panels.
    @return  panels_hidden_success     Boolean which is true if both panels are hidden.
    """
    WAIT_SEC = 1
    camera_3d_controls = self.browser.find_element(By.ID, "panel-3d-controls")
    scene_3d_controls = self.browser.find_element(By.ID, "scene-controls-3d")

    # Hide 3d panels
    self.browser.execute_script("arguments[0].style.display = 'none';", camera_3d_controls)
    self.browser.execute_script("arguments[0].style.display = 'none';", scene_3d_controls)
    time.sleep(WAIT_SEC)

    # Check if panels are hidden successfully
    if camera_3d_controls.is_displayed() or scene_3d_controls.is_displayed():
      return False

    return True

  def unhide_control_panels(self) -> bool:
    """! Unhides the 3D scene and camera control panels.
    @return   panels_displayed_success        Boolean representing success.
    """
    WAIT_SEC = 1
    camera_3d_controls = self.browser.find_element(By.ID, "panel-3d-controls")
    scene_3d_controls = self.browser.find_element(By.ID, "scene-controls-3d")

    #Unhide 3d panels
    time.sleep(WAIT_SEC)
    self.browser.execute_script("arguments[0].style.display = 'block';", camera_3d_controls)
    self.browser.execute_script("arguments[0].style.display = 'block';", scene_3d_controls)

    # Check if panels are unhidden successfully
    if not camera_3d_controls.is_displayed() or not scene_3d_controls.is_displayed():
      return False

    return True

class InteractWithSceneUpdate(InteractWithPage):
  """! Class for interacting with the scene update drawer. """

  def __init__(self, browser: Browser, interaction_params: InteractionParams=None):
    """! Initiate the class.
    @param    browser                  Object wrapping the Selenium driver.
    @param    interaction_params       InteractionParams object.
    @return   None
    """
    InteractWithPage.__init__(self, browser, interaction_params)
    return

  def navigate_to_page(self, expected_path: str) -> bool:
    """! Opens the scene edit drawer from the scenes home page.
    @param    expected_path            Unused (legacy Django update path).
    @return   bool                     Boolean representing success.
    """
    wait = WebDriverWait(self.browser, BROWSER_WAIT)
    click_nav_link(self.browser, "nav-scenes")
    wait.until(
      EC.element_to_be_clickable((By.ID, f"scene-edit-{TEST_SCENE_ID}"))
    ).click()
    wait.until(
      EC.visibility_of_element_located((By.ID, "ss-scene-manage-map-file"))
    )
    return True

  def upload_file(self) -> bool:
    """! Uploads a map file via the React scene edit drawer.
    @return   correct_address          True when the drawer opened and save clicked.
    """
    wait = WebDriverWait(self.browser, BROWSER_WAIT)
    correct_address = self.navigate_to_page(self.interaction_params.page_path)
    field_selector = self.interaction_params.field_selector or "#ss-scene-manage-map-file"
    wait.until(
      EC.presence_of_element_located((By.CSS_SELECTOR, field_selector))
    ).send_keys(self.interaction_params.file_path)
    submit_ss_drawer(self.browser)
    if correct_address:
      success_str = "Submitting upload {fname} succeeded: {fpath}".format(
        fname=self.interaction_params.field_name,
        fpath=self.interaction_params.file_path,
      )
      print(success_str)
    return correct_address

  def upload_scene_file(self, checks: CheckInteraction) -> bool:
    """! Upload a scene map file.
    @return   bool                     Boolean representing success.
    """
    upload_success = False
    correct_address = self.upload_file()
    if not correct_address:
      print(f"Scene update page not reached before upload; current_url={self.browser.current_url!r}")

    # Wait for the drawer save to complete and the Scenes home chrome to return.
    # 3D assets (.glb) can take longer to process server-side (mesh validation,
    # thumbnail generation) than flat image uploads, so allow more time here.
    redirected = selenium_wait_for_elements(self.browser, (By.ID, "new_scene"), 15)
    if not redirected:
      print(f"Timed out waiting for redirect after upload; current_url={self.browser.current_url!r}")
    successful_checks = self.check_successful_interaction(checks)
    if successful_checks and correct_address:
      upload_success = True
    return upload_success

  def upload_scene_3D_map(self, checks: CheckInteraction) -> bool:
    """! Upload a 3d scene map file.
    @return   bool                     Boolean representing success.
    """
    upload_checks = replace(checks, screenshots_differ=False)
    upload_success = self.upload_scene_file(upload_checks)
    assert upload_success, (
      f"3D map upload of {self.interaction_params.file_name!r} failed checks {upload_checks}; "
      f"stored_file_name={self.stored_file_name!r} current_url={self.browser.current_url!r}"
    )
    return upload_success
