"""Termine + LG-Verwaltung background worker (systemd: verwaltung-sync.service).

* refreshes the public Termine every TERMINE_REFRESH_SECONDS (default 600)
* refreshes the Verwaltung people list every 30 min (needs VERWALTUNG_PASSWORD)
* works off the VerwaltungBooking queue every 15 s
  (VERWALTUNG_WRITE=0, the default, only records what would be written)

Usage: manage.py verwaltung_sync [--once]
"""
import time

from django.core.management.base import BaseCommand

from attendance import termine, verwaltung

QUEUE_SECONDS = 15
PEOPLE_SECONDS = 1800


class Command(BaseCommand):
    help = 'Refresh Termine, sync people list and book attendance into the LG-Verwaltung.'

    def add_arguments(self, parser):
        parser.add_argument('--once', action='store_true', help='run every step once and exit')

    def out(self, msg):
        self.stdout.write(msg)
        self.stdout.flush()

    def handle(self, *args, **opts):
        tcfg = termine.load_config()
        vcfg = verwaltung.load_config()
        self.out('Verwaltung sync: write=%s, password=%s, Termine every %ss'
                 % ('ja' if vcfg['write'] else 'nein (Testbetrieb)',
                    'gesetzt' if vcfg['password'] else 'fehlt', tcfg['refresh_seconds']))
        next_termine = next_people = 0.0
        while True:
            now = time.monotonic()
            try:
                if now >= next_termine:
                    ok = termine.refresh(tcfg)
                    next_termine = now + (tcfg['refresh_seconds'] if ok else 120)
                    if opts['once']:
                        self.out('Termine: %s' % ('ok' if ok else 'Fehler, alter Stand bleibt'))
                if vcfg['password'] and now >= next_people:
                    ok = verwaltung.refresh_people(vcfg)
                    next_people = now + (PEOPLE_SECONDS if ok else 300)
                    if opts['once']:
                        self.out('Verwaltung Namensliste: %s' % ('ok' if ok else 'Fehler'))
                stats = verwaltung.process_queue(vcfg)
                if stats.get('processed') or stats.get('retry') or opts['once']:
                    self.out('Verwaltung Warteschlange: %s' % stats)
            except Exception as exc:  # keep the worker alive
                self.stderr.write('verwaltung_sync error: %s' % exc.__class__.__name__)
            if opts['once']:
                return
            time.sleep(QUEUE_SECONDS)
