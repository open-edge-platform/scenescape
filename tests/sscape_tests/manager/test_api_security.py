# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from unittest.mock import Mock, patch

import logging
import pytest
from rest_framework.test import APIRequestFactory, force_authenticate

from manager import api


@pytest.mark.django_db
@pytest.mark.parametrize("superuser", [False, True])
def test_pairing_qr_is_rendered_only_in_3d_for_superuser(superuser, settings):
  from django.contrib.auth.models import User
  from django.template.loader import render_to_string
  from django.test import RequestFactory
  from manager.models import Scene

  settings.ALLOWED_HOSTS = ["testserver"]
  user = User.objects.create_user("qr-user", is_staff=True, is_superuser=superuser)
  scene = Scene.objects.create(name="QR scene")
  request = RequestFactory().get("/")
  request.user = user
  context = {"scene": scene, "scenes": [scene], "user": user}
  page = render_to_string("scene/scene_detail.html", context, request=request)
  assert ('id="scene-qr-data"' in page) is superuser
  assert ('id="scene-qr-modal"' in page) is superuser
  assert ('js/scene-qr.js' in page) is superuser
  if superuser:
    assert "<svg" in page
    assert "s2://?" in page
  for template in ("sscape/index.html", "sscape/sceneDetail.html"):
    page = render_to_string(template, context, request=request)
    assert "scene-qr-button" not in page
    assert 'id="scene-qr-modal"' not in page


@pytest.mark.parametrize(
  ("remote_addr", "expected"),
  [
    ("127.0.0.1", True),
    ("::1", True),
    ("192.0.2.1", False),
    ("not-an-ip", False),
    (None, False),
  ],
)
def test_is_loopback_request(remote_addr, expected):
  request = APIRequestFactory().get(
    "/api/v1/health",
    **({"REMOTE_ADDR": remote_addr} if remote_addr else {}),
  )
  # handle the case where REMOTE_ADDR is not set in request.META
  if not remote_addr:
    request.META.pop("REMOTE_ADDR", None)

  assert api.is_loopback_request(request) is expected


@pytest.mark.parametrize("view_class", [api.ServiceHealth, api.DatabaseReady])
def test_internal_endpoints_reject_non_loopback_requests(view_class):
  request = APIRequestFactory().get(
    "/api/v1/health",
    REMOTE_ADDR="192.0.2.1",
  )

  with patch.object(view_class, "checkDatabase") as check_database:
    response = view_class.as_view()(request)

  assert response.status_code == 403
  check_database.assert_not_called()


def test_database_ready_allows_loopback_request():
  request = APIRequestFactory().get(
    "/api/v1/database-ready",
    REMOTE_ADDR="127.0.0.1",
  )
  database_status = Mock(is_ready=True)

  with patch.object(api.DatabaseReady, "checkDatabase", return_value=True), \
       patch.object(api.DatabaseStatus.objects, "first", return_value=database_status), \
       patch.object(api.User.objects, "count", return_value=1):
    response = api.DatabaseReady.as_view()(request)

  assert response.status_code == 200
  assert response.data == {"databaseReady": True}


def test_service_health_allows_loopback_request():
  request = APIRequestFactory().get(
    "/api/v1/health",
    REMOTE_ADDR="127.0.0.1",
  )
  database_status = Mock(is_ready=True)

  with patch.object(api.ServiceHealth, "checkDatabase", return_value=True), \
       patch.object(api.DatabaseStatus.objects, "first", return_value=database_status), \
       patch.object(api.User.objects, "count", return_value=1):
    response = api.ServiceHealth.as_view()(request)

  assert response.status_code == 200
  assert response.data["status"] == "healthy"


def test_aclcheck_unknown_user_log_is_formatted_and_sanitized():
  request = APIRequestFactory().post(
    "/api/v1/aclcheck",
    {"username": "evil\nINFO forged", "topic": "t", "acc": 1},
    format="json",
  )
  admin = Mock(is_superuser=True, is_authenticated=True)
  force_authenticate(request, user=admin)

  with patch.object(api.User.objects, "get", side_effect=api.User.DoesNotExist), \
       patch.object(api.log, "warning") as warning:
    response = api.ACLCheck.as_view()(request)

  assert response.status_code == 403
  message = warning.call_args.args[0]
  assert "%s" not in message
  assert "\n" not in message
  assert "evil" in message


def test_integrity_error_text_is_not_returned_to_clients_or_logged(caplog):
  request = APIRequestFactory().post("/api/v1/scene", {"name": "dup"}, format="json")
  force_authenticate(request, user=Mock(is_superuser=True, is_authenticated=True))
  serializer = Mock()
  serializer.is_valid.return_value = True
  # PostgreSQL puts the values of the failing row into the error detail
  serializer.save.side_effect = api.IntegrityError(
    "UNIQUE constraint failed: manager_scene.secret_column\nDETAIL: Failing row contains (hunter2-mqtt-password)")

  with patch.object(api, "get_class_and_serializer", return_value=(Mock(), Mock(return_value=serializer), "uid")), \
       caplog.at_level(logging.DEBUG):
    response = api.ManageThing.as_view()(request, "scene")

  assert response.status_code == 400
  assert "secret_column" not in str(response.data)
  assert "Integrity error while saving scene" in caplog.text
  assert "hunter2-mqtt-password" not in caplog.text and "secret_column" not in caplog.text
  assert all(record.exc_info is None for record in caplog.records)
