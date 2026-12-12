"""Views for external integrations (kept out of views.py on purpose)."""
from django.http import JsonResponse
from django.utils import timezone

from . import divera, termine


def banner_data(now=None):
    """Kiosk banner: an open Divera alarm wins over the current/next Termin."""
    now = now or timezone.now()
    alarm = divera.cached_alarm(now)
    if alarm:
        since = ''
        if alarm.get('ts'):
            since = 'seit ' + divera.local_dt(alarm['ts']).strftime('%H:%M')
        return {'kind': 'alarm', 'label': 'Alarm', 'title': alarm.get('title') or 'Alarm',
                'when': since, 'place': alarm.get('address') or '', 'now': True,
                'id': alarm.get('id')}
    return termine.display(termine.cached_events(), now)


def termin(request):
    """Banner JSON for the kiosk (alarm or Termin), ``{}`` when there is none."""
    resp = JsonResponse(banner_data() or {})
    resp["Cache-Control"] = "no-store"
    return resp
