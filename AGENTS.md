<!--
Concise, project-specific guidance for AI coding assistants working on
WIFI_based_RFID_attendance-system_using_NodeMcu_and_Django.
Keep suggestions concrete and reference files below.
-->

# Copilot / AI-assistant instructions (short)

This repository is a small Django-backed RFID attendance system with an
ESPHome firmware (YAML) for the hardware reader. Use these notes to be
productive quickly.

- Big picture
  - Backend: Django app located in `rfid_project/` with the core app
    `attendance/` (models: `Student`, `Log`; views in
    `attendance/views.py`; templates in `attendance/templates/attendance/`).
  - Frontend: server-rendered Django templates, one standalone stylesheet
    (`attendance/static/attendance/kiosk.css`) and vanilla JS
    (`kiosk.js`, `virtual-keyboard.js`). No Bootstrap, no jQuery. Pages:
    `/` (present list, polls `/present/` every 2s) and `/manage/` (user list
    polls the JSON endpoint `aujnjmciejidwwwenixasi/`, edits via POST
    `/cardedit/`, name removal via POST `/cardselect/`). The home page deletes
    an entry via CSRF-protected POST `/present/delete/` (not `/process/`,
    which needs the bridge token).
  - Open entries stay present across midnight until token scan, Divera or the
    delete button close them; `attendance/entries.py` closes them as fallback
    after `AUTO_LOGOUT_HOURS` (48, status suffix `-auto`, `time_out=time_in`
    because `Log` has no check-out date). Query open entries via `open_logs()`.
    A Divera check-in closes an open entry from an earlier day the same way and
    opens a new one; a token scan only checks out (scan again to check in).
    Privacy decision: the kiosk and `/present/` never expose check-in times;
    `since` is empty for today and the date for earlier days. No login, notice
    or retention limit wanted (user decision 2026-12-12).
  - `card_id` goes to the browser as a string (JS rounds above 2^53).
  - Alarm display is NOT part of this project anymore: it runs in a separate
    application. Do not re-add `/alarm/` or a Divera tab switcher here. The
    only alarm UI here is the home banner: `divera_sync` caches the newest
    open alarm (`IntegrationCache` "divera_alarm", ignored when older than
    180 s) and `GET /termin/` (`views_integrations.banner_data`) returns it
    instead of the Termin (red bar: keyword, "seit HH:MM", address; wakes
    the screen). Termine show the start time only, never the end.
  - Divera status sync (read-only, attendance only): `attendance/divera.py` +
    `manage.py divera_sync` (systemd `divera-sync.service`) polls
    `/api/v2/pull/all` with a personal access key (`DIVERA_ACCESS_KEY` in
    `deployment/rfid.env`; no system user exists, so we can NOT set Divera
    status). Only status *changes* of members linked via
    `Student.divera_user_id` act: change to `DIVERA_PRESENT_STATUS_IDS`
    (78650 = Gerätehaus) today -> open Log (`Log.status='divera'`), change
    away -> close the open Log. First sync = baseline only; RFID scans write
    `Log.status='rfid'`. Payload: `monitor["3"][uid]={status,ts}`,
    `cluster.consumer[uid]` names. `DiveraMember` caches names + last state.
  - Termine + LG-Verwaltung (`attendance/termine.py`, `attendance/verwaltung.py`,
    worker `manage.py verwaltung_sync` / `verwaltung-sync.service`):
    public Termine (`lg-voerde.de/termine-api.php`) are cached in
    `IntegrationCache` every 10 min; kiosk banner via `GET /termin/`. Active
    window = start-1h..end (missing end = start+2h); titles with
    `TERMINE_EXCLUDE_KEYWORDS` don't count. A new `Log` (rfid OR divera) while
    exactly one counting Termin is active queues a `VerwaltungBooking` (Log
    post_save signal in `attendance/signals.py`, one per person+Termin). The
    worker logs in (`VERWALTUNG_PASSWORD`), reads `?action=state`, finds the
    service key `YYYY-MM-DD[#svc_…]` by date+time (never `excludeAttendance`)
    or creates one, resolves the person's index by `Student.verwaltung_name`
    right before writing, sets only empty/"Offen" to "Anwesend" and saves the
    whole state with `expected_revision` (3 conflict retries). Top-level `__*`
    keys are never touched. `VERWALTUNG_WRITE=0` (default) = dry run, state
    `dryrun`. No check-out sync (the Verwaltung has no per-person times).
  - Tests for integrations live in `attendance/test_integrations.py`.
  - Device: ESP8266/ESP32 firmware is configured via ESPHome YAML at
    `RFID_NodeMCU/RFID_NodeMCU.yaml` (PN532 NFC reader over I2C). The device
    streams the raw, hyphenated RFID UID over its USB-serial adapter
    (local `ttyUSB0` → udev symlink `/dev/ttyRFID`). The host-side
    `rfid_project/rfid_serial_bridge.py` reads that port and forwards each UID
    to the Django `/process/?uid=...` endpoint. No Wi‑Fi/HTTP on the device.
  - Deployment: The repo includes `install-rpi.sh` that shows the
    intended Raspberry Pi setup and creates a systemd service
    (`/etc/systemd/system/rfid-server.service`) that runs
    `manage.py runserver` from the virtualenv at
    `/home/pi/.../rfid_project/bin/python3`.

- Developer workflows & commands
  - Create/activate venv (project uses a venv in `rfid_project/`):
    - python3 -m venv rfid_project
    - source rfid_project/bin/activate
    - pip install -r rfid_project/requirements.txt
  - Database migrations and local server (from `rfid_project/`):
    - python3 manage.py makemigrations
    - python3 manage.py migrate
    - python3 manage.py runserver 0.0.0.0:8000
  - The install script `install-rpi.sh` shows how the systemd service is
    defined and the display configuration for a Raspberry Pi Wayland
    kiosk environment. Use it as a reference, not as a blind installer.

- UI performance rule (Raspberry Pi 3 + WayVNC): the hardware is weak and
  heavy animation makes the kiosk sluggish. Keep the UI lightweight: no
  infinite/looping animations, no CSS `filter`/`backdrop-filter`, no big
  gradients or shadows, no UI frameworks; state changes are instant. Skip
  DOM re-renders when polled data is unchanged. Display: 7" touchscreen,
  800x480 (1px ≈ 0.19mm), read standing at arm's length and used by finger:
  touch targets >= 48px (≈9mm), text >= .9rem (≈15px; only uppercase
  labels/badges down to .78rem), layout must fit 800x480 without page
  scroll, and the name field must stay above the on-screen keyboard
  (keyboard ≈ 255px tall; keys 46px).

- Kiosk browser on the Pi: never reload it via CDP `/json/new` - that opens a
  normal Chromium window (address bar, taskbar) outside kiosk mode. To reload
  after a deploy, restart it (as `pi`):
  `pkill -x chromium; sleep 3; XDG_RUNTIME_DIR=/run/user/1000 WAYLAND_DISPLAY=wayland-0 nohup /usr/local/bin/kiosk-browser.sh >/tmp/kiosk.log 2>&1 &`
  Verify with `grim` (screenshot), not only with HTTP status codes.

- Project-specific patterns & conventions
  - Views: function-based; the manage page keeps the selected user in the
    session (`selected_card_id`). No module-level mutable state.
  - Models: `Student` uses `card_id` (IntegerField) and may have blank
    profiles; `Log` stores per-scan records. `attendance/functions.py`
    contains helper `add_user()` that assumes a contiguous max `card_id`.
  - URLs: There are both readable paths and intentionally obfuscated
    endpoints used by templates (see `attendance/urls.py` where some
    admin-like pages live under unpredictable paths). Prefer editing
    URLs carefully — changing them affects the NodeMCU/device and
    templates.
  - Templates: Look in `attendance/templates/attendance/` for the UI.
    Authentication uses Django's built‑in LoginView/LogoutView in
    `rfid_project/urls.py` and redirect settings are set in
    `rfid_project/settings.py` (`LOGIN_REDIRECT_URL`, `LOGOUT_REDIRECT_URL`).

- Integration & external dependencies
  - The NodeMCU posts card IDs to `/process/` (see `attendance.process`).
  - The repo includes `requirements.txt` inside `rfid_project/` — install
    from that file for a reproducible dev environment.
  - `install-rpi.sh` documents additional OS-level dependencies (Wayland
    utilities, gamescope) and demonstrates how the server is run as a
    systemd service on a Pi user `pi` — use it for packaging hints.

- Safety checks & quick debugging tips
  - The project runs with DEBUG=True and SQLite; keep that in mind when
    debugging auth/template issues locally.
  - Many view functions iterate over QuerySets in Python (not filtered)
    — watch for O(n) loops when the dataset grows. Prefer `filter()` or
    indexed lookups by `card_id`/`id` when adding features.
  - Tests: there are skeleton `tests.py` files. Run `python manage.py test`
    from `rfid_project/` to run tests; add focused unit tests around
    `attendance.functions` and `attendance.views.process` when changing
    device-protocol behaviour.

- Examples to reference while coding
  - Device -> server: the ESPHome firmware (`RFID_NodeMCU/RFID_NodeMCU.yaml`)
    streams the raw UID over USB serial; `rfid_project/rfid_serial_bridge.py`
    forwards it as `GET /process/?uid=<hex>`; server handler:
    `attendance/views.process` -> `preprocess_uid` -> `attend()`.
  - DB schema: `attendance/models.py` (`Student`, `Log`).
  - Deployment hint: `install-rpi.sh` (systemd unit and venv path).

- Device protocol example (concrete)
  - The ESPHome firmware streams the raw UID (hyphen-separated hex, e.g.
    `74-10-37-94` for a 4-byte MIFARE tag) over USB serial. The
    `rfid_serial_bridge` strips the hyphens and forwards it as
    `GET /process/?uid=74103794`. The Django handler `attendance.views.process`
    reads `uid` (raw) and runs `preprocess_uid`.
  - Example request (URL-encoded GET):

    GET /process/?uid=74103794 HTTP/1.1

  - Server-side handler: `attendance/views.process` reads `uid` (raw) and runs `preprocess_uid`; a legacy `card_id` parameter is also accepted.
    It will:
    - If `card_id` matches an existing `Student.card_id` -> call `attend(user)` and return one of:
      - `auth` — new Log entry created (time_in)
      - `logout` — time_out updated on existing Log
      - `time out already saved` or `profile saved` depending on state
    - If `card_id` is unknown -> create a new `Student(card_id=...)` and return `registered successfully`.

  - When you modify protocol behavior, update `RFID_NodeMCU/RFID_NodeMCU.yaml`
    (device side) and `rfid_project/rfid_serial_bridge.py` /
    `attendance/uid_utils.py` (host side) accordingly.

If anything above is unclear or you want more details (for example a
short diagram of request flows or tests to add), tell me which part and
I'll expand this file.
