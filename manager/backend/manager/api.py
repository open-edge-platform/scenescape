# SPDX-FileCopyrightText: (C) 2023 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import logging
import os
import tempfile
import threading
import uuid
import asyncio
from collections.abc import Mapping
import ipaddress
from datetime import datetime, timezone

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, OperationalError, connection, transaction
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils.decorators import method_decorator
from rest_framework.views import APIView
from rest_framework import authentication, permissions
from rest_framework.response import Response
from rest_framework.serializers import ValidationError
from rest_framework import status
from rest_framework import generics
from rest_framework.authtoken.views import ObtainAuthToken

from manager.models import Scene, Cam, SingletonSensor, Region, Tripwire, Asset3D, ChildScene, CalibrationMarker, DatabaseStatus, PubSubACL, SceneMappingArtifact
from manager.serializers import *
from manager.geospatial_child_link import compute_pose_for_scenes
from manager.scene_import import ImportScene
from manager.mapping_store import (
  DIGEST_HEADER, MappingStoreError, activate_source_map, delete_artifact,
  delete_source_map, download_digest, isoformat_z, source_map_for_method,
  store_artifact, validate_slug, MAX_ARTIFACT_BYTES,
)
from manager.scene_archive import SceneArchiveSerializer
from scene_common.timestamp import get_epoch_time, get_iso_time
from scene_common.mqtt import PubSub
from scene_common.options import *
from scene_common import log

logger = logging.getLogger(__name__)


class IsAdminOrReadOnly(permissions.BasePermission):
  def has_permission(self, request, view):
    if request.method in permissions.SAFE_METHODS:
      return request.user.is_authenticated
    return request.user.is_superuser


class IsSuperUser(permissions.BasePermission):
  """Match Django SuperUserCheck for REST endpoints that must stay admin-only."""

  def has_permission(self, request, view):
    return bool(
      request.user and request.user.is_authenticated and request.user.is_superuser)

def is_loopback_request(request):
  """Check if the request is coming from a loopback address (localhost)"""
  remote_addr = request.META.get("REMOTE_ADDR")

  if not remote_addr:
    return False

  try:
    return ipaddress.ip_address(remote_addr).is_loopback
  except ValueError:
    return False

def get_class_and_serializer(thing_type):
  if thing_type in ("scene", "scenes"):
    return Scene, SceneSerializer, 'pk'
  elif thing_type in ("camera", "cameras"):
    return Cam, CamSerializer, 'sensor_id'
  elif thing_type in ("sensor", "sensors"):
    return SingletonSensor, SingletonSerializer, 'sensor_id'
  elif thing_type in ("region", "regions"):
    return Region, RegionSerializer, 'uuid'
  elif thing_type in ("tripwire", "tripwires"):
    return Tripwire, TripwireSerializer, 'uuid'
  elif thing_type in ("user", "users"):
    return User, UserSerializer, 'username'
  elif thing_type in ("asset", "assets"):
    return Asset3D, Asset3DSerializer, 'pk'
  elif thing_type in ("child"):
    return ChildScene, ChildSceneSerializer, 'pk'
  elif thing_type in ("calibrationmarker", "calibrationmarkers"):
    return CalibrationMarker, CalibrationMarkerSerializer, 'marker_id'
  return None, None, None


_SENSOR_LIST_FILTERS = {'id': 'id', 'name': 'name', 'scene': 'scene'}

# Supported query filters per model: query parameter -> ORM lookup path.
LIST_FILTERS = {
  Scene: {'id': 'id', 'name': 'name', 'parent': 'parent__parent'},
  Cam: _SENSOR_LIST_FILTERS,
  SingletonSensor: _SENSOR_LIST_FILTERS,
  Region: _SENSOR_LIST_FILTERS,
  Tripwire: _SENSOR_LIST_FILTERS,
  User: {'id': 'id', 'username': 'username'},
  Asset3D: {'id': 'id', 'name': 'name'},
  ChildScene: {'id': 'id', 'parent': 'parent'},
  CalibrationMarker: {'scene': 'scene'},
}

LIST_PAGINATION_PARAMS = ('page',)

def _clean_filter_value(model, lookup, value):
  """Coerce and validate a query filter value against the model field it targets.

  Relation lookups are validated against the related model's primary key.
  Raises django.core.exceptions.ValidationError on invalid input.
  """
  field = None
  for part in lookup.split('__'):
    field = model._meta.get_field(part)
    if field.is_relation:
      model = field.related_model
  if field.is_relation:
    field = model._meta.pk
  return field.clean(value, None)

class ListThings(generics.ListAPIView):
  authentication_classes = [authentication.TokenAuthentication]
  permission_classes = [permissions.IsAuthenticated]

  def get_queryset(self):
    thing_class, _, _ = get_class_and_serializer(self.args[0])
    queryset = thing_class.objects.all()
    if thing_class is Cam:
      queryset = queryset.select_related('scene')

    allowed_filters = LIST_FILTERS.get(thing_class, {})
    query_params = self.request.query_params
    unknown_params = [key for key in query_params.keys()
                      if key not in allowed_filters and key not in LIST_PAGINATION_PARAMS]
    if unknown_params:
      raise ValidationError({key: ["Unknown query parameter."] for key in unknown_params})

    filter_params = {}
    errors = {}
    for key, lookup in allowed_filters.items():
      if key not in query_params:
        continue
      try:
        filter_params[lookup] = _clean_filter_value(thing_class, lookup, query_params.get(key))
      except DjangoValidationError as e:
        errors[key] = e.messages
    if errors:
      raise ValidationError(errors)

    if filter_params:
      queryset = queryset.filter(**filter_params)
    return queryset

  def get_serializer_class(self):
    _, thing_serializer, _ = get_class_and_serializer(self.args[0])
    return thing_serializer

class SceneExportAPIView(APIView):
  authentication_classes = [authentication.TokenAuthentication]
  permission_classes = [permissions.IsAdminUser]

  def get(self, request, uid):
    scene = get_object_or_404(Scene, pk=uid)
    return Response(
      SceneArchiveSerializer(scene, context={"request": request}).data
    )


class SceneImportAPIView(APIView):
  authentication_classes = [authentication.TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  def post(self, request, *args, **kwargs):
    if "zipFile" not in request.FILES:
      return Response({"error": "zipFile is required"}, status=status.HTTP_400_BAD_REQUEST)

    options = SceneImportSerializer(data=request.data)
    if not options.is_valid():
      return Response({"scene": options.errors}, status=status.HTTP_400_BAD_REQUEST)
    zip_file = options.validated_data["zipFile"]
    scene_import_instance = SceneImport.objects.create(zipFile=zip_file)

    zip_path = scene_import_instance.zipFile.path

    if not os.path.exists(zip_path):
      return Response({"error": f"Uploaded file not found at {zip_path}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    user_token = request.auth.key if hasattr(request.auth, "key") else str(request.auth)
    scene = ImportScene(
      zip_path, user_token,
      restore_ids=options.validated_data.get("restore_ids", False),
      remote_credentials=options.validated_data.get("remote_credentials", {}),
      reuse_existing=options.validated_data.get("reuse_existing", False),
    )
    summary = asyncio.run(scene.loadScene())
    error_fields = ("scene", "cameras", "tripwires", "regions", "sensors", "calibration_markers")
    failed = any(summary.get(key) for key in error_fields)
    return Response(
      summary,
      status=status.HTTP_400_BAD_REQUEST if failed else status.HTTP_201_CREATED,
    )


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class SceneMappingArtifactView(APIView):
  """!Upload, download, or delete one mapping method's resume zip.

  The zip is one method's opaque blob plus an optional ``manifest.json``
  (method metadata, fiducials, proposed cameras). Form fields ``sha256``,
  ``fiducials`` and ``contributor`` arrive on the same request; unknown form
  keys are ignored. Meshes are uploaded separately via the scene ``map``.
  """
  authentication_classes = [authentication.TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  def get(self, request, scene_id, method):
    """!Download the current zip for ``method``, or 404 if this method has none."""
    scene = _lookup_scene(scene_id)
    if scene is None:
      return Response(status=status.HTTP_404_NOT_FOUND)
    try:
      validate_slug(method)
    except DjangoValidationError as exc:
      return Response({"error": "; ".join(exc.messages)}, status=status.HTTP_400_BAD_REQUEST)
    artifact = SceneMappingArtifact.objects.filter(scene=scene, method=method).first()
    if artifact is None or not artifact.bundle:
      return Response(status=status.HTTP_404_NOT_FOUND)
    filename = os.path.basename(artifact.bundle.name) or f"{method}.zip"
    response = FileResponse(artifact.bundle.open("rb"), content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response[DIGEST_HEADER] = download_digest(artifact)
    return response

  def put(self, request, scene_id, method):
    """!Store the current zip for ``method``, replacing any previous one. Multipart file field: ``bundle``."""
    scene = _lookup_scene(scene_id)
    if scene is None:
      return Response(status=status.HTTP_404_NOT_FOUND)
    upload = request.FILES.get("bundle")
    if upload is None:
      return Response({"error": "bundle file is required"}, status=status.HTTP_400_BAD_REQUEST)
    sha256 = request.data.get("sha256")
    if sha256 is None or sha256 == "":
      return Response({"error": "sha256 is required"}, status=status.HTTP_400_BAD_REQUEST)
    tmp_path = None
    try:
      tmp_path = _spool_upload(upload)
      artifact = store_artifact(
        scene,
        method,
        tmp_path,
        str(sha256),
        request.data.get("fiducials"),
        str(request.data.get("contributor") or ""),
      )
    except MappingStoreError as exc:
      logger.warning(f"Failed to store mapping artifact for scene={scene_id} method={method}: {exc}")
      return Response({"error": exc.public_message}, status=exc.status)
    finally:
      if tmp_path:
        try:
          os.remove(tmp_path)
        except OSError:
          pass
    log.info("Mapping artifact uploaded", scene.pk, method, artifact.sha256)
    return Response(_artifact_payload(artifact), status=status.HTTP_200_OK)

  def delete(self, request, scene_id, method):
    """!Delete this method's current ZIP without removing its mesh."""
    scene = _lookup_scene(scene_id)
    if scene is None:
      return Response(status=status.HTTP_404_NOT_FOUND)
    try:
      removed = delete_artifact(scene, method)
    except DjangoValidationError as exc:
      return Response({"error": "; ".join(exc.messages)}, status=status.HTTP_400_BAD_REQUEST)
    if not removed:
      return Response(status=status.HTTP_404_NOT_FOUND)
    return Response(status=status.HTTP_204_NO_CONTENT)


def _spool_upload(upload):
  if upload.size > MAX_ARTIFACT_BYTES:
    raise MappingStoreError("Mapping artifact upload is too large", 413,
                            public_message=f"Mapping artifact exceeds {MAX_ARTIFACT_BYTES} bytes")
  handle = tempfile.NamedTemporaryFile(prefix="mapping-artifact-", suffix=".zip", delete=False)
  try:
    size = 0
    for chunk in upload.chunks():
      size += len(chunk)
      if size > MAX_ARTIFACT_BYTES:
        raise MappingStoreError("Mapping artifact upload is too large", 413,
                                public_message=f"Mapping artifact exceeds {MAX_ARTIFACT_BYTES} bytes")
      handle.write(chunk)
  except BaseException:
    handle.close()
    os.remove(handle.name)
    raise
  finally:
    handle.close()
  return handle.name


def _artifact_payload(artifact):
  created = isoformat_z(artifact.created)
  return {
    "id": artifact.id,
    "method": artifact.method,
    "created": created,
    "contributor": artifact.contributor,
    "sha256": artifact.sha256,
    "size": artifact.size,
    "fiducials": artifact.fiducials or [],
    "manifest": artifact.manifest or {},
  }


def _source_map_payload(scene, source_map, request=None):
  def _url(field):
    if not field or not field.name:
      return None
    url = field.url
    return request.build_absolute_uri(url) if request is not None else url

  return {
    "method": source_map.method,
    "contributor": source_map.contributor,
    "created": isoformat_z(source_map.created),
    "sha256": source_map.sha256,
    "transform": source_map.transform or {},
    "is_default": scene.default_source_map_id == source_map.id,
    "file": _url(source_map.file),
    "thumbnail": _url(source_map.thumbnail),
  }


def _lookup_scene(scene_id):
  try:
    return Scene.objects.get(pk=scene_id)
  except (Scene.DoesNotExist, ValueError, DjangoValidationError):
    return None


class SceneMappingArtifactListView(APIView):
  """!Every method's live artifact for a scene, with manifest metadata."""
  authentication_classes = [authentication.TokenAuthentication]
  permission_classes = [permissions.IsAuthenticated]

  def get(self, request, scene_id):
    scene = _lookup_scene(scene_id)
    if scene is None:
      return Response(status=status.HTTP_404_NOT_FOUND)
    rows = SceneMappingArtifact.objects.filter(scene=scene).order_by("method")
    return Response([_artifact_payload(row) for row in rows])


class SceneSourceMapListView(APIView):
  """!The current mesh from each method for a scene, with the default method."""
  authentication_classes = [authentication.TokenAuthentication]
  permission_classes = [permissions.IsAuthenticated]

  def get(self, request, scene_id):
    scene = _lookup_scene(scene_id)
    if scene is None:
      return Response(status=status.HTTP_404_NOT_FOUND)
    rows = scene.source_maps.order_by("method")
    default = scene.default_source_map
    return Response({
      "default": default.method if default else None,
      "maps": [_source_map_payload(scene, row, request) for row in rows],
    })


def _lookup_source_map(scene_id, method):
  scene = _lookup_scene(scene_id)
  if scene is None:
    return None, None
  return scene, source_map_for_method(scene, method)


class SceneSourceMapView(APIView):
  """!Inspect or delete one method's mesh."""
  authentication_classes = [authentication.TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]
  http_method_names = ['get', 'delete', 'head', 'options']

  def get(self, request, scene_id, method):
    scene, source_map = _lookup_source_map(scene_id, method)
    if source_map is None:
      return Response(status=status.HTTP_404_NOT_FOUND)
    return Response(_source_map_payload(scene, source_map, request))

  def delete(self, request, scene_id, method):
    scene, source_map = _lookup_source_map(scene_id, method)
    if source_map is None:
      return Response(status=status.HTTP_404_NOT_FOUND)
    try:
      delete_source_map(scene, source_map)
    except MappingStoreError as exc:
      log.error("Failed to delete source map", scene_id, method, exc)
      return Response(
        {"error": exc.public_message},
        status=exc.status,
      )
    return Response(status=status.HTTP_204_NO_CONTENT)


class SceneSourceMapActivateView(APIView):
  """!POST ``…/maps/{method}/activate`` makes that mesh the scene default."""
  authentication_classes = [authentication.TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]
  http_method_names = ['post', 'options']

  def post(self, request, scene_id, method):
    scene, source_map = _lookup_source_map(scene_id, method)
    if source_map is None:
      return Response(status=status.HTTP_404_NOT_FOUND)
    try:
      source_map = activate_source_map(scene, source_map)
    except MappingStoreError as exc:
      log.error("Failed to activate source map", scene_id, method, exc)
      return Response(
        {"error": exc.public_message},
        status=exc.status,
      )
    scene.refresh_from_db()
    log.info("Source map activated", scene.pk, method)
    return Response(_source_map_payload(scene, source_map, request))

class ManageThing(APIView):
  authentication_classes = [authentication.TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  def validateUnknownParams(self, request, allowed_query_params=None):
    allowed_query_params = allowed_query_params or set()
    incoming_params = set(request.query_params.keys())
    unknown_params = incoming_params - allowed_query_params

    if unknown_params:
      raise ValidationError({param: ["Unknown query parameter."] for param in unknown_params})
    return

  @staticmethod
  def _parse_uuid4(uid):
    try:
      return uuid.UUID(uid, version=4)
    except (TypeError, ValueError):
      raise ValidationError({"uid": "Invalid UUID format"})

  def _parse_uid(self, uid, thing_type):
    """
    Parse and convert a UID string to its appropriate type based on the thing_type.

    @param uid        The UID string to be parsed and converted
    @param thing_type The type of object determining how the UID should be interpreted
    """
    _, _, uid_field = get_class_and_serializer(thing_type)

    if uid_field in ['sensor_id', 'username', 'marker_id']:
      return uid

    # Child links are addressed by ChildScene pk, local Scene UUID, or remote_child_id.
    if thing_type == "child":
      if isinstance(uid, str) and uid.isdigit():
        return int(uid)
      return self._parse_uuid4(uid)

    if uid_field == 'pk' and thing_type != 'scene':
      return int(uid) if uid.isdigit() else None

    if uid_field == 'uuid' or thing_type in ['region', 'tripwire', 'scene']:
      return self._parse_uuid4(uid)

    return uid

  @staticmethod
  def _numeric_pk(uid):
    if isinstance(uid, int):
      return uid
    return int(uid) if str(uid).isdigit() else None

  @staticmethod
  def _resolve_child(thing_class, uid):
    thing = (thing_class.objects.filter(remote_child_id=uid).first()
             or thing_class.objects.filter(child_id=uid).first())
    if thing is None and isinstance(uid, int):
      thing = thing_class.objects.filter(pk=uid).first()
    return thing

  def _resolve_thing(self, thing_class, thing_type, uid_field, uid):
    thing = thing_class.objects.filter(**{uid_field: uid}).first()
    if thing is not None or uid is None:
      return thing
    if thing_type == "child":
      return self._resolve_child(thing_class, uid)
    # Django delete URLs use Cam/SingletonSensor pk; REST clients use sensor_id.
    if thing_type in ("camera", "sensor"):
      pk = self._numeric_pk(uid)
      if pk is not None:
        return thing_class.objects.filter(pk=pk).first()
    return thing

  def get(self, request, thing_type, uid=None):
    thing_class, thing_serializer, uid_field = get_class_and_serializer(thing_type)

    self.validateUnknownParams(request)

    if uid is None:
      return Response(
          {"error": "UID is required"},
          status=status.HTTP_400_BAD_REQUEST
      )

    try:
      uid = self._parse_uid(uid, thing_type)
    except ValidationError as e:
      return Response(e.detail, status=status.HTTP_400_BAD_REQUEST)

    thing = self._resolve_thing(thing_class, thing_type, uid_field, uid)
    if thing is None:
      return Response(status=status.HTTP_404_NOT_FOUND)

    serializer = thing_serializer(thing, context={"request": request})
    return Response(serializer.data)

  def post(self, request, thing_type, uid=None):
    thing_class, thing_serializer, uid_field = get_class_and_serializer(thing_type)

    self.validateUnknownParams(request)

    thing = None

    if uid is not None:
      try:
        uid = self._parse_uid(uid, thing_type)
      except ValidationError as e:
        return Response(e.detail, status=status.HTTP_400_BAD_REQUEST)

      thing = self._resolve_thing(thing_class, thing_type, uid_field, uid)

      if thing is None:
        return Response(status=status.HTTP_404_NOT_FOUND)

    context = {"request": request}
    serializer = thing_serializer(
        thing,
        data=request.data,
        partial=True,
        context=context,
    ) if thing else thing_serializer(data=request.data, context=context)

    if not serializer.is_valid():
      raise ValidationError(serializer.errors)

    try:
      serializer.save()
    except IntegrityError as e:
      raise ValidationError(str(e))

    return Response(
        serializer.data,
        status=status.HTTP_201_CREATED if thing is None else status.HTTP_200_OK
    )

  def put(self, request, thing_type, uid=None):
    self.validateUnknownParams(request)
    if uid is None:
      return Response(
        {"error": "UID is required"},
        status=status.HTTP_400_BAD_REQUEST
      )
    return self.post(request, thing_type, uid)

  def delete(self, request, thing_type, uid=None):
    thing_class, _, uid_field = get_class_and_serializer(thing_type)

    self.validateUnknownParams(request)

    if uid is None:
      return Response(
          {"error": "UID is required"},
          status=status.HTTP_400_BAD_REQUEST
      )

    try:
      uid = self._parse_uid(uid, thing_type)
    except ValidationError as e:
      return Response(e.detail, status=status.HTTP_400_BAD_REQUEST)

    obj = self._resolve_thing(thing_class, thing_type, uid_field, uid)

    if not obj:
      return Response(status=status.HTTP_404_NOT_FOUND)

    obj.delete()

    log.info("DELETED", thing_type, {uid_field: uid})

    return Response({uid_field: uid}, status=status.HTTP_200_OK)


class PreviewGeospatialChildTransform(APIView):
  """Compute a child-to-parent Euler pose from two georeferenced scenes. No DB write."""
  authentication_classes = [authentication.TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  def post(self, request):
    if not isinstance(request.data, dict):
      return Response(
        {'non_field_errors': ['Expected a JSON object.']},
        status=status.HTTP_400_BAD_REQUEST,
      )
    parent_uid = request.data.get('parent')
    child_uid = request.data.get('child')
    missing = {}
    if not parent_uid:
      missing['parent'] = ['This field is required.']
    if not child_uid:
      missing['child'] = ['This field is required.']
    if missing:
      return Response(missing, status=status.HTTP_400_BAD_REQUEST)

    errors = {}
    parent_pk = None
    child_pk = None
    try:
      parent_pk = uuid.UUID(str(parent_uid))
    except (ValueError, TypeError, AttributeError):
      errors['parent'] = ['Must be a valid UUID.']
    try:
      child_pk = uuid.UUID(str(child_uid))
    except (ValueError, TypeError, AttributeError):
      errors['child'] = ['Must be a valid UUID.']
    if errors:
      return Response(errors, status=status.HTTP_400_BAD_REQUEST)

    parent_scene = Scene.objects.filter(pk=parent_pk).first()
    child_scene = Scene.objects.filter(pk=child_pk).first()
    if parent_scene is None:
      errors['parent'] = ['Scene not found.']
    if child_scene is None:
      errors['child'] = ['Scene not found.']
    if errors:
      return Response(errors, status=status.HTTP_404_NOT_FOUND)

    pose = compute_pose_for_scenes(parent_scene, child_scene)
    return Response({
        'translation': pose['translation'],
        'rotation': pose['rotation'],
        'scale': pose['scale'],
        'residual_m': pose['residual_m'],
    })


class CustomAuthToken(ObtainAuthToken):
  serializer_class = CustomAuthTokenSerializer

  def post(self, request, *args, **kwargs):
    serializer = self.serializer_class(data=request.data,
                                           context={'request': request})
    if serializer.is_valid():
      token = serializer.validated_data['token']
      return Response({'token': token}, status=status.HTTP_200_OK)
    else:
      return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class DatabaseReady(APIView):
  def checkDatabase(self):
    try:
      connection.ensure_connection()
      return True
    except OperationalError:
      return False

  def get(self, request):
    if not is_loopback_request(request):
      return Response({'detail': 'Forbidden'}, status=status.HTTP_403_FORBIDDEN)
    db_status = DatabaseStatus.objects.first()
    if not self.checkDatabase() or not db_status or not db_status.is_ready:
      return Response({'databaseReady': False}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

    user_count = User.objects.count()
    database_ready = user_count > 0
    return Response({'databaseReady': database_ready}, status=status.HTTP_200_OK)


class RecordingsView(APIView):
  """Phase 2.0: list .rrd recordings written by the recorder service.

  GET /api/v1/recordings/?scene=<uuid> ->
    {recordings: [{id, scene, start, end, size, provider, url}]}
  """
  authentication_classes = [authentication.TokenAuthentication]
  permission_classes = [permissions.IsAuthenticated]

  def get(self, request):
    from pathlib import Path

    scene_id = request.query_params.get("scene", "").strip()
    if not scene_id:
      return Response({"detail": "scene query param required"},
                      status=status.HTTP_400_BAD_REQUEST)
    try:
      scene = Scene.objects.get(pk=scene_id)
    except (Scene.DoesNotExist, ValueError):
      return Response({"detail": "scene not found"},
                      status=status.HTTP_404_NOT_FOUND)

    storage = Path(os.environ.get("RECORDER_STORAGE_DIR", "/data/recordings"))
    scene_dir = storage / str(scene.id)
    recordings = []
    if scene_dir.is_dir():
      for rrd in sorted(scene_dir.glob("*.rrd")):
        try:
          stat = rrd.stat()
        except OSError:
          continue
        # Hourly partitions: YYYY-MM-DD-HH.rrd — start = hour start (UTC).
        start_ms = 0
        end_ms = int(stat.st_mtime * 1000)
        try:
          dt = datetime.strptime(rrd.stem, "%Y-%m-%d-%H").replace(tzinfo=timezone.utc)
          start_ms = int(dt.timestamp() * 1000)
          end_ms = min(end_ms, start_ms + 3600 * 1000)
        except ValueError:
          pass
        recordings.append({
          "id": f"{scene.id}/{rrd.name}",
          "scene": str(scene.id),
          "start": start_ms,
          "end": end_ms,
          "size": stat.st_size,
          "provider": "rerun",
          "url": f"/api/v1/recordings/{scene.id}/{rrd.name}",
        })
    return Response({"recordings": recordings})


class RecordingDownloadView(APIView):
  """Serve a single .rrd file for the Rerun web viewer.

  Token auth is used by the React island (fetch + blob URL). Session auth
  covers same-origin cookie GETs if the viewer ever loads the URL directly.
  """
  authentication_classes = [
    authentication.TokenAuthentication,
    authentication.SessionAuthentication,
  ]
  permission_classes = [permissions.IsAuthenticated]

  def get(self, request, scene_id, filename):
    from pathlib import Path

    try:
      Scene.objects.get(pk=scene_id)
    except (Scene.DoesNotExist, ValueError):
      return Response({"detail": "scene not found"},
                      status=status.HTTP_404_NOT_FOUND)
    # Prevent path traversal.
    if "/" in filename or "\\" in filename or not filename.endswith(".rrd"):
      return Response({"detail": "invalid filename"},
                      status=status.HTTP_400_BAD_REQUEST)
    storage = Path(os.environ.get("RECORDER_STORAGE_DIR", "/data/recordings"))
    path = storage / str(scene_id) / filename
    if not path.is_file():
      return Response({"detail": "recording not found"},
                      status=status.HTTP_404_NOT_FOUND)
    # Inline so the Rerun web viewer can stream/parse the body as an .rrd.
    response = HttpResponse(path.open("rb"), content_type="application/octet-stream")
    response["Content-Disposition"] = f'inline; filename="{filename}"'
    # The self-hosted Rerun viewer may fetch .rrd cross-origin.
    response["Access-Control-Allow-Origin"] = "*"
    return response


class ServiceHealth(APIView):
  def checkDatabase(self):
    try:
      connection.ensure_connection()
      return True
    except OperationalError:
      return False

  def get(self, request):
    if not is_loopback_request(request):
      return Response({'detail': 'Forbidden'}, status=status.HTTP_403_FORBIDDEN)
    database_connected = self.checkDatabase()
    try:
      db_status = DatabaseStatus.objects.first() if database_connected else None
      user_count = User.objects.count() if database_connected else 0
    except OperationalError:
      database_connected = False
      db_status = None
      user_count = 0

    db_status_ready = bool(db_status and db_status.is_ready)
    ready = bool(database_connected and db_status_ready and user_count > 0)

    if ready:
      health_status = "healthy"
      http_status = status.HTTP_200_OK
    elif database_connected:
      health_status = "degraded"
      http_status = status.HTTP_202_ACCEPTED
    else:
      health_status = "unhealthy"
      http_status = status.HTTP_503_SERVICE_UNAVAILABLE

    payload = {
      "status": health_status,
      "ready": ready,
      "component": "manager",
      "timestamp": datetime.now(timezone.utc).isoformat(),
      "version": "1.0",
      "details": {
        "database": {
          "connected": database_connected,
          "schema_ready": db_status_ready,
        },
        "users": {
          "count": user_count,
        },
      },
    }

    return Response(payload, status=http_status)


class CameraManager(APIView):
  authentication_classes = [authentication.TokenAuthentication]
  permission_classes = [permissions.IsAuthenticated]

  def openPubSub(self):
    broker = os.environ.get("BROKER")
    if broker is None:
      log.error("WHY IS THERE NO BROKER?")
      return Response(status=status.HTTP_503_SERVICE_UNAVAILABLE)

    auth = os.environ.get("BROKERAUTH")
    rootcert = os.environ.get("BROKERROOTCERT")
    if rootcert is None:
      rootcert = "/run/secrets/certs/scenescape-ca.pem"
    cert = os.environ.get("BROKERCERT")

    try:
      pubsub = PubSub(auth, cert, rootcert, broker)
      pubsub.connect()
    except OSError as e:
      # Covers DNS failures (socket.gaierror), refused connections, timeouts and TLS errors.
      log.error("Unable to connect", e)
      return Response(status=status.HTTP_503_SERVICE_UNAVAILABLE)

    pubsub.loopStart()
    return pubsub

  def get(self, request, thing_type):
    query = request.data
    if not query:
      query = request.query_params

    camera = query.get('camera', None)
    if not isinstance(camera, str) or not camera.strip():
      raise ValidationError({'camera': "Must provide camera ID"})

    if thing_type == "frame":
      timestamp = query.get('timestamp', None)
      if not isinstance(timestamp, str) or not timestamp.strip():
        raise ValidationError({'timestamp': "Must provide valid timestamp"})
      try:
        get_epoch_time(timestamp)
      except ValueError:
        raise ValidationError({'timestamp': "Must provide valid timestamp"})
    elif thing_type != "video":
      return Response(status=status.HTTP_404_NOT_FOUND)

    pubsub = self.openPubSub()
    if isinstance(pubsub, Response):
      return pubsub

    # FIXME - make sure camera exists

    if thing_type == "frame":
      return self.getFrame(camera, query, pubsub)
    return self.getVideo(camera, query, pubsub)

  def getFrame(self, camera, params, pubsub):
    timestamp = params.get('timestamp', None)
    try:
      ts_epoch = get_epoch_time(timestamp)
    except ValueError:
      raise ValidationError({'timestamp': "Must provide valid timestamp"})

    query = {
      'channel': str(uuid.uuid4()),
      'timestamp': get_iso_time(ts_epoch),
    }
    if 'type' in params:
      ftype = params['type'].split()
      query['frame_type'] = ftype

    topic = PubSub.formatTopic(PubSub.CMD_CAMERA, camera_id=camera)
    jdata = f"getimage: {json.dumps(query)}"
    channelTopic = PubSub.formatTopic(PubSub.CHANNEL, channel=query['channel'])
    self.received = None
    self.imageCondition = threading.Condition()
    pubsub.addCallback(channelTopic, self.imageReceived)
    pubsub.publish(topic, jdata, qos=2)

    self.imageCondition.acquire()
    found = self.imageCondition.wait(timeout=3)
    self.imageCondition.release()
    pubsub.removeCallback(topic)

    if found and self.received:
      return Response(self.received, status=status.HTTP_200_OK)
    return Response(status=status.HTTP_404_NOT_FOUND)

  def imageReceived(self, pubsub, userdata, message):
    with self.imageCondition:
      self.received = json.loads(str(message.payload.decode("utf-8")))
      self.imageCondition.notify()
    return

  def getVideo(self, camera, params, pubsub):
    query = {
      'channel': str(uuid.uuid4()),
    }
    topic = PubSub.formatTopic(PubSub.CMD_CAMERA, camera_id=camera)
    jdata = f"getvideo: {json.dumps(query)}"
    msg = pubsub.publish(topic, jdata, qos=2)

    topic = PubSub.formatTopic(PubSub.CHANNEL, channel=query['channel'])
    data = pubsub.receiveFile(topic)
    if data is not None:
      response = HttpResponse(bytes(data))
      response['Content-Disposition'] = f"attachment; filename={camera}.mp4"
      response['Content-Type'] = "application/octet-stream"
      return response

    return Response(status=status.HTTP_404_NOT_FOUND)


class ACLCheck(APIView):
  authentication_classes = [authentication.TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  def post(self, request):
    if not isinstance(request.data, Mapping):
      log.warning('Request body must be a JSON object')
      return Response(
        {'detail': 'Request body must be a JSON object.'},
        status=status.HTTP_400_BAD_REQUEST
      )

    username = request.data.get('username')
    currentTopic = request.data.get('topic')

    if not username or not currentTopic:
      log.warning('Missing required parameters')
      return Response(
        {'detail': 'Missing required parameters.'},
        status=status.HTTP_400_BAD_REQUEST
      )

    try:
      user = User.objects.get(username=username)
    except User.DoesNotExist:
      log.warning("Access denied: unknown user '%s'.", username)
      return Response({'result': 'deny'}, status=status.HTTP_403_FORBIDDEN)

    try:
      requestedAccess = int(request.data['acc'])
    except (KeyError, TypeError, ValueError):
      log.warning('Missing or invalid acc parameter')
      return Response(
        {'detail': 'Missing or invalid acc parameter.'},
        status=status.HTTP_400_BAD_REQUEST
      )

    user_acls = PubSubACL.objects.filter(user=user)

    # Admin users have full read/write access to the broker.
    if user.is_superuser:
      return Response({'result': 'allow', 'acc': READ_AND_WRITE}, status=status.HTTP_200_OK)

    if not user_acls.exists():
      log.warning("Access denied based on ACL restrictions.")
      return Response({'result': 'deny'}, status=status.HTTP_403_FORBIDDEN)

    matchedACL = None
    for acl in user_acls:
      templateTopic = PubSub.getTopicByTemplateName(acl.topic).template
      if PubSub.match_topic(templateTopic, currentTopic):
        matchedACL = acl

    if matchedACL:
      if matchedACL.access == requestedAccess:
        return Response({'result': 'allow', 'acc': requestedAccess}, status=status.HTTP_200_OK)
      elif matchedACL.access == READ_AND_WRITE and requestedAccess == CAN_SUBSCRIBE:
        return Response({'result': 'allow', 'acc': CAN_SUBSCRIBE}, status=status.HTTP_200_OK)
      elif matchedACL.access == READ_AND_WRITE and requestedAccess == WRITE_ONLY:
        return Response({'result': 'allow', 'acc': WRITE_ONLY}, status=status.HTTP_200_OK)
      elif matchedACL.access == READ_AND_WRITE and requestedAccess == READ_ONLY:
        return Response({'result': 'allow', 'acc': CAN_SUBSCRIBE}, status=status.HTTP_200_OK)
      elif matchedACL.access == CAN_SUBSCRIBE and requestedAccess == READ_ONLY:
        return Response({'result': 'allow', 'acc': CAN_SUBSCRIBE}, status=status.HTTP_200_OK)
      elif matchedACL.access == READ_ONLY and requestedAccess == CAN_SUBSCRIBE:
        return Response({'result': 'allow', 'acc': CAN_SUBSCRIBE}, status=status.HTTP_200_OK)
      else:
        return Response({'result': 'deny'}, status=status.HTTP_403_FORBIDDEN)
    else:
      return Response({'result': 'deny'}, status=status.HTTP_403_FORBIDDEN)


class GenerateSceneMesh(APIView):
  """POST /api/v1/scene/<uuid>/generate-mesh/ — Token auth (superuser)."""
  authentication_classes = [authentication.TokenAuthentication]
  permission_classes = [permissions.IsAdminUser]

  def post(self, request, pk):
    scene = Scene.objects.filter(pk=pk).first()
    if scene is None:
      return Response(
        {"success": False, "error": "Scene not found"},
        status=status.HTTP_404_NOT_FOUND,
      )
    # Generating a mesh replaces an applied GLB, so require explicit confirmation
    if scene.use_glb_map and request.data.get("override_glb") != "true":
      return Response(
        {"success": False, "error": "A GLB map is applied to this scene. Confirm to replace it with the generated mesh.", "glb_applied": True},
        status=status.HTTP_409_CONFLICT,
      )
    mesh_type = request.data.get("mesh_type", "mesh")
    uploaded_map = request.FILES.get("map", None)
    from manager.mesh_http import start_mesh_generation_payload
    payload, code = start_mesh_generation_payload(
      scene, mesh_type, uploaded_map=uploaded_map, replace_glb=scene.use_glb_map
    )
    return Response(payload, status=code)


class GenerateSceneMeshStatus(APIView):
  """GET /api/v1/scene/<uuid>/generate-mesh-status/?request_id= — Token auth."""
  authentication_classes = [authentication.TokenAuthentication]
  permission_classes = [permissions.IsAdminUser]

  def get(self, request, pk):
    scene = Scene.objects.filter(pk=pk).first()
    if scene is None:
      return Response(
        {"success": False, "error": "Scene not found"},
        status=status.HTTP_404_NOT_FOUND,
      )
    request_id = request.query_params.get("request_id")
    from manager.mesh_http import mesh_generation_status_payload
    payload, code = mesh_generation_status_payload(scene, request_id)
    return Response(payload, status=code)


class UiBootstrap(APIView):
  """
  GET /api/v1/ui-bootstrap/?page=chrome|scenes|scene|cameras|sensors|assets|models|list-sheets&id=

  Session cookie or Token. Chrome allows anonymous; other pages need auth.
  Same payloads as former Django json_script bootstraps (host-independent UI).
  For list-sheets, id is cam|sensor|asset. For scene, id is scene UUID.
  """
  authentication_classes = [
    authentication.TokenAuthentication,
    authentication.SessionAuthentication,
  ]
  permission_classes = [permissions.AllowAny]

  def get(self, request):
    from django.http import Http404
    from django.middleware.csrf import get_token
    from manager.services.ui_bootstrap import resolve_ui_bootstrap

    page = request.query_params.get("page", "").strip()
    entity_id = request.query_params.get("id")
    # Chrome + sign-in bootstraps are public; other pages need auth.
    if page not in ("chrome", "sign-in", "signin", "login") and not request.user.is_authenticated:
      return Response(
        {"detail": "Authentication credentials were not provided."},
        status=status.HTTP_401_UNAUTHORIZED,
      )
    try:
      payload = resolve_ui_bootstrap(request, page, entity_id)
    except ValueError as exc:
      return Response(
        {"detail": str(exc)},
        status=status.HTTP_400_BAD_REQUEST,
      )
    except Http404:
      return Response(
        {"detail": "Not found."},
        status=status.HTTP_404_NOT_FOUND,
      )
    # Ensure CSRF cookie for static sign-in shells that never hit Django HTML.
    if page in ("sign-in", "signin", "login"):
      get_token(request)
    response = Response(payload)
    # Bootstrap payloads may include a DRF token; keep them out of shared caches.
    response["Cache-Control"] = "private, no-store"
    return response

