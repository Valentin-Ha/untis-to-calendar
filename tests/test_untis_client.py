import datetime
import json
import logging

import pytest
import requests
import webuntis

from untis_to_calendar.config import Config
from untis_to_calendar.core import untis_client
from untis_to_calendar.core.untis_client import (
    FETCH_DAYS,
    REQUEST_TIMEOUT,
    UntisConnectionError,
    fetch_timetable,
    get_timetable_events,
)


START = datetime.date(2025, 1, 13)
FULL_END = START + datetime.timedelta(days=FETCH_DAYS)


def make_config() -> Config:
    return Config(
        server="example.webuntis.com",
        username="user",
        password="pw",
        school="schule",
    )


def fake_session(login_error: Exception):
    class FakeSession:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def login(self):
            raise login_error

    return FakeSession


def test_network_error_on_login_raises_untis_connection_error(monkeypatch, caplog):
    error = requests.exceptions.ConnectionError("Connection reset by peer")
    monkeypatch.setattr(untis_client.webuntis, "Session", fake_session(error))

    with caplog.at_level(logging.INFO), pytest.raises(UntisConnectionError, match="WebUntis nicht erreichbar") as exc_info:
        get_timetable_events(make_config())

    # Kein verketteter Traceback und kein irreführender Hinweis auf die Zugangsdaten
    assert exc_info.value.__suppress_context__
    assert "Prüfpunkte" not in caplog.text
    assert "Login fehlgeschlagen" not in caplog.text


def test_bad_credentials_keep_hint_and_original_error(monkeypatch, caplog):
    error = webuntis.errors.BadCredentialsError("bad credentials")
    monkeypatch.setattr(untis_client.webuntis, "Session", fake_session(error))

    with caplog.at_level(logging.INFO), pytest.raises(webuntis.errors.BadCredentialsError):
        get_timetable_events(make_config())

    assert "Login fehlgeschlagen" in caplog.text
    assert "Prüfpunkte" in caplog.text


class FakeTimetableSession:
    """Answers my_timetable() like WebUntis; rejects every range that ends after last_allowed."""

    def __init__(self, periods=("Stunde",), last_allowed=None, network_error_from=None):
        self.periods = list(periods)
        self.last_allowed = last_allowed
        self.network_error_from = network_error_from
        self.requested_ends = []

    def my_timetable(self, start, end):
        self.requested_ends.append(end)
        if self.last_allowed and end > self.last_allowed:
            raise webuntis.errors.DateNotAllowed("no allowed date")
        if self.network_error_from and end >= self.network_error_from:
            raise requests.exceptions.ReadTimeout("Read timed out")
        return self.periods


def test_full_range_needs_only_one_request():
    session = FakeTimetableSession()

    assert fetch_timetable(session, START) == (["Stunde"], FULL_END)
    assert session.requested_ends == [FULL_END]


def test_empty_range_needs_only_one_request():
    session = FakeTimetableSession(periods=())

    assert fetch_timetable(session, START) == ([], START)
    assert session.requested_ends == [FULL_END]


def test_rejected_full_range_falls_back_to_probing(caplog):
    last_allowed = START + datetime.timedelta(days=4)
    session = FakeTimetableSession(last_allowed=last_allowed)

    with caplog.at_level(logging.WARNING):
        assert fetch_timetable(session, START) == (["Stunde"], last_allowed)

    assert len(caplog.records) == 1
    assert f"nutze Daten bis {last_allowed}" in caplog.text


def test_network_error_does_not_start_probing():
    session = FakeTimetableSession(network_error_from=START)

    with pytest.raises(requests.exceptions.ReadTimeout):
        fetch_timetable(session, START)

    assert session.requested_ends == [FULL_END]


def test_network_error_while_probing_is_raised_instead_of_returning_partial_data():
    session = FakeTimetableSession(
        last_allowed=START + datetime.timedelta(days=10),
        network_error_from=START + datetime.timedelta(days=3),
    )

    with pytest.raises(requests.exceptions.ReadTimeout):
        fetch_timetable(session, START)


def test_every_webuntis_request_has_a_timeout(monkeypatch):
    """Runs the real webuntis library; only the network layer is replaced."""
    today = datetime.date.today()
    results = {
        "authenticate": {"sessionId": "abc", "personId": 1, "personType": 5},
        "getSchoolyears": [
            {
                "id": 1,
                "name": "Schuljahr",
                "startDate": int((today - datetime.timedelta(days=100)).strftime("%Y%m%d")),
                "endDate": int((today + datetime.timedelta(days=100)).strftime("%Y%m%d")),
            }
        ],
    }
    requested = []

    def fake_send(self, request, timeout=None, **kwargs):
        body = json.loads(request.body)
        requested.append((body["method"], timeout))
        response = requests.Response()
        response.status_code = 200
        response.url = request.url
        response.request = request
        response._content = json.dumps(
            {"jsonrpc": "2.0", "id": body["id"], "result": results.get(body["method"], [])}
        ).encode()
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", fake_send)

    events, _, _ = get_timetable_events(make_config())

    assert events == []
    assert [method for method, _ in requested].count("getTimetable") == 1
    assert {timeout for _, timeout in requested} == {REQUEST_TIMEOUT}
