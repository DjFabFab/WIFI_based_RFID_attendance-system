"""Views for external integrations (kept out of views.py on purpose)."""
from django.http import JsonResponse
from django.utils import timezone

from . import termine


def termin(request):
    """Kiosk line: current or next Termin from the cached public list."""
    info = termine.display(termine.cached_events(), timezone.now())
    resp = JsonResponse(info or {})
    resp["Cache-Control"] = "no-store"
    return resp
