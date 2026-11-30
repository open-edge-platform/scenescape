# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Asset3D.model_3d files are removed from media when cleared, replaced or deleted."""

import os
from unittest.mock import Mock

import pytest
from django.conf import settings as django_settings
from django.core.files.base import ContentFile
from django.db import transaction

from manager import models
from manager.models import Asset3D

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _isolated_media(monkeypatch, tmp_path, settings):
  settings.MEDIA_ROOT = str(tmp_path / "media")
  monkeypatch.setattr(models, "sendUpdateCommand", lambda *a, **k: None)


def _media_path(name):
  return os.path.join(django_settings.MEDIA_ROOT, name)


def _create_asset(name, filename):
  asset = Asset3D(name=name)
  asset.model_3d.save(filename, ContentFile(b"glb-bytes"), save=False)
  asset.save()
  return asset


def _submit_form_value(asset, value):
  """Apply a model_3d form value the way ModelForm does (False means Clear was ticked)."""
  Asset3D._meta.get_field("model_3d").save_form_data(asset, value)
  asset.save()


def test_clear_removes_model_file(django_capture_on_commit_callbacks):
  asset = _create_asset("box", "box.glb")
  old_path = _media_path(asset.model_3d.name)
  assert os.path.exists(old_path)

  with django_capture_on_commit_callbacks(execute=True):
    _submit_form_value(Asset3D.objects.get(pk=asset.pk), False)

  assert not os.path.exists(old_path)
  assert not Asset3D.objects.get(pk=asset.pk).model_3d


def test_reupload_after_clear_keeps_original_name(django_capture_on_commit_callbacks):
  asset = _create_asset("box", "box.glb")
  with django_capture_on_commit_callbacks(execute=True):
    _submit_form_value(Asset3D.objects.get(pk=asset.pk), False)

  with django_capture_on_commit_callbacks(execute=True):
    _submit_form_value(Asset3D.objects.get(pk=asset.pk), ContentFile(b"new", name="box.glb"))

  assert Asset3D.objects.get(pk=asset.pk).model_3d.name == "box.glb"


def test_replace_removes_previous_model_file(django_capture_on_commit_callbacks):
  asset = _create_asset("box", "box.glb")
  old_path = _media_path(asset.model_3d.name)

  with django_capture_on_commit_callbacks(execute=True):
    _submit_form_value(Asset3D.objects.get(pk=asset.pk), ContentFile(b"new", name="other.glb"))

  updated = Asset3D.objects.get(pk=asset.pk)
  assert not os.path.exists(old_path)
  assert os.path.exists(_media_path(updated.model_3d.name))


def test_save_without_file_change_keeps_model_file(django_capture_on_commit_callbacks):
  asset = _create_asset("box", "box.glb")
  path = _media_path(asset.model_3d.name)

  with django_capture_on_commit_callbacks(execute=True):
    reloaded = Asset3D.objects.get(pk=asset.pk)
    reloaded.scale = 2.0
    reloaded.save()

  assert os.path.exists(path)


def test_clear_keeps_file_still_referenced_by_another_asset(django_capture_on_commit_callbacks):
  asset = _create_asset("box", "box.glb")
  other = Asset3D.objects.create(name="box-copy", model_3d=asset.model_3d.name)
  path = _media_path(asset.model_3d.name)

  with django_capture_on_commit_callbacks(execute=True):
    _submit_form_value(Asset3D.objects.get(pk=asset.pk), False)

  assert os.path.exists(path)
  assert Asset3D.objects.get(pk=other.pk).model_3d.name == asset.model_3d.name


def test_clear_keeps_file_until_transaction_commits():
  asset = _create_asset("box", "box.glb")
  path = _media_path(asset.model_3d.name)

  _submit_form_value(Asset3D.objects.get(pk=asset.pk), False)

  assert os.path.exists(path)


def test_stale_metadata_save_keeps_replacement(django_capture_on_commit_callbacks):
  asset = _create_asset("box", "box.glb")
  stale = Asset3D.objects.get(pk=asset.pk)
  with django_capture_on_commit_callbacks(execute=True):
    _submit_form_value(asset, ContentFile(b"replacement", name="other.glb"))
  with django_capture_on_commit_callbacks(execute=True):
    stale.scale = 2.0
    stale.save()

  updated = Asset3D.objects.get(pk=asset.pk)
  assert updated.scale == 2.0
  assert updated.model_3d.name == "other.glb"
  with updated.model_3d.open() as model_file:
    assert model_file.read() == b"replacement"


def test_cleanup_failure_still_notifies(monkeypatch, django_capture_on_commit_callbacks, caplog):
  asset = _create_asset("box", "box.glb")
  notify = Mock()
  monkeypatch.setattr(models, "sendUpdateCommand", notify)
  monkeypatch.setattr(asset.model_3d.storage, "delete", Mock(side_effect=PermissionError("cleanup denied")))
  with django_capture_on_commit_callbacks(execute=True):
    _submit_form_value(asset, False)

  assert not Asset3D.objects.get(pk=asset.pk).model_3d
  notify.assert_called_once_with()
  assert "cleanup denied" in caplog.text


def test_delete_removes_only_last_reference(django_capture_on_commit_callbacks):
  asset = _create_asset("box", "box.glb")
  other = Asset3D.objects.create(name="box-copy", model_3d=asset.model_3d.name)
  path = _media_path(asset.model_3d.name)
  with django_capture_on_commit_callbacks(execute=True):
    asset.delete()
  assert os.path.exists(path)

  with django_capture_on_commit_callbacks(execute=True):
    other.delete()
    assert os.path.exists(path)
  assert not os.path.exists(path)


def test_rolled_back_delete_keeps_file(django_capture_on_commit_callbacks):
  asset = _create_asset("box", "box.glb")
  pk = asset.pk
  with django_capture_on_commit_callbacks(execute=True), transaction.atomic():
    asset.delete()
    transaction.set_rollback(True)

  restored = Asset3D.objects.get(pk=pk)
  assert os.path.exists(_media_path(restored.model_3d.name))
