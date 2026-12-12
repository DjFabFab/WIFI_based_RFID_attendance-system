"""LG-Verwaltung (https://verwaltung.lg-voerde.de/api.php): mark people "Anwesend".

API (verified read-only 2026-12-12):
* POST ?action=login  JSON {"password"} -> session cookie + {"ok", "csrf"}
* GET  ?action=state  -> {"ok", "people": ["Nachname, Vorname", ...], "data": {...}, "revision"}
* POST ?action=save   headers X-CSRF-Token, JSON {"people", "data", "expected_revision"}
  -> always writes the WHOLE data set.

Data: ``data[key][<position in people as str>] = "Anwesend" | "Entschuldigt" | ...``
with ``key = YYYY-MM-DD`` or ``YYYY-MM-DD#svc_<id>`` when a day has several
services. Optional ``__meta`` {type, topic, specialEventType, excludeAttendance}
and ``__content`` {venue, duration: "HH:MM - HH:MM[ Uhr]", ...}. Keys starting
with ``__`` at top level (``__members``, ``__importantData``, ...) are never
touched. Positions in ``people`` can change, so they are resolved by name right
before every write.

Safety: VERWALTUNG_WRITE defaults to 0 (dry run: compute and record what would
be written, write nothing). A save only changes the person values we set and,
if needed, one new service entry; everything else goes back as read.
"""
import copy
import datetime
import logging
import os
import random
import re
import string

import requests
from django.utils import timezone

from .models import IntegrationCache, VerwaltungBooking

log = logging.getLogger(__name__)

DEFAULT_URL = 'https://verwaltung.lg-voerde.de/api.php'
PEOPLE_CACHE_KEY = 'verwaltung_people'
KEY_RE = re.compile(r'^(\d{4}-\d{2}-\d{2})(?:#[A-Za-z0-9_-]+)?$')
TIME_RE = re.compile(r'(\d{1,2}):(\d{2})')
PRESENT = 'Anwesend'
OVERWRITABLE = (None, '', 'Offen')      # anything else (Entschuldigt, ...) stays
MATCH_TOLERANCE_MIN = 60
MAX_CONFLICT_RETRIES = 3
MAX_ATTEMPTS = 20
BACKOFF_MIN = [1, 2, 5, 10, 30, 60]


class VerwaltungError(Exception):
    pass


class Conflict(VerwaltungError):
    pass


def load_config(environ=None):
    env = os.environ if environ is None else environ
    return {
        'url': (env.get('VERWALTUNG_URL') or DEFAULT_URL).strip(),
        'password': env.get('VERWALTUNG_PASSWORD') or '',
        'write': (env.get('VERWALTUNG_WRITE') or '0').strip().lower() in ('1', 'true', 'yes', 'ja'),
    }


# --------------------------------------------------------------- client ---
class Client:
    def __init__(self, url, password, timeout=20):
        self.url = url
        self.password = password
        self.timeout = timeout
        self.session = requests.Session()
        self.csrf = None

    def _json(self, resp):
        try:
            return resp.json()
        except ValueError:
            raise VerwaltungError('HTTP %s, keine JSON-Antwort' % resp.status_code)

    @staticmethod
    def _err(body):
        if not isinstance(body, dict):
            return ''
        return str(body.get('error') or body.get('message') or '')[:200]

    def login(self):
        try:
            resp = self.session.post(self.url, params={'action': 'login'},
                                     json={'password': self.password}, timeout=self.timeout)
        except requests.RequestException as exc:
            raise VerwaltungError('Login: %s' % exc.__class__.__name__)
        body = self._json(resp)
        if resp.status_code != 200 or not body.get('ok') or not body.get('csrf'):
            raise VerwaltungError('Login fehlgeschlagen (HTTP %s) %s' % (resp.status_code, self._err(body)))
        self.csrf = body['csrf']

    def state(self):
        try:
            resp = self.session.get(self.url, params={'action': 'state'}, timeout=self.timeout)
        except requests.RequestException as exc:
            raise VerwaltungError('State: %s' % exc.__class__.__name__)
        body = self._json(resp)
        if resp.status_code != 200 or not body.get('ok') or not isinstance(body.get('people'), list) \
                or not isinstance(body.get('data'), dict) or not isinstance(body.get('revision'), int):
            raise VerwaltungError('State unerwartet (HTTP %s) %s' % (resp.status_code, self._err(body)))
        return body

    def save(self, people, data, expected_revision):
        try:
            resp = self.session.post(
                self.url, params={'action': 'save'},
                headers={'X-CSRF-Token': self.csrf or '', 'Content-Type': 'application/json'},
                json={'people': people, 'data': data, 'expected_revision': expected_revision},
                timeout=self.timeout)
        except requests.RequestException as exc:
            raise VerwaltungError('Save: %s' % exc.__class__.__name__)
        body = self._json(resp)
        if resp.status_code == 200 and body.get('ok'):
            return body.get('revision')
        text = self._err(body)
        if resp.status_code == 409 or re.search(r'revision|conflict|konflikt|veraltet', text, re.I):
            raise Conflict(text or 'Versionskonflikt')
        raise VerwaltungError('Save fehlgeschlagen (HTTP %s) %s' % (resp.status_code, text))


# ---------------------------------------------------------- pure logic ---
def parse_duration(text):
    """'18:00 - 20:00 Uhr' -> (1080, 1200) minutes, or None."""
    found = TIME_RE.findall(text or '')
    if len(found) < 2:
        return None
    (h1, m1), (h2, m2) = found[0], found[1]
    return int(h1) * 60 + int(m1), int(h2) * 60 + int(m2)


def service_type(title):
    t = (title or '').lower()
    if 'übung' in t or 'uebung' in t:
        return 'Übungsdienst'
    if 'schulung' in t:
        return 'Schulungsdienst'
    if 'wartung' in t or 'pflege' in t:
        return 'Wartungs- und Pflegedienst'
    return 'Sonstige Veranstaltung'


def _local(iso):
    return timezone.localtime(datetime.datetime.fromisoformat(iso))


def event_date(event):
    return _local(event['start']).strftime('%Y-%m-%d')


def event_duration(event):
    return '%s - %s' % (_local(event['start']).strftime('%H:%M'), _local(event['end']).strftime('%H:%M'))


def _excluded(service):
    meta = service.get('__meta')
    return isinstance(meta, dict) and bool(meta.get('excludeAttendance'))


def find_service_key(data, event):
    """Existing counting service for the event's date with a matching time.

    Services without a parsable duration (older entries) match any time.
    Returns the key or None. Excluded services (excludeAttendance) never match.
    """
    date = event_date(event)
    start = _local(event['start'])
    start_min = start.hour * 60 + start.minute
    best = None
    for key, svc in data.items():
        m = KEY_RE.match(key)
        if not m or m.group(1) != date or not isinstance(svc, dict) or _excluded(svc):
            continue
        content = svc.get('__content') if isinstance(svc.get('__content'), dict) else {}
        dur = parse_duration(content.get('duration'))
        diff = 0 if dur is None else abs(dur[0] - start_min)
        if dur is not None and diff > MATCH_TOLERANCE_MIN:
            continue
        rank = (diff, 0 if key == date else 1, key)
        if best is None or rank < best[0]:
            best = (rank, key)
    return best[1] if best else None


def _base36(n):
    chars = string.digits + string.ascii_lowercase
    out = ''
    while n:
        n, r = divmod(n, 36)
        out = chars[r] + out
    return out or '0'


def new_service_key(data, date, now=None, rnd=None):
    if date not in data:
        return date
    rnd = rnd or random.SystemRandom()
    ms = int((now or timezone.now()).timestamp() * 1000)
    while True:
        key = '%s#svc_%s_%s' % (date, _base36(ms), ''.join(rnd.choice(string.digits + string.ascii_lowercase) for _ in range(6)))
        if key not in data:
            return key


def new_service(event):
    stype = service_type(event.get('title'))
    return {
        '__meta': {'type': stype, 'topic': '', 'specialEventType': '', 'excludeAttendance': False},
        '__content': {'venue': event.get('location') or '', 'duration': event_duration(event), 'type': stype,
                      'leader': '', 'planner': '', 'topic': '', 'details': '', 'hazards': '',
                      'otherType': '', 'specialEventType': ''},
    }


def apply_bookings(state, bookings, now=None):
    """Apply ``[(booking_id, verwaltung_name, event_dict)]`` to a copy of state.

    Returns ``(new_data, results, changed)``; results maps booking_id to
    ``(new_state, message)``. Never mutates ``state``.
    """
    people = state['people']
    data = copy.deepcopy(state['data'])
    results, changed = {}, False
    for bid, name, event in bookings:
        if not name or name not in people:
            results[bid] = (VerwaltungBooking.FAILED, 'Name „%s“ steht nicht in der Verwaltung' % (name or ''))
            continue
        pos = str(people.index(name))
        key = find_service_key(data, event)
        created = False
        if key is None:
            key = new_service_key(data, event_date(event), now)
            data[key] = new_service(event)
            created = changed = True
        current = data[key].get(pos)
        if current in OVERWRITABLE:
            data[key][pos] = PRESENT
            changed = True
            results[bid] = (VerwaltungBooking.DONE, '%s: Anwesend%s' % (key, ' (Dienst neu angelegt)' if created else ''))
        elif current == PRESENT:
            results[bid] = (VerwaltungBooking.DONE, '%s: war schon Anwesend' % key)
        else:
            results[bid] = (VerwaltungBooking.DONE, '%s: steht auf „%s“, nicht geändert' % (key, current))
    return data, results, changed


def changed_paths(old, new):
    """Top-level/second-level differences, used to prove a save is minimal."""
    diffs = []
    for k in set(old) | set(new):
        if k not in old:
            diffs.append((k, None))
        elif k not in new:
            diffs.append((k, 'deleted'))
        elif old[k] != new[k]:
            if isinstance(old[k], dict) and isinstance(new[k], dict):
                diffs += [(k, kk) for kk in set(old[k]) | set(new[k]) if old[k].get(kk) != new[k].get(kk)]
            else:
                diffs.append((k, '*'))
    return sorted(diffs, key=str)


# --------------------------------------------------------------- queue ---
def cache_people(people):
    IntegrationCache.objects.update_or_create(
        key=PEOPLE_CACHE_KEY, defaults={'payload': {'people': list(people)}, 'fetched_at': timezone.now()})


def cached_people():
    row = IntegrationCache.objects.filter(key=PEOPLE_CACHE_KEY).first()
    people = row.payload.get('people') if row and isinstance(row.payload, dict) else None
    return [p for p in people if isinstance(p, str)] if isinstance(people, list) else []


def _retry_later(items, now, message):
    for b in items:
        b.attempts += 1
        b.message = message[:500]
        if b.attempts >= MAX_ATTEMPTS:
            b.state = VerwaltungBooking.FAILED
        else:
            b.next_attempt = now + datetime.timedelta(minutes=BACKOFF_MIN[min(b.attempts, len(BACKOFF_MIN)) - 1])
        b.save(update_fields=['attempts', 'message', 'state', 'next_attempt', 'updated'])
    log.warning('Verwaltung: %d Buchung(en) später erneut: %s', len(items), message)


def _finish(items, results, final_state=None):
    for b in items:
        state, msg = results[b.id]
        if final_state and state == VerwaltungBooking.DONE:
            state, msg = final_state, 'Testbetrieb, würde schreiben: ' + msg
        b.state, b.message = state, msg[:500]
        b.attempts += 1
        b.save(update_fields=['state', 'message', 'attempts', 'updated'])


def process_queue(cfg, client=None, now=None):
    """Work off due pending bookings. Returns a short stats dict."""
    now = now or timezone.now()
    from django.db.models import Q
    items = list(VerwaltungBooking.objects.filter(state=VerwaltungBooking.PENDING)
                 .filter(Q(next_attempt__isnull=True) | Q(next_attempt__lte=now))
                 .select_related('student').order_by('id'))
    if not items:
        return {'processed': 0}
    if not cfg['password']:
        _retry_later(items, now, 'VERWALTUNG_PASSWORD fehlt')
        return {'processed': 0, 'retry': len(items)}
    client = client or Client(cfg['url'], cfg['password'])
    bookings = [(b.id, b.student.verwaltung_name, b.event) for b in items]
    try:
        client.login()
        for _ in range(MAX_CONFLICT_RETRIES):
            state = client.state()
            cache_people(state['people'])
            new_data, results, changed = apply_bookings(state, bookings, now)
            if not cfg['write']:
                _finish(items, results, final_state=VerwaltungBooking.DRYRUN)
                log.warning('Verwaltung Testbetrieb (VERWALTUNG_WRITE=0), nichts geschrieben: %s',
                            [results[b.id][1] for b in items])
                return {'processed': len(items), 'dryrun': True}
            if changed:
                try:
                    client.save(state['people'], new_data, state['revision'])
                except Conflict:
                    continue                    # reload, re-apply, retry
            _finish(items, results)
            return {'processed': len(items), 'written': changed}
        _retry_later(items, now, 'Versionskonflikt nach %d Versuchen' % MAX_CONFLICT_RETRIES)
        return {'processed': 0, 'retry': len(items)}
    except VerwaltungError as exc:
        _retry_later(items, now, str(exc))
        return {'processed': 0, 'retry': len(items)}


def refresh_people(cfg, client=None):
    """Update the cached people list for the manage page. Returns True on success."""
    if not cfg['password']:
        return False
    client = client or Client(cfg['url'], cfg['password'])
    try:
        client.login()
        cache_people(client.state()['people'])
        return True
    except VerwaltungError as exc:
        log.warning('Verwaltung people refresh failed: %s', exc)
        return False
