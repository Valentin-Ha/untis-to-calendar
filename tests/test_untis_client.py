import logging

import pytest
import requests
import webuntis

from untis_to_calendar.config import Config
from untis_to_calendar.core import untis_client
from untis_to_calendar.core.untis_client import UntisConnectionError, get_timetable_events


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
