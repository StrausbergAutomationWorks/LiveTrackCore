"""Dataudveksleren (Denmark's national access point): one SIRI feed read over plain HTTPS. No Home Assistant imports.

Rejseplanen's live times are PUSHED: each user makes a free account at the Danish Road Directorate's portal, a service
account in it, and one subscription per operator (decided 2026-12-18: each user's own). A subscription is a queue of XML
messages on Azure Service Bus. This module reads it with an aiohttp session the caller already has (Home Assistant's), so
it needs no package of Microsoft's (MEASURED 2026-12-21: the token in 0.4 s, valid an hour; a message in 0.5 s at the
median).

HOW. A token from Microsoft Entra ID (client credentials: tenant, service account id, its password), then Service Bus's
REST "receive and delete", `DELETE .../messages/head?timeout=20`: the answer waits up to 20 s for a message, HTTP 200 with
one or 204 with none. One reader per subscription; a second while the queue holds old messages (CATCHUP_AGE_S), as after
a restart: unread messages are kept about 30 minutes (MEASURED), so a short stop loses nothing and a long one leaves a
gap the timetable fills.

! TWO READERS ON ONE SUBSCRIPTION SPLIT IT (MEASURED: two connections, no message in common). A subscription belongs to one
Home Assistant and one consumer. A message lost on its way is not asked for again: the next update replaces it.

The password is sent to login.microsoftonline.com alone; no error text here carries it or a token.
"""

from __future__ import annotations

import asyncio
import email.utils
import json
import logging
import re
import time
from typing import Any, Callable

_LOGGER = logging.getLogger(__name__)

PORTAL_URL = "https://du-portal-ui.dataudveksler.app.vd.dk"
NAMESPACE = "https://sb-duvproddistribution.servicebus.windows.net"
TOKEN_URL = "https://login.microsoftonline.com/%s/oauth2/v2.0/token"
SCOPE = "https://servicebus.azure.net/.default"

LONG_POLL_S = 20
REQUEST_TIMEOUT_S = 45.0
MAX_BODY = 8 * 1024 * 1024
# A token is asked for again this long before it runs out.
TOKEN_MARGIN_S = 300.0
# A message this old means a backlog: a second reader helps until messages are CAUGHT_UP_S old.
CATCHUP_AGE_S = 60.0
CAUGHT_UP_S = 10.0
BACKOFF_S = (5.0, 15.0, 60.0, 300.0)

INVALID_AUTH = "invalid_auth"
INVALID_SUBSCRIPTION = "invalid_subscription"
CANNOT_CONNECT = "cannot_connect"

_GUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.I)
_AMQP = re.compile(r"t-distribution-(\d+)/(?:subscriptions/)?([0-9a-f-]{36})", re.I)


class DataudvekslerenError(Exception):
    """Base error for this client."""


class Unavailable(DataudvekslerenError):
    """Transport failure, or an answer that is neither a message nor a refusal."""


class Refused(DataudvekslerenError):
    """`kind`: INVALID_AUTH (the account's values) or INVALID_SUBSCRIPTION (the subscription's)."""

    def __init__(self, kind: str, text: str) -> None:
        super().__init__(text)
        self.kind = kind


def guid(text: Any) -> str | None:
    """The id in a pasted value, lower case; None when it is not one."""
    s = str(text or "").strip()
    return s.lower() if _GUID.fullmatch(s) else None


def parse_subscription(text: Any) -> tuple[str | None, str | None]:
    """(dataset, subscription id) from what the portal shows: the whole AMQP URL ("amqps://.../t-distribution-785/<id>"),
    or the id alone (dataset None). (None, None) when it is neither."""
    s = str(text or "").strip()
    m = _AMQP.search(s)
    if m and guid(m.group(2)):
        return m.group(1), m.group(2).lower()
    return None, guid(s)


class FeedReader:
    """One subscription, read until cancelled: `on_message(body)` is called on the event loop for each message, oldest
    first. Nothing here raises out of run(): a failure is kept (`status()`) and tried again."""

    def __init__(self, session: Any, tenant: str, client_id: str, secret: str, dataset: str, subscription: str,
                 on_message: Callable[[bytes], None] | None = None, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], Any] = asyncio.sleep) -> None:
        for name, value in (("tenant", tenant), ("client id", client_id), ("subscription", subscription)):
            if guid(value) is None:
                raise ValueError("the %s is not an id" % name)
        if not str(dataset).isdigit():
            raise ValueError("the dataset is not a number")
        self._session, self._secret = session, secret
        self._tenant, self._client = guid(tenant), guid(client_id)
        self.dataset, self._sub = str(dataset), guid(subscription)
        self._on_message, self._clock, self._sleep = on_message, clock, sleep
        self._token: str | None = None
        self._token_until = 0.0
        self._token_lock = asyncio.Lock()
        self.messages = self.bad_messages = 0
        self.last_message_at: float | None = None
        self.last_answer_at: float | None = None
        self.last_error: str | None = None
        self.refused: str | None = None
        self.refused_since: float | None = None

    def __repr__(self) -> str:
        return "FeedReader(%s)" % self.dataset

    def status(self) -> dict[str, Any]:
        """For diagnostics: no secret, no token, no id."""
        return {"dataset": self.dataset, "messages": self.messages, "bad_messages": self.bad_messages,
                "last_message_at": self.last_message_at, "last_answer_at": self.last_answer_at,
                "last_error": self.last_error, "refused": self.refused}

    def refused_for(self, now: float) -> float:
        """How long, in seconds, the service has been refusing the user's values; 0 when it is not."""
        return 0.0 if self.refused_since is None else max(0.0, now - self.refused_since)

    async def _request(self, method: str, url: str, **kw: Any) -> tuple[int, bytes, Any]:
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT_S):
                async with self._session.request(method, url, **kw) as resp:
                    body = b""
                    async for chunk in resp.content.iter_chunked(65536):
                        body += chunk
                        if len(body) > MAX_BODY:
                            raise Unavailable("an answer of more than %d bytes" % MAX_BODY)
                    return resp.status, body, resp.headers
        except (DataudvekslerenError, asyncio.CancelledError):
            raise
        except Exception as err:  # noqa: BLE001 - aiohttp's errors, by name only: it is not imported here
            raise Unavailable(type(err).__name__) from None

    async def _bearer(self) -> str:
        async with self._token_lock:
            if self._token is not None and self._clock() < self._token_until:
                return self._token
            status, body, _ = await self._request("POST", TOKEN_URL % self._tenant, data={
                "grant_type": "client_credentials", "client_id": self._client, "client_secret": self._secret,
                "scope": SCOPE})
            try:
                answer = json.loads(body)
            except ValueError:
                answer = {}
            if status == 200 and answer.get("access_token"):
                self._token = answer["access_token"]
                self._token_until = self._clock() + max(60.0, float(answer.get("expires_in") or 0) - TOKEN_MARGIN_S)
                return self._token
            if status in (400, 401):
                raise Refused(INVALID_AUTH, "the sign-in was refused (%s)" % (str(answer.get("error"))[:40]))
            raise Unavailable("HTTP %s at the sign-in" % status)

    async def receive(self, wait_s: int = LONG_POLL_S) -> tuple[bytes, float | None] | None:
        """One message and when it was queued, or None when none came within `wait_s`. Raises Refused or Unavailable."""
        url = "%s/t-distribution-%s/subscriptions/%s/messages/head?timeout=%d" % (NAMESPACE, self.dataset, self._sub, wait_s)
        for again in (False, True):
            token = await self._bearer()
            status, body, headers = await self._request("DELETE", url, headers={"Authorization": "Bearer " + token})
            if status != 401 or again:
                break
            self._token = None      # it ran out early: one new token, then believe the refusal
        if status == 200:
            return body, self._queued_at(headers)
        if status == 204:
            return None
        if status in (401, 403):
            raise Refused(INVALID_SUBSCRIPTION, "HTTP %s from the feed" % status)
        if status in (404, 410):
            raise Refused(INVALID_SUBSCRIPTION, "no such subscription (HTTP %s)" % status)
        raise Unavailable("HTTP %s from the feed" % status)

    @staticmethod
    def _queued_at(headers: Any) -> float | None:
        try:
            text = json.loads(headers.get("BrokerProperties") or "{}").get("EnqueuedTimeUtc")
            return email.utils.parsedate_to_datetime(text).timestamp() if text else None
        except (TypeError, ValueError, AttributeError):
            return None

    async def _one(self) -> float | None:
        """Receive and hand on one message. How old it was, in seconds; None when none came."""
        got = await self.receive()
        now = self._clock()
        self.last_answer_at, self.last_error, self.refused, self.refused_since = now, None, None, None
        if got is None:
            return None
        body, queued = got
        self.messages += 1
        self.last_message_at = now
        try:
            if self._on_message is not None:
                self._on_message(body)
        except ValueError as err:
            self.bad_messages += 1
            _LOGGER.debug("dataset %s: a message was not read: %s", self.dataset, str(err)[:120])
        return 0.0 if queued is None else now - queued

    async def _help(self) -> None:
        """The second reader: until the queue is empty or its messages are new, or anything fails."""
        try:
            while True:
                age = await self._one()
                if age is None or age < CAUGHT_UP_S:
                    return
        except DataudvekslerenError:
            return      # the first reader meets the same trouble and says so

    async def run(self) -> None:
        """Read until cancelled."""
        failures = 0
        helper: asyncio.Task | None = None
        try:
            while True:
                try:
                    age = await self._one()
                    failures = 0
                    if age is not None and age > CATCHUP_AGE_S and (helper is None or helper.done()):
                        helper = asyncio.create_task(self._help())
                    continue
                except Refused as err:
                    self.last_error, self.refused = str(err), err.kind
                    if self.refused_since is None:
                        self.refused_since = self._clock()
                except Unavailable as err:
                    self.last_error = str(err)
                if failures == 0:
                    _LOGGER.warning("Dataudveksleren, dataset %s: %s; trying again. The trains run on the timetable "
                                    "meanwhile", self.dataset, self.last_error)
                await self._sleep(BACKOFF_S[min(failures, len(BACKOFF_S) - 1)])
                failures += 1
        finally:
            if helper is not None and not helper.done():
                helper.cancel()


async def check(session: Any, tenant: Any, client_id: Any, secret: Any, dataset: str, subscription: Any) -> str | None:
    """The setup form's check: None when the values open the feed, else INVALID_AUTH, INVALID_SUBSCRIPTION or
    CANNOT_CONNECT. It signs in and asks for one message (which, if there is one, is used up: the next replaces it)."""
    said, sub = parse_subscription(subscription)
    if sub is None or (said is not None and said != str(dataset)):
        return INVALID_SUBSCRIPTION
    if guid(tenant) is None or guid(client_id) is None or not str(secret or "").strip():
        return INVALID_AUTH
    try:
        await FeedReader(session, tenant, client_id, str(secret).strip(), dataset, sub).receive(wait_s=1)
    except Refused as err:
        return err.kind
    except DataudvekslerenError:
        return CANNOT_CONNECT
    return None
