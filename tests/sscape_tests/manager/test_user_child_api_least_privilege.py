# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Least-privilege behaviour of the user and child-scene REST endpoints."""

import pytest
from django.contrib.auth.models import User
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from manager.models import ChildScene, PubSubACL, Scene

pytestmark = pytest.mark.django_db

STRONG_PASSWORD = "Gen3ral-Test#Pw9"


def _client(user):
  token, _ = Token.objects.get_or_create(user=user)
  api = APIClient()
  api.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
  return api


@pytest.fixture
def admin():
  return User.objects.create_superuser("admin", "admin@example.com", STRONG_PASSWORD)


@pytest.fixture
def reader():
  return User.objects.create_user("reader", "reader@example.com", STRONG_PASSWORD)


@pytest.fixture
def remote_child():
  parent = Scene.objects.create(name="parent")
  return ChildScene.objects.create(
    parent=parent, child_type="remote", remote_child_id="2b3a7d5e-4c0e-4f2a-9a52-7f4f6f2d9a11",
    child_name="remote", host_name="remote.example.com",
    mqtt_username="remote-user", mqtt_password="remote-secret")


def test_non_admin_cannot_list_users(admin, reader):
  assert _client(reader).get("/api/v1/users").status_code == 403
  response = _client(admin).get("/api/v1/users")
  assert response.status_code == 200
  assert response.json()["count"] == 2


def test_non_admin_can_only_read_own_user_record(admin, reader):
  client = _client(reader)
  assert client.get("/api/v1/user/admin").status_code == 403
  response = client.get("/api/v1/user/reader")
  assert response.status_code == 200
  assert response.json()["username"] == "reader"
  assert _client(admin).get("/api/v1/user/reader").status_code == 200


def test_acls_only_returned_to_superusers(admin, reader):
  PubSubACL.objects.create(user=reader, topic="CHANNEL", access=1)

  assert "acls" not in _client(reader).get("/api/v1/user/reader").json()
  assert _client(admin).get("/api/v1/user/reader").json()["acls"]


@pytest.mark.parametrize("password", ["short", "password", "12345678901"])
def test_weak_password_rejected_on_create(admin, password):
  response = _client(admin).post("/api/v1/user", {"username": "newuser", "password": password}, format="json")
  assert response.status_code == 400
  assert "password" in response.json()
  assert not User.objects.filter(username="newuser").exists()


def test_weak_password_rejected_on_update(admin, reader):
  response = _client(admin).post("/api/v1/user/reader", {"password": "short"}, format="json")
  assert response.status_code == 400
  assert User.objects.get(username="reader").check_password(STRONG_PASSWORD)


def test_password_too_similar_to_username_rejected(admin):
  response = _client(admin).post("/api/v1/user", {"username": "newuser1", "password": "newuser1"}, format="json")
  assert response.status_code == 400


def test_password_similar_to_new_username_rejected_on_combined_update(admin, reader):
  response = _client(admin).post(
    "/api/v1/user/reader", {"username": "renamed-account", "password": "renamed-account"}, format="json")
  assert response.status_code == 400
  assert "password" in response.json()
  user = User.objects.get(pk=reader.pk)
  assert user.username == "reader" and user.check_password(STRONG_PASSWORD)


def test_strong_password_accepted_on_create(admin):
  response = _client(admin).post("/api/v1/user", {"username": "newuser", "password": STRONG_PASSWORD}, format="json")
  assert response.status_code == 201
  assert User.objects.get(username="newuser").check_password(STRONG_PASSWORD)


@pytest.mark.parametrize("url", ["/api/v1/scenes/child", "/api/v1/child/{pk}"])
def test_child_mqtt_password_only_returned_to_superusers(admin, reader, remote_child, url):
  url = url.format(pk=remote_child.pk)

  def body(user):
    response = _client(user).get(url)
    assert response.status_code == 200
    data = response.json()
    return data["results"][0] if "results" in data else data

  assert "mqtt_password" not in body(reader)
  assert body(admin)["mqtt_password"] == "remote-secret"

