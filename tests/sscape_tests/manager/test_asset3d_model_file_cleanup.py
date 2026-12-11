# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Asset3D.model_3d files are removed from media when cleared, replaced or deleted."""

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

import pytest
from django.conf import settings as django_settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import OperationalError, connection, transaction
from rest_framework.test import APIClient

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


@pytest.mark.django_db(transaction=True)
def test_asset_api_model_file_lifecycle(admin_user, repo_root):
  """API writes must release old storage names when the request commits."""
  client = APIClient()
  client.force_authenticate(admin_user)
  glb = (Path(repo_root) / 'tests/ui/test_media/box.glb').read_bytes()
  def upload(name):
    return SimpleUploadedFile(name, glb, content_type='model/gltf-binary')

  collection = '/api/v1/asset'
  created = client.post(collection, {'name': 'box', 'model_3d': upload('box.glb')}, format='multipart')
  assert created.status_code == 201, created.content
  detail = f"{collection}/{created.json()['uid']}"
  original = Path(_media_path('box.glb'))
  assert original.read_bytes() == glb

  cleared = client.put(detail, {'name': 'box', 'model_3d': None}, format='json')
  assert cleared.status_code == 200, cleared.content
  assert not original.exists()

  for filename in ('box.glb', 'replacement.glb'):
    updated = client.put(detail, {'name': 'box', 'model_3d': upload(filename)}, format='multipart')
    assert updated.status_code == 200, updated.content
    stored = client.get(detail)
    assert stored.status_code == 200, stored.content
    assert stored.json()['model_3d'].endswith('/' + filename)
    assert Path(_media_path(filename)).read_bytes() == glb
  assert not original.exists()

  deleted = client.delete(detail)
  assert deleted.status_code == 200, deleted.content
  assert not Path(_media_path('replacement.glb')).exists()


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


@pytest.mark.parametrize("replacement_name", [None, "other.glb"], ids=["clear", "replace"])
def test_rolled_back_file_change_keeps_original(replacement_name, django_capture_on_commit_callbacks):
  asset = _create_asset("box", "box.glb")
  value = ContentFile(b"replacement", name=replacement_name) if replacement_name else False
  with django_capture_on_commit_callbacks(execute=True), transaction.atomic():
    _submit_form_value(asset, value)
    asset.refresh_from_db()
    assert (asset.model_3d.name or None) == replacement_name
    transaction.set_rollback(True)

  asset.refresh_from_db()
  assert asset.model_3d.name == "box.glb"
  with asset.model_3d.open() as original:
    assert original.read() == b"glb-bytes"


def test_rolled_back_delete_keeps_file(django_capture_on_commit_callbacks):
  asset = _create_asset("box", "box.glb")
  pk = asset.pk
  with django_capture_on_commit_callbacks(execute=True), transaction.atomic():
    asset.delete()
    transaction.set_rollback(True)

  restored = Asset3D.objects.get(pk=pk)
  assert os.path.exists(_media_path(restored.model_3d.name))


def test_queryset_delete_reclaims_only_unshared_files(monkeypatch, django_capture_on_commit_callbacks):
  unique = _create_asset("unique", "unique.glb")
  shared = _create_asset("shared", "shared.glb")
  survivor = Asset3D.objects.create(name="survivor", model_3d=shared.model_3d.name)
  Asset3D.objects.create(name="duplicate", model_3d=unique.model_3d.name)
  notify = Mock()
  monkeypatch.setattr(models, "sendUpdateCommand", notify)
  with django_capture_on_commit_callbacks(execute=True) as callbacks:
    Asset3D.objects.filter(name__in=["unique", "shared", "duplicate"]).delete()
    assert os.path.exists(unique.model_3d.path)
    assert os.path.exists(shared.model_3d.path)
    notify.assert_not_called()

  assert not os.path.exists(unique.model_3d.path)
  assert os.path.exists(Asset3D.objects.get(pk=survivor.pk).model_3d.path)
  notify.assert_called_once_with()
  assert len(callbacks) == 2


def test_bulk_upsert_cannot_clear_file_but_can_update_metadata():
  asset = _create_asset('box', 'box.glb')
  incoming = Asset3D(name=asset.name, scale=2.0)
  target = ['name'] if connection.features.supports_update_conflicts_with_target else None
  with pytest.raises(ValueError, match=r'Use Asset3D\.save\(\)'):
    Asset3D.objects.bulk_create([incoming], update_conflicts=True,
                                update_fields=['model_3d'], unique_fields=target)
  Asset3D.objects.bulk_create([incoming], update_conflicts=True,
                              update_fields=['scale'], unique_fields=target)
  asset.refresh_from_db()
  assert asset.scale == 2.0
  assert asset.model_3d.name == 'box.glb'
  assert asset.model_3d.storage.exists('box.glb')


def test_bulk_update_cannot_attach_file_but_can_update_metadata():
  asset = _create_asset('box', 'box.glb')
  asset.model_3d = 'missing.glb'
  asset.scale = 2.0
  with pytest.raises(ValueError, match=r'Use Asset3D\.save\(\)'), transaction.atomic():
    Asset3D.objects.bulk_update([asset], ['model_3d'])
  Asset3D.objects.bulk_update([asset], ['scale'])
  asset.refresh_from_db()
  assert asset.scale == 2.0
  assert asset.model_3d.name == 'box.glb'
  assert asset.model_3d.storage.exists('box.glb')


def test_cannot_attach_file_after_cleanup(django_capture_on_commit_callbacks):
  asset = _create_asset("box", "box.glb")
  filename = asset.model_3d.name
  with django_capture_on_commit_callbacks(execute=True):
    asset.delete()

  with pytest.raises(ValidationError):
    Asset3D.objects.create(name="late", model_3d=filename)
  assert not Asset3D.objects.filter(name="late").exists()


def test_first_asset_write_can_retry_after_rollback():
  models.AssetFileLock.objects.all().delete()
  with transaction.atomic():
    Asset3D.objects.create(name="first")
    assert models.AssetFileLock.objects.filter(pk=1).exists()
    transaction.set_rollback(True)

  assert not models.AssetFileLock.objects.exists()
  Asset3D.objects.create(name="first")
  Asset3D.objects.create(name="second")
  assert list(models.AssetFileLock.objects.values_list('pk', flat=True)) == [1]


@pytest.mark.django_db(transaction=True)
def test_writer_cannot_attach_between_reference_check_and_delete(monkeypatch):
  asset = _create_asset("box", "box.glb")
  storage = asset.model_3d.storage
  delete_file = storage.delete
  blocked = []

  def attach(name):
    try:
      with connection.cursor() as cursor:
        if connection.vendor == 'postgresql':
          cursor.execute("SET lock_timeout = '300ms'")
        elif connection.vendor == 'mysql':
          cursor.execute('SET SESSION innodb_lock_wait_timeout = 1')
        else:
          cursor.execute('PRAGMA busy_timeout = 300')
      Asset3D.objects.create(name="concurrent", model_3d=name)
    except OperationalError as error:
      blocked.append(str(error).lower())
    finally:
      connection.close()

  def delete_while_writer_contends(name):
    with ThreadPoolExecutor(max_workers=1) as pool:
      pool.submit(attach, name).result(timeout=10)
    delete_file(name)

  monkeypatch.setattr(storage, "delete", delete_while_writer_contends)
  asset.delete()

  assert len(blocked) == 1 and 'lock' in blocked[0]
  assert not Asset3D.objects.filter(name="concurrent").exists()
  assert not storage.exists("box.glb")
