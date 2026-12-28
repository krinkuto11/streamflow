"""Refresh live Dispatcharr data before releasing an interrupted Full Check."""
import logging
import time

from apps.config.dispatcharr_config import get_dispatcharr_config
from apps.core.dispatcharr_gate import gate
from apps.udi import get_udi_manager
from apps.udi.fetcher import UDIFetcher

logger = logging.getLogger(__name__)


def startup_udi_refresh(manager):
    """Keep normal startup bounded. A pending run may outlast the first five minutes."""
    fetcher = UDIFetcher()
    deadline = time.monotonic() + 300
    check = manager.full_check
    while True:
        try:
            candidate = check.restart_candidate()
        except Exception:
            # A checkpoint read failure must not block the ordinary inventory refresh.
            logger.exception("Could not verify startup recovery. Leaving the Full Check paused")
            with check.lock:
                check.pending_restart = None
            candidate = None
        if not candidate and time.monotonic() >= deadline:
            logger.warning("Dispatcharr unavailable at startup. Use Reload UDI on the dashboard.")
            return

        access = gate.status(get_dispatcharr_config())
        # A saved pause belongs to one credential. The shared gate suppresses the
        # rejected key locally but allows verification of a replacement on boot.
        delay = 10 if time.monotonic() < deadline else 60
        if not access['retry_after'] and fetcher.test_connection(fresh=bool(candidate)):
            try:
                udi = get_udi_manager()
                ready = udi.initialize(force_refresh=True) and udi.is_network_ready()
            except Exception:
                logger.exception("Background startup UDI refresh failed")
                ready = False
            if not candidate:
                return
            if ready:
                access = gate.status(get_dispatcharr_config())
                if not access['paused'] and not access['retry_after']:
                    if manager.maintenance_action('resume', candidate, automatic=True):
                        logger.info("Resuming interrupted Full Check after Dispatcharr refresh")
                    return
            # A partial inventory is not sufficient. Avoid repeating a full sync in a tight loop.
            delay = 60
        elif not candidate and gate.status(get_dispatcharr_config())['paused']:
            logger.info("Startup refresh paused until Dispatcharr access is restored")
            return
        time.sleep(delay)
