"""Poll Divera 24/7 and mirror "Gerätehaus" status changes into attendance.

Usage:
    manage.py divera_sync           # loop forever (systemd: divera-sync.service)
    manage.py divera_sync --once    # single poll, e.g. for testing

Config via environment (deployment/rfid.env): DIVERA_ACCESS_KEY (required,
read-only personal key is enough), DIVERA_PRESENT_STATUS_IDS (default 78650),
DIVERA_POLL_SECONDS (default 30), DIVERA_API_URL.
"""
import logging
import time

from django.core.management.base import BaseCommand

from attendance import divera

log = logging.getLogger("attendance.divera")


class Command(BaseCommand):
    help = "Mirror Divera status changes (Gerätehaus) into attendance entries."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="poll once and exit")

    def handle(self, *args, **opts):
        cfg = divera.load_config()
        if not cfg["access_key"]:
            self.stdout.write("DIVERA_ACCESS_KEY not set - Divera sync disabled.")
            return
        self.stdout.write("Divera sync: present status ids %s, every %ss"
                          % (sorted(cfg["present_ids"]), cfg["poll_seconds"]))
        while True:
            started = time.monotonic()
            payload = divera.fetch(cfg)
            if payload is not None:
                try:
                    divera.cache_alarm(payload)      # kiosk banner
                except Exception:
                    log.exception("Divera alarm cache failed")
                try:
                    stats = divera.sync_once(cfg, payload)
                    if stats["checkin"] or stats["checkout"] or opts["once"]:
                        self.stdout.write("Divera sync: %s" % stats)
                        self.stdout.flush()
                except Exception:  # keep the daemon alive; next poll retries
                    log.exception("Divera sync failed")
            if opts["once"]:
                return
            time.sleep(max(1.0, cfg["poll_seconds"] - (time.monotonic() - started)))
