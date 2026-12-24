import logging
import signal
import time
from pathlib import Path
from datetime import datetime, timedelta

from .config import Config
from .core.untis_client import UntisConnectionError, get_timetable_events
from .sinks import SinkError, create_sinks, write_to_sinks
from .sinks.ical import event_fingerprint


logger = logging.getLogger(__name__)

# Wartezeiten in Minuten nach Verbindungsfehlern zu WebUntis, danach gilt wieder UPDATE_INTERVAL
RETRY_DELAYS = (1, 2, 5)

shutdown_requested = False


def signal_handler(signum, frame):
    global shutdown_requested
    logger.info(f"Signal {signum} empfangen. Shutdown wird eingeleitet...")
    shutdown_requested = True


def get_events_hash(events) -> int:
    """Einfacher Hash zum Erkennen von Änderungen."""
    return hash(tuple(event_fingerprint(event) for event in events))


def get_retry_delay(failures: int, update_interval: int) -> int:
    """Return the minutes to wait after ``failures`` consecutive connection failures."""
    if failures > len(RETRY_DELAYS):
        return update_interval
    return min(RETRY_DELAYS[failures - 1], update_interval)


def run_scheduler() -> None:
    global shutdown_requested

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
        force=True,
    )

    signal.signal(signal.SIGTERM, signal_handler)
    signal.signal(signal.SIGINT, signal_handler)

    base_dir = Path(__file__).resolve().parent.parent.parent
    env_file = base_dir / ".env"

    config = Config.from_env(env_file)

    sinks = create_sinks(config, fallback="docker")

    # Für Change-Detection (nur fürs Log, geschrieben wird immer)
    last_hash = None

    logger.info(
        f"Scheduler gestartet. Intervall: {config.update_interval} Minuten. Modus: {config.mode or 'docker'}"
    )

    run_count = 0
    connection_failures = 0
    while not shutdown_requested:
        run_count += 1
        wait_minutes = config.update_interval
        try:
            logger.info(f"Run #{run_count}: Hole Stundenplan...")
            events, window_start, window_end = get_timetable_events(config)
            connection_failures = 0
            write_to_sinks(sinks, events, window_start, window_end)

            current_hash = get_events_hash(events)
            if current_hash != last_hash:
                logger.info("Stundenplan hat sich geändert. Calendar-App wird aktualisiert.")
                last_hash = current_hash
            else:
                logger.debug("Keine Änderungen am Stundenplan.")

            next_run = (datetime.now() + timedelta(minutes=wait_minutes)).strftime("%Y-%m-%d %H:%M")
            logger.info(f"Nächster Lauf um {next_run} (in {wait_minutes} Minuten).")

        except UntisConnectionError as e:
            # Meist vorübergehend, daher zunächst schneller wiederholen
            connection_failures += 1
            wait_minutes = get_retry_delay(connection_failures, config.update_interval)
            logger.error(f"Fehler im Scheduler-Lauf: {e}")
            logger.info(f"Nächster Versuch in {wait_minutes} {'Minute' if wait_minutes == 1 else 'Minuten'}.")
        except SinkError as e:
            # Erwarteter Fehler: Meldung reicht, kein Traceback. Kein schneller Versuch wegen Rate Limits
            logger.error(f"Fehler im Scheduler-Lauf: {e}")
            logger.info(f"Nächster Versuch in {wait_minutes} Minuten.")
        except Exception as e:
            # Z. B. falsche Zugangsdaten: schnelle Versuche könnten das Konto sperren
            connection_failures = 0
            logger.error(f"Fehler im Scheduler-Lauf: {e}", exc_info=True)
            logger.info(f"Nächster Versuch in {wait_minutes} Minuten.")

        # Sleep in kleinen Schritten für schnelleren Shutdown
        for _ in range(wait_minutes * 60):
            if shutdown_requested:
                break
            time.sleep(1)

    logger.info("Scheduler wurde ordnungsgemäß beendet.")


if __name__ == "__main__":
    run_scheduler()