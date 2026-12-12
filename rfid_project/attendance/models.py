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
