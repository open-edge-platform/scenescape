# SPDX-FileCopyrightText: (C) 2022 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

# Microservices needed for test:
#   * broker
#   * ntpserv
#   * pgserver
#   * scene (regulated topic)
#   * video
#   * web (REST)

import os
import time
import zipfile
import json
import pytest

from scene_common.mqtt import PubSub
from scene_common.rest_client import RESTClient

import tests.ui.common_ui_test_utils as common
from tests.ui import UserInterfaceTest

from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException
from tests.utils.spec import FuncTestSpec, AUTH_CONTROLLER
from tests.utils.profiles import FULL_STACK_WITH_VIDEO_AND_RETAIL

SCENESCAPE_SPEC = FuncTestSpec(
  profile=FULL_STACK_WITH_VIDEO_AND_RETAIL,
  auth=AUTH_CONTROLLER,
)

MAX_CONTROLLER_WAIT = 30  # seconds
TEST_WAIT_TIME = 10
TEST_NAME = "NEX-T13051"

SUCCESS = '0'
EMPTY_ZIP = '1'
INVALID_ZIP = '2'
SCENE_EXISTS = '3'
ORPHANED_CAMERA = '4'

class SceneImportTest(UserInterfaceTest):
  def __init__(self, testName, request, zipFile, expected, waitTime):
    super().__init__(testName, request, None)
    self.sceneName = self.params['scene']
    self.sceneUID = self.params['scene_id']
    self.waitTime = waitTime
    self.expected = expected
    self.errors = {
      EMPTY_ZIP: "No JSON file found",
      INVALID_ZIP: "Failed to parse JSON",
      SCENE_EXISTS: "A scene with the name '{}' already exists."
    }
    if self.expected != SUCCESS and self.expected != ORPHANED_CAMERA:
      print('expected error:', self.errors[self.expected])

    if self.expected == EMPTY_ZIP:
      self.createEmptyZip()
    else:
      self.zipFile = os.path.join(common.TEST_MEDIA_PATH, zipFile)

    print(self.zipFile)
    self.pubsub = PubSub(
      self.params['auth'],
      None,
      self.params['rootcert'],
      self.params['broker_url'],
      int(self.params['broker_port'])
    )
    self.rest = RESTClient(self.params['resturl'], rootcert=self.params['rootcert'])
    assert self.rest.authenticate(self.params['user'], self.params['password'])

    if self.expected == SUCCESS or self.expected == SCENE_EXISTS or self.expected == ORPHANED_CAMERA:
      self.sceneData = self.readJSONFromZip()
    self.pubsub.connect()
    self.pubsub.loopStart()
    return

  def createEmptyZip(self):
    self.zipFile = os.path.join(common.TEST_MEDIA_PATH, "Empty.zip")
    with zipfile.ZipFile(self.zipFile, 'w') as zf:
      pass
    return

  def getThingTabCount(self, thing):
    count_element = self.findElement(
      self.By.CSS_SELECTOR, f"#ss-tab-{thing} .ss-tabs-count"
    )
    return int(count_element.text.strip())

  def closeImportDialog(self):
    """Dismiss the import ConfirmDialog if it is still on screen."""
    cancels = self.browser.find_elements(
      self.By.CSS_SELECTOR, ".ss-confirm-footer .ss-btn--secondary"
    )
    if cancels:
      cancels[0].click()
      WebDriverWait(self.browser, self.waitTime).until(
        EC.invisibility_of_element_located((self.By.CSS_SELECTOR, ".ss-confirm"))
      )
    return

  def importScene(self):
    # A dialog left open from a previous failed import would eat this click.
    self.closeImportDialog()
    importSceneButton = self.findElement(self.By.ID, "import-scene")
    importSceneButton.click()
    time.sleep(self.waitTime)
    self.findElement(self.By.ID, "ss-scene-import-file").send_keys(self.zipFile)
    # Import is a ConfirmDialog, not a form page: confirm is the primary button.
    self.findElement(
      self.By.CSS_SELECTOR, ".ss-confirm-footer .ss-btn--primary"
    ).click()
    return

  def readJSONFromZip(self):
    with zipfile.ZipFile(self.zipFile, 'r') as zip_ref:
      json_files = [f for f in zip_ref.namelist() if f.endswith('.json')]
      if not json_files:
        raise ValueError(f"No JSON file found inside {self.zipFile}")
      with zip_ref.open(json_files[0]) as json_file:
        return json.load(json_file)

  def tolerant_dict_equivalence(self, dict1, dict2, tol=1e-9):
    # Numeric comparison (int or float) with tolerance
    if isinstance(dict1, (int, float)) and isinstance(dict2, (int, float)):
      return float(dict1) == pytest.approx(float(dict2), abs=tol)

    # Dict comparison: subset-based (dict2 keys must match in dict1)
    if isinstance(dict1, dict) and isinstance(dict2, dict):
      for key in dict2:
        if key not in dict1:
          return False
        if not self.tolerant_dict_equivalence(dict1[key], dict2[key], tol):
          return False
      return True

    # List comparison
    if isinstance(dict1, (list, tuple)) and isinstance(dict2, (list, tuple)):
      if len(dict1) != len(dict2):
        return False
      for v1, v2 in zip(dict1, dict2):
        if not self.tolerant_dict_equivalence(v1, v2, tol):
          return False
      return True

    # Fallback strict equality
    return dict1 == dict2

  def validate_scene(self, scene):
    for cam in scene.get('cameras', []):
      res = self.rest.getCamera(cam['uid'])
      cam.pop('scene', None)
      cam.pop('distortion', None)
      res.pop('scene', None)
      assert self.tolerant_dict_equivalence(res, cam), f"Camera mismatch: {res} != {cam}"

    for tripwire in scene.get('tripwires', []):
      results = self.rest.getTripwires({'name': tripwire['name']}).get('results', [])
      if not results:
        raise ValueError(f"No tripwire found for tripwire {tripwire['name']}")
      res = results[0]
      for k in ('uid', 'scene'):
        res.pop(k, None)
        tripwire.pop(k, None)
      assert self.tolerant_dict_equivalence(res, tripwire), f"Tripwire mismatch: {res} != {tripwire}"

    for region in scene.get('regions', []):
      results = self.rest.getRegions({'name': region['name']}).get('results', [])
      if not results:
        raise ValueError(f"No region found for region {region['name']}")
      res = results[0]
      for k in ('uid', 'scene'):
        res.pop(k, None)
        region.pop(k, None)
      assert self.tolerant_dict_equivalence(res, region), f"Region mismatch: {res} != {region}"

    for sensor in scene.get('sensors', []):
      results = self.rest.getSensors({'name': sensor['name']}).get('results', [])
      if not results:
        raise ValueError(f"No sensor found for sensor {sensor['name']}")
      res = results[0]
      for k in ('uid', 'scene'):
        res.pop(k, None)
        sensor.pop(k, None)
      assert self.tolerant_dict_equivalence(res, sensor), f"Sensor mismatch: {res} != {sensor}"

    for child in scene.get('children', []):
      results = self.rest.getScenes({'name': child['name']}).get('results', [])
      res_meta = dict(results[0])
      child_meta = dict(child)

      # Ignore volatile keys
      for k in ('uid', 'map', 'parent', 'map_processed'):
        res_meta.pop(k, None)
        child_meta.pop(k, None)

      # Remove nested collections from metadata comparison
      for k in ('cameras', 'sensors', 'tripwires', 'regions'):
        res_meta.pop(k, None)
        child_meta.pop(k, None)

      assert self.tolerant_dict_equivalence(res_meta, child_meta), \
        f"Child scene metadata mismatch: {res_meta} != {child_meta}"

      # Validate nested components recursively
      self.validate_scene(child)

  def checkForMalfunctions(self, result_recorder):
    try:
      waitTopic = PubSub.formatTopic(PubSub.DATA_CAMERA, camera_id="+")
      assert self.waitForTopic(waitTopic, MAX_CONTROLLER_WAIT), "Video Analytics not ready"

      waitTopic = PubSub.formatTopic(PubSub.DATA_REGULATED, scene_id=self.sceneUID)
      assert self.waitForTopic(waitTopic, MAX_CONTROLLER_WAIT), "Loading schema file.."

      assert self.login()

      if self.expected == SCENE_EXISTS:
        # Ensure the scene exists before testing the duplicate-import error.
        # A prior test may have removed it.
        self.importScene()
        time.sleep(self.waitTime)
        assert self.navigateDirectlyToPage("/")

      self.importScene()
      time.sleep(self.waitTime)
      if self.expected == SCENE_EXISTS or self.expected == EMPTY_ZIP or self.expected == INVALID_ZIP:
        errorMessage = self.errors[self.expected]

        if self.expected == SCENE_EXISTS:
          errorMessage = errorMessage.format(self.sceneData['name'])

        errors_list = self.findElement(self.By.CSS_SELECTOR, ".ss-confirm-error")
        assert errors_list
        print("Errors detected")
        print(errors_list.text.strip())
        assert errorMessage in errors_list.text.strip()
        # The dialog stays open on failure; close it so later nav clicks land.
        self.closeImportDialog()

      if self.expected == ORPHANED_CAMERA:
        common.delete_scene(self.browser, self.sceneData['name'])
        time.sleep(self.waitTime)
        self.importScene()

        popUps =  len(self.sceneData.get('cameras', [])) + len(self.sceneData.get('sensors', []))
        for i in range(popUps):
          try:
            WebDriverWait(self.browser, self.waitTime).until(EC.alert_is_present())
            alert = self.browser.switch_to.alert
            print(f"Alert {i+1} text:", alert.text)
            alert.accept()
          except TimeoutException:
            print(f"No alert {i+1} appeared within {self.waitTime} seconds.")
            break

        cameras = len(self.sceneData.get('cameras', []))
        sensors = len(self.sceneData.get('sensors', []))
        assert self.navigateToScene(self.sceneData['name'])
        cameraCount = self.getThingTabCount("cameras")
        sensorCount = self.getThingTabCount("sensors")
        assert cameras == cameraCount
        assert sensors == sensorCount

      if self.expected == SUCCESS:
        print("No errors detected")
        print('navigating to: ', self.sceneData['name'])
        assert self.navigateToScene(self.sceneData['name'])
        cameras = len(self.sceneData.get('cameras', []))
        tripwires = len(self.sceneData.get('tripwires', []))
        regions = len(self.sceneData.get('regions', []))
        sensors = len(self.sceneData.get('sensors', []))
        children = len(self.sceneData.get('children', []))

        cameraCount = self.getThingTabCount("cameras")
        tripwireCount = self.getThingTabCount("tripwires")
        regionCount = self.getThingTabCount("regions")
        sensorCount = self.getThingTabCount("sensors")
        childrenCount = self.getThingTabCount("children")

        assert cameras == cameraCount
        assert tripwires == tripwireCount
        assert regions == regionCount
        assert sensors == sensorCount
        assert children == childrenCount

        self.validate_scene(self.sceneData)

      result_recorder.success()

    finally:
      if self.expected == EMPTY_ZIP:
        if os.path.exists(self.zipFile):
          os.remove(self.zipFile)
    return

@pytest.mark.test_name("NEX-T13051")
@pytest.mark.parametrize(
  "zipFile, expected, waitTime",
  [
    ("Retail-import.zip", SUCCESS, TEST_WAIT_TIME), # Standard scene with tripwire, sensor, region and cameras
    ("Empty.zip", EMPTY_ZIP, TEST_WAIT_TIME), # Empty zip file
    ("Retail-import.zip", SCENE_EXISTS, TEST_WAIT_TIME), # Duplicate scene
    ("Parent.zip", SUCCESS, TEST_WAIT_TIME), # Local scene hierarchy
    ("Invalid.zip", INVALID_ZIP, TEST_WAIT_TIME), # Malformed JSON
    ("Retail-import.zip", ORPHANED_CAMERA, TEST_WAIT_TIME), # Orphaned cameras and sensor
    ("Intersection-Demo.zip", SUCCESS, TEST_WAIT_TIME * 6) # Intersection demo
  ]
)
def test_scene_import(scenescape_env, request, result_recorder, zipFile, expected, waitTime):
  """! Imports a scene archive via the UI and verifies the outcome.
  Successful imports must recreate every camera, tripwire, region, sensor and child
  scene from the archive; invalid, empty or duplicate archives must show the matching error.
  @param    scenescape_env          Fixture providing the running SceneScape stack.
  @param    request                 Pytest request providing the test parameters.
  @param    result_recorder         Fixture recording the test result.
  @param    zipFile                 Archive under tests/ui/test_media to import.
  @param    expected                Expected outcome code (SUCCESS, EMPTY_ZIP, ...).
  @param    waitTime                Seconds to wait for UI actions to settle.
  """
  test = SceneImportTest(TEST_NAME, request, zipFile, expected, waitTime)
  try:
    test.checkForMalfunctions(result_recorder)
  finally:
    browser = getattr(test, "browser", None)
    if browser is not None:
      browser.quit()
