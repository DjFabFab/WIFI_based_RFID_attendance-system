from django.shortcuts import render, redirect
from django.http import HttpResponse, JsonResponse
from django.contrib import messages
from django.conf import settings
from .models import Student, Log
from .uid_utils import preprocess_uid
import datetime
import hmac
import json
import logging
import os

logger = logging.getLogger(__name__)


def index1(request):
	logf = Log.objects.filter(date=datetime.date.today()).order_by('-id')
	dataset = {'log': logf}
	return render(request, 'attendance/attendance.html', dataset)


def search(request):
	id_val = request.POST.get('search')
	if id_val:
		try:
			sel_user = Student.objects.get(card_id=int(id_val))
			logf = Log.objects.filter(
				ida=id_val,
				date__month=datetime.datetime.now().month,
				date__year=datetime.datetime.now().year
			).order_by('-id')
			return render(request, 'attendance/search.html', {'use': sel_user, 'log': logf})
		except (Student.DoesNotExist, ValueError):
			return redirect('/')
	return redirect('/')


def index(request):
	logs = Log.objects.filter(date=datetime.date.today(), time_out__isnull=True).order_by('-id').only("name", "card_id", "date")
	present = [{'name': log.name, 'card_id': log.card_id, 'date': log.date.strftime('%d.%m.%Y')} for log in logs]
	students = Student.objects.all().order_by('-id').only("id", "card_id", "name")
	registered = [{'name': s.name or str(s.card_id), 'card_id': s.card_id} for s in students]
	resp = render(request, 'attendance/index.html', {'initial_present_json': json.dumps(present), 'initial_present': present, 'registered_users': registered})
	resp["Cache-Control"] = "no-store, no-cache, must-revalidate"
	resp["Pragma"] = "no-cache"
	return resp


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
		# find the most recent open Log for this card dated today
		open_log = Log.objects.filter(
			card_id=cid, time_out__isnull=True,
			date=datetime.date.today()).order_by('-time_in').first()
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
	user = Student.objects.filter(card_id=card).first()
	if user:
		ans = attend(user)
		return HttpResponse(ans)
	new_user = Student(card_id=card)
	new_user.save()
	return HttpResponse('registered successfully')


def attend(user):
	display_name = user.name if user.name and str(user.name).strip() else str(user.card_id)
	open_log = Log.objects.filter(
		card_id=user.card_id, time_out__isnull=True).order_by('id').first()
	if open_log:
		open_log.time_out = datetime.datetime.now()
		open_log.save()
		return 'logout'
	new_log = Log(ida=user.id, card_id=user.card_id, name=display_name, date=datetime.datetime.now(),
			  time_in=datetime.datetime.now(), status='')
	new_log.save()
	return 'auth'


def details1(request):
	users = Student.objects.order_by('-id')
	userset = {'users': users}
	return render(request, 'attendance/userdetails.html', userset)


def details(request):
	return render(request, 'attendance/details.html')


def manage1(request):
	users = Student.objects.order_by('-id')
	userset = {'users': users}
	resp = render(request, 'attendance/allusers.html', userset)
	resp["Cache-Control"] = "no-store, no-cache, must-revalidate"
	resp["Pragma"] = "no-cache"
	return resp


def manage(request):
	users = Student.objects.order_by('-id').only("id", "card_id", "name")
	selected_id = request.session.get('selected_card_id')
	selected_user = Student.objects.filter(id=selected_id).first() if selected_id else None
	initial_manage = [{'id': u.id, 'card_id': u.card_id, 'name': u.name or ''} for u in users[:50]]
	resp = render(request, 'attendance/manage.html', {'users': users, 'selected_user': selected_user, 'initial_manage_json': json.dumps(initial_manage)})
	resp["Cache-Control"] = "no-store, no-cache, must-revalidate"
	resp["Pragma"] = "no-cache"
	return resp


def card(request):
	if request.method != 'POST':
		return redirect('/manage')
	if request.POST.get("sel"):
		ids = request.POST.get('idsearch', 'kuch nahi mila')
		try:
			user = Student.objects.filter(id=int(ids)).first()
		except (ValueError, TypeError):
			user = None
		if user:
			messages.info(request, 'Card is Selected')
			request.session['selected_card_id'] = user.id
		else:
			messages.info(request, 'Card not found')
		return redirect('/manage')
	else:
		ids = request.POST.get('idsearch')
		try:
			cid = int(ids)
		except (ValueError, TypeError):
			messages.info(request, 'Card not found')
			return redirect('/manage')
		if Student.objects.filter(id=cid).exists():
			Student.objects.filter(id=cid).update(
				name=None, dob=None, sex=None, email=None, address=None)
			messages.info(request, 'Deleted Successfully')
		else:
			messages.info(request, 'Card not found')
		return redirect('/manage')


def edit(request):
	selected_id = request.POST.get('selected_card_id') or request.POST.get('idsearch') or request.session.get('selected_card_id')
	if selected_id is None or str(selected_id).strip() == '':
		messages.info(request, 'No Card was Selected')
		return redirect('/manage')
	try:
		selected_id = int(selected_id)
	except (ValueError, TypeError):
		messages.info(request, 'Card not found')
		return redirect('/manage')
	user = Student.objects.filter(id=selected_id).first()
	if user is None:
		messages.info(request, 'Card not found')
		return redirect('/manage')
	name = request.POST.get('name')
	dob = request.POST.get('date')
	email = request.POST.get('email')
	gender = request.POST.get('gender')
	address = request.POST.get('address')
	new = [name, dob, email, gender, address]
	old = [user.name, user.dob, user.email, user.sex, user.address]
	i = 0
	for item in new:
		if item == '' or item is None:
			new[i] = old[i]
		i = i + 1
	user.name = new[0]
	user.dob = new[1]
	user.email = new[2]
	user.sex = new[3]
	user.address = new[4]
	user.save()
	messages.info(request, 'Profile Updated')
	request.session.pop('selected_card_id', None)
	return redirect('/manage')


def present(request):
	logs = Log.objects.filter(
		date=datetime.date.today(), time_out__isnull=True).order_by('-id').only("name", "card_id", "date")
	data = [{'name': log.name, 'card_id': log.card_id,
			 'date': log.date.strftime('%d.%m.%Y')} for log in logs]
	resp = JsonResponse(data, safe=False)
	resp["Cache-Control"] = "no-store, no-cache, must-revalidate"
	resp["Pragma"] = "no-cache"
	return resp
