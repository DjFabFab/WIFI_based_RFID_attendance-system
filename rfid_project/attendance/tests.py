import os
from datetime import datetime, timedelta, timedelta
from unittest.mock import MagicMock, Mock, patch

from django.test import client as django_test_client
def _dummy_store_rendered_templates(*args, **kwargs):
    pass
django_test_client.store_rendered_templates = _dummy_store_rendered_templates

import rfid_serial_bridge
from django.test import TestCase, Client
from attendance.models import Student, Log
from attendance.uid_utils import preprocess_uid


class PreprocessUidTests(TestCase):
    def test_dash_strip(self):
        self.assertEqual(preprocess_uid("12-34-56-78"), 305419896)

    def test_rightmost_16_truncation(self):
        # 24 hex chars -> keep rightmost 16; value fits in 63 bits
        long_uid = "FFFFFFFFFFFF0000000000001234"
        expected = int("0000000000001234", 16)  # 4660
        self.assertEqual(preprocess_uid(long_uid), expected)

    def test_rightmost_16_truncation_with_dashes(self):
        # Hyphens are stripped before the rightmost-16 truncation applies.
        # 28 hex chars -> rightmost 16; value fits in 63 bits.
        long_dashed = "AB-CD-EF-01-23-45-00-00-00-00-00-00-12-34"
        expected = int("0000000000001234", 16)  # 4660
        self.assertEqual(preprocess_uid(long_dashed), expected)

    def test_odd_length_padding(self):
        self.assertEqual(preprocess_uid("123"), int("0123", 16))

    def test_7_byte_uids_stay_distinct(self):
        a = preprocess_uid("04-A2-2B-3C-4D-5E-80")
        b = preprocess_uid("04-B3-2B-3C-4D-5E-80")
        self.assertEqual(a, 0x04A22B3C4D5E80)
        self.assertNotEqual(a, b)

    def test_8_bytes_fit_signed_64_bit(self):
        self.assertEqual(preprocess_uid("FF" * 8), 2**63 - 1)

    def test_non_hex_raises(self):
        with self.assertRaises(ValueError):
            preprocess_uid("ZZ")
        with self.assertRaises(ValueError):
            preprocess_uid("invalid-g1")


class ProcessEndpointTests(TestCase):
    def setUp(self):
        self.client = Client()

    def test_invalid_uid_returns_400(self):
        resp = self.client.get("/process/?uid=ZZ")
        self.assertEqual(resp.status_code, 400)
        self.assertIn(b"invalid uid", resp.content)

    def test_invalid_card_id_returns_400(self):
        resp = self.client.get("/process/?card_id=abc")
        self.assertEqual(resp.status_code, 400)
        self.assertIn(b"invalid card id", resp.content)

    def test_delete_flag_removes_open_log(self):
        card_id = 777
        Student.objects.create(card_id=card_id, name="Dan")
        self.client.get("/process/?card_id=777")  # opens a Log (attend -> auth)
        self.assertTrue(Log.objects.filter(card_id=card_id, time_out__isnull=True).exists())
        resp = self.client.get("/process/?card_id=777&delete=1")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"deleted", resp.content)
        self.assertFalse(Log.objects.filter(card_id=card_id).exists())

    def test_delete_flag_with_no_open_entry(self):
        Student.objects.create(card_id=888, name="Eve")
        resp = self.client.get("/process/?card_id=888&delete=1")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"no open entry", resp.content)

    def test_end_to_end_creates_student_and_log(self):
        card_id = 305419896
        # First scan registers a new student (name is None at this point)
        resp1 = self.client.get("/process/?uid=12-34-56-78")
        self.assertEqual(resp1.status_code, 200)
        self.assertTrue(Student.objects.filter(card_id=card_id).exists())
        # Simulate the operator completing the student's profile (real flow)
        Student.objects.filter(card_id=card_id).update(name="Test User")
        # Second scan now triggers attend() which creates a Log
        resp2 = self.client.get("/process/?uid=12-34-56-78")
        self.assertEqual(resp2.status_code, 200)
        self.assertTrue(Log.objects.filter(card_id=card_id).exists())


class LegacyCardIdEndpointTests(TestCase):
    """Guards the legacy decoded-number acceptance path (?card_id=<int>)."""

    def setUp(self):
        self.client = Client()

    def test_legacy_card_id_path_returns_auth(self):
        Student.objects.create(card_id=999, name="Carol")
        resp = self.client.get("/process/?card_id=999")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"auth", resp.content)


class ProcessBridgeTokenTests(TestCase):
    """When BRIDGE_TOKEN is configured, /process/ requires the matching header."""

    def setUp(self):
        self.client = Client()

    def test_missing_token_returns_403(self):
        with patch.dict(os.environ, {"BRIDGE_TOKEN": "sekrit"}):
            resp = self.client.get("/process/?uid=12-34-56-78")
        self.assertEqual(resp.status_code, 403)
        self.assertIn(b"forbidden", resp.content)

    def test_wrong_token_returns_403(self):
        with patch.dict(os.environ, {"BRIDGE_TOKEN": "sekrit"}):
            resp = self.client.get(
                "/process/?uid=12-34-56-78", HTTP_X_BRIDGE_TOKEN="wrong")
        self.assertEqual(resp.status_code, 403)

    def test_correct_token_allows_request(self):
        with patch.dict(os.environ, {"BRIDGE_TOKEN": "sekrit"}):
            resp = self.client.get(
                "/process/?uid=12-34-56-78", HTTP_X_BRIDGE_TOKEN="sekrit")
        self.assertEqual(resp.status_code, 200)


class PresentEndpointTests(TestCase):
    """Tests for the JSON /present/ endpoint (today's open attendance logs)."""

    def setUp(self):
        self.client = Client()

    def test_no_data_returns_empty_list(self):
        resp = self.client.get("/present/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), [])

    def test_open_log_today_is_listed(self):
        student = Student.objects.create(card_id=1234, name="Alice")
        Log.objects.create(ida=student.id, card_id=student.card_id, name=student.name,
                           date=datetime.now(), time_in=datetime.now(), status="")
        resp = self.client.get("/present/")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(len(data), 1)
        entry = data[0]
        self.assertEqual(set(entry.keys()), {"name", "card_id", "date", "since", "source"})
        self.assertEqual(entry["name"], "Alice")
        self.assertEqual(entry["card_id"], "1234")
        self.assertEqual(entry["date"], datetime.now().strftime("%d.%m.%Y"))

    def test_closed_logs_are_excluded(self):
        student = Student.objects.create(card_id=5678, name="Bob")
        # Closed log today: time_out is set -> must not appear
        Log.objects.create(ida=student.id, card_id=student.card_id, name=student.name,
                           date=datetime.now(), time_in=datetime.now(),
                           time_out=datetime.now(), status="")
        resp = self.client.get("/present/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), [])


class ForwardUidTests(TestCase):
    """Tests for rfid_serial_bridge.forward_uid retry/drop policy.

    Contract: 2xx -> accepted (True, single request); 4xx -> dropped
    immediately (False, single request); 5xx and network errors -> retried
    with backoff up to max_attempts, then dropped (False).
    """

    def setUp(self):
        self.uid = "74-10-37-94"

    def _get(self, status=200, raise_on_call=None):
        mock = Mock(side_effect=raise_on_call)
        if raise_on_call is None:
            mock.return_value = Mock(status_code=status)
        return mock

    def test_2xx_returns_true_single_request(self):
        with patch("rfid_serial_bridge.requests.get", self._get(200)) as get:
            result = rfid_serial_bridge.forward_uid("http://api", self.uid)
        self.assertTrue(result)
        get.assert_called_once()

    def test_token_sent_as_header(self):
        with patch("rfid_serial_bridge.requests.get", self._get(200)) as get:
            result = rfid_serial_bridge.forward_uid(
                "http://api", self.uid, token="sekrit")
        self.assertTrue(result)
        _, kwargs = get.call_args
        self.assertEqual(kwargs["headers"], {"X-Bridge-Token": "sekrit"})

    def test_no_token_sends_no_header(self):
        with patch("rfid_serial_bridge.requests.get", self._get(200)) as get:
            result = rfid_serial_bridge.forward_uid("http://api", self.uid)
        self.assertTrue(result)
        _, kwargs = get.call_args
        self.assertEqual(kwargs.get("headers"), {})

    def test_4xx_drops_immediately(self):
        with patch("rfid_serial_bridge.requests.get", self._get(400)) as get:
            result = rfid_serial_bridge.forward_uid("http://api", self.uid)
        self.assertFalse(result)
        get.assert_called_once()

    def test_5xx_retries_then_drops(self):
        with patch("rfid_serial_bridge.time.sleep"):
            with patch("rfid_serial_bridge.requests.get", self._get(503)) as get:
                result = rfid_serial_bridge.forward_uid(
                    "http://api", self.uid, max_attempts=3)
        self.assertFalse(result)
        self.assertEqual(get.call_count, 3)

    def test_5xx_then_2xx_recovers(self):
        side_effect = [Mock(status_code=500), Mock(status_code=200)]
        with patch("rfid_serial_bridge.time.sleep"):
            with patch("rfid_serial_bridge.requests.get", Mock(side_effect=side_effect)) as get:
                result = rfid_serial_bridge.forward_uid(
                    "http://api", self.uid, max_attempts=3)
        self.assertTrue(result)
        self.assertEqual(get.call_count, 2)

    def test_network_error_retries_then_drops(self):
        import requests
        with patch("rfid_serial_bridge.time.sleep"):
            with patch("rfid_serial_bridge.requests.get",
                       Mock(side_effect=requests.exceptions.ConnectionError("down"))) as get:
                result = rfid_serial_bridge.forward_uid(
                    "http://api", self.uid, max_attempts=2)
        self.assertFalse(result)
        self.assertEqual(get.call_count, 2)


class SerialLineTests(TestCase):
    def test_partial_line_is_held_until_newline(self):
        line, buf = rfid_serial_bridge.split_line(b"", b"74-10-")
        self.assertIsNone(line)
        line, buf = rfid_serial_bridge.split_line(buf, b"37-94\n")
        self.assertEqual((line, buf), ("74-10-37-94", b""))

    def test_endless_noise_is_discarded(self):
        self.assertEqual(rfid_serial_bridge.split_line(b"", b"x" * 300), (None, b""))

    def test_only_whole_uids_match(self):
        regex = rfid_serial_bridge.UID_LINE_RE
        for good in ("74-10-37-94", "04-A2-2B-3C-4D-5E-80", "88-04-A2-2B-3C-4D-5E-6F-70-81"):
            self.assertTrue(regex.match(good), good)
        for bad in ("74-10", "37-94", "-", "A", "xx74-10-37-94", "74103794",
                    "04-A2-2B-3C-4D", "04-A2-2B-3C-4D-5E"):
            self.assertFalse(regex.match(bad), bad)


class AlarmRemovedTests(TestCase):
    """The alarm dashboard moved to a separate application."""

    def test_alarm_routes_are_gone(self):
        for url in ("/alarm/", "/alarm/data/"):
            self.assertEqual(Client().get(url).status_code, 404)

    def test_nav_has_no_alarm_link(self):
        self.assertNotContains(Client().get("/"), 'href="/alarm/"')


class KioskUiTests(TestCase):
    """Home + manage pages and the UI-only endpoints."""

    def setUp(self):
        self.client = Client()
        self.s = Student.objects.create(card_id=4711, name="Anna")
        now = datetime.now()
        self.log = Log.objects.create(ida=self.s.id, card_id=4711, name="Anna",
                                      date=now, time_in=now, status="")

    def test_home_renders_present_server_side(self):
        resp = self.client.get("/")
        self.assertContains(resp, 'class="present-name">Anna<')
        self.assertNotContains(resp, "bootstrap")
        self.assertNotContains(resp, "jquery")

    def test_present_hides_check_in_time_of_today(self):
        entry = self.client.get("/present/").json()[0]
        self.assertEqual(entry["since"], "")
        self.assertNotContains(self.client.get("/"), '<span class="present-since">')

    def test_present_delete_requires_post(self):
        self.assertEqual(self.client.get("/present/delete/").status_code, 405)

    def test_present_delete_works_with_bridge_token_set(self):
        with patch.dict(os.environ, {"BRIDGE_TOKEN": "sekrit"}):
            resp = self.client.post("/present/delete/", {"card_id": 4711})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Log.objects.filter(id=self.log.id).exists())

    def test_present_delete_enforces_csrf(self):
        c = Client(enforce_csrf_checks=True)
        self.assertEqual(c.post("/present/delete/", {"card_id": 4711}).status_code, 403)

    def test_present_delete_unknown_card(self):
        self.assertEqual(self.client.post("/present/delete/", {"card_id": 1}).status_code, 404)
        self.assertEqual(self.client.post("/present/delete/", {"card_id": "x"}).status_code, 400)

    def test_users_json(self):
        data = self.client.get("/aujnjmciejidwwwenixasi/").json()
        self.assertEqual(data, [{"id": self.s.id, "card_id": "4711", "name": "Anna", "divera_user_id": None}])

    def test_edit_renames_and_syncs_open_log(self):
        resp = self.client.post("/cardedit/", {"selected_card_id": self.s.id, "name": "  Anna B. "})
        self.assertRedirects(resp, "/manage", fetch_redirect_response=False)
        self.s.refresh_from_db(); self.log.refresh_from_db()
        self.assertEqual(self.s.name, "Anna B.")
        self.assertEqual(self.log.name, "Anna B.")

    def test_edit_rejects_empty_name(self):
        self.client.post("/cardedit/", {"selected_card_id": self.s.id, "name": " "})
        self.s.refresh_from_db()
        self.assertEqual(self.s.name, "Anna")

    def test_remove_name_keeps_card(self):
        self.client.post("/cardselect/", {"idsearch": self.s.id, "del": "1"})
        self.s.refresh_from_db()
        self.assertIsNone(self.s.name)
        self.assertEqual(self.s.card_id, 4711)

    def test_manage_preselects_after_save(self):
        self.client.post("/cardedit/", {"selected_card_id": self.s.id, "name": "Anna"})
        resp = self.client.get("/manage/")
        self.assertContains(resp, 'id="selected-id-json" type="application/json">%d<' % self.s.id)
        self.assertContains(resp, "Gespeichert: Anna")

    def test_legacy_pages_removed(self):
        for url in ("/users/", "/anujnjbxhabnajnxnixtry/", "/aujnjmciejidncjeiuwcni/"):
            self.assertEqual(self.client.get(url).status_code, 404)


from django.utils import timezone as dj_tz
from attendance import divera
from attendance.models import DiveraMember

GH, AWAY, OTHER = 78650, 78647, 78645


def _payload(states, names=None):
    names = names or {}
    return {"success": True, "data": {
        "monitor": {"3": {str(uid): {"id": uid, "status": st, "ts": ts, "note": "", "vehicle": 0}
                          for uid, (st, ts) in states.items()}},
        "cluster": {"consumer": {str(uid): {"firstname": "", "lastname": "",
                                            "stdformat_name": names.get(uid, "M%d" % uid)}
                                 for uid in states},
                    "status": {str(GH): {"name": "Gerätehaus"}}},
    }}


class DiveraParseTests(TestCase):
    def test_parse_members(self):
        m = divera.parse_members(_payload({7: (GH, 100)}, {7: "Becker, Anna"}))
        self.assertEqual(m, {7: {"name": "Becker, Anna", "status": GH, "ts": 100}})

    def test_parse_garbage_never_raises(self):
        for p in (None, {}, {"data": None}, {"data": {"monitor": "x", "cluster": []}},
                  {"data": {"monitor": {"3": {"a": 1, "5": "x"}}}}):
            self.assertIsInstance(divera.parse_members(p), dict)

    def test_status_names(self):
        self.assertEqual(divera.parse_status_names(_payload({1: (GH, 1)})), {GH: "Gerätehaus"})

    def test_config(self):
        cfg = divera.load_config({"DIVERA_PRESENT_STATUS_IDS": "78650, 1 ,x", "DIVERA_POLL_SECONDS": "2"})
        self.assertEqual(cfg["present_ids"], {78650, 1})
        self.assertEqual(cfg["poll_seconds"], 10)
        self.assertEqual(divera.load_config({})["present_ids"], {78650})


class DiveraDecideTests(TestCase):
    def setUp(self):
        self.now = int(dj_tz.now().timestamp())
        self.today = dj_tz.localdate()
        self.ids = {GH}

    def d(self, prev, cur):
        return divera.decide(prev, cur, self.ids, self.today)

    def test_first_sight_is_baseline(self):
        self.assertIsNone(self.d(None, (GH, self.now)))

    def test_unchanged(self):
        self.assertIsNone(self.d((GH, self.now), (GH, self.now)))

    def test_change_to_gh(self):
        self.assertEqual(self.d((AWAY, self.now - 60), (GH, self.now)), "checkin")

    def test_change_away_from_gh(self):
        self.assertEqual(self.d((GH, self.now - 60), (AWAY, self.now)), "checkout")

    def test_change_between_other_statuses(self):
        self.assertIsNone(self.d((OTHER, self.now - 60), (AWAY, self.now)))

    def test_stale_change_ignored(self):
        old = self.now - 3 * 86400
        self.assertIsNone(self.d((AWAY, old - 60), (GH, old)))


class DiveraSyncTests(TestCase):
    def setUp(self):
        self.cfg = divera.load_config({"DIVERA_ACCESS_KEY": "k"})
        self.now = int(dj_tz.now().timestamp())
        self.s = Student.objects.create(card_id=4242, name="Anna", divera_user_id=7)

    def open_logs(self):
        return Log.objects.filter(card_id=4242, time_out__isnull=True)

    def test_first_sync_only_records_baseline(self):
        stats = divera.sync_once(self.cfg, _payload({7: (GH, self.now), 8: (GH, self.now)}))
        self.assertEqual(stats["checkin"], 0)
        self.assertFalse(self.open_logs().exists())
        self.assertEqual(DiveraMember.objects.count(), 2)

    def test_checkin_then_checkout(self):
        divera.sync_once(self.cfg, _payload({7: (AWAY, self.now - 600)}))
        divera.sync_once(self.cfg, _payload({7: (GH, self.now - 300)}))
        entry = self.open_logs().get()
        self.assertEqual(entry.status, "divera")
        self.assertEqual(entry.name, "Anna")
        divera.sync_once(self.cfg, _payload({7: (AWAY, self.now)}))
        self.assertFalse(self.open_logs().exists())

    def test_present_endpoint_marks_divera_source(self):
        divera.sync_once(self.cfg, _payload({7: (AWAY, self.now - 600)}))
        divera.sync_once(self.cfg, _payload({7: (GH, self.now - 300)}))
        self.assertEqual(Client().get("/present/").json()[0]["source"], "divera")

    def test_no_double_checkin_when_scanned(self):
        divera.sync_once(self.cfg, _payload({7: (AWAY, self.now - 600)}))
        Client().get("/process/?card_id=4242")              # RFID check-in
        divera.sync_once(self.cfg, _payload({7: (GH, self.now)}))
        self.assertEqual(self.open_logs().count(), 1)
        self.assertEqual(self.open_logs().get().status, "rfid")

    def test_divera_checkout_closes_rfid_entry(self):
        divera.sync_once(self.cfg, _payload({7: (GH, self.now - 600)}))
        Client().get("/process/?card_id=4242")
        divera.sync_once(self.cfg, _payload({7: (AWAY, self.now)}))
        self.assertFalse(self.open_logs().exists())

    def test_rfid_checkout_not_undone_by_steady_status(self):
        divera.sync_once(self.cfg, _payload({7: (AWAY, self.now - 600)}))
        divera.sync_once(self.cfg, _payload({7: (GH, self.now - 300)}))
        Client().get("/process/?card_id=4242")              # RFID check-out
        divera.sync_once(self.cfg, _payload({7: (GH, self.now - 300)}))
        self.assertFalse(self.open_logs().exists())

    def _yesterdays_checkout(self, entry_hours_ago):
        start = datetime.now() - timedelta(hours=entry_hours_ago)
        Log.objects.create(ida=self.s.id, card_id=4242, name="Anna", date=start.date(),
                           time_in=start.time(), status="divera")
        DiveraMember.objects.create(id=7, name="Anna", status_id=GH, status_ts=self.now - 40 * 3600)
        return divera.sync_once(self.cfg, _payload({7: (AWAY, self.now - 26 * 3600)}))

    def test_missed_checkout_from_earlier_day_closes_entry(self):
        self.assertEqual(self._yesterdays_checkout(30)["checkout"], 1)
        self.assertFalse(self.open_logs().exists())

    def test_old_checkout_keeps_newer_entry(self):
        self.assertEqual(self._yesterdays_checkout(1)["checkout"], 0)
        self.assertTrue(self.open_logs().exists())

    def test_unmapped_member_ignored(self):
        divera.sync_once(self.cfg, _payload({9: (AWAY, self.now - 600)}))
        divera.sync_once(self.cfg, _payload({9: (GH, self.now)}))
        self.assertFalse(Log.objects.exists())

    def test_empty_payload_touches_nothing(self):
        divera.sync_once(self.cfg, _payload({7: (GH, self.now)}))
        divera.sync_once(self.cfg, {"success": True, "data": {}})
        self.assertEqual(DiveraMember.objects.count(), 1)

    def test_departed_member_removed(self):
        divera.sync_once(self.cfg, _payload({7: (GH, self.now), 8: (GH, self.now)}))
        divera.sync_once(self.cfg, _payload({7: (GH, self.now)}))
        self.assertEqual(list(DiveraMember.objects.values_list("id", flat=True)), [7])

    def test_command_without_key_is_noop(self):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO()
        with patch.dict(os.environ, {"DIVERA_ACCESS_KEY": ""}):
            call_command("divera_sync", "--once", stdout=out)
        self.assertIn("disabled", out.getvalue())


class DiveraManageTests(TestCase):
    def setUp(self):
        DiveraMember.objects.create(id=7, name="Becker, Anna")
        self.a = Student.objects.create(card_id=1, name="Anna Becker")
        self.b = Student.objects.create(card_id=2, name="Bob")

    def test_manage_lists_members(self):
        self.assertContains(Client().get("/manage/"), '<option value="7">Becker, Anna</option>')

    def test_link_and_unlink(self):
        c = Client()
        c.post("/cardedit/", {"selected_card_id": self.a.id, "name": "Anna Becker", "divera_user_id": "7"})
        self.a.refresh_from_db()
        self.assertEqual(self.a.divera_user_id, 7)
        c.post("/cardedit/", {"selected_card_id": self.a.id, "name": "Anna Becker", "divera_user_id": ""})
        self.a.refresh_from_db()
        self.assertIsNone(self.a.divera_user_id)

    def test_name_only_post_keeps_link(self):
        Student.objects.filter(id=self.a.id).update(divera_user_id=7)
        Client().post("/cardedit/", {"selected_card_id": self.a.id, "name": "Anna"})
        self.a.refresh_from_db()
        self.assertEqual(self.a.divera_user_id, 7)

    def test_duplicate_link_rejected(self):
        Student.objects.filter(id=self.a.id).update(divera_user_id=7)
        c = Client()
        c.post("/cardedit/", {"selected_card_id": self.b.id, "name": "Bob", "divera_user_id": "7"})
        self.b.refresh_from_db()
        self.assertIsNone(self.b.divera_user_id)
        self.assertContains(c.get("/manage/"), "bereits Anna Becker zugeordnet")


class OpenEntryTests(TestCase):
    """Entries stay open across days until the 48 h fallback."""

    def setUp(self):
        self.s = Student.objects.create(card_id=4711, name="Anna")

    def _open(self, hours_ago, card_id=4711):
        start = datetime.now() - timedelta(hours=hours_ago)
        return Log.objects.create(ida=self.s.id, card_id=card_id, name="Anna",
                                  date=start.date(), time_in=start.time(), status="rfid")

    def test_earlier_day_shows_date_instead_of_time(self):
        log = self._open(30)
        entry = self.client.get("/present/").json()[0]
        self.assertEqual(entry["since"], log.date.strftime("%d.%m."))

    def test_scan_closes_entry_of_earlier_day(self):
        log = self._open(30)
        self.assertEqual(self.client.get("/process/?card_id=4711").content, b"logout")
        log.refresh_from_db()
        self.assertIsNotNone(log.time_out)
        self.assertEqual(Log.objects.count(), 1)

    def test_delete_entry_of_earlier_day(self):
        self._open(30)
        resp = self.client.post("/present/delete/", {"card_id": "4711"})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Log.objects.exists())

    def test_expired_entry_is_closed_and_marked(self):
        log = self._open(49)
        self.assertEqual(self.client.get("/present/").json(), [])
        log.refresh_from_db()
        self.assertEqual(log.time_out, log.time_in)
        self.assertEqual(log.status, "rfid-auto")

    def test_scan_after_expiry_checks_in(self):
        self._open(49)
        self.assertEqual(self.client.get("/process/?card_id=4711").content, b"auth")

    def test_divera_checkin_replaces_entry_of_earlier_day(self):
        old = self._open(30)
        self.assertTrue(divera._checkin(self.s, dj_tz.localtime()))
        old.refresh_from_db()
        self.assertEqual((old.time_out, old.status), (old.time_in, "rfid-auto"))
        new = Log.objects.get(time_out__isnull=True)
        self.assertEqual((new.date, new.status), (dj_tz.localdate(), "divera"))

    def test_large_card_id_survives_the_browser(self):
        big = 2**53 + 1
        self._open(1, card_id=big)
        entry = self.client.get("/present/").json()[0]
        self.assertEqual(entry["card_id"], str(big))
        resp = self.client.post("/present/delete/", {"card_id": entry["card_id"]})
        self.assertEqual(resp.status_code, 200)

    def test_out_of_range_card_id_is_rejected(self):
        for query in ("card_id=99999999999999999999", "card_id=-1",
                      "card_id=99999999999999999999&delete=1"):
            self.assertEqual(self.client.get("/process/?" + query).status_code, 400, query)
