# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from django.db import migrations, models


class Migration(migrations.Migration):

  dependencies = [
    ('manager', '0020_meshgenerationrequest_replace_glb'),
  ]

  operations = [
    migrations.AddField(
      model_name='tripwire',
      name='tripwire_type',
      field=models.CharField(blank=True, default='', help_text='Type or category of the tripwire', max_length=150),
    ),
  ]
