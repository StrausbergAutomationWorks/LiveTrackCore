"""Tests for saw_livetrack.dataudveksleren (Denmark, backlog 395): offline, against the answers MEASURED on 2026-12-21
(bin\\dk_siri_errors_20261221.txt): a wrong password 401 invalid_client, an unknown account 400, an unknown tenant 400, an
unknown subscription 404, a spoiled token 401, an empty queue 204.
Run:  python tests/test_dataudveksleren.py
"""
import asyncio
import email.utils
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import saw_livetrack.dataudveksleren as d  # noqa: E402

T, C, S = ("%08d-1111-4111-8111-111111111111" % n for n in (1, 2, 3))
SECRET = "hunter2-very-secret"


class Resp:
    def __init__(self, status, body=b"", headers=None):
        self.status, self._body, self.headers = status, body, headers or {}
        self.content = self

    async def iter_chunked(self, n):
        for i in range(0, len(self._body), n):
            yield self._body[i:i + n]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class Session:
    """Answers the sign-in, then each DELETE from `queue`; past its end, the reader is cancelled."""

    def __init__(self, queue=(), token=None):
        self.queue, self.token = list(queue), token or [Resp(200, json.dumps({"access_token": "tok", "expires_in": 3599}).encode())]
        self.asked, self.sent = [], []

    def request(self, method, url, **kw):
        self.asked.append((method, url))
        self.sent.append(kw)
        if method == "POST":
            return self.token[0] if len(self.token) == 1 else self.token.pop(0)
        if not self.queue:
            raise asyncio.CancelledError
        x = self.queue.pop(0)
        if isinstance(x, Exception):
            raise x
        return x


def message(body=b"<x/>", age=0.0, now=1000000.0):
    return Resp(200, body, {"BrokerProperties": json.dumps({"EnqueuedTimeUtc": email.utils.formatdate(now - age, usegmt=True)})})


def reader(session, got=None, slept=None, now=1000000.0):
    async def sleep(s):
        (slept if slept is not None else []).append(s)
    return d.FeedReader(session, T, C, SECRET, "785", S, on_message=got.append if got is not None else None,
                        clock=lambda: now, sleep=sleep)


def drain(rd):
    async def go():
        try:
            await rd.run()
        except asyncio.CancelledError:
            pass
    asyncio.run(go())


class Reading(unittest.TestCase):
    def test_messages_in_order_then_quiet(self):
        got, s = [], Session([message(b"1"), message(b"2"), Resp(204), message(b"3")])
        rd = reader(s, got)
        drain(rd)
        self.assertEqual((got, rd.messages, rd.last_error), ([b"1", b"2", b"3"], 3, None))
        self.assertEqual([m for m, _ in s.asked].count("POST"), 1)
        self.assertEqual(s.asked[1][1], "https://sb-duvproddistribution.servicebus.windows.net/t-distribution-785/"
                                        "subscriptions/%s/messages/head?timeout=20" % S)

    def test_the_password_goes_to_the_sign_in_alone(self):
        s = Session([message()])
        rd = reader(s, [])
        drain(rd)
        for (method, url), kw in zip(s.asked, s.sent):
            self.assertEqual(SECRET in repr(kw), method == "POST", url)
            self.assertNotIn(SECRET, url)
        self.assertTrue(s.asked[0][1].startswith("https://login.microsoftonline.com/%s/" % T))
        self.assertNotIn(SECRET, repr(rd) + repr(rd.status()))

    def test_a_backlog_gets_a_second_reader(self):
        got = []
        s = Session([message(b"%d" % i, age=900) for i in range(6)] + [message(b"new", age=1)] + [Resp(204)] * 3)
        most = [0, 0]
        inner = s.request

        def request(method, url, **kw):
            resp = inner(method, url, **kw)
            if method == "DELETE":
                async def enter():
                    most[0] += 1
                    most[1] = max(most)
                    await asyncio.sleep(0)
                    return resp
                async def leave(*a):
                    most[0] -= 1
                    return False
                holder = type("H", (), {"__aenter__": lambda self: enter(), "__aexit__": lambda self, *a: leave()})
                return holder()
            return resp
        s.request = request
        drain(reader(s, got))
        self.assertEqual(sorted(got), sorted([b"%d" % i for i in range(6)] + [b"new"]))
        self.assertEqual(most[1], 2)

    def test_a_spoiled_token_is_replaced_once(self):
        got, s = [], Session([Resp(401), message(b"1")])
        rd = reader(s, got)
        drain(rd)
        self.assertEqual((got, [m for m, _ in s.asked].count("POST"), rd.refused), ([b"1"], 2, None))

    def test_trouble_is_waited_out(self):
        got, slept = [], []
        s = Session([OSError("x"), Resp(500), Resp(429), message(b"1"), Resp(503), message(b"2")])
        rd = reader(s, got, slept)
        with self.assertLogs(d._LOGGER, "WARNING") as log:
            drain(rd)
        self.assertEqual((got, slept), ([b"1", b"2"], [5.0, 15.0, 60.0, 5.0]))
        self.assertEqual(len(log.output), 2)        # once per run of failures
        self.assertNotIn(SECRET, "".join(log.output))

    def test_a_refusal_is_timed(self):
        s = Session([Resp(404)] * 2)
        rd = reader(s, [])
        with self.assertLogs(d._LOGGER, "WARNING"):
            drain(rd)
        self.assertEqual(rd.refused, d.INVALID_SUBSCRIPTION)
        self.assertEqual(rd.refused_for(1000000.0 + 700), 700)

    def test_a_consumer_that_cannot_read_a_message_does_not_stop_it(self):
        def bad(body):
            raise ValueError("no")
        rd = d.FeedReader(Session([message(), message()]), T, C, SECRET, "785", S, on_message=bad, clock=lambda: 1e6)
        drain(rd)
        self.assertEqual((rd.messages, rd.bad_messages), (2, 2))

    def test_ids_only_in_the_address(self):
        for args in ((T + "/x", C, "785", S), (T, "me", "785", S), (T, C, "785/..", S), (T, C, "785", "head?x")):
            with self.assertRaises(ValueError):
                d.FeedReader(None, args[0], args[1], SECRET, args[2], args[3])


class Form(unittest.TestCase):
    def check(self, session, sub=S, tenant=T, client=C, secret=SECRET):
        return asyncio.run(d.check(session, tenant, client, secret, "785", sub))

    def refusal(self, status, error):
        return Session(token=[Resp(status, json.dumps({"error": error}).encode())])

    def test_each_wrong_value_is_named(self):
        self.assertIsNone(self.check(Session([message()])))
        self.assertIsNone(self.check(Session([Resp(204)])))
        self.assertEqual(self.check(self.refusal(401, "invalid_client")), d.INVALID_AUTH)
        self.assertEqual(self.check(self.refusal(400, "unauthorized_client")), d.INVALID_AUTH)
        self.assertEqual(self.check(self.refusal(400, "invalid_request")), d.INVALID_AUTH)
        self.assertEqual(self.check(Session([Resp(404)])), d.INVALID_SUBSCRIPTION)
        self.assertEqual(self.check(Session([Resp(401), Resp(401)])), d.INVALID_SUBSCRIPTION)
        self.assertEqual(self.check(Session([Resp(500)])), d.CANNOT_CONNECT)
        self.assertEqual(self.check(Session([OSError()])), d.CANNOT_CONNECT)

    def test_nothing_is_asked_for_a_value_that_cannot_be_right(self):
        s = Session()
        self.assertEqual(self.check(s, tenant="x"), d.INVALID_AUTH)
        self.assertEqual(self.check(s, secret=" "), d.INVALID_AUTH)
        self.assertEqual(self.check(s, sub="x"), d.INVALID_SUBSCRIPTION)
        self.assertEqual(self.check(s, sub="amqps://sb-x.servicebus.windows.net/t-distribution-789/" + S), d.INVALID_SUBSCRIPTION)
        self.assertEqual(s.asked, [])

    def test_the_portal_address(self):
        self.assertEqual(d.parse_subscription(" amqps://sb-duvproddistribution.servicebus.windows.net/t-distribution-785/%s " % S.upper()),
                         ("785", S))
        self.assertEqual(d.parse_subscription(S), (None, S))
        self.assertEqual(d.parse_subscription("785"), (None, None))
        self.assertEqual(d.parse_subscription(None), (None, None))


if __name__ == "__main__":
    unittest.main()
