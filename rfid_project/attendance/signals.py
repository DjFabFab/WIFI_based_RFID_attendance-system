"""Queue a Verwaltung booking whenever a new attendance entry appears.

Hooked on Log creation so it covers every source (RFID scan in views.attend,
Divera sync) without touching those code paths. Never raises: a scan must not
fail because of the Verwaltung integration.
"""
import logging

from django.db import IntegrityError, transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone

from .models import Log, Student, VerwaltungBooking

log = logging.getLogger(__name__)

BOOKING_SOURCES = ('rfid', 'divera')     # user decision: Divera check-ins count too


def queue_booking(entry, now=None):
    from . import termine
    if entry.status not in BOOKING_SOURCES:
        return None
    student = Student.objects.filter(id=entry.ida).first() or Student.objects.filter(card_id=entry.card_id).first()
    if student is None or not student.verwaltung_name:
        return None
    cfg = termine.load_config()
    event = termine.the_one_active(termine.cached_events(), now or timezone.now(), cfg['exclude'])
    if event is None:
        return None
    try:
        with transaction.atomic():
            booking, created = VerwaltungBooking.objects.get_or_create(
                student=student, event_id=event['id'],
                defaults={'log': entry, 'event': termine.serialize(event)})
    except IntegrityError:
        return None
    return booking if created else None


@receiver(post_save, sender=Log, dispatch_uid='verwaltung_queue_booking')
def _on_log_created(sender, instance, created, raw=False, **kwargs):
    if not created or raw:
        return
    try:
        queue_booking(instance)
    except Exception:
        log.exception('Verwaltung: could not queue booking')
