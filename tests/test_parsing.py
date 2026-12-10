from datetime import date, datetime, timezone

import pytest
import requests

from wikipipe import wiki
from wikipipe.http import ApiError, Client


def test_views_url_encodes_titles():
    url = wiki.views_url("Detoxification (alternative medicine)", date(2015, 7, 1), date(2026, 12, 9))
    assert url.endswith("/Detoxification_%28alternative_medicine%29/daily/2015070100/2026120900")
    assert "AC%2FDC" in wiki.views_url("AC/DC", date(2026, 1, 1), date(2026, 1, 2))


def test_parse_views():
    raw = {"items": [{"timestamp": "2026120800", "views": 1866}, {"timestamp": "2026120900", "views": 0}]}
    assert wiki.parse_views(raw, 7) == [(7, date(2026, 12, 8), 1866), (7, date(2026, 12, 9), 0)]
    assert wiki.parse_views({"items": []}, 7) == []


def test_parse_rc_flags_and_delta():
    row = wiki.parse_rc({"type": "edit", "pageid": 5, "revid": 99, "timestamp": "2026-12-10T21:43:27Z",
                         "oldlen": 100, "newlen": 90, "minor": "", "anon": ""})
    assert row["rev_id"] == 99 and row["page_id"] == 5
    assert row["edited_at"] == datetime(2026, 12, 10, 21, 43, 27, tzinfo=timezone.utc)
    assert row["size_delta"] == -10
    assert row["is_minor"] and row["is_anon"] and not row["is_bot"] and not row["is_new_page"]
    assert wiki.parse_rc({"type": "new", "pageid": 5, "revid": 1, "timestamp": "2026-12-10T00:00:00Z",
                          "newlen": 50})["is_new_page"]


def test_parse_revisions_delta_within_batch():
    revs = [{"revid": 1, "parentid": 0, "timestamp": "2026-12-01T00:00:00Z", "size": 100},
            {"revid": 2, "parentid": 1, "timestamp": "2026-12-02T00:00:00Z", "size": 130, "minor": ""}]
    rows = wiki.parse_revisions(revs, 5)
    assert [r["size_delta"] for r in rows] == [None, 30]
    assert rows[0]["is_new_page"] and rows[1]["is_minor"] and rows[1]["is_bot"] is None


# --- HTTP client retries -------------------------------------------------------------

class FakeResponse:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self._body, self.headers, self.text = status, body, headers or {}, str(body)

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, responses):
        self.responses, self.headers = list(responses), {}

    def get(self, url, params=None, timeout=None):
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def client_with(*responses):
    sleeps = []
    return Client(min_interval=0, session=FakeSession(responses), sleep=sleeps.append), sleeps


def test_retries_429_honoring_retry_after_then_succeeds():
    c, sleeps = client_with(FakeResponse(429, "slow down", {"Retry-After": "47"}),
                            requests.ConnectionError("reset"), FakeResponse(200, {"ok": 1}))
    assert c.get_json("u") == {"ok": 1}
    assert 47 in sleeps and c.requests_made == 3


def test_maxlag_is_retried():
    c, _ = client_with(FakeResponse(200, {"error": {"code": "maxlag"}}), FakeResponse(200, {"query": {}}))
    assert c.get_json("u") == {"query": {}}


def test_client_errors_are_not_retried():
    c, _ = client_with(FakeResponse(403, "forbidden"))
    with pytest.raises(ApiError):
        c.get_json("u")
    assert c.requests_made == 1


def test_404_allowed_returns_none():
    c, _ = client_with(FakeResponse(404, {}))
    assert c.get_json("u", allow_404=True) is None


def test_gives_up_after_max_retries():
    c, _ = client_with(*[FakeResponse(503, "down")] * 6)
    with pytest.raises(ApiError, match="giving up"):
        c.get_json("u")
