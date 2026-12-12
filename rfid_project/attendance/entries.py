"""Rules for open attendance entries (shared by views and the Divera sync)."""
import datetime

from django.conf import settings

from .models import Log


def close_unknown(entry):
    """Close an entry whose real leaving time is unknown.

    ``Log`` has no check-out date, so time_out is set to time_in and the
    ``-auto`` status suffix marks it.
    """
    entry.time_out = entry.time_in
    entry.status = entry.status + '-auto' if entry.status else 'auto'
    entry.save(update_fields=['time_out', 'status'])


def close_expired_logs(now=None):
    """Fallback check-out for entries nobody closed by token or Divera.

    An entry stays open across midnight until it is AUTO_LOGOUT_HOURS old.
    """
    now = now or datetime.datetime.now()
    cutoff = now - datetime.timedelta(hours=settings.AUTO_LOGOUT_HOURS)
    for entry in Log.objects.filter(time_out__isnull=True, date__lte=cutoff.date()):
        if datetime.datetime.combine(entry.date, entry.time_in) <= cutoff:
            close_unknown(entry)


def open_logs():
    """All entries that still count as present, whatever day they started."""
    close_expired_logs()
    return Log.objects.filter(time_out__isnull=True)
