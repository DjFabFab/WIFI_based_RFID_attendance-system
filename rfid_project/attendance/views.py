from django.shortcuts import render, redirect
from django.http import HttpResponse, JsonResponse
from django.contrib import messages
from django.conf import settings
from .models import Student, Log, DiveraMember, VerwaltungBooking
from . import verwaltung
from .uid_utils import preprocess_uid
from .entries import open_logs
import datetime
import hmac
import json
import logging
import os

logger = logging.getLogger(__name__)


def _no_store(resp):
	resp["Cache-Control"] = "no-store, no-cache, must-revalidate"
	resp["Pragma"] = "no-cache"
	return resp


def _present_entries():
	"""Open attendance entries, newest first (shared by page + poll).

	card_id is a string: JavaScript rounds numbers above 2^53.
	"""
	today = datetime.date.today()
	logs = open_logs().order_by('-id').only("name", "card_id", "date", "time_in", "status")
	return [{
		'name': log.name,
		'card_id': str(log.card_id),
		'date': log.date.strftime('%d.%m.%Y'),
		# Entries from an earlier day show the date instead of the time.
		'since': log.time_in.strftime('%H:%M') if log.date == today else log.date.strftime('%d.%m.'),
		'source': 'divera' if log.status == 'divera' else 'rfid',
	} for log in logs]


def _user_entries():
	users = Student.objects.order_by('-id').only("id", "card_id", "name", "divera_user_id")
	return [{'id': u.id, 'card_id': str(u.card_id), 'name': u.name or '', 'divera_user_id': u.divera_user_id} for u in users]


def index(request):
	from django.utils import timezone
	from . import termine
	return _no_store(render(request, 'attendance/index.html', {
		'initial_present': _present_entries(),
		'termin': termine.display(termine.cached_events(), timezone.now()),
	}))


def process(request):
	# Bridge auth: if a BRIDGE_TOKEN is configured, require the matching
	# X-Bridge-Token header (sent by rfid_serial_bridge.py). When unset
	# (dev/tests) the endpoint stays open for backwards compatibility.
	# Strip both sides so manually exported tokens with trailing whitespace
	# don't cause spurious 403; use constant-time compare.
	expected = (os.environ.get("BRIDGE_TOKEN") or getattr(settings, "BRIDGE_TOKEN", "")).strip()
	if expected:
		sent = request.headers.get("X-Bridge-Token")
		sent = sent.strip() if isinstance(sent, str) else sent
		if not isinstance(sent, str) or not hmac.compare_digest(sent, expected):
			return HttpResponse("forbidden", status=403)
	else:
		# Log once at most per process — per-request warning is noisy in dev
		if not getattr(process, "_warned_no_token", False):
			logger.warning("BRIDGE_TOKEN not configured — /process/ unauthenticated")
			process._warned_no_token = True

	uid = request.GET.get("uid", None)
	if uid is not None:
		try:
			card = preprocess_uid(uid)
		except ValueError:
			return HttpResponse("invalid uid", status=400)
	else:
		card = request.GET.get("card_id", "kuch nahi mila")
	# support deletion via ?card_id=...&delete=1
	delete_flag = request.GET.get('delete', None)
	# if delete flag present, try to delete today's open Log for the card
	if delete_flag is not None:
		try:
			cid = int(card)
		except (ValueError, TypeError):
			return HttpResponse('invalid card id')
		if not 0 <= cid < 2**63:
			return HttpResponse('invalid card id', status=400)
		# find the most recent open Log for this card
		open_log = open_logs().filter(card_id=cid).order_by('-id').first()
		if open_log:
			open_log.delete()
			return HttpResponse('deleted')
		else:
			return HttpResponse('no open entry')

	# normal process: create or update attendance
	try:
		card = int(card)
	except (TypeError, ValueError):
		return HttpResponse('invalid card id', status=400)
	if not 0 <= card < 2**63:
		return HttpResponse('invalid card id', status=400)
	user = Student.objects.filter(card_id=card).first()
	if user:
		ans = attend(user)
		return HttpResponse(ans)
	new_user = Student(card_id=card)
	new_user.save()
	return HttpResponse('registered successfully')


def attend(user):
	display_name = user.name if user.name and str(user.name).strip() else str(user.card_id)
	# A scan closes every open entry of this card, also one from yesterday.
	if open_logs().filter(card_id=user.card_id).update(time_out=datetime.datetime.now().time()):
		return 'logout'
	new_log = Log(ida=user.id, card_id=user.card_id, name=display_name, date=datetime.datetime.now(),
			  time_in=datetime.datetime.now(), status='rfid')
	new_log.save()
	return 'auth'


def manage1(request):
	"""JSON list of all users, polled by the manage page."""
	return _no_store(JsonResponse(_user_entries(), safe=False))


def manage(request):
	selected_id = request.session.get('selected_card_id')
	members = [{'id': m.id, 'name': m.name} for m in DiveraMember.objects.only('id', 'name')]
	return _no_store(render(request, 'attendance/manage.html', {
		'initial_users': _user_entries(),
		'selected_id': selected_id if isinstance(selected_id, int) else None,
		'divera_members': members,
		'verwaltung_people': verwaltung.cached_people(),
		'verwaltung_links': _verwaltung_links(),
	}))


def _verwaltung_links():
	"""{student_id: {"name", "last"}} for the manage page (LG-Verwaltung)."""
	links = {str(s.id): {'name': s.verwaltung_name, 'last': ''}
			 for s in Student.objects.exclude(verwaltung_name=None).only('id', 'verwaltung_name')}
	for b in VerwaltungBooking.objects.order_by('id'):
		entry = links.setdefault(str(b.student_id), {'name': None, 'last': ''})
		entry['last'] = '%s (%s): %s' % (b.event.get('title', ''), b.get_state_display(), b.message)
	return links


def _selected_student(raw):
	try:
		return Student.objects.filter(id=int(raw)).first()
	except (TypeError, ValueError):
		return None


def card(request):
	if request.method != 'POST':
		return redirect('/manage')
	user = _selected_student(request.POST.get('idsearch'))
	if user is None:
		messages.error(request, 'Nutzer nicht gefunden')
		return redirect('/manage')
	request.session['selected_card_id'] = user.id
	if request.POST.get("sel"):
		messages.info(request, 'Nutzer ausgewählt')
	else:
		Student.objects.filter(id=user.id).update(
			name=None, dob=None, sex=None, email=None, address=None)
		messages.success(request, 'Name entfernt — Karte bleibt registriert')
	return redirect('/manage')


def edit(request):
	if request.method != 'POST':
		return redirect('/manage')
	raw = request.POST.get('selected_card_id') or request.POST.get('idsearch') or request.session.get('selected_card_id')
	if raw is None or str(raw).strip() == '':
		messages.error(request, 'Kein Nutzer ausgewählt')
		return redirect('/manage')
	user = _selected_student(raw)
	if user is None:
		messages.error(request, 'Nutzer nicht gefunden')
		return redirect('/manage')
	name = (request.POST.get('name') or '').strip()
	if not name:
		messages.error(request, 'Bitte einen Namen eingeben')
		request.session['selected_card_id'] = user.id
		return redirect('/manage')
	fields = ['name']
	if 'divera_user_id' in request.POST:
		raw_div = (request.POST.get('divera_user_id') or '').strip()
		try:
			div_id = int(raw_div) if raw_div else None
		except ValueError:
			div_id = None
		if div_id is not None:
			other = Student.objects.filter(divera_user_id=div_id).exclude(id=user.id).first()
			if other is not None:
				messages.error(request, 'Divera-Mitglied ist bereits %s zugeordnet' % (other.name or other.card_id))
				request.session['selected_card_id'] = user.id
				return redirect('/manage')
		user.divera_user_id = div_id
		fields.append('divera_user_id')
	if 'verwaltung_name' in request.POST:
		vname = (request.POST.get('verwaltung_name') or '').strip()[:100] or None
		if vname is not None:
			other = Student.objects.filter(verwaltung_name=vname).exclude(id=user.id).first()
			if other is not None:
				messages.error(request, 'Verwaltungs-Name ist bereits %s zugeordnet' % (other.name or other.card_id))
				request.session['selected_card_id'] = user.id
				return redirect('/manage')
		user.verwaltung_name = vname
		fields.append('verwaltung_name')
	user.name = name[:50]
	user.save(update_fields=fields)
	# Keep today's open attendance entry in sync with the new name.
	Log.objects.filter(ida=user.id, time_out__isnull=True).update(name=user.name)
	request.session['selected_card_id'] = user.id
	messages.success(request, 'Gespeichert: ' + user.name)
	return redirect('/manage')


def present_delete(request):
	"""Delete the open entry for a card (UI 'Löschen' on the home page).

	Separate from /process/ because that endpoint requires the bridge token;
	this one is a CSRF-protected POST from the kiosk page itself.
	"""
	if request.method != 'POST':
		return HttpResponse('method not allowed', status=405)
	try:
		cid = int(request.POST.get('card_id', ''))
	except (TypeError, ValueError):
		return HttpResponse('invalid card id', status=400)
	open_log = open_logs().filter(card_id=cid).order_by('-id').first()
	if open_log is None:
		return HttpResponse('no open entry', status=404)
	open_log.delete()
	return HttpResponse('deleted')


def present(request):
	return _no_store(JsonResponse(_present_entries(), safe=False))
