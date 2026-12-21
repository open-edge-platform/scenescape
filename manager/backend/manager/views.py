# SPDX-FileCopyrightText: (C) 2023 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import functools
import json
import math
import os
import random
import time
import traceback
import uuid
from collections import namedtuple
from functools import partial, wraps
import tempfile
import subprocess
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import user_passes_test
from django.contrib.auth import REDIRECT_FIELD_NAME
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.contrib.auth import user_logged_in, user_login_failed
from django.contrib.sessions.models import Session
from rest_framework.authtoken.models import Token
from django.db import IntegrityError, transaction
from django.dispatch.dispatcher import receiver
from django.http import FileResponse, HttpResponse, HttpResponseNotFound, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views import View
from django.views.generic import DetailView, RedirectView, TemplateView
from django.views.generic.edit import DeleteView
from django.core.files.storage import default_storage
from django.urls import reverse
from rest_framework.exceptions import ParseError
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.authentication import SessionAuthentication, TokenAuthentication

from manager.api import IsAdminOrReadOnly, IsSuperUser
from manager import osm_query, osm_roi, osm_tripwire, glb_staging, glb_state
from manager.ppl_generator import generate_pipeline_string_from_dict, PipelineGenerationValueError, PipelineGenerationNotImplementedError
from manager.pipeline_runtime import PipelineSyncError, describe_camera_instance, \
  reconcile_camera_pipeline, reconcile_pipeline_cameras, sync_vippet_pipelines
from manager.models import Scene, ChildScene, \
  Cam, Asset3D, Pipeline, \
  SingletonSensor, \
  Region, RegionPoint, Tripwire, TripwirePoint, \
  UserSession, FailedLogin, \
  RegionOccupancyThreshold, SceneImport, sendUpdateCommand
from manager.forms import CamCalibrateForm, PipelineForm, PipelineSyncForm
from manager.validators import add_form_error, validate_uuid

def _is_number(v):
  """True for real, finite numbers; rejects bool (an int subclass) and NaN/Infinity."""
  return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


MIN_REGION_POINTS = 3
MIN_TRIPWIRE_POINTS = 2


def _valid_points(points, min_points):
  """True if points has at least min_points entries, each an [x, y] pair of finite, non-bool numbers."""
  return isinstance(points, (list, tuple)) and len(points) >= min_points and all(
    isinstance(p, (list, tuple)) and len(p) == 2 and _is_number(p[0]) and _is_number(p[1])
    for p in points)


REGION_NAME_MAX_LENGTH = Region._meta.get_field('name').max_length
REGION_TYPE_MAX_LENGTH = Region._meta.get_field('roi_type').max_length
TRIPWIRE_NAME_MAX_LENGTH = Tripwire._meta.get_field('name').max_length
TRIPWIRE_TYPE_MAX_LENGTH = Tripwire._meta.get_field('tripwire_type').max_length


def _check_name_and_type(noun, name, item_type, name_max, type_max):
  """Raise ValueError (reported as a 400) if a name or type is longer than its column allows."""
  if len(name) > name_max:
    raise ValueError(f'{noun} name must be at most {name_max} characters')
  if len(item_type) > type_max:
    raise ValueError(f'{noun} type must be at most {type_max} characters')


def _write_points(point_model, owner_field, owner, points):
  """Store points in order through their sequence field; reuse unchanged rows, drop the rest.

  Reads order by (sequence, id), so a moved point keeps its place instead of moving to the
  end as a new row, which would silently flip a tripwire's direction.
  """
  owner_filter = {owner_field: owner}
  kept_ids = set()
  for point_idx, (x, y) in enumerate(points):
    point, _ = point_model.objects.update_or_create(x=x, y=y, sequence=point_idx, **owner_filter)
    kept_ids.add(point.id)
  point_model.objects.filter(**owner_filter).exclude(id__in=kept_ids).delete()


def _scoped_uuid(model, query_uuid, scene):
  """Force a fresh uuid if the client-supplied one belongs to another scene,
  so a reused/guessed uuid can't reassign that scene's region/tripwire."""
  if model.objects.filter(uuid=query_uuid).exclude(scene=scene).exists():
    return uuid.uuid4()
  return query_uuid


def _uuid_and_name(model, scene, item_uuid, title, default_prefix, seen_names):
  """Resolve the uuid and batch-unique name for one region/tripwire from a form save."""
  # when a new item is created its uuid is invalid
  query_uuid = item_uuid if isinstance(item_uuid, str) and validate_uuid(item_uuid) else uuid.uuid4()
  query_uuid = _scoped_uuid(model, query_uuid, scene)
  name = str(title) if title else f"{default_prefix}_{query_uuid}"
  max_length = model._meta.get_field('name').max_length
  return query_uuid, osm_tripwire.claim_name(name, seen_names, max_length)

from scene_common.options import *
from scene_common.scene_model import SceneModel
from scene_common.transform import applyChildTransform
from scene_common import log

@receiver(user_login_failed)
def login_has_failed(sender, credentials, request, **kwargs):
  user = FailedLogin.objects.filter(ip=request.META.get('REMOTE_ADDR')).first()
  if user:
    log.warning("User had already failed a login will update delay")
    old_delay = user.delay
    user.delay = random.uniform(0.1, old_delay + 0.9)
    user.save()
  else:
    FailedLogin.objects.create(ip=request.META.get('REMOTE_ADDR'), delay=0.7)
    log.warning("User 1st wrong credentials attempt")

@receiver(user_logged_in)
def remove_other_sessions(sender, user, request, **kwargs):
  # Force other sessions to expire
  old_sessions = Session.objects.filter(usersession__user=user)

  request.session.save()

  old_sessions = old_sessions.exclude(session_key=request.session.session_key)
  if old_sessions:
    for session in old_sessions:
      session.delete()

  # create a link from the user to the current session (for later removal)
  UserSession.objects.get_or_create(
      user=user,
      session=Session.objects.get(pk=request.session.session_key)
  )
  failed_login = FailedLogin.objects.filter(ip=request.META.get('REMOTE_ADDR'))
  if failed_login:
    failed_login.delete()

class SuperUserCheck(UserPassesTestMixin):
  def test_func(self):
    return self.request.user.is_superuser


class SpaShellView(LoginRequiredMixin, TemplateView):
  """Auth host document for browse/list routes; islands boot via spa.js."""
  template_name = "sscape/spa_shell.html"


def sheet_redirect(path, action, entity_id=None):
  """Redirect into a host page that opens a React sheet via ?ss=&id=."""
  sep = '&' if '?' in path else '?'
  url = f"{path}{sep}ss={action}"
  if entity_id is not None:
    url += f"&id={entity_id}"
  return redirect(url)

def scene_path(scene_id):
  return f"/{scene_id}/"


def _mlops_atomic(view):
  """Keep camera view locking and its transaction exclusive to the MLOps Flow."""
  @wraps(view)
  def wrapped(*args, **kwargs):
    if settings.ENABLE_MLOPS_FLOW:
      with transaction.atomic():
        return view(*args, **kwargs)
    return view(*args, **kwargs)
  return wrapped

def superuser_required(view_func=None, redirect_field_name=REDIRECT_FIELD_NAME,
                   login_url='sign_in'):

  actual_decorator = user_passes_test(
      lambda u: u.is_active and u.is_superuser,
      login_url=login_url,
      redirect_field_name=redirect_field_name
  )
  if view_func:
    return actual_decorator(view_func)
  return actual_decorator

@login_required(login_url="sign_in")
def index(request):
  """Scenes home — same SPA shell as browse lists; islands boot via spa.js."""
  return render(request, SpaShellView.template_name)

def _media_request_authenticated(request):
  """!True for a logged-in browser session or a valid API token.

  Scene map files live under /media/. The handheld downloads them with the
  same Token header as the REST API. This view used to accept only a Django
  session, so that download returned 401 even after a successful API login.
  """
  user = getattr(request, "user", None)
  if user is not None and user.is_authenticated:
    return True
  header = request.META.get("HTTP_AUTHORIZATION", "")
  scheme, _, key = header.partition(" ")
  if scheme.lower() != "token" or not key.strip():
    return False
  try:
    token = Token.objects.select_related("user").get(key=key.strip())
  except Token.DoesNotExist:
    return False
  return bool(token.user.is_active)


def protected_media(request, path, media_root):
  if _media_request_authenticated(request):
    if path != "":
      media_root_real = os.path.realpath(media_root)
      file = os.path.realpath(os.path.join(media_root, path))
      # startswith (not commonpath) is required here: it's the check CodeQL's
      # path-injection analysis recognizes as sanitizing the path below.
      if file.startswith(media_root_real + os.sep) and os.path.isfile(file):
        response = FileResponse(open(file, 'rb'))
        return response
    return HttpResponseNotFound()
  return HttpResponse("401 Unauthorized", status=401)

@superuser_required
def list_resources(request, folder_name):
  """! List files in folder_name inside MEDIA_ROOT and return them as JSON."""
  media_root_real = os.path.realpath(settings.MEDIA_ROOT)
  base_path = os.path.realpath(os.path.join(settings.MEDIA_ROOT, folder_name))
  # startswith (not commonpath) is required here: it's the check CodeQL's
  # path-injection analysis recognizes as sanitizing the path below.
  if base_path.startswith(media_root_real + os.sep) and os.path.isdir(base_path):
    files = [f for f in os.listdir(base_path) if os.path.isfile(os.path.join(base_path, f))]
    return JsonResponse({"files": files})
  return JsonResponse({"error": "Invalid folder"}, status=400)

@login_required(login_url="sign_in")
def sceneDetail(request, scene_id):
  """Scene workspace — SPA shell; map/DOM contracts built from ui-bootstrap."""
  get_object_or_404(Scene, pk=scene_id)
  return render(request, SpaShellView.template_name)

@login_required(login_url="sign_in")
def child_scene_metadata(request, scene_id):
  """Return the current transformed child overlays for a parent scene."""
  scene = get_object_or_404(Scene, pk=scene_id)
  rois, tripwires, sensors = getAllChildrenMetaData(scene.id)
  return JsonResponse({
    'rois': json.loads(rois),
    'tripwires': json.loads(tripwires),
    'sensors': json.loads(sensors),
  })

def _save_one_region(scene, roi, seen_names):
  """Create/update one Region (with its points and optional sectors) from a parsed roi.

  Returns the saved Region.
  """
  roi_type = str(getattr(roi, 'type', '') or '')
  # Check the submitted title before suffixing, so an overlong title is rejected, not truncated.
  _check_name_and_type('Region', str(roi.title or ''), roi_type, REGION_NAME_MAX_LENGTH, REGION_TYPE_MAX_LENGTH)
  # Use the provided title or default to "roi_<query_uuid>"
  query_uuid, roi_title = _uuid_and_name(Region, scene, roi.uuid, roi.title, 'roi', seen_names)

  region, _ = Region.objects.update_or_create(uuid=query_uuid, defaults={
    'scene': scene,
    'name': roi_title,
    'volumetric': getattr(roi, 'volumetric', False),
    'height': getattr(roi, 'height', 1),
    'buffer_size': getattr(roi, 'buffer_size', 0),
    'roi_type': roi_type
    })

  # sequence field stores order of points
  _write_points(RegionPoint, 'region', region, roi.points)

  if hasattr(roi, 'sectors'):
    sectors = [{"color": sector.color, "color_min": sector.color_min} for sector in roi.sectors]
    RegionOccupancyThreshold.objects.update_or_create(region=region, defaults={
      'sectors': sectors, 'range_max': roi.range_max
    })

  return region


def _rows_and_range_max(sectors_raw, range_max_fallback):
  """Extract sector rows and optional range_max from flat or nested shapes."""
  if isinstance(sectors_raw, list):
    return sectors_raw, range_max_fallback
  if not isinstance(sectors_raw, dict):
    return None, range_max_fallback
  for key in ('thresholds', 'sectors'):
    rows = sectors_raw.get(key)
    if not isinstance(rows, list):
      continue
    range_max = sectors_raw.get('range_max')
    if isinstance(range_max, (int, float)):
      return rows, range_max
    return rows, range_max_fallback
  return None, range_max_fallback


def _sector_ns_list(sectors_raw, range_max_fallback=10):
  """Normalize sectors from flat, nested, or REST color_ranges shapes."""
  rows, range_max = _rows_and_range_max(sectors_raw, range_max_fallback)
  if not rows:
    return None, range_max
  Sector = namedtuple('Sector', 'color color_min')
  sectors = [
    Sector(row.get('color'), row.get('color_min'))
    for row in rows if isinstance(row, dict)
  ]
  return sectors or None, range_max


def _roi_from_dict(roi_dict):
  """Attribute-access ROI for _save_one_region from a JSON object."""
  if not isinstance(roi_dict, dict):
    raise ValueError('Each roi must be an object')
  sectors_raw = roi_dict.get('sectors')
  if sectors_raw is None:
    sectors_raw = roi_dict.get('color_ranges')
  range_fallback = roi_dict.get('range_max', 10)
  sectors, range_max = _sector_ns_list(sectors_raw, range_fallback)
  fields = {
    'uuid': roi_dict.get('uuid') or '',
    'title': roi_dict.get('title') or roi_dict.get('name') or '',
    'points': roi_dict.get('points') or [],
    'volumetric': bool(roi_dict.get('volumetric', False)),
    'height': roi_dict.get('height', 1),
    'buffer_size': roi_dict.get('buffer_size', 0),
    'type': roi_dict.get('type') or roi_dict.get('roi_type') or '',
    'range_max': range_max,
  }
  if sectors is not None:
    fields['sectors'] = sectors
  return namedtuple('RoiIn', fields.keys())(*fields.values())


def _trip_from_dict(trip_dict):
  """Attribute-access tripwire for batch save from a JSON object."""
  if not isinstance(trip_dict, dict):
    raise ValueError('Each tripwire must be an object')
  fields = {
    'uuid': trip_dict.get('uuid') or '',
    'title': trip_dict.get('title') or trip_dict.get('name') or '',
    'points': trip_dict.get('points') or [],
  }
  if isinstance(trip_dict.get('height'), (int, float)):
    fields['height'] = trip_dict['height']
  if 'type' in trip_dict or 'tripwire_type' in trip_dict:
    fields['type'] = str(trip_dict.get('type') or trip_dict.get('tripwire_type') or '')
  return namedtuple('TripIn', fields.keys())(*fields.values())


def _save_one_tripwire(scene, trip, seen_names):
  """Create/update one Tripwire (with points) from a parsed trip. Returns the Tripwire."""
  query_uuid = trip.uuid
  if not validate_uuid(trip.uuid):
    query_uuid = uuid.uuid4()
  query_uuid = _scoped_uuid(Tripwire, query_uuid, scene)

  trip_type = str(getattr(trip, 'type', '') or '')
  # Check the submitted title before suffixing, so an overlong title is rejected, not truncated.
  _check_name_and_type('Tripwire', str(trip.title or ''), trip_type, TRIPWIRE_NAME_MAX_LENGTH, TRIPWIRE_TYPE_MAX_LENGTH)
  trip_title = trip.title if trip.title else f"tripwire_{query_uuid}"
  trip_title = osm_tripwire.claim_name(trip_title, seen_names, TRIPWIRE_NAME_MAX_LENGTH)

  defaults = {'scene': scene, 'name': trip_title}
  if hasattr(trip, 'height'):
    defaults['height'] = trip.height
  if hasattr(trip, 'type'):
    defaults['tripwire_type'] = trip_type
  tripwire, _ = Tripwire.objects.update_or_create(uuid=query_uuid, defaults=defaults)

  # sequence field stores order of points
  _write_points(TripwirePoint, 'tripwire', tripwire, trip.points)
  return tripwire


def _persist_rois(scene, rois, roi_objs):
  """Create/update rois and delete orphans. Returns client-uuid → server-uuid map."""
  roi_ids = {}
  current_region_ids = set()
  seen_names = set()
  for raw, roi in zip(rois, roi_objs):
    client_uuid = str(raw.get('uuid') or '')
    region = _save_one_region(scene, roi, seen_names)
    current_region_ids.add(region.uuid)
    if client_uuid:
      roi_ids[client_uuid] = str(region.uuid)

  regions_to_delete = Region.objects.filter(scene=scene).exclude(
    uuid__in=current_region_ids)
  RegionPoint.objects.filter(region__in=regions_to_delete).delete()
  RegionOccupancyThreshold.objects.filter(region__in=regions_to_delete).delete()
  regions_to_delete.delete()
  return roi_ids


def _persist_tripwires(scene, tripwires, trip_objs):
  """Create/update tripwires and delete orphans. Returns client→server uuid map."""
  trip_ids = {}
  current_trip_ids = set()
  seen_trip_names = set()
  for raw, trip in zip(tripwires, trip_objs):
    client_uuid = str(raw.get('uuid') or '')
    tripwire = _save_one_tripwire(scene, trip, seen_trip_names)
    current_trip_ids.add(tripwire.uuid)
    if client_uuid:
      trip_ids[client_uuid] = str(tripwire.uuid)

  trips_to_delete = Tripwire.objects.filter(scene=scene).exclude(
    uuid__in=current_trip_ids)
  TripwirePoint.objects.filter(tripwire__in=trips_to_delete).delete()
  trips_to_delete.delete()
  return trip_ids


def _batch_save_geometry(scene, rois, tripwires):
  """Replace a scene's regions+tripwires atomically. Returns (roi_ids, trip_ids) maps.

  Client temp ids (non-UUID) map to the server UUIDs that were created. Both
  collections are written in one transaction so a mid-failure leaves neither.
  """
  if not isinstance(rois, list) or not isinstance(tripwires, list):
    raise ValueError('rois and tripwires must be lists')

  roi_objs = [_roi_from_dict(r) for r in rois]
  trip_objs = [_trip_from_dict(t) for t in tripwires]

  if not all(_valid_points(roi.points, MIN_REGION_POINTS) for roi in roi_objs):
    raise ValueError(
      f'Each roi needs at least {MIN_REGION_POINTS} numeric, finite [x, y] points')
  if not all(_valid_points(trip.points, MIN_TRIPWIRE_POINTS) for trip in trip_objs):
    raise ValueError(
      f'Each tripwire needs at least {MIN_TRIPWIRE_POINTS} numeric, finite [x, y] points')

  with transaction.atomic():
    roi_ids = _persist_rois(scene, rois, roi_objs)
    trip_ids = _persist_tripwires(scene, tripwires, trip_objs)

  transaction.on_commit(lambda: sendUpdateCommand(scene_id=scene.id))
  return roi_ids, trip_ids

#Cam CRUD
class CamCreateView(SuperUserCheck, View):
  """React drawer only; URL redirects into ?ss=cam-create."""

  def _sheet(self, request):
    scene_id = request.GET.get('scene') or request.POST.get('scene')
    if scene_id:
      return sheet_redirect(scene_path(scene_id), 'cam-create')
    return sheet_redirect(reverse('cam_list'), 'cam-create')

  def get(self, request, *args, **kwargs):
    return self._sheet(request)

  def post(self, request, *args, **kwargs):
    return self._sheet(request)

class CamDeleteView(SuperUserCheck, DeleteView):
  model = Cam
  # Confirm UX is React; GET redirects away. POST still deletes.
  template_name = "sscape/embed_done.html"

  def get(self, request, *args, **kwargs):
    self.object = self.get_object()
    if self.object.scene_id:
      return redirect(scene_path(self.object.scene_id))
    return redirect(reverse('cam_list'))

  def get_success_url(self):
    if self.object.scene is not None:
      scene_id = self.object.scene.id
      return '/' + str(scene_id)
    return reverse_lazy('cam_list')

class CamDetailView(SuperUserCheck, View):
  """Legacy detail URL → calibrate sheet on the camera list."""

  def get(self, request, *args, **kwargs):
    cam = get_object_or_404(Cam, pk=kwargs['pk'])
    if cam.scene_id:
      return sheet_redirect(reverse('cam_list'), 'calibrate-cam', cam.pk)
    return redirect(reverse('cam_list'))

class CamListView(SpaShellView):
  pass


class CamUpdateView(SuperUserCheck, View):
  """React sheet only; URL redirects into ?ss=cam-edit."""

  def get(self, request, *args, **kwargs):
    cam = get_object_or_404(Cam, pk=kwargs['pk'])
    return sheet_redirect(reverse('cam_list'), 'cam-edit', cam.sensor_id)

  def post(self, request, *args, **kwargs):
    return self.get(request, *args, **kwargs)

#Scene CRUD
class SceneCreateView(SuperUserCheck, View):
  """React sheet only; URL redirects into ?ss=scene-create."""

  def get(self, request, *args, **kwargs):
    return sheet_redirect(reverse('index'), 'scene-create')

  def post(self, request, *args, **kwargs):
    return sheet_redirect(reverse('index'), 'scene-create')

class SceneDeleteView(SuperUserCheck, DeleteView):
  model = Scene
  template_name = "sscape/embed_done.html"
  success_url = reverse_lazy('index')

  def get(self, request, *args, **kwargs):
    return redirect(reverse('index'))


class SceneListView(LoginRequiredMixin, RedirectView):
  """Scenes home is React on index; keep URL for bookmarks."""
  permanent = False

  def get_redirect_url(self, *args, **kwargs):
    return reverse('index')

class SceneUpdateView(SuperUserCheck, View):
  """React manage panel only; no Django embed form."""

  def get(self, request, *args, **kwargs):
    scene = get_object_or_404(Scene, pk=kwargs['pk'])
    return sheet_redirect(scene_path(scene.pk), 'scene-manage')

  def post(self, request, *args, **kwargs):
    return self.get(request, *args, **kwargs)

class SceneImportView(SuperUserCheck, View):
  """React modal only; URL redirects into ?ss=scene-import."""

  def get(self, request, *args, **kwargs):
    return sheet_redirect(reverse('index'), 'scene-import')

  def post(self, request, *args, **kwargs):
    return sheet_redirect(reverse('index'), 'scene-import')

#Singleton Sensor CRUD
class SingletonSensorCreateView(SuperUserCheck, View):
  """React drawer only; URL redirects into ?ss=sensor-create."""

  def _sheet(self, request):
    scene_id = request.GET.get('scene') or request.POST.get('scene')
    if scene_id:
      return sheet_redirect(scene_path(scene_id), 'sensor-create')
    return sheet_redirect(reverse('singleton_sensor_list'), 'sensor-create')

  def get(self, request, *args, **kwargs):
    return self._sheet(request)

  def post(self, request, *args, **kwargs):
    return self._sheet(request)

class SingletonSensorDeleteView(SuperUserCheck, DeleteView):
  model = SingletonSensor
  template_name = "sscape/embed_done.html"

  def get(self, request, *args, **kwargs):
    self.object = self.get_object()
    if self.object.scene_id:
      return redirect(scene_path(self.object.scene_id))
    return redirect(reverse('singleton_sensor_list'))

  def get_success_url(self):
    if self.object.scene is not None:
      scene_id = self.object.scene.id
      return '/' + str(scene_id)
    return reverse_lazy('singleton_sensor_list')

class SingletonSensorDetailView(SuperUserCheck, View):
  """Legacy detail URL → calibrate sheet on the sensor list."""

  def get(self, request, *args, **kwargs):
    sensor = get_object_or_404(SingletonSensor, pk=kwargs['pk'])
    if sensor.scene_id:
      return sheet_redirect(
        reverse('singleton_sensor_list'), 'calibrate-sensor', sensor.pk
      )
    return redirect(reverse('singleton_sensor_list'))

class SingletonSensorListView(SpaShellView):
  pass


class SingletonSensorUpdateView(SuperUserCheck, View):
  """React sheet only; URL redirects into ?ss=sensor-edit."""

  def get(self, request, *args, **kwargs):
    sensor = get_object_or_404(SingletonSensor, pk=kwargs['pk'])
    return sheet_redirect(
      reverse('singleton_sensor_list'), 'sensor-edit', sensor.sensor_id
    )

  def post(self, request, *args, **kwargs):
    return self.get(request, *args, **kwargs)

# 3D Asset CRUD
class AssetCreateView(SuperUserCheck, View):
  """React drawer only; URL redirects into ?ss=asset-create."""

  def get(self, request, *args, **kwargs):
    return sheet_redirect(reverse('asset_list'), 'asset-create')

  def post(self, request, *args, **kwargs):
    return sheet_redirect(reverse('asset_list'), 'asset-create')

class AssetDeleteView(SuperUserCheck, DeleteView):
  model = Asset3D
  template_name = "sscape/embed_done.html"
  success_url = reverse_lazy('asset_list')

  def get(self, request, *args, **kwargs):
    return redirect(reverse('asset_list'))

class AssetListView(SpaShellView):
  pass


class AssetUpdateView(SuperUserCheck, View):
  """React sheet only; URL redirects into ?ss=asset-edit."""

  def get(self, request, *args, **kwargs):
    asset = get_object_or_404(Asset3D, pk=kwargs['pk'])
    return sheet_redirect(reverse('asset_list'), 'asset-edit', asset.pk)

  def post(self, request, *args, **kwargs):
    return self.get(request, *args, **kwargs)


PIPELINE_SYNC_SESSION_KEY = 'pipeline_sync_filter'


class PipelineListView(SuperUserCheck, RedirectView):
  """Legacy /pipeline/list/ bookmarks → React Pipelines page."""
  permanent = False

  def get_redirect_url(self, *args, **kwargs):
    return reverse('pipelines')


def _sync_summary(result, tag_filter):
  counts = (f"{len(result.created)} created, {len(result.updated)} updated, "
            f"{result.unchanged} unchanged.")
  if not tag_filter.labels:
    return f"Synced with ViPPET: {counts}"
  return (f"Synced with ViPPET ({tag_filter.describe()}): {result.pipelines_matched} of "
          f"{result.pipelines_total} pipelines matched; {counts}")


def _add_warnings(request, warnings):
  for warning in warnings:
    messages.warning(request, warning)


def _cameras_for(request):
  """Cameras to load for ``request``.

  An MLOps-enabled POST holds the camera row until the transaction ends, so concurrent saves
  apply in turn from the latest state before reconciling its DLSPS pipeline.
  """
  if settings.ENABLE_MLOPS_FLOW and request.method == 'POST':
    return Cam.objects.select_for_update()
  return Cam.objects.all()


def _reconcile_camera_pipeline(request, cam):
  reconcile_camera_pipeline(cam.pk, on_warnings=partial(_add_warnings, request))


def _mlops_disabled_response():
  return Response({'error': settings.MLOPS_FLOW_DISABLED_HINT}, status=403)


def _pipeline_row(pipeline):
  return {
    'id': pipeline.pk,
    'name': pipeline.name,
    'vippetPipelineId': pipeline.vippet_pipeline_id,
    'pipeline': pipeline.pipeline,
  }


class PipelinesPage(SuperUserCheck, TemplateView):
  template_name = SpaShellView.template_name


class PipelineLibrary(APIView):
  """List the pipeline library (superusers) and create pipelines (MLOps Flow)."""
  authentication_classes = [SessionAuthentication, TokenAuthentication]
  permission_classes = [IsSuperUser]

  def get(self, request):
    state = CameraPipeline._state(None)
    last = request.session.get(PIPELINE_SYNC_SESSION_KEY) or {}
    state['pipelines'] = [_pipeline_row(p) for p in Pipeline.objects.all()]
    state['syncFilter'] = {
      'tags': last.get('tags', ''),
      'tagMatch': last.get('tag_match') or PipelineSyncForm.MATCH_ANY,
    }
    return Response(state)

  def post(self, request):
    if not settings.ENABLE_MLOPS_FLOW:
      return _mlops_disabled_response()
    form = PipelineForm(request.data)
    if not form.is_valid():
      return Response(form.errors, status=400)
    return Response(_pipeline_row(form.save()), status=201)


class PipelineDetail(APIView):
  """Update or delete one pipeline; cameras using it are reconciled with DLSPS."""
  authentication_classes = [SessionAuthentication, TokenAuthentication]
  permission_classes = [IsSuperUser]

  def put(self, request, pk):
    if not settings.ENABLE_MLOPS_FLOW:
      return _mlops_disabled_response()
    pipeline = get_object_or_404(Pipeline, pk=pk)
    form = PipelineForm(request.data, instance=pipeline)
    if not form.is_valid():
      return Response(form.errors, status=400)
    warnings = []
    with transaction.atomic():
      pipeline = form.save()
      if 'pipeline' in form.changed_data:
        # Deferred to commit, which precedes response rendering, so warnings are complete.
        reconcile_pipeline_cameras(pipeline, on_warnings=warnings.extend)
    return Response({**_pipeline_row(pipeline), 'warnings': warnings})

  def delete(self, request, pk):
    if not settings.ENABLE_MLOPS_FLOW:
      return _mlops_disabled_response()
    warnings = []
    with transaction.atomic():
      pipeline = get_object_or_404(Pipeline.objects.select_for_update(), pk=pk)
      camera_ids = list(pipeline.cameras.values_list('pk', flat=True))
      pipeline.delete()
      for camera_id in camera_ids:
        reconcile_camera_pipeline(camera_id, on_warnings=warnings.extend)
    return Response({'warnings': warnings})


class PipelineSync(APIView):
  """Import ViPPET pipeline variants, optionally limited by tags."""
  authentication_classes = [SessionAuthentication, TokenAuthentication]
  permission_classes = [IsSuperUser]

  def post(self, request):
    if not settings.ENABLE_MLOPS_FLOW:
      return _mlops_disabled_response()
    form = PipelineSyncForm(request.data)
    if not form.is_valid():
      return Response(form.errors, status=400)
    request.session[PIPELINE_SYNC_SESSION_KEY] = {
      'tags': form.cleaned_data['tags'],
      'tag_match': form.cleaned_data['tag_match'] or PipelineSyncForm.MATCH_ANY,
    }
    tag_filter = form.cleaned_data['tag_filter']
    warnings = []
    try:
      result = sync_vippet_pipelines(tag_filter, on_warnings=warnings.extend)
    except PipelineSyncError as e:
      return Response({'error': str(e)}, status=502)
    return Response({
      'summary': _sync_summary(result, tag_filter),
      'skipped': list(result.skipped),
      'warnings': warnings,
    })


class CameraPipeline(APIView):
  """Read or select the DLSPS pipeline run for a camera (MLOps Flow).

  Separate from the camera REST resource on purpose: that contract does not carry the
  pipeline, so API clients cannot overwrite a pipeline selected in the UI.
  """
  authentication_classes = [SessionAuthentication, TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  @staticmethod
  def _state(cam, warnings=None):
    taken = Cam.objects.filter(pipeline__isnull=False)
    if cam is not None:
      taken = taken.exclude(pk=cam.pk)
    options = Pipeline.objects.exclude(pk__in=taken.values('pipeline_id'))
    state = {
      'enabled': bool(settings.ENABLE_MLOPS_FLOW),
      'disabledHint': settings.MLOPS_FLOW_DISABLED_HINT,
      'pipeline': cam.pipeline_id if cam is not None else None,
      'dlspsInstanceId': (
        str(cam.dlsps_instance_id) if cam is not None and cam.dlsps_instance_id else None),
      'options': [{'id': p.pk, 'name': p.name} for p in options],
      'warnings': warnings if warnings is not None else [],
    }
    if cam is not None:
      live = describe_camera_instance(cam)
      if live:
        state['status'] = live.get('state')
        state['message'] = live.get('message')
    return state

  def get(self, request, sensor_id=None):
    cam = get_object_or_404(Cam, sensor_id=sensor_id) if sensor_id is not None else None
    return Response(self._state(cam))

  def put(self, request, sensor_id):
    if not settings.ENABLE_MLOPS_FLOW:
      return Response({'error': settings.MLOPS_FLOW_DISABLED_HINT}, status=403)
    raw = request.data.get('pipeline') if hasattr(request.data, 'get') else None
    if raw in ('', None):
      pipeline = None
    else:
      try:
        pipeline = Pipeline.objects.get(pk=int(raw))
      except (TypeError, ValueError, Pipeline.DoesNotExist):
        return Response({'pipeline': ['Select a valid pipeline.']}, status=400)

    warnings = []
    with transaction.atomic():
      cam = get_object_or_404(Cam.objects.select_for_update(), sensor_id=sensor_id)
      if pipeline is not None and Cam.objects.filter(pipeline=pipeline).exclude(pk=cam.pk).exists():
        return Response({'pipeline': ['Pipeline is already used by another camera.']}, status=400)
      cam.pipeline = pipeline
      cam.save()
      # Deferred until the request transaction commits, which happens before the
      # response is rendered, so the warnings list is complete by then.
      reconcile_camera_pipeline(cam.pk, on_warnings=warnings.extend)
    return Response(self._state(cam, warnings))


# Scene Child CRUD
class ChildCreateView(SuperUserCheck, View):
  """React drawer only; URL redirects into ?ss=child-create."""

  def _sheet(self, request):
    scene_id = request.GET.get('scene') or request.POST.get('scene')
    if scene_id:
      return sheet_redirect(scene_path(scene_id), 'child-create')
    return sheet_redirect(reverse('index'), 'child-create')

  def get(self, request, *args, **kwargs):
    return self._sheet(request)

  def post(self, request, *args, **kwargs):
    return self._sheet(request)

class ChildDeleteView(SuperUserCheck, DeleteView):
  model = ChildScene
  template_name = "sscape/embed_done.html"

  def get(self, request, *args, **kwargs):
    self.object = self.get_object()
    if self.object.parent_id:
      return redirect(scene_path(self.object.parent_id))
    return redirect(reverse('index'))

  def get_success_url(self):
    if self.object.parent_id:
      return scene_path(self.object.parent_id)
    return reverse_lazy('index')

class ChildUpdateView(SuperUserCheck, View):
  """React sheet only; URL redirects into ?ss=child-edit."""

  def get(self, request, *args, **kwargs):
    child = get_object_or_404(ChildScene, pk=kwargs['pk'])
    parent = child.parent
    if parent is None:
      return redirect(reverse('index'))
    if child.child_id:
      rest_uid = str(child.child_id)
    elif child.remote_child_id:
      rest_uid = str(child.remote_child_id)
    else:
      rest_uid = str(child.pk)
    return sheet_redirect(scene_path(parent.id), 'child-edit', rest_uid)

  def post(self, request, *args, **kwargs):
    return self.get(request, *args, **kwargs)

class ModelListView(SpaShellView):
  pass

def get_login_delay(request):
  log.info(request.META.get('REMOTE_ADDR'))
  user = FailedLogin.objects.filter(ip=request.META.get('REMOTE_ADDR')).first()
  if user:
    return user.delay
  else:
    return 0

def _wants_json(request) -> bool:
  accept = request.headers.get("Accept", "")
  return (
    "application/json" in accept
    or request.headers.get("X-Requested-With") == "XMLHttpRequest"
  )


def _sign_in_success_url(request, value_next: str | None) -> str:
  allowed = set(settings.ALLOWED_HOSTS)
  if value_next:
    if url_has_allowed_host_and_scheme(url=value_next, allowed_hosts=allowed):
      return value_next
    return reverse("index")
  if Scene.objects.count() == 1:
    return reverse("sceneDetail", args=[Scene.objects.first().id])
  return reverse("index")


def _bind_sign_in_form(request, max_length):
  if len(request.POST['username']) <= max_length:
    return AuthenticationForm(data=request.POST, request=request)
  form = AuthenticationForm()
  form.cleaned_data = {}
  form.add_error(None, 'Username should not be more than {} characters'.format(max_length))
  return form


def _sign_in_errors(form) -> list[str]:
  errors = [str(e) for e in form.non_field_errors()]
  errors += [
    str(err)
    for field, field_errors in form.errors.items() if field != "__all__"
    for err in field_errors
  ]
  return errors or ["Invalid username or password."]


def _sign_in_success(request, user, value_next):
  Token.objects.get_or_create(user=user)
  login(request, user)
  redirect_to = _sign_in_success_url(request, value_next)
  if _wants_json(request):
    return JsonResponse({"ok": True, "redirect": redirect_to})
  return redirect(redirect_to)


@ensure_csrf_cookie
def sign_in(request):
  form = AuthenticationForm()
  value_next = request.GET.get('next')
  if request.method == 'POST':
    delay = get_login_delay(request)
    if delay:
      time.sleep(delay)

    form = _bind_sign_in_form(request, form['username'].field.max_length)
    user = form.get_user() if form.is_valid() else None
    if user is not None:
      return _sign_in_success(request, user, value_next)

    if _wants_json(request):
      return JsonResponse({"ok": False, "errors": _sign_in_errors(form)}, status=400)

  return render(request, 'sscape/sign_in.html', {'form': form})

def sign_out(request):
  # Capture before logout clears request.user; drop the browser DRF token so a
  # stolen Authorization header cannot outlive the session.
  user = request.user if getattr(request.user, "is_authenticated", False) else None
  logout(request)
  if user is not None:
    Token.objects.filter(user=user).delete()
  return HttpResponseRedirect("/")

def account_locked(request):
  return render(request, 'sscape/account_locked.html')

def page_not_found(request, exception=None):
  """Styled 404 for every visitor, signed in or not; never echoes the request path."""
  if request.path.startswith('/api/') or 'application/json' in request.headers.get('Accept', ''):
    return JsonResponse({'detail': 'Not found.'}, status=404)
  return render(request, 'sscape/404.html', status=404)

def _render_cam_calibrate(request, form, cam_inst, embed):
  return render(request, 'cam/cam_calibrate.html', {
    'form': form,
    'caminst': cam_inst,
    'generated_pipeline_url': reverse(
      'generate_camera_pipeline', kwargs={'sensor_id': cam_inst.pk}),
    'embed': embed,
  })


def _calibrate_redirect(cam_inst, embed):
  """Redirect for requests that cannot show the embedded calibrate panel, else None."""
  if embed and cam_inst.scene_id:
    return None
  if not embed and cam_inst.scene_id:
    return sheet_redirect(reverse('cam_list'), 'calibrate-cam', cam_inst.pk)
  return redirect(reverse('cam_list'))


def _kubernetes_pipeline_error(form, cam_inst):
  """Message when the camera's pipeline settings are unusable, else None."""
  if cam_inst.use_camera_pipeline and not cam_inst.camera_pipeline:
    return ("ERROR! Camera Pipeline field cannot be empty if "
            "'Use Camera Pipeline' is enabled.")
  try:
    generated_pipeline = generate_pipeline_string_from_dict(form.cleaned_data)
    log.info(
      "Camera settings validated. Successfully generated pipeline: "
      f"{generated_pipeline[:100]}...")
  except (PipelineGenerationValueError,
          PipelineGenerationNotImplementedError) as e:
    log.error(f"Invalid camera settings for camera {cam_inst.name}: {e}")
    return f"ERROR! Invalid camera settings: {str(e)}."
  except Exception as e:
    log.error(f"Invalid camera settings for camera {cam_inst.name}: {e}")
    return "ERROR! Invalid camera settings: internal error."
  return None


@superuser_required
@_mlops_atomic
def cameraCalibrate(request, sensor_id):
  """Embed-only 3D CamCanvas + Viewport for the React calibrate panel."""
  cam_inst = get_object_or_404(_cameras_for(request), pk=sensor_id)
  embed = request.GET.get('embed') == '1' or request.POST.get('embed') == '1'

  redirect_response = _calibrate_redirect(cam_inst, embed)
  if redirect_response is not None:
    return redirect_response

  if request.method != 'POST':
    form = CamCalibrateForm(instance=cam_inst)
    return _render_cam_calibrate(request, form, cam_inst, embed)

  form = CamCalibrateForm(request.POST, request.FILES, instance=cam_inst)
  if not form.is_valid():
    log.warning('Form not valid!')
    return _render_cam_calibrate(request, form, cam_inst, embed)

  log.info('Form received {}'.format(form.cleaned_data))
  error = (_kubernetes_pipeline_error(form, cam_inst)
           if settings.KUBERNETES_SERVICE_HOST else None)
  if error:
    form.add_error(None, error)
    return _render_cam_calibrate(request, form, cam_inst, embed)

  instance = form.save()
  _reconcile_camera_pipeline(request, instance)
  return render(request, 'cam/cam_calibrate_done.html', {'reload': True})

def _child_transformed(items, child_name, pose):
  """Copy each geometry item, tag the child scene, and apply the child pose."""
  result = []
  for item in items:
    tagged = dict(item)
    tagged['from_child_scene'] = child_name
    result.append(applyChildTransform(tagged, pose))
  return result


def _child_sensors_transformed(sensors, child_name, pose):
  """Tag sensors and transform circle/poly areas into parent coordinates."""
  result = []
  for sensor in sensors:
    tagged = dict(sensor)
    tagged['from_child_scene'] = child_name
    if tagged.get('area') in [CIRCLE, POLY]:
      result.append(applyChildTransform(tagged, pose))
    else:
      result.append(tagged)
  return result


def _local_child_overlays(child):
  """Collect transformed rois, tripwires, and sensors for a local child scene."""
  child_scene = get_object_or_404(Scene, pk=child.child.id)
  name = child.child.name
  pose = child.cameraPose
  rois = _child_transformed(json.loads(child_scene.roiJSON()), name, pose)
  trips = _child_transformed(json.loads(child_scene.tripwireJSON()), name, pose)
  sensors_raw = [
    json.loads(sensor.areaJSON()) | {'title': sensor.name}
    for sensor in child_scene.sensor_set.all() if sensor.type == 'generic'
  ]
  return rois, trips, _child_sensors_transformed(sensors_raw, name, pose)


def _remote_child_overlays(child):
  """Collect transformed rois, tripwires, and sensors for a remote child scene."""
  name = child.child_name
  pose = child.cameraPose
  rois = _child_transformed(child.cached_rois or [], name, pose)
  trips = _child_transformed(child.cached_tripwires or [], name, pose)
  sensors = _child_sensors_transformed(child.cached_sensors or [], name, pose)
  return rois, trips, sensors


def getAllChildrenMetaData(scene_id):
  child_rois, child_trips, child_sensors = [], [], []
  for child in ChildScene.objects.filter(parent=scene_id):
    if child.child_type == "local":
      rois, trips, sensors = _local_child_overlays(child)
    elif child.child_type == "remote":
      rois, trips, sensors = _remote_child_overlays(child)
    else:
      continue
    child_rois.extend(rois)
    child_trips.extend(trips)
    child_sensors.extend(sensors)
  return json.dumps(child_rois), json.dumps(child_trips), json.dumps(child_sensors)

class SaveGeospatialSnapshot(APIView):
  """Save geospatial snapshot as PNG and return filename for map field."""
  # Called from an authenticated browser session, not an external API client
  authentication_classes = [SessionAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  def post(self, request):
    try:
      import base64
      from django.utils import timezone

      # Get the image data from the request
      image_data = request.data.get('image_data')
      if not image_data:
        return JsonResponse({'error': 'No image data provided'}, status=400)

      # Remove data URL prefix if present
      if image_data.startswith('data:image/png;base64,'):
        image_data = image_data.replace('data:image/png;base64,', '')

      # Decode base64 image data
      try:
        image_binary = base64.b64decode(image_data)
      except Exception as decode_error:
        return JsonResponse({'error': 'Failed to decode image data'}, status=400)

      # Generate unique filename
      timestamp = timezone.now().strftime('%Y%m%d_%H%M%S')
      filename = f'geospatial_map_{timestamp}.png'

      # Save to media directory
      file_path = os.path.join(settings.MEDIA_ROOT, filename)
      os.makedirs(settings.MEDIA_ROOT, exist_ok=True)

      with open(file_path, 'wb') as f:
        f.write(image_binary)

      # Return the filename for the map field
      return JsonResponse({
        'success': True,
        'filename': filename,
        'media_url': settings.MEDIA_URL + filename
      })

    except Exception as e:
      log.error("Error saving geospatial snapshot")
      return JsonResponse({'error': 'An internal error has occurred'}, status=500)


def _invalid_bounds(bounds):
  """True if bounds is present but not a dict of 4 numeric minX/minY/maxX/maxY keys."""
  if bounds is None:
    return False
  return (
    not isinstance(bounds, dict)
    or not all(k in bounds for k in ('minX', 'minY', 'maxX', 'maxY'))
    or not all(_is_number(bounds[k]) for k in ('minX', 'minY', 'maxX', 'maxY'))
  )


def _parse_geo_bbox(raw):
  """Return a validated lon/lat BoundingBox, None when absent; raises OsmQueryError if malformed."""
  if raw is None:
    return None
  if not isinstance(raw, dict) or not all(k in raw for k in ('south', 'west', 'north', 'east')):
    raise osm_query.OsmQueryError('bbox must have south, west, north, east')
  return osm_query.validate_bbox(raw['south'], raw['west'], raw['north'], raw['east'])


class _PreviewRequestError(ValueError):
  """Raised for an unusable preview request; the message is user-facing and sent with a 400."""


def _json_object(request):
  """The request body as a dict; anything else (bad JSON, a list, a scalar) is a 400."""
  try:
    data = request.data
  except ParseError as e:
    raise _PreviewRequestError('Request body must be valid JSON') from e
  if not isinstance(data, dict):
    raise _PreviewRequestError('Request body must be a JSON object')
  return data


def _parse_preview_area(data):
  """Optional selection bounds and OSM query bbox from a preview body; None when absent."""
  bounds = data.get('bounds')
  if _invalid_bounds(bounds):
    raise _PreviewRequestError('bounds must have numeric minX, minY, maxX, maxY')
  try:
    bbox = _parse_geo_bbox(data.get('bbox'))
  except osm_query.OsmQueryError as e:
    raise _PreviewRequestError(str(e)) from e
  return bounds, bbox


class _OsmPreviewBase(APIView):
  """Shared flow of the OSM previews: body and scene checks, error mapping.

  Derives the query bounding box from the scene's frame_corners_lla (invariant frame). Nothing is persisted.

  Subclasses name the response key and nouns, validate the body in parse_params, and compute
  the previews in build_result.
  """
  authentication_classes = [SessionAuthentication, TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  result_key = None  # response key holding the previews
  plural = None  # noun used in error messages, e.g. "ROIs"
  singular = None  # noun used in error messages, e.g. "ROI"

  def parse_params(self, data):
    """Validate the JSON body; return whatever build_result needs or raise _PreviewRequestError."""
    raise NotImplementedError

  def build_result(self, scene, params):
    """Return the list of previews for the scene."""
    raise NotImplementedError

  def _preview(self, request, scene_uid):
    params = self.parse_params(_json_object(request))

    # Get the scene; 404 if not found or invalid UUID
    try:
      scene = Scene.objects.get(pk=scene_uid)
    except (Scene.DoesNotExist, ValueError):
      return JsonResponse({'error': 'Scene not found or invalid UUID'}, status=404)

    if not scene.frameCornersLLA():
      raise _PreviewRequestError(
        'Scene map corners not set. '
        'Click "Generate Geospatial Bounds & Snapshot" in scene editor first.')

    return JsonResponse({self.result_key: self.build_result(scene, params)})

  def post(self, request, scene_uid):
    try:
      return self._preview(request, scene_uid)
    except _PreviewRequestError as e:
      return JsonResponse({'error': str(e)}, status=400)
    except osm_roi.OsmRoiNotReadyError as e:
      log.error(f"OSM {self.singular} preview not ready: {e}")
      return JsonResponse({'error': osm_roi.TRS_MATRIX_NOT_READY_MSG}, status=400)
    except osm_roi.OsmRoiError as e:
      log.error(f"OSM {self.singular} preview validation error: {e}")
      log.error(f"Traceback: {traceback.format_exc()}")
      return JsonResponse(
        {'error': f'Unable to preview {self.plural} from OSM with the provided scene data'}, status=400)
    except osm_query.FeatureLimitError as e:
      log.warning(f"OSM feature limit exceeded while previewing {self.plural}: {e}")
      return JsonResponse({
        'error': 'Too many roads and footways in this area. Select a smaller area and try again.'
      }, status=400)
    except osm_query.OsmQueryError as e:
      log.error(f"OSM query error while previewing {self.plural}: {e}")
      log.error(f"Traceback: {traceback.format_exc()}")
      return JsonResponse({'error': f'Unable to fetch OSM data for {self.singular} preview'}, status=400)
    except Exception as e:
      log.error(f"Error previewing OSM {self.plural}: {e}")
      log.error(f"Traceback: {traceback.format_exc()}")
      return JsonResponse({'error': 'An internal error has occurred'}, status=500)


class OsmRoiPreviews(_OsmPreviewBase):
  """Preview OSM-derived polygon ROIs before creation.

  Derives the query bounding box from the scene's frame_corners_lla (invariant frame).
  Fetches line geometries from OSM (cached on the scene after first fetch),
  converts to scene-local coordinates, buffers to polygons, and returns a
  preview list with temporary UUIDs without persisting to DB.

  Previews are already in scene-local meters, so they line up with the scene
  for any map bearing.

  Optional "bounds" ({minX, minY, maxX, maxY} in scene-local meters) scopes the
  preview to a sub-region, keeping any polygon that at least partially overlaps
  it (full, unclipped shape) - equivalent to dragging a selection box in the
  Regions tab UI.

  Optional "bbox" ({south, west, north, east} in WGS84 degrees) queries OSM only
  for that area (span capped at 0.05 degrees); it is not cached on the scene.
  """
  result_key = 'rois'
  plural = 'ROIs'
  singular = 'ROI'

  def parse_params(self, data):
    return _parse_preview_area(data)

  def build_result(self, scene, params):
    bounds, bbox = params
    previews = osm_roi.build_roi_previews(scene, bbox)
    if bounds is not None:
      previews = osm_roi.filter_by_bounds(previews, bounds)
    return previews


class OsmTripwirePreviews(_OsmPreviewBase):
  """Preview OSM-derived tripwires along the boundaries between region categories.

  Body: either {"types": [category, ...]} or {"pairs": [[first, second], ...]}, not both.
  A category is a preset key (see OsmTripwireCategories) or a raw OSM way type such as
  "footway". "types" needs at least two distinct categories and yields every pair in request
  order; "pairs" lists directed pairs explicitly, so any ordering is possible. For each
  (first, second) pair, tripwires lie on the edge where the first touches the second, and
  crossing from the first into the second reports +1 in the controller.

  Optional "bounds" ({minX, minY, maxX, maxY} in scene-local meters) keeps any
  tripwire that at least partially overlaps the selection, as in OsmRoiPreviews. Without
  bounds, the queried area is used. Names avoid the scene's existing tripwire names.

  Nothing is persisted; accept previews through OsmTripwires or the scene's Trips form.
  """
  result_key = 'tripwires'
  plural = 'tripwires'
  singular = 'tripwire'

  def parse_params(self, data):
    types, pairs = data.get('types'), data.get('pairs')
    if types is not None and pairs is not None:
      raise _PreviewRequestError('Provide either types or pairs, not both')
    if pairs is not None:
      parsed = osm_tripwire.normalize_tripwire_pairs(pairs)
      if parsed is None:
        raise _PreviewRequestError(
          f'pairs must list 1 to {osm_tripwire.MAX_TRIPWIRE_PAIRS} [first, second] pairs of '
          'different, non-overlapping supported categories or OSM way types')
    else:
      categories = osm_tripwire.normalize_tripwire_categories(types)
      if categories is None:
        raise _PreviewRequestError(
          'types must list at least 2 distinct, non-overlapping supported categories '
          'or OSM way types')
      parsed = osm_tripwire.pairs_from_categories(categories)
    return parsed, _parse_preview_area(data)

  def build_result(self, scene, params):
    pairs, (bounds, bbox) = params
    # Unclipped ways keep each tripwire's full length, so the overlap filter below sees it whole.
    previews = osm_roi.build_roi_previews(scene, bbox, clip=False)
    if bounds is None:
      bounds = osm_roi.query_area_bounds(scene, bbox)
    reserved_names = Tripwire.objects.filter(scene=scene).values_list('name', flat=True)
    try:
      return osm_tripwire.build_pair_tripwires(
        previews, pairs, bounds, reserved_names=reserved_names)
    except osm_tripwire.TripwireLimitError as e:
      log.warning(f"OSM tripwire limit exceeded while previewing tripwires: {e}")
      raise _PreviewRequestError(
        'Too many tripwires in this area. Select a smaller area or fewer categories '
        'and try again.') from e


class OsmTripwireCategories(APIView):
  """List the tripwire categories and request limits that OsmTripwirePreviews accepts."""
  authentication_classes = [SessionAuthentication, TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  def get(self, request):
    return JsonResponse(osm_tripwire.describe_categories())


class _ItemValidationError(ValueError):
  """Raised for any invalid roi/tripwire entry in an accept POST body; message is user-facing."""


def _create_roi(scene, query_uuid, name, roi_type, points):
  region = Region.objects.create(
    uuid=query_uuid, scene=scene, name=name, volumetric=False, buffer_size=0, roi_type=roi_type)
  _write_points(RegionPoint, 'region', region, points)
  return region


def _create_tripwire(scene, query_uuid, name, tripwire_type, points):
  tripwire = Tripwire.objects.create(
    uuid=query_uuid, scene=scene, name=name, tripwire_type=tripwire_type)
  _write_points(TripwirePoint, 'tripwire', tripwire, points)
  return tripwire


# How one kind of item is validated and created when accepting OSM previews.
_OsmItemSpec = namedtuple('_OsmItemSpec', [
  'key', 'noun', 'plural_label', 'model', 'min_points', 'name_max', 'type_max',
  'default_prefix', 'create'])

_ROI_SPEC = _OsmItemSpec(
  'rois', 'roi', 'Regions', Region, MIN_REGION_POINTS, REGION_NAME_MAX_LENGTH,
  REGION_TYPE_MAX_LENGTH, 'roi', _create_roi)
_TRIPWIRE_SPEC = _OsmItemSpec(
  'tripwires', 'tripwire', 'Tripwires', Tripwire, MIN_TRIPWIRE_POINTS, TRIPWIRE_NAME_MAX_LENGTH,
  TRIPWIRE_TYPE_MAX_LENGTH, 'tripwire', _create_tripwire)


def _validate_item(item, seen_uuids, spec):
  """Validate and normalize one roi/tripwire dict in the preview shape.

  Returns (uuid, name, type, points) on success. Raises _ItemValidationError
  (with a user-facing message) on the first problem found.
  """
  if not isinstance(item, dict):
    raise _ItemValidationError(f'Each {spec.noun} must be an object')

  points = item.get('points')
  if not _valid_points(points, spec.min_points):
    raise _ItemValidationError(
      f'Each {spec.noun} needs a "points" list of at least {spec.min_points} [x, y] number pairs')

  item_uuid = item.get('uuid')
  has_uuid = isinstance(item_uuid, str) and validate_uuid(item_uuid)
  query_uuid = str(uuid.UUID(item_uuid)) if has_uuid else str(uuid.uuid4())
  if query_uuid in seen_uuids:
    raise _ItemValidationError(f'Duplicate {spec.noun} uuid in request: {query_uuid}')

  name = str(item.get('name')) if item.get('name') else f"{spec.default_prefix}_{query_uuid}"
  item_type = str(item.get('type') or '')
  _check_name_and_type(spec.noun, name, item_type, spec.name_max, spec.type_max)

  return query_uuid, name, item_type, points


def _validate_items(items, spec):
  """Validate every item up front, so a bad entry can't leave a partially-accepted batch behind.

  Returns (to_create, seen_uuids). Raises ValueError on the first invalid item.
  """
  to_create = []
  seen_uuids = set()
  for item in items:
    query_uuid, name, item_type, points = _validate_item(item, seen_uuids, spec)
    seen_uuids.add(query_uuid)
    to_create.append((query_uuid, name, item_type, points))
  return to_create, seen_uuids


def _create_items(scene, to_create, spec):
  """Create all validated items in one transaction and schedule the scene update notification."""
  created = []
  with transaction.atomic():
    for query_uuid, name, item_type, points in to_create:
      item = spec.create(scene, query_uuid, name, item_type, points)
      created.append({'uuid': str(item.uuid), 'name': item.name})

  transaction.on_commit(lambda: sendUpdateCommand(scene_id=scene.id))
  return created


class _OsmAcceptBase(APIView):
  """Persist chosen OSM previews as new items without touching the scene's other items.

  Additive only: creates the posted items and leaves the scene's other regions and
  tripwires untouched. Lets API callers accept previews without first re-submitting
  everything else in the scene. Takes the preview shape ("uuid", "name", "type",
  "points"); an existing uuid is a 409.
  """
  authentication_classes = [SessionAuthentication, TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  spec = None

  def post(self, request, scene_uid):
    spec = self.spec
    try:
      items = _json_object(request).get(spec.key)
    except _PreviewRequestError as e:
      return JsonResponse({'error': str(e)}, status=400)
    if not isinstance(items, list) or not items:
      return JsonResponse({'error': f'{spec.key} must be a non-empty list'}, status=400)

    try:
      scene = Scene.objects.get(pk=scene_uid)
    except (Scene.DoesNotExist, ValueError):
      return JsonResponse({'error': 'Scene not found or invalid UUID'}, status=404)

    try:
      to_create, seen_uuids = _validate_items(items, spec)
    except ValueError as e:
      log.warning(f"Rejected invalid OSM {spec.noun} payload: {e}")
      return JsonResponse({'error': f'Invalid {spec.noun} in request'}, status=400)

    # Additive only: never overwrite an existing item through a reused uuid.
    existing = spec.model.objects.filter(uuid__in=seen_uuids).values_list('uuid', flat=True)
    if existing:
      return JsonResponse(
        {'error': f'{spec.plural_label} with these uuids already exist',
         'existing': sorted(str(u) for u in existing)}, status=409)

    try:
      created = _create_items(scene, to_create, spec)
    except Exception as e:
      log.error(f"Error accepting OSM {spec.key}: {e}")
      log.error(f"Traceback: {traceback.format_exc()}")
      return JsonResponse({'error': 'An internal error has occurred'}, status=500)

    return JsonResponse({'created': created})


class OsmRois(_OsmAcceptBase):
  """Persist chosen OSM ROI previews (from OsmRoiPreviews) as new Regions."""
  spec = _ROI_SPEC


class OsmTripwires(_OsmAcceptBase):
  """Persist chosen OSM tripwire previews (from OsmTripwirePreviews) as new Tripwires.

  Point order is kept through the sequence field, since it sets the +1 direction.
  """
  spec = _TRIPWIRE_SPEC


def _require_bool_enabled(value):
  """A layer's enabled flag must be a JSON boolean; a string such as "yes" is not."""
  if not isinstance(value, bool):
    raise glb_staging.GlbAlignmentError(400, 'enabled must be a boolean')


def glb_api_errors(operation):
  """Answer a GLB endpoint's GlbAlignmentError with its status, and any other failure with a logged 500."""
  def decorate(handler):
    @functools.wraps(handler)
    def wrapper(*args, **kwargs):
      try:
        return handler(*args, **kwargs)
      except glb_staging.GlbAlignmentError as e:
        return JsonResponse({'error': e.message}, status=e.status)
      except Exception as e:
        log.error(f"Error in geospatial GLB {operation}: {e}")
        log.error(f"Traceback: {traceback.format_exc()}")
        return JsonResponse({'error': 'An internal error has occurred'}, status=500)
    return wrapper
  return decorate


class GeospatialGlbPreview(APIView):
  """Stage an uploaded GLB and return a top-down preview PNG, its footprint and a default anchor.

  The anchor defaults to the scene's saved map centre with heading 0. Nothing on the scene
  is modified; the staged files are removed after the TTL or when the request fails.
  """
  authentication_classes = [SessionAuthentication, TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  @glb_api_errors('preview')
  def post(self, request, scene_uid):
    scene = glb_state.get_geospatial_scene(scene_uid)
    if scene.map_center_lat is None or scene.map_center_lng is None:
      return JsonResponse({'error': 'Scene map centre is not set'}, status=400)
    upload = request.FILES.get('file')
    if upload is None or not upload.name.lower().endswith('.glb'):
      return JsonResponse({'error': 'A .glb file is required in the "file" field'}, status=400)

    token = glb_staging.stage_glb(upload)
    try:
      footprint, px_per_m = glb_staging.build_preview(token)
    except Exception:
      glb_staging.remove_staged_files(token)
      raise
    return JsonResponse({
      'token': token,
      'preview_url': f'{settings.MEDIA_URL}{glb_staging.STAGING_SUBDIR}/{token}.png',
      'footprint_m': footprint,
      'anchor': {'lat': scene.map_center_lat, 'lng': scene.map_center_lng, 'heading_deg': 0.0},
      'px_per_m': px_per_m,
    })


def _glb_request_body(request):
  """The JSON object of a GLB request body; GlbAlignmentError(400) otherwise."""
  try:
    data = request.data
  except ParseError:
    data = None
  if not isinstance(data, dict):
    raise glb_staging.GlbAlignmentError(400, 'Request body must be a JSON object')
  return data


class GeospatialGlbLayers(APIView):
  """List or store the geospatial GLB layers of a scene.

  GET: returns {max_layers, layers} with the layers in draw order
  POST {token, anchor, enabled?, layer_id?}: store the staged GLB as a new layer, or replace the file of layer_id
  """
  authentication_classes = [SessionAuthentication, TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  @glb_api_errors('list')
  def get(self, request, scene_uid):
    scene = glb_state.get_geospatial_scene(scene_uid)
    return JsonResponse({'max_layers': settings.GLB_MAX_LAYERS, 'layers': glb_state.list_layers(scene)})

  @glb_api_errors('POST')
  def post(self, request, scene_uid):
    data = _glb_request_body(request)
    token = data.get('token')
    anchor = data.get('anchor')
    enabled = data.get('enabled', False)
    if not token or not anchor:
      return JsonResponse({'error': 'token and anchor are required'}, status=400)
    _require_bool_enabled(enabled)
    with transaction.atomic():
      scene = glb_state.get_geospatial_scene(scene_uid, lock=True)
      layer = glb_state.get_layer(scene, data['layer_id']) if data.get('layer_id') else None
      layer = glb_state.commit_layer(scene, token, anchor, layer=layer, enable=enabled)
    # The preview render is kept out of the write transaction
    return JsonResponse(glb_state.write_response(layer))


class GeospatialGlbLayer(APIView):
  """Move, place or remove one geospatial GLB layer.

  PUT {anchor?, enabled?, name?}: MOVE the anchor, PLACE/TAKE OFF the layer and/or RENAME it
  DELETE: remove the layer
  """
  authentication_classes = [SessionAuthentication, TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  @glb_api_errors('PUT')
  def put(self, request, scene_uid, layer_id):
    data = _glb_request_body(request)
    has_enabled = 'enabled' in data
    if has_enabled:
      _require_bool_enabled(data['enabled'])
    with transaction.atomic():
      scene = glb_state.get_geospatial_scene(scene_uid, lock=True)
      layer = glb_state.get_layer(scene, layer_id)
      if 'name' in data:
        glb_state.rename_layer(layer, data['name'])
      # A move followed by a failed placement rolls back together, files included
      with glb_state.discard_files_on_failure(scene):
        if data.get('anchor') is not None:
          glb_state.move_layer(scene, layer, data['anchor'])
        if has_enabled and data['enabled'] != layer.enabled:
          glb_state.set_layer_enabled(scene, layer, data['enabled'])
    return JsonResponse(glb_state.write_response(layer))

  @glb_api_errors('DELETE')
  def delete(self, request, scene_uid, layer_id):
    with transaction.atomic():
      scene = glb_state.get_geospatial_scene(scene_uid, lock=True)
      glb_state.remove_layer(scene, glb_state.get_layer(scene, layer_id))
    return JsonResponse({'success': True})


@login_required
def geospatial_glb_layer_download(request, scene_uid, layer_id):
  """Download the file of one stored GLB layer."""
  # Not glb_api_errors: a file download answers with plain-text bodies, not the JSON error object.
  try:
    try:
      scene = glb_state.get_geospatial_scene(scene_uid)
      layer = glb_state.get_layer(scene, layer_id)
    except glb_staging.GlbAlignmentError as e:
      return HttpResponse(e.message, status=e.status)
    if not layer.file:
      return HttpResponse('Not found', status=404)

    # Validate filename to prevent path traversal
    filename = os.path.basename(layer.file.name)
    if not filename.lower().endswith('.glb'):
      return HttpResponse('Invalid file', status=400)

    response = FileResponse(layer.file.open('rb'), content_type='model/gltf-binary')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response
  except Exception as e:
    log.error(f"Error downloading GLB: {e}")
    return HttpResponse('An error occurred', status=500)


class SceneGeometryBatch(APIView):
  """Atomically upsert/delete a scene's regions and tripwires in one request.

  One transaction boundary for the React persist path, which previously issued
  sequential REST create/update/delete calls and could leave partial geometry
  on mid-failure.
  """
  authentication_classes = [SessionAuthentication, TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  def post(self, request, scene_uid):
    rois = request.data.get('rois')
    tripwires = request.data.get('tripwires')
    if rois is None:
      rois = []
    if tripwires is None:
      tripwires = []

    try:
      scene = Scene.objects.get(pk=scene_uid)
    except (Scene.DoesNotExist, ValueError):
      return JsonResponse({'error': 'Scene not found or invalid UUID'}, status=404)

    try:
      roi_ids, trip_ids = _batch_save_geometry(scene, rois, tripwires)
    except ValueError as e:
      return JsonResponse({'error': str(e)}, status=400)
    except Exception as e:
      log.error(f"Error saving scene geometry: {e}")
      log.error(f"Traceback: {traceback.format_exc()}")
      return JsonResponse({'error': 'An internal error has occurred'}, status=500)

    return JsonResponse({'roi_ids': roi_ids, 'trip_ids': trip_ids})


class SceneRegionSave(APIView):
  """Upsert one region in a scene; other regions and tripwires are left untouched."""
  authentication_classes = [SessionAuthentication, TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  def post(self, request, scene_uid):
    try:
      scene = Scene.objects.get(pk=scene_uid)
    except (Scene.DoesNotExist, ValueError):
      return JsonResponse({'error': 'Scene not found or invalid UUID'}, status=404)

    try:
      roi = _roi_from_dict(request.data)
      if not _valid_points(roi.points, MIN_REGION_POINTS):
        raise ValueError(
          f'Each roi needs at least {MIN_REGION_POINTS} numeric, finite [x, y] points')
      # Seed names from the scene's other regions so this save cannot clash with them.
      others = Region.objects.filter(scene=scene)
      if validate_uuid(roi.uuid):
        others = others.exclude(uuid=roi.uuid)
      seen_names = set(others.values_list('name', flat=True))
      with transaction.atomic():
        region = _save_one_region(scene, roi, seen_names)
      transaction.on_commit(lambda: sendUpdateCommand(scene_id=scene.id))
    except ValueError as e:
      return JsonResponse({'error': str(e)}, status=400)
    except Exception as e:
      log.error(f"Error saving scene region: {e}")
      log.error(f"Traceback: {traceback.format_exc()}")
      return JsonResponse({'error': 'An internal error has occurred'}, status=500)

    client_uuid = str(request.data.get('uuid') or '')
    roi_ids = {client_uuid: str(region.uuid)} if client_uuid else {}
    return JsonResponse({'roi_ids': roi_ids})


@superuser_required
def generate_camera_pipeline(request, sensor_id):
  """Generate camera pipeline preview for a specific camera sensor."""
  log.debug(f"generate_camera_pipeline called with sensor_id={sensor_id}, method={request.method}")

  if request.method != 'POST':
    return JsonResponse({"error": "Only POST method allowed"}, status=405)

  try:
    form_data = json.loads(request.body.decode('utf-8'))
    log.debug(f"Received form data: {form_data}")
  except json.JSONDecodeError as e:
    log.error(f"JSON decode error: {e}")
    return JsonResponse({"error": "Invalid JSON data"}, status=400)
  except UnicodeDecodeError as e:
    log.error(f"Unicode decode error: {e}")
    return JsonResponse({"error": "Invalid request encoding"}, status=400)

  try:
    pipeline = generate_pipeline_string_from_dict(form_data)
    return JsonResponse({
      "pipeline": pipeline,
      "success": True
    })
  # error messages specific for pipeline generation are controlled and should be relayed to user
  except (PipelineGenerationValueError, PipelineGenerationNotImplementedError) as e:
    log.error(f"Pipeline generation error: {e}")
    log.error(f"Traceback: {traceback.format_exc()}")
    return JsonResponse({"error": str(e)}, status=500)
  # otherwise show generic error message and not reveal any internal details
  except Exception as e:
    log.error(f"Exception occurred: {e}")
    log.error(f"Traceback: {traceback.format_exc()}")
    return JsonResponse({"error": "Error generating pipeline"}, status=500)

@superuser_required
def check_mapping_service_status(request):
  """Check if the mapping service is available and ready."""
  if request.method != 'GET':
    return JsonResponse({"error": "Only GET method allowed"}, status=405)

  try:
    from manager.mesh_generator import MappingServiceClient

    # Check mapping service health
    client = MappingServiceClient()
    health_status = client.checkHealth()

    return JsonResponse(health_status)

  except Exception as e:
    log.error(f"Error checking mapping service status: {e}")
    return JsonResponse({
      "available": False,
      "error": f"An internal error occurred while checking mapping service status"
    }, status=500)
