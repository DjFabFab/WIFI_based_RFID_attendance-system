from django.db import models
from django.utils import timezone

# Create your models here.
class Student(models.Model):
    card_id = models.BigIntegerField()
    name = models.CharField(max_length=50, blank=True, null=True)
    dob = models.DateField(blank=True, null=True)
    sex = models.CharField(max_length=7, blank=True, null=True)
    email = models.EmailField(blank=True, null=True)
    address = models.CharField(max_length=100, blank=True, null=True)
    # Divera 24/7 user id (monitor/consumer key in /api/v2/pull/all); lets
    # divera_sync check this person in/out from their Divera status.
    divera_user_id = models.IntegerField(blank=True, null=True, unique=True)
    # Name exactly as in the LG-Verwaltung people list ("Nachname, Vorname").
    # The position in that list changes, so we store the name, never the index.
    verwaltung_name = models.CharField(max_length=100, blank=True, null=True, unique=True)

    def __str__(self):
        if self.name == None:
            return str(self.card_id)
        else:
            return str(self.name) + ' : ' + str(self.id)


class Log(models.Model):
    ida = models.IntegerField(default=0)
    card_id = models.BigIntegerField()
    name = models.CharField(max_length=50)
    date = models.DateField(default=timezone.now, db_index=True)
    time_in = models.TimeField(default=timezone.now)
    time_out = models.TimeField(blank=True, null=True)
    status = models.TextField(max_length=100)

    def __str__(self):
        return str(self.name) + ' : ' + str(self.date)

class DiveraMember(models.Model):
    """Last seen Divera state per unit member, written by `manage.py divera_sync`.

    Serves two purposes: the member list for the manage page (no Divera call
    in the request path) and the baseline for detecting status *changes*.
    """
    id = models.IntegerField(primary_key=True)          # Divera user id
    name = models.CharField(max_length=100)
    status_id = models.IntegerField(blank=True, null=True)
    status_ts = models.BigIntegerField(blank=True, null=True)  # unix seconds
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class IntegrationCache(models.Model):
    """Last good response of an external source (Termine, Verwaltung people).

    Written by `manage.py verwaltung_sync`; read by views so no request ever
    waits for an external API. On fetch errors the old payload stays.
    """
    key = models.CharField(max_length=50, primary_key=True)
    payload = models.JSONField(default=dict)
    fetched_at = models.DateTimeField()


class VerwaltungBooking(models.Model):
    """Queue: mark one person "Anwesend" for one Termin in the LG-Verwaltung."""
    PENDING, DONE, FAILED, DRYRUN = 'pending', 'done', 'failed', 'dryrun'
    STATES = [(PENDING, 'wartet'), (DONE, 'eingetragen'), (FAILED, 'fehlgeschlagen'), (DRYRUN, 'Testbetrieb')]

    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='verwaltung_bookings')
    log = models.ForeignKey(Log, on_delete=models.SET_NULL, null=True, blank=True)
    event_id = models.CharField(max_length=100)
    event = models.JSONField(default=dict)      # {id,title,start,end,location} as ISO strings
    state = models.CharField(max_length=10, choices=STATES, default=PENDING, db_index=True)
    attempts = models.IntegerField(default=0)
    next_attempt = models.DateTimeField(null=True, blank=True)
    message = models.TextField(blank=True, default='')
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['student', 'event_id'], name='one_booking_per_event')]

    def __str__(self):
        return '%s @ %s: %s' % (self.student_id, self.event_id, self.state)
