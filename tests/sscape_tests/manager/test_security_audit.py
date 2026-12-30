# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import logging
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.auth import authenticate
from django.contrib.auth.models import User
from django.db import connection, transaction
from django.test import Client, RequestFactory
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate

from manager import api, security_audit
from manager.models import Scene


@pytest.fixture(autouse=True)
def propagateSecurityLog(monkeypatch):
  """The security logger does not propagate; let caplog see it."""
  monkeypatch.setattr(logging.getLogger('security'), 'propagate', True)


def test_security_logger_configured(settings):
  assert 'security' in settings.LOGGING['loggers']
  assert settings.REST_FRAMEWORK['EXCEPTION_HANDLER'] == 'manager.security_audit.exceptionHandler'


def test_unexpected_error_returns_generic_body_and_logs_detail(caplog):
  request = APIRequestFactory().get("/api/v1/scenes")
  try:
    raise RuntimeError("secret internal detail")
  except RuntimeError as exc:
    with caplog.at_level(logging.ERROR, logger='security'):
      response = security_audit.exceptionHandler(exc, {'request': request})
  assert response.status_code == 500
  assert set(response.data) == {'error', 'correlation_id'}
  assert "secret internal detail" not in str(response.data)
  assert response.data['correlation_id'] in caplog.text
  assert "secret internal detail" in caplog.text


def test_drf_client_errors_are_preserved():
  response = security_audit.exceptionHandler(ValidationError({"name": ["bad"]}), {})
  assert response.status_code == 400
  assert response.data == {"name": ["bad"]}


def test_denied_access_is_logged(caplog):
  request = APIRequestFactory().get("/api/v1/scenes")
  with caplog.at_level(logging.WARNING, logger='security'):
    response = security_audit.exceptionHandler(PermissionDenied(), {'request': request})
  assert response.status_code == 403
  assert "access denied" in caplog.text


def test_audit_log_never_fails_for_users_without_get_username(caplog):
  # Authenticated stand-ins (as used by other tests) may carry no Django User API
  request = APIRequestFactory().get("/api/v1/scenes")
  request.user = SimpleNamespace(is_authenticated=True, username="stand-in")
  with caplog.at_level(logging.WARNING, logger='security'):
    assert security_audit.actingUser(request) == "stand-in"
    response = security_audit.exceptionHandler(PermissionDenied(), {'request': request})
  assert response.status_code == 403
  assert "user=stand-in" in caplog.text
  request.user = SimpleNamespace(is_authenticated=True)
  assert security_audit.actingUser(request) == "unknown"

@pytest.mark.django_db
def test_login_events_are_logged_without_password(caplog):
  User.objects.create_user("alice", password="correct-horse")
  request = RequestFactory().post("/sign_in")
  with caplog.at_level(logging.INFO, logger='security'):
    assert authenticate(request, username="alice\nforged", password="hunter2-wrong") is None
  assert "Login failed user=alice_forged" in caplog.text
  assert "hunter2-wrong" not in caplog.text

  caplog.clear()
  client = Client()
  with caplog.at_level(logging.INFO, logger='security'):
    client.force_login(User.objects.get(username="alice"))
    client.logout()
  assert "Login succeeded user=alice" in caplog.text
  assert "Logout user=alice" in caplog.text


@pytest.mark.django_db
def test_rest_mutations_log_acting_user(caplog, django_capture_on_commit_callbacks):
  admin = User.objects.create_superuser("rest-admin", password="x")
  factory = APIRequestFactory()
  view = api.ManageThing.as_view()
  with caplog.at_level(logging.INFO, logger='security'):
    request = factory.post("/api/v1/scene", {"name": "audited"}, format="json")
    force_authenticate(request, user=admin)
    with django_capture_on_commit_callbacks() as callbacks:
      response = view(request, "scene")
    assert response.status_code == 201
    assert "REST created" not in caplog.text  # nothing is recorded before the commit
    for callback in callbacks:
      callback()
    uid = str(response.data["uid"])
    assert "REST created scene" in caplog.text and "by user=rest-admin" in caplog.text

    caplog.clear()
    request = factory.delete(f"/api/v1/scene/{uid}")
    force_authenticate(request, user=admin)
    with django_capture_on_commit_callbacks(execute=True):
      assert view(request, "scene", uid).status_code == 200
    assert "REST deleted scene" in caplog.text and "by user=rest-admin" in caplog.text


@pytest.mark.django_db(transaction=True)
def test_unexpected_error_rolls_back_the_requests_writes(caplog):
  admin = User.objects.create_superuser("rollback-admin", "a@example.com", "Str0ng-Pass#word1")
  client = APIClient()
  client.force_authenticate(user=admin)
  # The scene is saved, then something that is not a database error fails: the 500 response
  # replaces the exception, so the handler itself has to mark the transaction for rollback.
  # Production runs with ATOMIC_REQUESTS; the unit test settings do not.
  with patch.dict(connection.settings_dict, {'ATOMIC_REQUESTS': True}), \
       patch.object(api, "Response", side_effect=RuntimeError("boom after save")), \
       caplog.at_level(logging.INFO, logger='security'):
    response = client.post("/api/v1/scene", {"name": "must-not-persist"}, format="json")
  assert response.status_code == 500
  assert response.json()["error"] == "Internal server error"
  assert not Scene.objects.filter(name="must-not-persist").exists()
  assert "REST created" not in caplog.text


def test_error_handler_survives_a_failing_user_lookup(caplog):
  class UnauthenticatableRequest:
    META = {"REMOTE_ADDR": "10.0.0.1"}
    path = "/api/v1/scene"
    method = "POST"

    @property
    def user(self):
      raise RuntimeError("authentication hit a database error")

  assert security_audit.actingUser(UnauthenticatableRequest()) == "unknown"
  with caplog.at_level(logging.ERROR, logger='security'):
    response = security_audit.exceptionHandler(ValueError("unrelated"), {'request': UnauthenticatableRequest()})
  assert response.status_code == 500
  assert response.data["correlation_id"] in caplog.text and "user=unknown" in caplog.text


@pytest.mark.django_db
def test_successful_token_issue_is_audited_without_creating_a_session(caplog, django_capture_on_commit_callbacks):
  user = User.objects.create_user("token-user", "t@example.com", "Str0ng-Pass#word1")
  client = APIClient()
  with caplog.at_level(logging.INFO, logger='security'), django_capture_on_commit_callbacks(execute=True):
    ok = client.post("/api/v1/auth", {"username": "token-user", "password": "Str0ng-Pass#word1"}, format="json")
    bad = client.post("/api/v1/auth", {"username": "token-user", "password": "wrong-password"}, format="json")
  assert ok.status_code == 200 and "token" in ok.json()
  assert bad.status_code == 400
  assert "Token issued user=token-user" in caplog.text
  assert "Login failed user=token-user" in caplog.text
  assert "Str0ng-Pass#word1" not in caplog.text and "wrong-password" not in caplog.text
  # Auditing must not log the user in: no Django session, no last_login update
  assert "sessionid" not in client.cookies
  user.refresh_from_db()
  assert user.last_login is None


def test_full_length_usernames_are_not_truncated():
  name = "u" * 150
  assert security_audit.clean(name) == name


def _request():
  request = RequestFactory().post("/api/v1/scene")
  request.user = SimpleNamespace(is_authenticated=True, username="audited")
  return request


@pytest.mark.django_db(transaction=True)
def test_token_issue_is_not_recorded_when_the_transaction_rolls_back(caplog):
  user = User.objects.create_user("rolled-back", "r@example.com", "Str0ng-Pass#word1")
  with caplog.at_level(logging.INFO, logger='security'):
    with pytest.raises(RuntimeError):
      with transaction.atomic():
        security_audit.auditTokenIssued(_request(), user)
        raise RuntimeError("fails after the token was created")
    assert "Token issued" not in caplog.text

    with transaction.atomic():
      security_audit.auditTokenIssued(_request(), user)
    assert "Token issued user=rolled-back" in caplog.text


@pytest.mark.django_db(transaction=True)
def test_mutation_record_survives_a_failing_commit_callback(caplog):
  def failingCallback():
    raise RuntimeError("MQTT is down")

  with caplog.at_level(logging.INFO, logger='security'):
    with pytest.raises(RuntimeError):
      with transaction.atomic():
        with security_audit.auditedMutation(_request(), "updated", "scene", "abc"):
          transaction.on_commit(failingCallback)  # queued by the write itself
  assert "REST updated scene abc by user=audited" in caplog.text


@pytest.mark.django_db(transaction=True)
def test_mutation_is_not_recorded_when_it_fails_or_changes_nothing(caplog):
  with caplog.at_level(logging.INFO, logger='security'):
    with pytest.raises(ValueError):
      with security_audit.auditedMutation(_request(), "deleted", "scene", "failed"):
        raise ValueError("write failed")
    with transaction.atomic():
      with security_audit.auditedMutation(_request(), "deleted", "scene", "missing") as audit:
        audit.cancel()
  assert "REST deleted" not in caplog.text


@pytest.mark.django_db(transaction=True)
def test_mutation_outside_a_transaction_is_recorded_after_the_write(caplog):
  with caplog.at_level(logging.INFO, logger='security'):
    with security_audit.auditedMutation(_request(), "created", "scene", lambda: "late-uid"):
      assert "REST created" not in caplog.text
  assert "REST created scene late-uid by user=audited" in caplog.text
