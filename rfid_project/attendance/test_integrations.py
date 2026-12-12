"""Tests for Termine (public events) and the LG-Verwaltung booking queue."""
import copy
import datetime
import os
import random
from unittest.mock import patch

from django.test import Client, TestCase
from django.utils import timezone

from attendance import termine, verwaltung
from attendance.models import IntegrationCache, Log, Student, VerwaltungBooking
from attendance.signals import queue_booking

TZ = datetime.timezone(datetime.timedelta(hours=1))


def iso(y, mo, d, h, mi=0):
    return datetime.datetime(y, mo, d, h, mi, tzinfo=TZ).isoformat()


def ev(id_, title, start, end=None, location='Gerätehaus'):
    return {'id': id_, 'title': title, 'start': start, 'end': end, 'location': location, 'note': ''}


EXCL = termine.load_config({})['exclude']


# ------------------------------------------------------------- Termine ---
class TermineRulesTests(TestCase):
    def setUp(self):
        self.events = termine.parse_events({'events': [
            ev(1, 'Übungsdienst', iso(2026, 12, 18, 18), iso(2026, 12, 18, 20)),
            ev(2, 'Bereitschaft Weihnachtsmarkt', iso(2026, 12, 18, 17), iso(2026, 12, 18, 23)),
            ev(3, 'Schulung', iso(2026, 12, 19, 10), None),
            {'id': 4, 'title': 'kaputt', 'start': 'nope'},
            'garbage',
        ]})

    def at(self, *a):
        return datetime.datetime(*a, tzinfo=TZ)

    def test_parse_skips_malformed_and_sorts(self):
        self.assertEqual([e['id'] for e in self.events], ['2', '1', '3'])

    def test_missing_end_is_two_hours(self):
        e = [x for x in self.events if x['id'] == '3'][0]
        self.assertEqual(e['end'] - e['start'], datetime.timedelta(hours=2))

    def test_window_starts_one_hour_early(self):
        self.assertIsNone(termine.the_one_active(self.events, self.at(2026, 12, 18, 16, 59), EXCL))
        self.assertEqual(termine.the_one_active(self.events, self.at(2026, 12, 18, 17, 0), EXCL)['id'], '1')
        self.assertEqual(termine.the_one_active(self.events, self.at(2026, 12, 18, 20, 0), EXCL)['id'], '1')
        self.assertIsNone(termine.the_one_active(self.events, self.at(2026, 12, 18, 20, 1), EXCL))

    def test_keyword_filter(self):
        self.assertFalse(termine.counts(self.events[0], EXCL))     # Bereitschaft
        cfg = termine.load_config({'TERMINE_EXCLUDE_KEYWORDS': 'übung'})
        self.assertFalse(termine.counts(self.events[1], cfg['exclude']))

    def test_two_counting_events_is_ambiguous(self):
        evs = termine.parse_events({'events': [
            ev(1, 'A', iso(2026, 12, 18, 18), iso(2026, 12, 18, 20)),
            ev(2, 'B', iso(2026, 12, 18, 19), iso(2026, 12, 18, 21))]})
        self.assertIsNone(termine.the_one_active(evs, self.at(2026, 12, 18, 19, 30), EXCL))

    def test_display_now_today_next(self):
        d = termine.display(self.events, self.at(2026, 12, 18, 18, 30))
        self.assertEqual(d['label'], 'Jetzt')
        d = termine.display(self.events, self.at(2026, 12, 18, 9))
        self.assertEqual(d['label'], 'Heute')
        self.assertEqual(d['text'], '17:00 · Bereitschaft Weihnachtsmarkt · Gerätehaus')
        self.assertNotIn('23:00', d['text'] + d['when'])           # no end times
        d = termine.display(self.events, self.at(2026, 12, 17, 9))
        self.assertEqual(d['label'], 'Nächster Termin')
        self.assertEqual(d['when'], 'Fr 18.12. 17:00')
        self.assertIsNone(termine.display(self.events, self.at(2027, 1, 1, 9)))


class TermineFetchTests(TestCase):
    def test_refresh_caches_and_keeps_old_on_error(self):
        import requests
        cfg = termine.load_config({})
        good = {'revision': 1, 'events': [ev(1, 'A', iso(2026, 12, 18, 18))]}
        with patch('attendance.termine.requests.get') as get:
            get.return_value.json.return_value = good
            get.return_value.raise_for_status.return_value = None
            self.assertTrue(termine.refresh(cfg))
        with patch('attendance.termine.requests.get', side_effect=requests.ConnectionError()):
            self.assertFalse(termine.refresh(cfg))
        self.assertEqual(len(termine.cached_events()), 1)

    def test_termin_endpoint(self):
        now = timezone.now()
        IntegrationCache.objects.create(key='termine', fetched_at=now, payload={'events': [
            ev(1, 'Übung', (now - datetime.timedelta(minutes=10)).isoformat(),
               (now + datetime.timedelta(hours=1)).isoformat())]})
        data = Client().get('/termin/').json()
        self.assertEqual(data['label'], 'Jetzt')
        IntegrationCache.objects.all().delete()
        self.assertEqual(Client().get('/termin/').json(), {})


# ---------------------------------------------------------- Verwaltung ---
EVENT = {'id': '1', 'title': 'Übungsdienst Atemschutz', 'location': 'Gerätehaus',
         'start': iso(2026, 12, 18, 18), 'end': iso(2026, 12, 18, 20)}


def state(**over):
    s = {
        'ok': True, 'revision': 10,
        'people': ['Becker, Anna', 'Schmidt, Jonas', 'Klein, Sophie'],
        'data': {
            '__members': {'secret': 1}, '__importantData': ['x'], '__checklists': {'a': [1, 2]},
            '2026-12-04': {'0': 'Anwesend', '1': 'Entschuldigt',
                           '__meta': {'type': 'Schulungsdienst', 'topic': 'T', 'excludeAttendance': False},
                           '__content': {'duration': '18:00 - 19:30', 'venue': 'GH'}},
        },
    }
    s.update(over)
    return s


class VerwaltungLogicTests(TestCase):
    def test_parse_duration(self):
        self.assertEqual(verwaltung.parse_duration('18:00 - 20:00 Uhr'), (1080, 1200))
        self.assertIsNone(verwaltung.parse_duration(''))

    def test_service_type(self):
        self.assertEqual(verwaltung.service_type('Übungsdienst X'), 'Übungsdienst')
        self.assertEqual(verwaltung.service_type('Gerätewartung und Pflegedienst'), 'Wartungs- und Pflegedienst')
        self.assertEqual(verwaltung.service_type('Freundschaftsschießen'), 'Sonstige Veranstaltung')

    def test_find_existing_service_by_time(self):
        data = {'2026-12-18': {'__content': {'duration': '18:00 - 20:00 Uhr'}},
                '2026-12-18#svc_a': {'__content': {'duration': '10:00 - 12:00'}}}
        self.assertEqual(verwaltung.find_service_key(data, EVENT), '2026-12-18')

    def test_find_prefers_closest_time(self):
        data = {'2026-12-18': {'__content': {'duration': '17:15 - 20:00'}},
                '2026-12-18#svc_b': {'__content': {'duration': '18:00 - 19:00'}}}
        self.assertEqual(verwaltung.find_service_key(data, EVENT), '2026-12-18#svc_b')

    def test_old_service_without_duration_matches(self):
        self.assertEqual(verwaltung.find_service_key({'2026-12-18': {'0': 'Anwesend'}}, EVENT), '2026-12-18')

    def test_excluded_service_never_matches(self):
        data = {'2026-12-18': {'__meta': {'excludeAttendance': True}, '__content': {'duration': '18:00 - 20:00'}}}
        self.assertIsNone(verwaltung.find_service_key(data, EVENT))

    def test_new_key_plain_or_svc(self):
        self.assertEqual(verwaltung.new_service_key({}, '2026-12-18'), '2026-12-18')
        key = verwaltung.new_service_key({'2026-12-18': {}}, '2026-12-18', rnd=random.Random(1))
        self.assertRegex(key, r'^2026-12-18#svc_[0-9a-z]+_[0-9a-z]{6}$')
        self.assertRegex(key, verwaltung.KEY_RE)

    def test_apply_creates_service_and_sets_position_by_name(self):
        st = state()
        before = copy.deepcopy(st)
        data, results, changed = verwaltung.apply_bookings(st, [(1, 'Klein, Sophie', EVENT)])
        self.assertTrue(changed)
        self.assertEqual(st, before)                         # input untouched
        svc = data['2026-12-18']
        self.assertEqual(svc['2'], 'Anwesend')
        self.assertEqual(svc['__meta']['type'], 'Übungsdienst')
        self.assertFalse(svc['__meta']['excludeAttendance'])
        self.assertEqual(svc['__content']['duration'], '18:00 - 20:00')
        self.assertEqual(svc['__content']['venue'], 'Gerätehaus')
        self.assertEqual(results[1][0], VerwaltungBooking.DONE)

    def test_save_is_minimal(self):
        st = state()
        st['data']['2026-12-18'] = {'1': 'Offen', '__content': {'duration': '18:00 - 20:00'}}
        data, _, _ = verwaltung.apply_bookings(st, [(1, 'Becker, Anna', EVENT), (2, 'Schmidt, Jonas', EVENT)])
        self.assertEqual(verwaltung.changed_paths(st['data'], data), [('2026-12-18', '0'), ('2026-12-18', '1')])
        for k in ('__members', '__importantData', '__checklists', '2026-12-04'):
            self.assertEqual(data[k], st['data'][k])

    def test_position_follows_current_people_order(self):
        st = state(people=['Klein, Sophie', 'Becker, Anna'])
        data, _, _ = verwaltung.apply_bookings(st, [(1, 'Becker, Anna', EVENT)])
        self.assertEqual(data['2026-12-18']['1'], 'Anwesend')
        self.assertNotIn('0', data['2026-12-18'])

    def test_other_values_untouched(self):
        st = state()
        st['data']['2026-12-18'] = {'0': 'Entschuldigt', '__content': {'duration': '18:00 - 20:00'}}
        data, results, changed = verwaltung.apply_bookings(st, [(1, 'Becker, Anna', EVENT)])
        self.assertFalse(changed)
        self.assertEqual(data['2026-12-18']['0'], 'Entschuldigt')
        self.assertIn('nicht geändert', results[1][1])

    def test_excluded_service_gets_new_entry_not_written(self):
        st = state()
        st['data']['2026-12-18'] = {'__meta': {'excludeAttendance': True}, '__content': {'duration': '18:00 - 20:00'}}
        data, _, _ = verwaltung.apply_bookings(st, [(1, 'Becker, Anna', EVENT)])
        self.assertEqual(data['2026-12-18'], st['data']['2026-12-18'])
        new = [k for k in data if k.startswith('2026-12-18#svc_')]
        self.assertEqual(len(new), 1)
        self.assertEqual(data[new[0]]['0'], 'Anwesend')

    def test_unknown_name_fails(self):
        _, results, changed = verwaltung.apply_bookings(state(), [(1, 'Niemand, Nie', EVENT)])
        self.assertFalse(changed)
        self.assertEqual(results[1][0], VerwaltungBooking.FAILED)


class FakeClient:
    def __init__(self, states, conflicts=0, fail=None):
        self.states = list(states)
        self.conflicts = conflicts
        self.fail = fail
        self.saved = []

    def login(self):
        if self.fail:
            raise verwaltung.VerwaltungError(self.fail)

    def state(self):
        return copy.deepcopy(self.states[0] if len(self.states) == 1 else self.states.pop(0))

    def save(self, people, data, rev):
        if self.conflicts:
            self.conflicts -= 1
            raise verwaltung.Conflict('revision mismatch')
        self.saved.append((people, data, rev))
        return rev + 1


class VerwaltungQueueTests(TestCase):
    def setUp(self):
        self.s = Student.objects.create(card_id=1, name='Anna Becker', verwaltung_name='Becker, Anna')
        self.b = VerwaltungBooking.objects.create(student=self.s, event_id='1', event=EVENT)
        self.cfg = {'url': 'x', 'password': 'pw', 'write': True}

    def test_dry_run_writes_nothing(self):
        fc = FakeClient([state()])
        verwaltung.process_queue(dict(self.cfg, write=False), client=fc)
        self.b.refresh_from_db()
        self.assertEqual(self.b.state, VerwaltungBooking.DRYRUN)
        self.assertIn('würde', self.b.message)
        self.assertEqual(fc.saved, [])

    def test_write_with_expected_revision(self):
        fc = FakeClient([state()])
        verwaltung.process_queue(self.cfg, client=fc)
        self.b.refresh_from_db()
        self.assertEqual(self.b.state, VerwaltungBooking.DONE)
        people, data, rev = fc.saved[0]
        self.assertEqual(rev, 10)
        self.assertEqual(data['2026-12-18']['0'], 'Anwesend')
        self.assertEqual(data['__members'], {'secret': 1})

    def test_conflict_reloads_and_retries(self):
        newer = state(revision=11)
        newer['data']['2026-12-18'] = {'2': 'Anwesend', '__content': {'duration': '18:00 - 20:00'}}
        fc = FakeClient([state(), newer], conflicts=1)
        verwaltung.process_queue(self.cfg, client=fc)
        people, data, rev = fc.saved[0]
        self.assertEqual(rev, 11)
        self.assertEqual(data['2026-12-18']['2'], 'Anwesend')   # other writer's change kept
        self.assertEqual(data['2026-12-18']['0'], 'Anwesend')

    def test_gives_up_after_three_conflicts(self):
        fc = FakeClient([state()], conflicts=5)
        verwaltung.process_queue(self.cfg, client=fc)
        self.b.refresh_from_db()
        self.assertEqual(self.b.state, VerwaltungBooking.PENDING)
        self.assertEqual(self.b.attempts, 1)
        self.assertIsNotNone(self.b.next_attempt)

    def test_network_error_keeps_pending_with_backoff(self):
        verwaltung.process_queue(self.cfg, client=FakeClient([state()], fail='Login: ConnectionError'))
        self.b.refresh_from_db()
        self.assertEqual(self.b.state, VerwaltungBooking.PENDING)
        self.assertIn('ConnectionError', self.b.message)
        # not due yet -> untouched
        verwaltung.process_queue(self.cfg, client=FakeClient([state()]))
        self.b.refresh_from_db()
        self.assertEqual(self.b.attempts, 1)

    def test_no_password_keeps_pending(self):
        verwaltung.process_queue(dict(self.cfg, password=''))
        self.b.refresh_from_db()
        self.assertEqual(self.b.state, VerwaltungBooking.PENDING)
        self.assertIn('VERWALTUNG_PASSWORD', self.b.message)

    def test_people_cached_on_state(self):
        verwaltung.process_queue(self.cfg, client=FakeClient([state()]))
        self.assertEqual(verwaltung.cached_people(), state()['people'])


class BookingTriggerTests(TestCase):
    """A new Log queues a booking only with exactly one counting Termin active."""

    def setUp(self):
        now = timezone.now()
        self.s = Student.objects.create(card_id=77, name='Anna', verwaltung_name='Becker, Anna')
        self.cache = IntegrationCache.objects.create(key='termine', fetched_at=now, payload={'events': [
            ev(5, 'Übungsdienst', (now - datetime.timedelta(minutes=30)).isoformat(),
               (now + datetime.timedelta(hours=1)).isoformat())]})

    def test_rfid_scan_queues_once(self):
        Client().get('/process/?card_id=77')     # in
        Client().get('/process/?card_id=77')     # out
        Client().get('/process/?card_id=77')     # in again, same Termin
        self.assertEqual(VerwaltungBooking.objects.count(), 1)
        b = VerwaltungBooking.objects.get()
        self.assertEqual((b.event_id, b.state), ('5', 'pending'))

    def test_divera_entry_queues(self):
        now = timezone.localtime()
        Log.objects.create(ida=self.s.id, card_id=77, name='Anna', date=now.date(), time_in=now.time(), status='divera')
        self.assertEqual(VerwaltungBooking.objects.count(), 1)

    def test_no_active_termin_no_booking(self):
        self.cache.payload = {'events': []}
        self.cache.save()
        Client().get('/process/?card_id=77')
        self.assertFalse(VerwaltungBooking.objects.exists())

    def test_excluded_termin_no_booking(self):
        self.cache.payload['events'][0]['title'] = 'Brandsicherheitswache Stadthalle'
        self.cache.save()
        Client().get('/process/?card_id=77')
        self.assertFalse(VerwaltungBooking.objects.exists())

    def test_unlinked_person_no_booking(self):
        Student.objects.filter(id=self.s.id).update(verwaltung_name=None)
        Client().get('/process/?card_id=77')
        self.assertFalse(VerwaltungBooking.objects.exists())

    def test_trigger_errors_never_break_a_scan(self):
        with patch('attendance.signals.queue_booking', side_effect=RuntimeError):
            resp = Client().get('/process/?card_id=77')
        self.assertEqual(resp.status_code, 200)


class VerwaltungManageTests(TestCase):
    def setUp(self):
        verwaltung.cache_people(['Becker, Anna', 'Klein, Sophie'])
        self.a = Student.objects.create(card_id=1, name='Anna Becker')
        self.b = Student.objects.create(card_id=2, name='Sophie Klein', verwaltung_name='Klein, Sophie')

    def test_manage_lists_people(self):
        self.assertContains(Client().get('/manage/'), '<option value="Becker, Anna">Becker, Anna</option>')

    def test_link_unlink_and_duplicate(self):
        c = Client()
        c.post('/cardedit/', {'selected_card_id': self.a.id, 'name': 'Anna Becker', 'verwaltung_name': 'Becker, Anna'})
        self.a.refresh_from_db()
        self.assertEqual(self.a.verwaltung_name, 'Becker, Anna')
        c.post('/cardedit/', {'selected_card_id': self.a.id, 'name': 'Anna Becker', 'verwaltung_name': 'Klein, Sophie'})
        self.a.refresh_from_db()
        self.assertEqual(self.a.verwaltung_name, 'Becker, Anna')
        c.post('/cardedit/', {'selected_card_id': self.a.id, 'name': 'Anna Becker', 'verwaltung_name': ''})
        self.a.refresh_from_db()
        self.assertIsNone(self.a.verwaltung_name)

    def test_config_defaults_to_dry_run(self):
        self.assertFalse(verwaltung.load_config({})['write'])
        self.assertTrue(verwaltung.load_config({'VERWALTUNG_WRITE': '1'})['write'])

    def test_command_once_without_network(self):
        from io import StringIO
        from django.core.management import call_command
        import requests
        out = StringIO()
        with patch.dict(os.environ, {'VERWALTUNG_PASSWORD': ''}), \
                patch('attendance.termine.requests.get', side_effect=requests.ConnectionError()):
            call_command('verwaltung_sync', '--once', stdout=out)
        self.assertIn('Termine: Fehler', out.getvalue())


# --------------------------------------------------------- alarm banner ---
from attendance import divera
from attendance.views_integrations import banner_data


def alarm_payload(items):
    return {"success": True, "data": {"alarm": {"items": items}}}


class DiveraAlarmTests(TestCase):
    def test_parse_open_alarm_newest(self):
        a = divera.parse_active_alarm(alarm_payload([
            {"id": 1, "title": "B3 Wohnung", "address": "Hauptstr. 1", "closed": False, "date": 100},
            {"id": 2, "title": "TH Baum", "address": "", "closed": False, "date": 200},
            {"id": 3, "title": "alt", "closed": True, "date": 300}]))
        self.assertEqual((a["id"], a["title"], a["ts"]), (2, "TH Baum", 200))

    def test_parse_dict_items_and_garbage(self):
        a = divera.parse_active_alarm(alarm_payload({"5": {"id": 5, "title": "X", "closed": False}}))
        self.assertEqual(a["id"], 5)
        for p in (None, {}, alarm_payload("x"), alarm_payload([None]), alarm_payload([{"closed": True}]),
                  alarm_payload([{"id": 1, "closed": False, "deleted": True}])):
            self.assertIsNone(divera.parse_active_alarm(p))

    def test_cache_and_staleness(self):
        divera.cache_alarm(alarm_payload([{"id": 9, "title": "B2", "closed": False, "date": 1}]))
        self.assertEqual(divera.cached_alarm()["id"], 9)
        later = timezone.now() + datetime.timedelta(seconds=divera.ALARM_STALE_SECONDS + 1)
        self.assertIsNone(divera.cached_alarm(later))
        divera.cache_alarm(alarm_payload([]))
        self.assertIsNone(divera.cached_alarm())

    def test_alarm_wins_over_termin(self):
        now = timezone.now()
        IntegrationCache.objects.create(key='termine', fetched_at=now, payload={'events': [
            ev(1, 'Übung', (now - datetime.timedelta(minutes=10)).isoformat())]})
        self.assertEqual(banner_data()['kind'], 'termin')
        divera.cache_alarm(alarm_payload([{"id": 9, "title": "B3 Wohnung", "address": "Hauptstr. 1",
                                           "closed": False, "date": int(now.timestamp())}]))
        b = Client().get('/termin/').json()
        self.assertEqual((b['kind'], b['title'], b['place']), ('alarm', 'B3 Wohnung', 'Hauptstr. 1'))
        self.assertTrue(b['when'].startswith('seit '))
        page = Client().get('/')
        self.assertContains(page, 'is-alarm')
        self.assertContains(page, 'B3 Wohnung')

    def test_header_shows_count(self):
        self.assertContains(Client().get('/'), 'id="present-count">0</b> anwesend')
