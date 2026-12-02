#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2022 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from tests.functional import FunctionalTest
from http import HTTPStatus
from scene_common.rest_client import RESTClient
from tests.functional.rest_test_cases import testCases
import string
import random
import os
import uuid
from tests.utils.spec import FuncTestSpec, AUTH_CONTROLLER
from tests.utils.profiles import FULL_STACK
from tests.utils.log import get_logger
import pytest
log = get_logger(__name__)


SCENESCAPE_SPEC = FuncTestSpec(
  profile=FULL_STACK,
  auth=AUTH_CONTROLLER,
)

TEST_NAME = 'NEX-T10464'

class TestAPI(FunctionalTest):
  def __init__(self, testName, request, recordXMLAttribute):
    super().__init__(testName, request, recordXMLAttribute)
    self.sceneName = self.params['scene']
    self.sceneID = None
    self.allThings = None
    self.nameField = 'name'
    self.uidField = 'uid'
    self.rest = RESTClient(self.params['resturl'], rootcert=self.params['rootcert'])
    assert self.rest.authenticate(self.params['user'], self.params['password'])
    return

  def verifyData(self, actualData, expectedData):
    toList = ['points', 'center']
    if 'marker_id' not in actualData:
      actualData.pop('uid')
    actualData.pop('scene', None)
    expectedData.pop('scene', None)
    expectedData.pop('transform_type', None)
    if 'center' in actualData or 'points' in actualData:
      actualData.pop('translation', None)
    expectedData.pop('password', None)  # API should not return password
    if 'username' in expectedData:  # Don't check for name if username exists
      expectedData.pop('name', None)

    expectedKeys = expectedData.keys()
    keysMatched = 0
    for key in expectedKeys:
      if key not in actualData:
        if key == 'scale' and actualData.get('transform_type') in ('euler', 'quaternion'):
          transforms = actualData.get('transforms') or []
          if len(transforms) >= 9:
            actualData[key] = transforms[-3:]
        if key not in actualData:
          break
      if key == 'rotation' or key == 'scale':
        actualData[key] = [round(val) for val in actualData[key]]
      if key in toList:
        newPoints = []
        for point in actualData[key]:
          if type(point) is list:
            newPoints.append(tuple(point))
          else:
            newPoints.append(point)
        actualData[key] = tuple(newPoints)
      if actualData[key] == expectedData[key]:
        keysMatched += 1
    log.info(f"actual: {actualData}")
    log.info(f"expected: {expectedData}")
    return keysMatched == len(expectedKeys)

  def getMethod(self, thingName):
    method = None
    try:
      method = getattr(self.rest, thingName)
    except AttributeError:
      raise NotImplementedError('method does not exist')
    return method

  def randomString(self, thingNames):
    randString = None
    while True:
      randString = ''.join(random.choice(string.ascii_letters) \
         for _ in range(random.choice(range(1, 10))))
      if randString not in thingNames:
        break
    return randString

  def prepareScene(self):
    res = self.rest.createScene({'name': self.sceneName})
    assert res, (res.statusCode, res.errors)
    self.sceneID = res['uid']
    assert self.sceneID
    return

  def createThing(self, thing, testCases, scene):
    create = self.getMethod('create{}'.format(thing))
    for test in testCases:
      data = test[0]
      expectedCode = test[1]
      if scene:
        data['scene'] = self.sceneID
      res = create(data)
      if expectedCode == HTTPStatus.CREATED:
        assert res.statusCode == HTTPStatus.CREATED, (res.statusCode, res.errors)
      if expectedCode == HTTPStatus.BAD_REQUEST:
        assert res.statusCode == HTTPStatus.BAD_REQUEST
    return

  def generateUniqueUID(self, thing):
    return str(uuid.uuid4())

  def updateThing(self, thing, testCases, scene):
    create = self.getMethod('create{}'.format(thing))
    update = self.getMethod('update{}'.format(thing))
    for test in testCases:
      uid = None
      data = test[0]
      expectedCode = test[1]
      if expectedCode == HTTPStatus.OK:
        createData = data.copy()
        createData['name'] = 'test_{}'.format(thing)
        if 'sensor_id' in createData:
          createData['sensor_id'] = createData['name']
        elif 'username' in createData:
          createData['username'] = createData['name']
          if 'password' not in createData:
            createData['password'] = 'test_password'
        elif 'marker_id' in createData:
          createData['marker_id'] = createData['name']
        if scene:
          createData['scene'] = self.sceneID
        res = create(createData)
        assert res
        log.info(f"CREATED {res}")
        uid = res[self.uidField]
      if 'uid' in data:
        uid = self.generateUniqueUID(thing)
      res = update(uid, data)
      assert res.statusCode == expectedCode, (res.statusCode, expectedCode, uid, data)
    return

  def verifyCreate(self, thing, testCases):
    getThings = self.getMethod('get{}s'.format(thing))
    for test in testCases:
      expectedCode = test[1]
      data = test[0]
      if expectedCode == HTTPStatus.CREATED:
        if thing == 'CalibrationMarker':
          result = self.rest.getCalibrationMarker(data[self.nameField])
          assert result.statusCode == HTTPStatus.OK, (
            result.statusCode, result.errors, thing, data[self.nameField])
          assert self.verifyData(result, data)
          continue
        res = getThings({self.nameField: data[self.nameField]})
        if len(res['results']) > 0:
          thing = res['results'][0]
          expectedCode = HTTPStatus.OK
          assert self.verifyData(thing, data)
    return

  def verifyGetAll(self, thing, testCases):
    getThings = self.getMethod('get{}s'.format(thing))
    self.thingNames = []
    self.thingUIDs = []
    ownThings = None

    for test in testCases:
      expectedCode = test[1]
      nameFilter = test[0]
      if thing == 'CalibrationMarker':
        nameFilter = {'scene': self.sceneID}
      if expectedCode == HTTPStatus.OK:
        res = getThings(nameFilter)
        assert res['results']
        self.allThings = res['results']
        if nameFilter and ownThings is None:
          ownThings = res['results']
    # Unfiltered lists include seeded data (e.g. the admin user) that must never be deleted.
    assert ownThings, f"No {thing} created by this test was listed"
    for thing in ownThings:
      self.thingNames.append(thing[self.nameField])
      self.thingUIDs.append(thing[self.uidField])
    return

  def verifyUpdate(self, thing, testCases):
    getThings = self.getMethod('get{}s'.format(thing))
    for test in testCases:
      expectedCode = test[1]
      data = test[0]
      if expectedCode == HTTPStatus.OK:
        if thing == 'CalibrationMarker':
          result = self.rest.getCalibrationMarker(data[self.nameField])
          assert result.statusCode == HTTPStatus.OK, (
            result.statusCode, result.errors, thing, data[self.nameField])
          assert self.verifyData(result, data)
          continue
        res = getThings({self.nameField: data[self.nameField]})
        if len(res['results']) > 0:
          thing = res['results'][0]
          expectedCode = HTTPStatus.OK
          assert self.verifyData(thing, data)
    return

  def verifyGetDelete(self, thing, method='delete'):
    getDelete = self.getMethod('{}{}'.format(method, thing))
    testCases = [HTTPStatus.OK, HTTPStatus.NOT_FOUND]

    for expectedCode in testCases:
      if expectedCode == HTTPStatus.NOT_FOUND:
        uid = self.generateUniqueUID(thing)
      else:
        uid = self.thingUIDs[0]
      res = getDelete(uid)
      assert res.statusCode == expectedCode, \
        (res.statusCode, expectedCode, thing, uid)

    if method == 'delete':
      uid = self.thingUIDs[0]
      res = getDelete(uid)
      assert res == {}
      assert res.statusCode == HTTPStatus.NOT_FOUND
    return

  def verifyAPI(self, thing, testCases):
    log.info("")
    if thing == 'User':
      self.nameField = 'username'
      self.uidField = 'username'
    if thing == 'CalibrationMarker':
      self.nameField = 'marker_id'
      self.uidField = 'marker_id'
    if self.sceneID is None:
      self.prepareScene()
    log.info(f"Running create{thing} test..")
    self.createThing(thing, testCases['create'], testCases['scene'])
    log.info(f"Running update{thing} test..")
    self.updateThing(thing, testCases['update'], testCases['scene'])
    log.info("")
    log.info(f"verifying create{thing} test..")
    self.verifyCreate(thing, testCases['create'])
    log.info(f"verifying update{thing} test..")
    self.verifyUpdate(thing, testCases['update'])
    log.info(f"verifying get{thing}s test..")
    self.verifyGetAll(thing, testCases['getAll'])
    log.info(f"verifying get{thing} test..")
    self.verifyGetDelete(thing, 'get')
    log.info(f"verifying delete{thing} test..")
    self.verifyGetDelete(thing, 'delete')
    return

  def verifyThings(self):
    for thing in testCases:
      self.verifyAPI(thing, testCases[thing])
    return

@pytest.mark.test_name("NEX-T10464")
def test_api(scenescape_env, demo_scene, request, record_xml_attribute, result_recorder):
  test = TestAPI(TEST_NAME, request, record_xml_attribute)
  test.sceneName = 'test_scene_1'
  test.verifyThings()
  result_recorder.success()
  return

def main():
  return test_api(None, None)

if __name__ == '__main__':
  os._exit(main() or 0)
