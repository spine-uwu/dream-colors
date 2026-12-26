"""Idempotency-Key support for endpoints that must not run twice.

    class CheckoutView(APIView):
        @idempotent("checkout", atomic=True)
        def post(self, request): ...

A client sends ``Idempotency-Key: <unique string>``. The first request runs
normally and its successful response is stored. Repeating the request with
the same key returns that stored response (header ``Idempotent-Replayed:
true``) without running anything again.

Rules
-----
* The key is optional; without it the endpoint behaves as before.
* Keys are scoped to the user and the operation, so two users (or a checkout
  and a refund) may use the same string.
* Same key, different request (path or body) -> 422.
* Same key while the first request is still running -> 409 with Retry-After.
* Only successful (2xx) responses are stored. An error releases the key, so
  the client can fix the problem and try again with the same key.
* ``atomic=True`` runs the handler and the storing of its response in ONE
  database transaction: either both happen or neither, even if the server
  dies half way. Use it for handlers that only touch the database. Handlers
  that call an external service (a payment gateway) must not hold a database
  transaction open during that call, so they run with ``atomic=False``; their
  own business rules already refuse a second execution.
* A request that died without finishing is taken over after
  IDEMPOTENCY_LOCK_SECONDS; finished records expire after
  IDEMPOTENCY_TTL_HOURS (purge_idempotency_keys deletes them).
"""
import functools
import hashlib
import json
import re
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response

from .models import IdempotencyRecord

HEADER = "Idempotency-Key"
KEY_PATTERN = re.compile(r"^[A-Za-z0-9._:\-]{8,128}$")

RUN, REPLAY, BUSY, MISMATCH = "run", "replay", "busy", "mismatch"


def _fingerprint(request):
    data = request.data

    if hasattr(data, "lists"):           # form data
        data = {k: (v if len(v) > 1 else v[0]) for k, v in data.lists()}

    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)

    return hashlib.sha256(
        f"{request.method}\n{request.path}\n{canonical}".encode()
    ).hexdigest()


def _begin(user, scope, key, request_hash):
    """Claim the key. Returns (what to do, the record)."""
    ttl = timedelta(hours=settings.IDEMPOTENCY_TTL_HOURS)
    lock = timedelta(seconds=settings.IDEMPOTENCY_LOCK_SECONDS)

    for _ in range(5):
        now = timezone.now()

        # The unique constraint decides who runs when requests race.
        try:
            with transaction.atomic():
                record = IdempotencyRecord.objects.create(
                    user=user, scope=scope, key=key, request_hash=request_hash,
                    locked_at=now, expires_at=now + ttl,
                )
            return RUN, record
        except IntegrityError:
            pass

        record = IdempotencyRecord.objects.filter(
            user=user, scope=scope, key=key
        ).first()

        if record is None:               # released in the meantime: claim it
            continue

        if record.expires_at <= now:     # too old to honour: forget it
            IdempotencyRecord.objects.filter(
                pk=record.pk, expires_at__lte=now
            ).delete()
            continue

        if record.request_hash != request_hash:
            return MISMATCH, record

        if record.state == IdempotencyRecord.State.COMPLETED:
            return REPLAY, record

        if now - record.locked_at < lock:
            return BUSY, record

        # The first attempt never finished (its process died). Take it over,
        # but only one of several competing retries may win.
        taken = IdempotencyRecord.objects.filter(
            pk=record.pk,
            state=IdempotencyRecord.State.IN_PROGRESS,
            locked_at=record.locked_at,
        ).update(locked_at=now)

        if taken:
            record.locked_at = now
            return RUN, record

    return BUSY, None


def _succeeded(response):
    return 200 <= response.status_code < 300 and hasattr(response, "data")


def _complete(record, response):
    data = response.data
    body = None if data is None else json.loads(JSONRenderer().render(data))

    IdempotencyRecord.objects.filter(pk=record.pk).update(
        state=IdempotencyRecord.State.COMPLETED,
        response_status=response.status_code,
        response_body=body,
        completed_at=timezone.now(),
    )


def _release(record):
    IdempotencyRecord.objects.filter(
        pk=record.pk, state=IdempotencyRecord.State.IN_PROGRESS
    ).delete()


def idempotent(scope, atomic=False):
    def decorator(handler):
        @functools.wraps(handler)
        def wrapper(self, request, *args, **kwargs):
            key = request.headers.get(HEADER)

            if key is None:
                return handler(self, request, *args, **kwargs)

            if not KEY_PATTERN.match(key):
                return Response(
                    {"detail": f"{HEADER} must be 8 to 128 characters: letters, "
                               "digits and . _ : -"},
                    status=400,
                )

            outcome, record = _begin(
                request.user, scope, key, _fingerprint(request)
            )

            if outcome == REPLAY:
                return Response(
                    record.response_body,
                    status=record.response_status,
                    headers={"Idempotent-Replayed": "true"},
                )

            if outcome == MISMATCH:
                return Response(
                    {"detail": f"This {HEADER} was already used for a different "
                               "request. Use a new key for a new request."},
                    status=422,
                )

            if outcome == BUSY:
                return Response(
                    {"detail": f"A request with this {HEADER} is still being "
                               "processed. Retry shortly."},
                    status=409,
                    headers={"Retry-After": "1"},
                )

            try:
                if atomic:
                    with transaction.atomic():
                        response = handler(self, request, *args, **kwargs)

                        if _succeeded(response):
                            _complete(record, response)
                else:
                    response = handler(self, request, *args, **kwargs)

                    if _succeeded(response):
                        _complete(record, response)
            except BaseException:
                _release(record)
                raise

            if not _succeeded(response):
                _release(record)

            return response

        return wrapper

    return decorator