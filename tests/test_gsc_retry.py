"""Search Console queries retry a slow or failing answer a bounded number of times."""
import pytest
import requests

from ace import gsc


class Resp:
    def __init__(self, code, rows=None):
        self.status_code, self._rows = code, rows or []

    def json(self):
        return {"rows": self._rows}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


class Session:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), 0

    def post(self, url, json, timeout):
        self.calls += 1
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


def test_a_read_timeout_is_retried_then_succeeds():
    s = Session([requests.ReadTimeout("slow"), Resp(200, [{"keys": ["a"]}])])
    slept = []
    resp = gsc._post(s, "u", {}, sleep=slept.append)
    assert resp.status_code == 200 and s.calls == 2 and slept == [gsc.QUERY_RETRY_PAUSE]


def test_5xx_and_429_are_retried_and_the_last_answer_is_returned():
    s = Session([Resp(503), Resp(429), Resp(500)])
    resp = gsc._post(s, "u", {}, sleep=lambda _: None)
    assert resp.status_code == 500 and s.calls == gsc.QUERY_TRIES


def test_a_client_error_is_not_retried():
    s = Session([Resp(403)])
    assert gsc._post(s, "u", {}, sleep=lambda _: None).status_code == 403 and s.calls == 1


def test_timeouts_on_every_try_raise():
    s = Session([requests.ReadTimeout("slow")] * gsc.QUERY_TRIES)
    with pytest.raises(requests.ReadTimeout):
        gsc._post(s, "u", {}, sleep=lambda _: None)
    assert s.calls == gsc.QUERY_TRIES


def test_query_pages_through_retries(monkeypatch):
    monkeypatch.setattr(gsc, "QUERY_RETRY_PAUSE", 0)
    s = Session([requests.ConnectionError("reset"), Resp(200, [{"keys": ["x"], "clicks": 1}])])
    assert gsc._query(s, "sc-domain:x.com", {"dimensions": ["page"]}) == [{"keys": ["x"], "clicks": 1}]
