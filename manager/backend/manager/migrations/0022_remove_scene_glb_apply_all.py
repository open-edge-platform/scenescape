# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from django.db import migrations


class Migration(migrations.Migration):

  dependencies = [
    ('manager', '0021_glblayer_name'),
  ]

  operations = [
    migrations.RemoveField(
      model_name='scene',
      name='glb_apply_all',
    ),
  ]
