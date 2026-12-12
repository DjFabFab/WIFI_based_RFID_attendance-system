"""Divera 24/7 status -> Presency attendance (read-only).

Reads ``GET /api/v2/pull/all`` with a personal access key and turns *status
changes* of members mapped to a ``Student`` (``Student.divera_user_id``) into
attendance entries:

* change **to** a present status (default 78650 "Gerätehaus") today
  -> open a ``Log`` (``status='divera'``) unless one from today is already
  open; an open entry from an earlier day is closed first,
* change **away from** a present status today -> close the open ``Log``
  (no matter whether it was opened by RFID or Divera).

Only transitions trigger anything, never a steady state: a member whose status
has said "Gerätehaus" for days is not checked in, the first sync only records
a baseline, and check-ins dated before today are ignored. A check-out from an
earlier day (midnight, sync downtime) still closes an entry that began before
it. RFID stays
authoritative: after an RFID check-out an unchanged Divera status does nothing.

Payload shape (verified against the live API)::

    data.monitor["3"][uid] = {"id", "status": int, "ts": unix_s, "note", "vehicle"}
    data.cluster.consumer[uid] = {"firstname", "lastname", "stdformat_name", ...}
    data.cluster.status[sid] = {"name", ...}
"""
import datetime
import logging
import os

import requests
from django.db import transaction
from django.utils import timezone

from .entries import close_unknown, open_logs
from .models import DiveraMember, IntegrationCache, Log, Student

log = logging.getLogger(__name__)

DEFAULT_API_URL = "https://app.divera247.com/api/v2/pull/all"
DEFAULT_PRESENT_STATUS_IDS = "78650"
DEFAULT_POLL_SECONDS = 15
ALARM_CACHE_KEY = "divera_alarm"
ALARM_STALE_SECONDS = 180      # cache older than this (sync down) shows no alarm
SOURCE = "divera"


def load_config(environ=None):
    env = os.environ if environ is None else environ
    ids = set()
    for part in (env.get("DIVERA_PRESENT_STATUS_IDS") or DEFAULT_PRESENT_STATUS_IDS).split(","):
        part = part.strip()
        if part.isdigit():
            ids.add(int(part))
    try:
        poll = max(10, int(env.get("DIVERA_POLL_SECONDS") or DEFAULT_POLL_SECONDS))
    except ValueError:
        poll = DEFAULT_POLL_SECONDS
    return {
        "access_key": (env.get("DIVERA_ACCESS_KEY") or "").strip(),
        "api_url": (env.get("DIVERA_API_URL") or DEFAULT_API_URL).strip(),
        "present_ids": ids,
        "poll_seconds": poll,
    }


def fetch(cfg, timeout=15):
    """Return the decoded payload, or None on any error (logged)."""
    try:
        resp = requests.get(cfg["api_url"], params={"accesskey": cfg["access_key"]}, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
    except (requests.RequestException, ValueError) as exc:
        log.warning("Divera fetch failed: %s", exc.__class__.__name__)
        return None
    if not isinstance(payload, dict) or not payload.get("success"):
        log.warning("Divera fetch: unsuccessful response")
        return None
    return payload


def _name(info, uid):
    if isinstance(info, dict):
        std = info.get("stdformat_name")
        if isinstance(std, str) and std.strip():
            return std.strip()
        parts = [p.strip() for p in (info.get("firstname"), info.get("lastname")) if isinstance(p, str) and p.strip()]
        if parts:
            return " ".join(parts)
    return str(uid)


def parse_members(payload):
    """``{uid: {"name", "status", "ts"}}`` from a pull/all payload; never raises."""
    out = {}
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return out
    monitor = data.get("monitor")
    states = monitor.get("3") if isinstance(monitor, dict) else None
    cluster = data.get("cluster")
    consumers = cluster.get("consumer") if isinstance(cluster, dict) else None
    if not isinstance(consumers, dict):
        consumers = {}
    if not isinstance(states, dict):
        states = {}
    for key in set(map(str, states)) | set(map(str, consumers)):
        if not key.isdigit():
            continue
        uid = int(key)
        st = states.get(key, states.get(uid))
        status = st.get("status") if isinstance(st, dict) else None
        ts = st.get("ts") if isinstance(st, dict) else None
        out[uid] = {
            "name": _name(consumers.get(key, consumers.get(uid)), uid),
            "status": status if isinstance(status, int) else None,
            "ts": ts if isinstance(ts, int) else None,
        }
    return out


def parse_status_names(payload):
    data = payload.get("data") if isinstance(payload, dict) else None
    cluster = data.get("cluster") if isinstance(data, dict) else None
    statuses = cluster.get("status") if isinstance(cluster, dict) else None
    if not isinstance(statuses, dict):
        return {}
    return {int(k): v.get("name", "") for k, v in statuses.items()
            if str(k).isdigit() and isinstance(v, dict)}


def local_dt(ts):
    return timezone.localtime(datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc))


def decide(prev, cur, present_ids, today):
    """Pure transition rule. ``prev``/``cur`` are ``(status, ts)`` tuples.

    Returns ``"checkin"``, ``"checkout"`` or ``None``.
    """
    if prev is None:
        return None                         # first sight: baseline only
    p_status, p_ts = prev
    c_status, c_ts = cur
    if c_status is None or c_ts is None:
        return None
    if c_status == p_status and c_ts == p_ts:
        return None                         # nothing happened
    if c_status in present_ids:
        # also re-set of the same status; a stale one must not check in
        return "checkin" if local_dt(c_ts).date() == today else None
    if p_status in present_ids:
        return "checkout"
    return None


def _checkin(student, when):
    entries = list(open_logs().filter(card_id=student.card_id))
    if any(entry.date >= when.date() for entry in entries):
        return False
    for entry in entries:               # forgotten check-out on an earlier day
        close_unknown(entry)
    name = student.name if student.name and str(student.name).strip() else str(student.card_id)
    Log.objects.create(ida=student.id, card_id=student.card_id, name=name,
                       date=when.date(), time_in=when.time().replace(microsecond=0), status=SOURCE)
    return True


def _checkout(student, when):
    open_log = open_logs().filter(card_id=student.card_id).order_by('-id').first()
    if open_log is None:
        return False
    started = datetime.datetime.combine(open_log.date, open_log.time_in)
    if when.date() < timezone.localdate() and started > when.replace(tzinfo=None):
        return False                        # entry is newer than this old check-out
    out = when.time().replace(microsecond=0)
    if open_log.date == when.date() and open_log.time_in and out < open_log.time_in:
        out = timezone.localtime().time().replace(microsecond=0)
    open_log.time_out = out
    open_log.save(update_fields=['time_out'])
    return True


def sync_once(cfg, payload, today=None):
    """Apply one payload. Returns ``{"members", "checkin", "checkout"}``."""
    today = today or timezone.localdate()
    members = parse_members(payload)
    stats = {"members": len(members), "checkin": 0, "checkout": 0}
    if not members:
        return stats                        # broken/empty payload: touch nothing
    students = {s.divera_user_id: s for s in Student.objects.filter(divera_user_id__in=list(members))}
    known = {m.id: m for m in DiveraMember.objects.filter(id__in=list(members))}
    with transaction.atomic():
        for uid, cur in members.items():
            row = known.get(uid)
            prev = (row.status_id, row.status_ts) if row else None
            action = decide(prev, (cur["status"], cur["ts"]), cfg["present_ids"], today)
            student = students.get(uid)
            if action and student is not None:
                when = local_dt(cur["ts"])
                if action == "checkin" and _checkin(student, when):
                    stats["checkin"] += 1
                    log.info("Divera check-in: student %s", student.id)
                elif action == "checkout" and _checkout(student, when):
                    stats["checkout"] += 1
                    log.info("Divera check-out: student %s", student.id)
            if row is None:
                DiveraMember.objects.create(id=uid, name=cur["name"][:100], status_id=cur["status"], status_ts=cur["ts"])
            elif (row.name, row.status_id, row.status_ts) != (cur["name"][:100], cur["status"], cur["ts"]):
                row.name, row.status_id, row.status_ts = cur["name"][:100], cur["status"], cur["ts"]
                row.save()
        DiveraMember.objects.exclude(id__in=list(members)).delete()
    return stats


# ------------------------------------------------------------- alarm ---
def _alarm_ts(item):
    for key in ("date", "ts_create", "ts_publish", "ts"):
        v = item.get(key)
        if isinstance(v, (int, float)) and v > 0:
            return int(v)
    return None


def parse_active_alarm(payload):
    """Newest open alarm as ``{"id", "title", "address", "ts"}`` or None.

    ``data.alarm.items`` may be a list or a dict keyed by id; an alarm is open
    while ``closed`` is falsy (and it isn't ``deleted``). Never raises.
    """
    data = payload.get("data") if isinstance(payload, dict) else None
    alarm = data.get("alarm") if isinstance(data, dict) else None
    items = alarm.get("items") if isinstance(alarm, dict) else None
    if isinstance(items, dict):
        items = list(items.values())
    if not isinstance(items, list):
        return None
    open_items = [a for a in items if isinstance(a, dict) and not a.get("closed") and not a.get("deleted")]
    if not open_items:
        return None
    newest = max(open_items, key=lambda a: (_alarm_ts(a) or 0, a.get("id") if isinstance(a.get("id"), int) else 0))
    title = newest.get("title") or newest.get("text") or "Alarm"
    return {
        "id": newest.get("id"),
        "title": str(title).strip()[:120],
        "address": str(newest.get("address") or "").strip()[:160],
        "ts": _alarm_ts(newest),
    }


def cache_alarm(payload):
    """Store the active alarm (or None) for the kiosk banner."""
    IntegrationCache.objects.update_or_create(
        key=ALARM_CACHE_KEY,
        defaults={"payload": {"alarm": parse_active_alarm(payload)}, "fetched_at": timezone.now()})


def cached_alarm(now=None):
    row = IntegrationCache.objects.filter(key=ALARM_CACHE_KEY).first()
    if row is None or not isinstance(row.payload, dict):
        return None
    if ((now or timezone.now()) - row.fetched_at).total_seconds() > ALARM_STALE_SECONDS:
        return None
    alarm = row.payload.get("alarm")
    return alarm if isinstance(alarm, dict) else None
