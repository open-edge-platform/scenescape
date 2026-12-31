# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from django.apps import AppConfig


class ManagerConfig(AppConfig):
  name = 'manager'
  default_auto_field = 'django.db.models.AutoField'

  def ready(self):
    from manager import security_audit  # registers the auth signal receivers
