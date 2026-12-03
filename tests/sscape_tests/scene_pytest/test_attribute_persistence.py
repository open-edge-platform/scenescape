#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import datetime
from types import SimpleNamespace

import pytest

from controller.moving_object import Chronoloc
from scene_common.geometry import Point, Rectangle

PLATE = 'ABC1234'
NEW_PLATE = 'XYZ9999'
PERSIST_CONFIG = {'car': [{'license_plate': 'text'}], 'person': ['gender']}
BOUNDS = Rectangle({'x': 0.0, 'y': 0.0, 'width': 1.0, 'height': 1.0})
CAMERA = SimpleNamespace(cameraID='cam-1')
WHEN = datetime.datetime.now(datetime.timezone.utc)


def plate_metadata(text=PLATE):
  return {'label': text, 'model_name': 'test-ocr', 'confidence': 0.9, 'text': text}


GENDER_METADATA = {'label': 'female', 'model_name': 'test-gender', 'confidence': 0.8}
COLOR_METADATA = {'label': 'red', 'model_name': 'test-color', 'confidence': 0.7}


def create(scene, category, metadata=None, object_id='obj-1'):
  """! Creates one object the way the Scene does for a detection, with its persist_attributes lookup."""
  info = {'id': object_id, 'category': category, 'confidence': 0.9,
          'bounding_box': {'x': 0.1, 'y': 0.2, 'width': 0.3, 'height': 0.4}}
  if metadata is not None:
    info['metadata'] = metadata
  [mobj] = scene.createMovingObjectsForDetection(category, [info], WHEN, CAMERA)
  mobj.location = [Chronoloc(Point(1.0, 1.0, 0.0), WHEN, BOUNDS)]
  return mobj


def persisted(mobj):
  return mobj.chain_data.persist if mobj.chain_data else {}


def follow(previous, current):
  """! Continues the track of previous with current, as the tracker does for a matched detection."""
  current.setPrevious(previous)
  return current


@pytest.fixture
def scene(scene_obj):
  scene_obj.persist_attributes = PERSIST_CONFIG
  return scene_obj


def test_unlisted_metadata_key_is_not_persisted(scene):
  car = create(scene, 'car', {'license_plate': plate_metadata(), 'color': COLOR_METADATA})

  assert persisted(car) == {'license_plate': {'text': PLATE}}


@pytest.mark.parametrize('persist_attributes, expected', [
  (PERSIST_CONFIG, {'license_plate': {'text': PLATE}}),
  ({}, {}),
], ids=['configured', 'empty'])
def test_attribute_survives_dropout_only_when_configured(scene, persist_attributes, expected):
  scene.persist_attributes = persist_attributes
  with_plate = create(scene, 'car', {'license_plate': plate_metadata()})
  without_plate = create(scene, 'car')

  assert persisted(follow(with_plate, without_plate)) == expected


@pytest.mark.parametrize('category, expected', [
  ('car', {'license_plate': {'text': PLATE}}),
  ('person', {'gender': GENDER_METADATA}),
], ids=['car-keeps-plate-only', 'person-keeps-gender-only'])
def test_attribute_configured_for_another_category_is_not_persisted(scene, category, expected):
  mobj = create(scene, category, {'license_plate': plate_metadata(), 'gender': GENDER_METADATA})

  assert persisted(mobj) == expected


def test_categories_in_one_scene_do_not_cross_pollinate(scene):
  car = create(scene, 'car', {'license_plate': plate_metadata()}, object_id='car-1')
  person = create(scene, 'person', {'gender': GENDER_METADATA}, object_id='person-1')
  car_after_dropout = follow(car, create(scene, 'car', object_id='car-1'))
  person_after_dropout = follow(person, create(scene, 'person', object_id='person-1'))

  assert persisted(car_after_dropout) == {'license_plate': {'text': PLATE}}
  assert persisted(person_after_dropout) == {'gender': GENDER_METADATA}


def test_category_without_persist_entry_persists_nothing(scene):
  bicycle = create(scene, 'bicycle', {
    'license_plate': plate_metadata(), 'gender': GENDER_METADATA, 'color': COLOR_METADATA})

  assert persisted(bicycle) == {}


def test_persisted_value_is_updated_by_a_newer_one_on_the_same_track(scene):
  first = create(scene, 'car', {'license_plate': plate_metadata(PLATE)})
  second = create(scene, 'car', {'license_plate': plate_metadata(NEW_PLATE)})

  assert persisted(follow(first, second)) == {'license_plate': {'text': NEW_PLATE}}
