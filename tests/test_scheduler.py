import datetime
import logging

import pytest

from untis_to_calendar import scheduler
from untis_to_calendar.config import Config
from untis_to_calendar.core.untis_client import UntisConnectionError
from untis_to_calendar.scheduler import get_retry_delay
from untis_to_calendar.sinks import SinkError


START = datetime.date(2025, 1, 13)
OK = ([], START, START)


@pytest.mark.parametrize(
    ("failures", "interval", "expected"),
    [(1, 15, 1), (2, 15, 2), (3, 15, 5), (4, 15, 15), (100, 15, 15), (3, 3, 3), (4, 3, 3)],
)
def test_retry_delay_grows_up_to_the_interval(failures, interval, expected):
    assert get_retry_delay(failures, interval) == expected


def run_and_collect_waits(monkeypatch, fetch_results, sink_error=None) -> list[float]:
    """Run the scheduler once per fetch result and return the minutes waited after each run."""
    config = Config(
        server="example.webuntis.com", username="user", password="pw", school="schule", update_interval=15
    )
    results = iter(fetch_results)
    waits: list[float] = []

    def fake_fetch(config):
        waits.append(0)
        result = next(results)
        if isinstance(result, Exception):
            raise result
        return result

    def fake_write(*args):
        if sink_error:
            raise sink_error

    def fake_sleep(seconds):
        waits[-1] += seconds / 60
        # Nach der vollen Wartezeit des letzten Laufs beenden
        if len(waits) == len(fetch_results) and waits[-1] >= 0.99:
            scheduler.shutdown_requested = True

    monkeypatch.setattr(scheduler, "shutdown_requested", False)
    monkeypatch.setattr(scheduler.Config, "from_env", lambda env_file: config)
    monkeypatch.setattr(scheduler, "create_sinks", lambda config, fallback: [])
    monkeypatch.setattr(scheduler, "write_to_sinks", fake_write)
    monkeypatch.setattr(scheduler, "get_timetable_events", fake_fetch)
    monkeypatch.setattr(scheduler.signal, "signal", lambda *args: None)
    monkeypatch.setattr(scheduler.logging, "basicConfig", lambda **kwargs: None)
    monkeypatch.setattr(scheduler.time, "sleep", fake_sleep)

    scheduler.run_scheduler()
    # Der letzte Lauf wird nach einer Minute abgebrochen, seine Wartezeit zählt nicht
    return [round(wait) for wait in waits[:-1]]


def test_connection_errors_are_retried_quickly_and_reset_after_success(monkeypatch, caplog):
    error = UntisConnectionError("WebUntis nicht erreichbar")

    with caplog.at_level(logging.INFO):
        waits = run_and_collect_waits(monkeypatch, [error, error, error, error, error, OK, error, OK])

    assert waits == [1, 2, 5, 15, 15, 15, 1]
    assert "Nächster Versuch in 1 Minute." in caplog.text
    assert "Nächster Versuch in 5 Minuten." in caplog.text


def test_other_errors_keep_the_normal_interval(monkeypatch):
    # Schnelle Versuche könnten bei falschen Zugangsdaten das Konto sperren
    error = RuntimeError("bad credentials")

    assert run_and_collect_waits(monkeypatch, [error, error, OK]) == [15, 15]


def test_sink_errors_keep_the_normal_interval(monkeypatch):
    # Schnelle Versuche würden ein Rate Limit des CalDAV-Servers verschärfen
    waits = run_and_collect_waits(monkeypatch, [OK, OK, OK], sink_error=SinkError("Rate Limit"))

    assert waits == [15, 15]
