"""Public LG-Voerde Termine (https://lg-voerde.de/termine-api.php).

Payload: ``{"revision", "serverTime", "events": [{"id", "title", "start",
"end"|null, "location", "note"}]}``; start/end are ISO strings with offset.
The list also contains past events.

Rules:
* missing end -> start + 2 h
* active window: start - 1 h .. end
* events whose title contains an exclude keyword (Bereitschaft, Brandwache,
  Brandsicherheitswache by default) never count for attendance
* attendance is booked only if exactly one counting event is active

`refresh()` is called by `manage.py verwaltung_sync` (every ~10 min) and stores
the last good payload in ``IntegrationCache``; everything else reads the cache.
"""
import datetime
import logging
import os

import requests
from django.utils import timezone

from .models import IntegrationCache

log = logging.getLogger(__name__)

CACHE_KEY = 'termine'
DEFAULT_URL = 'https://lg-voerde.de/termine-api.php'
DEFAULT_EXCLUDE = 'Bereitschaft,Brandwache,Brandsicherheitswache'
DEFAULT_DURATION = datetime.timedelta(hours=2)
LEAD_TIME = datetime.timedelta(hours=1)


def load_config(environ=None):
    env = os.environ if environ is None else environ
    keywords = [k.strip().lower() for k in (env.get('TERMINE_EXCLUDE_KEYWORDS') or DEFAULT_EXCLUDE).split(',') if k.strip()]
    try:
        refresh = max(60, int(env.get('TERMINE_REFRESH_SECONDS') or 600))
    except ValueError:
        refresh = 600
    return {
        'url': (env.get('TERMINE_URL') or DEFAULT_URL).strip(),
        'exclude': keywords,
        'refresh_seconds': refresh,
    }


def _parse_dt(raw):
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt)
    return dt


def parse_events(payload):
    """Normalised events sorted by start; malformed entries are skipped."""
    raw = payload.get('events') if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        return []
    out = []
    for e in raw:
        if not isinstance(e, dict):
            continue
        start = _parse_dt(e.get('start'))
        if start is None:
            continue
        end = _parse_dt(e.get('end'))
        if end is None or end <= start:
            end = start + DEFAULT_DURATION
        out.append({
            'id': str(e.get('id') if e.get('id') is not None else e.get('start')),
            'title': str(e.get('title') or '').strip(),
            'location': str(e.get('location') or '').strip(),
            'start': start,
            'end': end,
        })
    out.sort(key=lambda ev: ev['start'])
    return out


def counts(event, exclude):
    title = event['title'].lower()
    return not any(k in title for k in exclude)


def is_active(event, now):
    return event['start'] - LEAD_TIME <= now <= event['end']


def active_counting(events, now, exclude):
    return [e for e in events if is_active(e, now) and counts(e, exclude)]


def the_one_active(events, now, exclude):
    """The single counting event active at ``now``, else None (0 or >1)."""
    act = active_counting(events, now, exclude)
    return act[0] if len(act) == 1 else None


def serialize(event):
    return {'id': event['id'], 'title': event['title'], 'location': event['location'],
            'start': event['start'].isoformat(), 'end': event['end'].isoformat()}


def cached_events():
    row = IntegrationCache.objects.filter(key=CACHE_KEY).first()
    return parse_events(row.payload) if row else []


def refresh(cfg, timeout=15):
    """Fetch and cache. Returns True on success; on error the old cache stays."""
    try:
        resp = requests.get(cfg['url'], timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
    except (requests.RequestException, ValueError) as exc:
        log.warning('Termine fetch failed: %s', exc.__class__.__name__)
        return False
    if not isinstance(payload, dict) or not isinstance(payload.get('events'), list):
        log.warning('Termine fetch: unexpected payload')
        return False
    IntegrationCache.objects.update_or_create(
        key=CACHE_KEY, defaults={'payload': payload, 'fetched_at': timezone.now()})
    return True


WEEKDAYS = ['Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa', 'So']


def display(events, now):
    """Data for the kiosk line: current (incl. lead hour) or next event.

    Returns ``{"label", "text", "title", "when", "place", "now"}`` or None.
    All public events are shown, also those that don't count for attendance.
    """
    now_local = timezone.localtime(now)
    current = [e for e in events if is_active(e, now)]
    upcoming = [e for e in events if e['start'] - LEAD_TIME > now]
    if current:
        e, label = current[0], 'Jetzt'
    elif upcoming:
        e = upcoming[0]
        label = 'Heute' if timezone.localtime(e['start']).date() == now_local.date() else 'Nächster Termin'
    else:
        return None
    s, t = timezone.localtime(e['start']), timezone.localtime(e['end'])
    when = '%s–%s' % (s.strftime('%H:%M'), t.strftime('%H:%M'))
    if label == 'Nächster Termin':
        when = '%s %s %s' % (WEEKDAYS[s.weekday()], s.strftime('%d.%m.'), when)
    parts = [when, e['title']] + ([e['location']] if e['location'] else [])
    return {'label': label, 'text': ' · '.join(parts), 'title': e['title'],
            'when': when, 'place': e['location'], 'now': label == 'Jetzt'}
