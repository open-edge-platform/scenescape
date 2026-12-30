# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse


class TestGenerateCameraPipelineErrors(TestCase):
  """Request mistakes are 400 with their message; a broken server model config is a generic 500."""

  def setUp(self):
    user = User.objects.create_superuser('test_user', 'test_user@intel.com', 'testpassword')
    self.client.force_login(user)
    self.configs = tempfile.mkdtemp()
    patcher = patch.dict('os.environ', {'MODEL_CONFIGS_FOLDER': self.configs})
    patcher.start()
    self.addCleanup(patcher.stop)

  def _post(self, body):
    url = reverse('generate_camera_pipeline', kwargs={'sensor_id': 1})
    return self.client.post(url, data=json.dumps(body), content_type='application/json')

  def test_missing_default_model_config_is_a_generic_server_error(self):
    response = self._post({})
    self.assertEqual(response.status_code, 500)
    self.assertEqual(response.json(), {"error": "Error generating pipeline"})

  def test_unreadable_model_config_content_is_a_generic_server_error(self):
    Path(self.configs, 'model_config.json').write_text('{not json', encoding='utf-8')
    response = self._post({})
    self.assertEqual(response.status_code, 500)
    self.assertNotIn('JSON', response.content.decode())

  def test_unknown_model_config_chosen_by_client_is_a_bad_request(self):
    response = self._post({'modelconfig': 'chosen-by-client.json'})
    self.assertEqual(response.status_code, 400)
    self.assertIn('does not exist', response.json()['error'])
