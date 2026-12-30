# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Security audit trail: authentication events, REST mutations and REST error handling."""

import logging
import re
import uuid

from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.db import transaction
from django.dispatch import receiver
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler as drfExceptionHandler, set_rollback

securityLog = logging.getLogger('security')

_CONTROL_CHARS = re.compile(r'[\x00-\x1f\x7f]')
# Django usernames are up to 150 characters; truncating them would make two accounts that share a
# prefix indistinguishable in the trail
_MAX_VALUE_LENGTH = 150


def clean(value):
  """Make an untrusted value safe for a single log line."""
  return _CONTROL_CHARS.sub('_', str(value))[:_MAX_VALUE_LENGTH]


def clientIp(request):
  if request is None:
    return '-'
  return clean(request.META.get('REMOTE_ADDR', '-'))


def actingUser(request):
  """Best effort: this runs while handling errors, and resolving a DRF request's lazy `user`
  authenticates the request, which can fail again (for example on a database error)."""
  try:
    user = getattr(request, 'user', None)
    if user is not None and getattr(user, 'is_authenticated', False):
      return clean(getattr(user, 'username', 'unknown'))
  except Exception:
    return 'unknown'
  return 'anonymous'


def auditMutation(request, action, thingType, uid):
  """Record a successful mutation once its transaction commits, so that a request that is rolled
  back afterwards leaves no success record. The values are captured now, not at commit time."""
  message = "REST %s %s %s by user=%s ip=%s" % (action, clean(thingType), clean(uid),
                                               actingUser(request), clientIp(request))
  transaction.on_commit(lambda: securityLog.info("%s", message))


def auditTokenIssued(request, user):
  """POST /api/v1/auth authenticates without a Django login, so no `user_logged_in` is sent."""
  securityLog.info("Token issued user=%s ip=%s", clean(user.get_username()), clientIp(request))


@receiver(user_logged_in)
def _logLogin(sender, request, user, **kwargs):
  securityLog.info("Login succeeded user=%s ip=%s", clean(user.get_username()), clientIp(request))


@receiver(user_logged_out)
def _logLogout(sender, request, user, **kwargs):
  name = clean(user.get_username()) if user is not None else 'anonymous'
  securityLog.info("Logout user=%s ip=%s", name, clientIp(request))


@receiver(user_login_failed)
def _logLoginFailed(sender, credentials, request=None, **kwargs):
  # Never log the password; the username is attacker controlled and is cleaned.
  securityLog.warning("Login failed user=%s ip=%s", clean(credentials.get('username', '-')),
                      clientIp(request))


def exceptionHandler(exc, context):
  """DRF exception handler: DRF's own responses are kept, unexpected errors become a generic 500.

  The 500 body carries only a correlation id; the full traceback is logged under the same id.
  """
  response = drfExceptionHandler(exc, context)
  request = context.get('request')
  if response is not None:
    if response.status_code in (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN):
      securityLog.warning("REST access denied status=%s user=%s ip=%s path=%s", response.status_code,
                          actingUser(request), clientIp(request),
                          clean(getattr(request, 'path', '-')))
    return response

  # The response replaces the exception, so Django's ATOMIC_REQUESTS wrapper no longer sees it:
  # roll back the request's writes here, as DRF's own handler does for the errors it handles.
  set_rollback()
  correlationId = uuid.uuid4().hex
  securityLog.error("Unhandled REST error correlation_id=%s user=%s ip=%s method=%s path=%s",
                    correlationId, actingUser(request), clientIp(request),
                    clean(getattr(request, 'method', '-')), clean(getattr(request, 'path', '-')),
                    exc_info=(type(exc), exc, exc.__traceback__))
  return Response({'error': 'Internal server error', 'correlation_id': correlationId},
                  status=status.HTTP_500_INTERNAL_SERVER_ERROR)
