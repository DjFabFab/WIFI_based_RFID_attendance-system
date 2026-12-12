# based on rpios lite
sed -i 's/bookworm/trixie/g' /etc/apt/sources.list
sed -i 's/bookworm/trixie/g' /etc/apt/sources.list.d/raspi.list

apt-get purge -y avahi-daemon man-db modemmanager pigpio bluez --autoremove
echo "deb [signed-by=/usr/share/keyrings/azlux-archive-keyring.gpg] http://packages.azlux.fr/debian/ trixie main" | sudo tee /etc/apt/sources.list.d/azlux.list
sudo wget -O /usr/share/keyrings/azlux-archive-keyring.gpg  https://azlux.fr/repo.gpg
sudo apt update
sudo apt install -y log2ram vim
vim /etc/log2ram.conf

apt install -y chromium rpd-wayland-core

sudo -i -u pi
git clone https://github.com/DjFabFab/WIFI_based_RFID_attendance-system.git
cd WIFI_based_RFID_attendance-system/rfid_project
apt install -y python3-venv
python3 -m venv .
source bin/activate
pip3 install -r requirements.txt
python3 manage.py makemigrations
python3 manage.py migrate
# python3 manage.py runserver 0.0.0.0:8000
# python3 manage.py changepassword root


# Create the env file (BRIDGE_TOKEN) loaded by rfid-server and rfid-serial-bridge
test -f deployment/rfid.env || cp deployment/rfid.env.template deployment/rfid.env
# set BRIDGE_TOKEN (python3 -c "import secrets; print(secrets.token_urlsafe(32))")
nano deployment/rfid.env

# Create new systemd service file
cat << EOF | sudo tee /etc/systemd/system/rfid-server.service
[Unit]
Description=Run RFID Server
After=network.target

[Service]
Type=simple
EnvironmentFile=/home/pi/WIFI_based_RFID_attendance-system/rfid_project/deployment/rfid.env
ExecStart=/home/pi/WIFI_based_RFID_attendance-system/rfid_project/bin/python3 manage.py runserver 0.0.0.0:8000
WorkingDirectory=/home/pi/WIFI_based_RFID_attendance-system/rfid_project
User=pi
Restart=on-failure

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now rfid-server.service

# RFID Serial Bridge (ESP8266/ESP32 USB-serial adapter -> Django /process/)
# Installs the systemd unit that reads /dev/ttyRFID and the udev rule that
# creates the stable /dev/ttyRFID symlink for the device's USB-serial chip
# (CH340/CH341 = 1a86:7523, CP210x = 10c4:ea60). If your adapter uses a
# different chip, edit the VID/PID in rfid_project/deployment/99-rfid.rules first.
# The bridge authenticates to Django /process/ via the X-Bridge-Token header.
# BRIDGE_TOKEN lives in deployment/rfid.env (same file the rfid-server.service
# loads) — the rfid-serial-bridge.service below reads it via EnvironmentFile=.
RFID_DIR=/home/pi/WIFI_based_RFID_attendance-system/rfid_project
sudo cp "$RFID_DIR/deployment/rfid-serial-bridge.service" /etc/systemd/system/
sudo cp "$RFID_DIR/deployment/99-rfid.rules" /etc/udev/rules.d/
sudo udevadm control --reload-rules
sudo udevadm trigger
sudo systemctl daemon-reload
sudo systemctl enable --now rfid-serial-bridge.service

# Control Display
# export XDG_RUNTIME_DIR=/run/user/1000
# export XDG_VTNR=1
# export XDG_SEAT=seat0
# export XDG_SESSION_TYPE=tty
# export XDG_SESSION_CLASS=user
# cage -- /usr/bin/chromium

labwc

# labwc autostart should contain:
#   exec /usr/local/bin/kiosk-browser.sh &
# On-screen keyboard is now in-page (virtual-keyboard.js/css) — no OS
# dependency, see rfid_project/attendance/static/attendance/virtual-keyboard.*
# WAYLAND_DISPLAY=/run/user/1000/wayland-0 wlr-randr
# WAYLAND_DISPLAY=/run/user/1000/wayland-0 wlr-randr --output DSI-1 --transform 180
# WAYLAND_DISPLAY=/run/user/1000/wayland-0 wlopm --off DSI-1

cat << EOF | sudo tee /etc/udev/rules.d/95-rpi-ft5406.rules
KERNEL=="event[0-9]", SUBSYSTEM=="input", ENV{WL_OUTPUT}="DSI-1"
EOF

# WayVNC — throttle software encoder to 15 fps on Pi 3 (home dashboard pulse fix)
# Pairs with kiosk.css transform/opacity pulse (A). Without this, WayVNC defaults
# to 30 fps and encodes every pulse frame at 60fps damage → 100% CPU.
# NOTE: --max-fps is a command-line flag, not a /etc/wayvnc/config key.
# Patch the Pi's launcher /usr/sbin/wayvnc-run.sh to add --max-fps 15.
if grep -q -- '--max-fps' /usr/sbin/wayvnc-run.sh 2>/dev/null; then
  echo "wayvnc-run.sh already throttled"
else
  sudo sed -i '/^wayvnc --detached/a --max-fps 15 \\' /usr/sbin/wayvnc-run.sh 2>/dev/null || \
  sudo tee /usr/sbin/wayvnc-run.sh > /dev/null <<'EOS_WAYVNC'
#!/bin/sh
. /etc/default/keyboard
export XDG_RUNTIME_DIR=/tmp/wayvnc
mkdir -p "$XDG_RUNTIME_DIR"
export XKB_DEFAULT_MODEL="$XKBMODEL"
export XKB_DEFAULT_LAYOUT="$XKBLAYOUT"
SELF_PID=$$
{
	while ! wayvncctl --socket=/tmp/wayvnc/wayvncctl.sock version >/dev/null 2>&1; do sleep 0.1; done
	systemd-notify --ready --pid=$SELF_PID
} &
if ! raspi-config nonint is_pifive ; then export WAYVNC_CMA=/dev/dma_heap/linux,cma; fi
wayvnc --detached --gpu --max-fps 15 --config /etc/wayvnc/config --socket /tmp/wayvnc/wayvncctl.sock
EOS_WAYVNC
  sudo chmod +x /usr/sbin/wayvnc-run.sh
  sudo pkill wayvnc 2>/dev/null; sleep 2; sudo systemctl restart wayvnc 2>/dev/null || sudo -u vnc /usr/sbin/wayvnc-run.sh 2>/dev/null &
fi
RFID_DIR=/home/pi/WIFI_based_RFID_attendance-system/rfid_project
# Keep reference doc for throttling (not a real wayvnc config):
mkdir -p /home/pi/.config/wayvnc 2>/dev/null || true
cp "$RFID_DIR/deployment/wayvnc-config" /home/pi/.config/wayvnc/wayvnc-reference 2>/dev/null || true

# Divera status sync (optional, read-only): members who forget their token
# but set "Gerätehaus" in the Divera app are checked in, a change away from
# "Gerätehaus" checks them out. Needs DIVERA_ACCESS_KEY in deployment/rfid.env;
# link people in the web UI (Nutzer -> Divera-Mitglied). Without a key the
# service exits immediately and stays inactive.
sudo cp "$RFID_DIR/deployment/divera-sync.service" /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now divera-sync.service

# Termine + LG-Verwaltung (verwaltung-sync.service): shows the current/next
# Termin on the kiosk and books people as "Anwesend" in the Verwaltung when
# exactly one counting Termin is active. Needs VERWALTUNG_PASSWORD in rfid.env
# for the Verwaltung part; VERWALTUNG_WRITE=0 (default) is a dry run.
sudo cp "$RFID_DIR/deployment/verwaltung-sync.service" /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now verwaltung-sync.service

# Kiosk browser launcher (started from ~/.config/labwc/autostart:
#   exec /usr/local/bin/kiosk-browser.sh &)
# Alarm display is handled by a separate application, not by this project.
RFID_DIR=/home/pi/WIFI_based_RFID_attendance-system/rfid_project
sudo cp "$RFID_DIR/deployment/kiosk-browser.sh" /usr/local/bin/
sudo chmod +x /usr/local/bin/kiosk-browser.sh

# Upgrading an existing Pi that still runs the old Divera switcher:
#   sudo systemctl disable --now divera-kiosk.service
#   sudo rm /etc/systemd/system/divera-kiosk.service
#   grep -E '^(BRIDGE_TOKEN|DIVERA_ACCESS_KEY)=' "$RFID_DIR/deployment/divera_kiosk.env" > "$RFID_DIR/deployment/rfid.env"
#   rm "$RFID_DIR/deployment/divera_kiosk.env"
#   (re-run the rfid-server.service heredoc above, then)
#   sudo systemctl daemon-reload && sudo systemctl restart rfid-server rfid-serial-bridge
