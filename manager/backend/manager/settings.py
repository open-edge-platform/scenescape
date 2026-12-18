# SPDX-FileCopyrightText: (C) 2023 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import logging
import math
import os
from datetime import timedelta
from manager.secrets import *

# Application Naming
APP_NAME = 'manager'
APP_PROPER_NAME = 'Scenescape'
APP_BASE_NAME = 'scenescape'

# Build paths inside the project like this: os.path.join(BASE_DIR, ...)
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Quick-start development settings - unsuitable for production
# See https://docs.djangoproject.com/en/2.0/howto/deployment/checklist/

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = os.getenv('DJANGO_DEBUG', 'False').lower() in ['true', '1', 't']
PTZ_CALIBRATION_RESIDUAL_THRESHOLD_PX = os.getenv('PTZ_CALIBRATION_RESIDUAL_THRESHOLD_PX')

# Exposes test-only scene-graph hooks (e.g. window.__testScene) to the 3D UI.
# Must never be true outside the test/CI harness's own compose stack.
EXPOSE_TEST_HOOKS = os.getenv('EXPOSE_TEST_HOOKS', 'False').lower() in ['true', '1', 't']

def get_allowed_hosts():
  """
  Determine allowed hosts for Django's HOST header validation.

  Priority (highest to lowest):
  1. SCENESCAPE_ALLOWED_HOSTS env var (comma-separated list) extended with default hosts
  2. Fallback to default hosts if env var is not set or empty

  Default hosts include local hosts required for application to start correctly.

  Environment variable should contain comma-separated host values:
  - SCENESCAPE_ALLOWED_HOSTS=example.com,10.0.0.1
  """
  default_hosts = ['127.0.0.1', 'localhost', 'web.scenescape.svc.cluster.local', 'web.scenescape.intel.com']
  raw_hosts = os.getenv('SCENESCAPE_ALLOWED_HOSTS', '').strip()
  if raw_hosts:
    hosts = [h.strip() for h in raw_hosts.split(',') if h.strip()]
    default_hosts.extend(hosts)

  # Fallback for backwards compatibility
  return default_hosts

ALLOWED_HOSTS = get_allowed_hosts()
DEFAULT_CHARSET = "utf-8"

# Application definition

INSTALLED_APPS = [
  'django.contrib.admin',
  'django.contrib.auth',
  'django.contrib.contenttypes',
  'django.contrib.sessions',
  'django.contrib.messages',
  'django.contrib.staticfiles',
  'rest_framework',
  'rest_framework.authtoken',
  'axes',
  APP_NAME,
]

REST_FRAMEWORK = {
  'DEFAULT_AUTHENTICATION_CLASSES': [
    'rest_framework.authentication.TokenAuthentication',
  ],
  'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
  'PAGE_SIZE': 100
}

MIDDLEWARE = [
  'django.middleware.security.SecurityMiddleware',
  'django.contrib.sessions.middleware.SessionMiddleware',
  'django_session_timeout.middleware.SessionTimeoutMiddleware',
  'django.middleware.common.CommonMiddleware',
  'django.middleware.csrf.CsrfViewMiddleware',
  'django.contrib.auth.middleware.AuthenticationMiddleware',
  'django.contrib.messages.middleware.MessageMiddleware',
  'django.middleware.clickjacking.XFrameOptionsMiddleware',
  'axes.middleware.AxesMiddleware',
]

# Allow same-origin iframes (calibrate overlay on scene detail).
X_FRAME_OPTIONS = 'SAMEORIGIN'

ROOT_URLCONF = APP_NAME + '.urls'

TEMPLATES = [
  {
    'BACKEND': 'django.template.backends.django.DjangoTemplates',
    'DIRS': [],
    'APP_DIRS': True,
    'OPTIONS': {
      'context_processors': [
        'django.template.context_processors.debug',
        'django.template.context_processors.request',
        'django.contrib.auth.context_processors.auth',
        'django.contrib.messages.context_processors.messages',
        APP_NAME + '.context_processors.selected_settings'
      ],
    },
  },
]

WSGI_APPLICATION = APP_NAME + '.wsgi.application'

LOGOUT_EXPIRES = 10*60*60 # 10 hours cookie timeout
SECURE_CONTENT_TYPE_NOSNIFF = True
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_AGE = LOGOUT_EXPIRES
SESSION_SAVE_EVERY_REQUEST = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
SESSION_EXPIRE_SECONDS = LOGOUT_EXPIRES
SESSION_EXPIRE_AFTER_LAST_ACTIVITY = True # Reset expire timer after user activity

AXES_ENABLED = True
AXES_FAILURE_LIMIT = 5
AXES_COOLOFF_TIME = timedelta(minutes=15)
AXES_LOCKOUT_URL = '/account_locked'
AXES_LOCKOUT_PARAMETERS = [["username"]]

# Database
# https://docs.djangoproject.com/en/2.0/ref/settings/#databases

DATABASES = {
  'default': {
    'ENGINE': os.environ.get('ENGINE', 'django.db.backends.postgresql_psycopg2'),
    'ATOMIC_REQUESTS': True,
    'NAME': APP_BASE_NAME,
    'USER': APP_BASE_NAME,
    'PASSWORD': DATABASE_PASSWORD,
    'HOST': os.environ.get('DBHOST', 'localhost'),
    'PORT': os.environ.get('DBPORT', '')
  }
}

# Password validation
# https://docs.djangoproject.com/en/2.0/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
  {
    'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
  },
  {
    'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
  },
  {
    'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
  },
  {
    'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
  },
]

AUTHENTICATION_BACKENDS = [
  'axes.backends.AxesBackend',
  'django.contrib.auth.backends.ModelBackend',
]

# Internationalization
# https://docs.djangoproject.com/en/2.0/topics/i18n/

LANGUAGE_CODE = 'en-us'
USE_TZ = True
USE_L10N = True
TIME_ZONE = 'UTC'
USE_I18N = True

# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/2.0/howto/static-files/

STATIC_ROOT = os.path.join(BASE_DIR, 'static')
STATIC_URL = '/static/'

MEDIA_ROOT = os.getenv('MEDIA_ROOT', '/workspace/media')
MEDIA_URL = '/media/'

DOCS_ROOT = os.path.join(BASE_DIR, 'manager', 'docs')
DOCS_URL = '/docs/'

# File Upload Settings
# Increase limits for geospatial snapshot uploads (1280x1280 PNG base64 can be ~7MB)
DATA_UPLOAD_MAX_MEMORY_SIZE = int(os.getenv('DATA_UPLOAD_MAX_MEMORY_SIZE_MB', '132')) * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = int(os.getenv('FILE_UPLOAD_MAX_MEMORY_SIZE_MB', '132')) * 1024 * 1024
# Size cap for uploaded GLB maps. Not the Django upload settings above, which only
# control when an upload is spooled to disk.
GLB_UPLOAD_MAX_BYTES = int(os.getenv('GLB_UPLOAD_MAX_SIZE_MB', '132')) * 1024 * 1024
# Number of GLB layers a geospatial scene can hold; at least one.
GLB_MAX_LAYERS = max(1, int(os.getenv('GLB_MAX_LAYERS', '100')))
# Total size of the layer files baked into one scene map. Baking loads every layer into memory.
GLB_BAKE_MAX_BYTES = int(os.getenv('GLB_BAKE_MAX_SIZE_MB', '512')) * 1024 * 1024

# Geospatial API Keys
GOOGLE_MAPS_API_KEY = os.getenv('GOOGLE_MAPS_API_KEY', '')
MAPBOX_API_KEY = os.getenv('MAPBOX_API_KEY', '')

# Experimental MLOps Flow: ViPPET / DL Streamer Pipeline Server integration (Pipelines page,
# camera pipeline selector).
# Enabled with the webserver --enable-mlops-flow flag or ENABLE_MLOPS_FLOW=true.
def _env_flag(name, default='False'):
  return os.getenv(name, default).strip().lower() in ('true', '1', 't', 'yes', 'on')

ENABLE_MLOPS_FLOW = _env_flag('ENABLE_MLOPS_FLOW')
MLOPS_FLOW_DISABLED_HINT = ("Disabled: start Manager with --enable-mlops-flow (or set "
                            "ENABLE_MLOPS_FLOW=true) to enable the experimental MLOps Flow "
                            "(ViPPET and DL Streamer Pipeline Server).")
# Seconds a camera save waits for DLSPS to confirm that a replaced or cleared pipeline stopped.
def _dlsps_stop_timeout():
  try:
    timeout = float(os.environ.get("DLSPS_STOP_TIMEOUT_S", "10"))
    if math.isfinite(timeout) and timeout >= 0:
      return timeout
  except ValueError:
    pass
  logging.getLogger(__name__).warning(
    "Invalid DLSPS_STOP_TIMEOUT_S; using the default of 10 seconds.")
  return 10.0

DLSPS_STOP_TIMEOUT_S = _dlsps_stop_timeout()

MODEL_ROOT = os.path.join(BASE_DIR, 'models')
MODEL_URL = '/models/'

LOGIN_URL = 'sign_in'

# Get the running host
KUBERNETES_SERVICE_HOST = 'KUBERNETES_SERVICE_HOST' in os.environ

# Get the version number
def get_docs_version(version):
  """Return the documentation URL segment for an application version."""
  if not version or version == 'Unknown':
    return 'dev'

  # Release candidates aren't published docs yet, so link to dev docs.
  if 'dev' in version.lower() or 'rc' in version.lower():
    return 'dev'

  version_parts = version.split('.')
  if len(version_parts) >= 2 and all(part.isdigit() for part in version_parts[:2]):
    return '.'.join(version_parts[:2])

  return 'dev'

try:
  with open(BASE_DIR + '/' + APP_NAME + '/version.txt') as f:
    APP_VERSION_NUMBER = f.readline().rstrip()
    print(APP_PROPER_NAME + " version " + APP_VERSION_NUMBER)
except IOError:
  print(APP_PROPER_NAME + " version.txt file not found.")
  APP_VERSION_NUMBER = "Unknown"

def _read_git_commit():
  for key in ('SCENESCAPE_GIT_COMMIT', 'GIT_COMMIT'):
    value = os.environ.get(key, '').strip()
    if value:
      return value
  commit_path = os.path.join(BASE_DIR, APP_NAME, 'git-commit.txt')
  try:
    with open(commit_path) as f:
      value = f.readline().rstrip()
      if value:
        return value
  except IOError:
    pass
  return 'unknown'

# Full SHA of the commit used to build this Manager image (or runtime override).
APP_GIT_COMMIT = _read_git_commit()
DOCS_VERSION = get_docs_version(APP_VERSION_NUMBER)

# Set up support for proxy headers
USE_X_FORWARDED_HOST = True
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

if DEBUG:
  INSTALLED_APPS += ( 'debug_toolbar',)
  MIDDLEWARE += (
    'manager.middleware.Custom500Middleware',
    'debug_toolbar.middleware.DebugToolbarMiddleware',
  )
  DEBUG_TOOLBAR_PANELS = [
    'debug_toolbar.panels.versions.VersionsPanel',
    'debug_toolbar.panels.timer.TimerPanel',
    'debug_toolbar.panels.settings.SettingsPanel',
    'debug_toolbar.panels.headers.HeadersPanel',
    'debug_toolbar.panels.request.RequestPanel',
    'debug_toolbar.panels.sql.SQLPanel',
    'debug_toolbar.panels.staticfiles.StaticFilesPanel',
    'debug_toolbar.panels.templates.TemplatesPanel',
    'debug_toolbar.panels.cache.CachePanel',
    'debug_toolbar.panels.signals.SignalsPanel',
    'debug_toolbar.panels.redirects.RedirectsPanel',
  ]

  def true(request):
    return False #True

  DEBUG_TOOLBAR_CONFIG = {
    'SHOW_TOOLBAR_CALLBACK': "%s.true" % __name__,
  }

  DEBUG_PROPAGATE_EXCEPTIONS = True

DEFAULT_AUTO_FIELD = 'django.db.models.AutoField'
BROWSER_AUTH_FILE = "/run/secrets/browser.auth"
ROOT_CERT_FILE = "/run/secrets/certs/scenescape-ca.pem"
