#!/usr/bin/env python3
"""Metrics exporter (Prometheus / OpenMetrics text format) for Liberty Global cable boxes (Sunrise Connect Box 3, firmware LG-RDK).

Unofficial project: the box's REST API is undocumented and may change with any firmware.
Modes: (default) background loop + /metrics and /healthz on $PORT; --une-passe (one poll on
stdout); --decouverte (JSON of the candidate routes in $DATA/decouverte, secrets masked).
"""
import argparse
import hashlib
import json
import os
import random
import re
import signal
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.2.0"

BOX = os.environ.get("BOX_URL", "https://192.168.1.1")
PORT = int(os.environ.get("PORT", "9706"))
# 60 s: measured, a full poll takes 4 to 12 s (one slow route per cycle, at random); polling
# faster wins nothing and wears out the box's tiny HTTP server.
INTERVAL = float(os.environ.get("INTERVALLE", "60"))
SECRET = os.environ.get("BOX_SECRET", "/run/secrets/box_admin")
DATA = os.environ.get("DATA", "/data")
# 20 s: the firmware's DOCSIS subsystem freezes for 5 to 6 s about every 21 s (measured
# 2026-12-10); 12 s cut the cycle mid-hiccup and faked a "box is mute".
TIMEOUT = 20
# Late retry: a hiccup lasts >= 5 s, an immediate retry would land back inside it. Waiting
# 6.5 s costs ~6 s once per cycle in the worst case and lets the window pass.
RETRY_DELAY = 6.5
# "Visit the box" pause (GET /pause?minutes=N, default 10, ceiling 15): the box accepts one
# admin session at a time and has no logout route (/rest/v1/user/logout answers 404) — the
# session times out by itself. During the pause no authenticated route is called and the token
# is dropped, so the session stops being kept alive. Public routes carry on (box_up stays 1).
PAUSE_DEFAULT = float(os.environ.get("BOX_PAUSE_DEFAUT", "10"))
PAUSE_MAX = float(os.environ.get("BOX_PAUSE_MAX", "15"))
# Visit pause: on by default (the only way to free the box's admin session). BOX_PAUSE_ENABLE=0
# removes /pause and /box-pause-ui — for an exporter exposed without a proxy.
PAUSE_ENABLED = os.environ.get("BOX_PAUSE_ENABLE", "1").strip().lower() not in ("0", "false", "no", "off")
# Default language of the pause page (en / fr / de / it), set by BOX_LANGUE in the compose file;
# the page's own selector stays available on top and the browser remembers the choice.
LANGUAGES = ("en", "fr", "de", "it")
DEFAULT_LANGUAGE = os.environ.get("BOX_LANGUE", "en").strip().lower()
if DEFAULT_LANGUAGE not in LANGUAGES:
    DEFAULT_LANGUAGE = "en"
# Startup jitter: two exporters restarted together do not hit the box on the same second.
JITTER = 5.0

# The box's self-signed certificate is pinned on first contact and the context verifies it as a
# CA afterwards. Without that pin a LAN client could impersonate the box during the login POST
# and capture the admin password.
SSL = ssl.create_default_context()
SSL.check_hostname = False            # the certificate does not carry the IP; the pinned chain is enough
SSL.verify_mode = ssl.CERT_NONE       # raised by init_tls() as soon as the fingerprint is known
CERT_PIN = os.path.join(DATA, "box-cert.pem")


def raw_cert():
    import socket
    host = BOX.split("//")[-1].split("/")[0].split(":")[0]
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((host, 443), timeout=5) as raw:
            with ctx.wrap_socket(raw, server_hostname=host) as tls:
                return tls.getpeercert(binary_form=True) or b""
    except (OSError, ssl.SSLError):
        return b""


def init_tls():
    der = raw_cert()
    if der and not os.path.exists(CERT_PIN):
        try:
            os.makedirs(DATA, exist_ok=True)
            with open(CERT_PIN, "w", encoding="ascii") as f:
                f.write(ssl.DER_cert_to_PEM_cert(der))
        except OSError as e:
            print("cannot pin certificate:", e)
    if os.path.exists(CERT_PIN):
        try:
            SSL.load_verify_locations(cafile=CERT_PIN)
        except (OSError, ssl.SSLError) as e:
            print("unreadable pinned certificate:", e)
            return
        SSL.verify_mode = ssl.CERT_REQUIRED
        if der:
            with open(CERT_PIN, encoding="ascii") as f:
                pin = ssl.PEM_cert_to_DER_cert(f.read())
            if der != pin:
                print("WARNING: box certificate changed — delete %s to accept it again" % CERT_PIN)
    if der:
        print("box certificate: sha256 %s" % hashlib.sha256(der).hexdigest()[:32])

PUBLIC_ROUTES = {
    "downstream": "/rest/v1/cablemodem/downstream",
    "upstream": "/rest/v1/cablemodem/upstream",
    "serviceflows": "/rest/v1/cablemodem/serviceflows",
    "eventlog": "/rest/v1/cablemodem/eventlog",
    "modemmode": "/rest/v1/system/modemmode",
}
AUTH_ROUTES = {
    "info": "/rest/v1/system/info",
    "state": "/rest/v1/cablemodem/state",
    "hosts": "/rest/v1/network/hosts?connectedOnly=true",
    "loginstate": "/rest/v1/user/login",
}
# Discovery candidates: the final mapping is decided on real JSON, not on a guess.
CANDIDATES = ["/rest/v1/system/info", "/rest/v1/system/state", "/rest/v1/system/firmware",
              "/rest/v1/cablemodem/state", "/rest/v1/network/hosts?connectedOnly=true",
              "/rest/v1/network/hosts", "/rest/v1/network/wan", "/rest/v1/wan/status",
              "/rest/v1/firewall/portforward", "/rest/v1/firewall/dmz",
              "/rest/v1/system/leds", "/rest/v1/system/update", "/rest/v1/user/login",
              "/rest/v1/dhcp/lease", "/rest/v1/system/modemmode"]


class Box:
    """One reused session; reconnect only on a 401."""

    def __init__(self, secret=SECRET):
        self.secret = secret
        self.token = None
        self.user_id = None
        self.login_failures = 0
        self.busy_logged = False
        self.locked_until = 0.0
        self.perm_logged = False

    def read_secret(self):
        try:
            with open(self.secret, encoding="utf-8") as f:
                return f.read().strip()
        except FileNotFoundError:
            return ""
        except PermissionError:
            # The silent case: the file exists but the container's user cannot read it (root
            # owner, mode 600). Without this message it looks like "there is no login".
            if not self.perm_logged:
                print("secret unreadable (permissions):", self.secret,
                      "— give the file to the exporter's uid:gid (chown)")
                self.perm_logged = True
            return ""

    def connected(self):
        return bool(self.token)

    def drop_token(self):
        self.token = None
        self.user_id = None

    def logout(self):
        # DELETE /rest/v1/user/<userId>/token/<token> -> 204, route found in the UI bundle
        # (2026-12-28). Without it the session stayed open on the box until idle timeout and the
        # UI kept saying "someone is already logged in", even with the exporter stopped.
        token, uid = self.token, self.user_id
        self.token = None
        self.user_id = None
        if not token or not uid:
            return False
        req = urllib.request.Request(
            BOX + "/rest/v1/user/%s/token/%s" % (uid, token), method="DELETE",
            headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT, context=SSL) as r:
                return r.status in (200, 204)
        except (urllib.error.HTTPError, urllib.error.URLError, OSError) as e:
            print("box logout:", e)
            return False

    def login(self):
        if time.time() < self.locked_until:
            return False
        password = self.read_secret()
        if not password:
            return False
        body = json.dumps({"password": password}).encode()
        req = urllib.request.Request(BOX + "/rest/v1/user/login", data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT, context=SSL) as r:
                created = json.loads(r.read().decode())["created"]
            self.token = created["token"]
            self.user_id = created.get("userId")
            self.login_failures = 0
            self.busy_logged = False
            return True
        except urllib.error.HTTPError as e:
            self.token = None
            if e.code == 503:
                # 503 = admin session busy with a human (the box allows one). Not a wrong
                # password: count nothing and retry on the next poll (60 s). Counting it put the
                # exporter aside for an hour — two hours of blindness with a closed tab.
                if not self.busy_logged:
                    print("login deferred: box session busy (503) — new try on next poll")
                    self.busy_logged = True
                return False
            self.login_failures += 1
            # At most two failures per hour: beyond that the box locks the admin account.
            if self.login_failures >= 2:
                self.locked_until = time.time() + 3600
                print("login refused (%s x%d) — new attempt in 1 h" % (e.code, self.login_failures))
            return False
        except (urllib.error.URLError, OSError, KeyError, ValueError) as e:
            self.token = None
            print("login failed:", e)
            return False

    def get(self, path, authenticated=False):
        """(status, JSON object or None). Replays once after login on a 401."""
        for attempt in (1, 2):
            headers = {"Accept": "application/json"}
            if self.token:
                headers["Authorization"] = "Bearer " + self.token
            req = urllib.request.Request(BOX + path, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=TIMEOUT, context=SSL) as r:
                    return r.status, json.loads(r.read().decode() or "{}")
            except urllib.error.HTTPError as e:
                if e.code == 401 and authenticated and self.login() and attempt == 1:
                    continue
                return e.code, None
            except (urllib.error.URLError, OSError, ValueError):
                return 0, None
        return 401, None


def sorted_channels(channels):
    # Sorted by channel number: the Grafana table reads in spectrum order.
    return sorted(channels, key=lambda c: (c.get("channelId") is None, c.get("channelId") or 0))


def channel_labels(c):
    # Channel identity: number, type, modulation. The type (sc_qam / ofdm / atdma / ofdma) is
    # what thresholds filter on: OFDM channels carry counters of another nature (billions of
    # corrected errors, RxMER in tenths) — a hard-coded channel number breaks as soon as the
    # box renumbers its channels.
    return {"channel": str(c.get("channelId")),
            "channel_type": str(c.get("channelType") or "?"),
            "modulation": str(c.get("modulation") or "?")}


def num(value):
    return float(value) if isinstance(value, (int, float)) else None


def event_families(journal):
    # Test order matters: "Reboot because of - Software_Upgrade" is a restart, not an update.
    types = {"reboot": 0, "sync_failure": 0, "t3_timeout": 0, "dhcp_warning": 0,
             "firmware_update": 0, "login": 0, "autre": 0}
    for e in journal or []:
        text = str(e.get("message", "")).lower()
        if "reboot" in text:
            types["reboot"] += 1
        elif "sync timing synchronization" in text or "fec framing" in text:
            types["sync_failure"] += 1
        elif "t3 time-out" in text or "t3 timeout" in text:
            types["t3_timeout"] += 1
        elif "dhcp" in text:
            types["dhcp_warning"] += 1
        elif "sw download" in text or "software_upgrade" in text:
            types["firmware_update"] += 1
        elif "login" in text:
            types["login"] += 1
        else:
            types["autre"] += 1
    return types


PRIORITIES = ("alert", "critical", "error", "warning", "notice")


def priorities(journal):
    p = {k: 0 for k in PRIORITIES + ("autre",)}
    for e in journal or []:
        k = str(e.get("priority", "")).lower()
        p[k if k in PRIORITIES else "autre"] += 1
    return p


def collect(box, without_session=False):
    """One full pass: {metric: (type, help, [(labels, value)])}."""
    m = {}

    def gauge(name, help_text, samples):
        m[name] = ("gauge", help_text, samples)

    def counter(name, help_text, samples):
        m[name] = ("counter", help_text, samples)

    route_ok = []

    def read(route, authenticated=False):
        status, obj = box.get(route, authenticated=authenticated)
        # Only a timeout (0) and a 5xx deserve a retry: a 401/404 is a firm answer, waiting
        # 6.5 s for the same answer would only lengthen the cycle.
        if status == 0 or status >= 500:
            time.sleep(RETRY_DELAY)
            status, obj = box.get(route, authenticated=authenticated)
        if not authenticated:
            route_ok.append((route, status == 200))
        return status, obj

    _, downstream = read(PUBLIC_ROUTES["downstream"])
    _, upstream = read(PUBLIC_ROUTES["upstream"])
    _, flows = read(PUBLIC_ROUTES["serviceflows"])
    _, events = read(PUBLIC_ROUTES["eventlog"])
    _, modemmode = read(PUBLIC_ROUTES["modemmode"])

    failed = sum(1 for _, ok in route_ok if not ok)
    # "The box answers" is measured by the number of failed routes, not by the absence of any
    # hiccup: a box really down fails all five, a healthy box that hiccups loses one.
    online = failed < 2

    gauge("box_up", "1 if the box still answers (fewer than two public routes failed)",
          [({}, 1 if online else 0)])
    gauge("box_routes_failed", "Public routes failed after retry (0 to 5)", [({}, float(failed))])
    gauge("box_route_ok", "1 if the route answered 200 after retry",
          [({"route": r.split("/")[-1]}, 1 if ok else 0) for r, ok in route_ok])
    if not online:
        return m

    desc = sorted_channels((downstream or {}).get("downstream", {}).get("channels") or [])
    for key, name, help_text in (("power", "box_downstream_power_dbmv", "Downstream power"),
                                 ("snr", "box_downstream_snr_db", "Downstream SNR"),
                                 ("rxMer", "box_downstream_rxmer_db", "Downstream RxMER"),
                                 ("frequency", "box_downstream_frequency_hz", "Channel frequency"),
                                 ("correctedErrors", "box_downstream_corrected_total", "Corrected errors"),
                                 ("uncorrectedErrors", "box_downstream_uncorrected_total", "Uncorrected errors")):
        samples = []
        for c in desc:
            v = num(c.get(key))
            if v is None:
                continue
            # The firmware gives OFDM channels' RxMER in tenths of a dB (410 = 41.0 dB) and QAM
            # channels' one in dB: without normalisation 410 and 39 live in the same series.
            if key == "rxMer" and c.get("channelType") == "ofdm":
                v = v / 10.0
            samples.append((channel_labels(c), v))
        if samples:
            (counter if key.endswith("Errors") else gauge)(name, help_text, samples)
    gauge("box_downstream_locked", "1 if the downstream channel is locked",
          [(channel_labels(c), 1 if c.get("lockStatus") else 0) for c in desc])

    up = sorted_channels((upstream or {}).get("upstream", {}).get("channels") or [])
    for key, name, help_text in (("power", "box_upstream_power_dbmv", "Upstream power"),
                                 ("frequency", "box_upstream_frequency_hz", "Upstream frequency"),
                                 ("t3Timeout", "box_upstream_t3_timeouts_total", "T3 timeouts (ranging)"),
                                 ("t4Timeout", "box_upstream_t4_timeouts_total", "T4 timeouts")):
        samples = []
        for c in up:
            v = num(c.get(key))
            if v is not None:
                samples.append((channel_labels(c), v))
        if samples:
            (counter if "Timeout" in key else gauge)(name, help_text, samples)
    gauge("box_upstream_locked", "1 if the upstream channel is locked",
          [(channel_labels(c), 1 if c.get("lockStatus") else 0) for c in up])

    # One series per direction, and the maximum: several flows coexist (including the 128 kbit/s
    # management flow) and two samples with the same labels would make Prometheus reject the
    # whole scrape.
    per_direction = {}
    for f in (flows or {}).get("serviceFlows") or []:
        s = f.get("serviceFlow", {})
        v = num(s.get("maxTrafficRate"))
        if v is None:
            continue
        d = str(s.get("direction"))
        per_direction[d] = max(per_direction.get(d, 0.0), v)
    gauge("box_serviceflow_max_bps", "Maximum provisioned rate per direction",
          [({"direction": d}, v) for d, v in sorted(per_direction.items())])
    gauge("box_serviceflow_count", "Number of provisioned flows per direction",
          [({"direction": d}, float(sum(1 for f in (flows or {}).get("serviceFlows") or []
                                     if str(f.get("serviceFlow", {}).get("direction")) == d)))
           for d in sorted(per_direction)])

    journal = (events or {}).get("eventlog")
    gauge("box_events", "Events present in the log, by family",
          [({"type": t}, float(n)) for t, n in event_families(journal).items()])
    gauge("box_eventlog_entries", "Log lines present, by priority",
          [({"priority": p}, float(n)) for p, n in priorities(journal).items()])

    mode = (modemmode or {}).get("modemmode", {}).get("enable")
    gauge("box_modem_mode", "1 if the box is in modem (bridge) mode", [({}, 1 if mode else 0)])

    # During a "visit the box" pause: nothing behind the login, no authenticated request.
    if without_session:
        return m

    # Behind login: missing or failing, those series vanish without breaking the rest.
    # Real shapes seen on the Sunrise Connect Box 3 (F3896LG, LG-RDK 14.12.3) on 2026-12-06.
    status, info = read(AUTH_ROUTES["info"], authenticated=True)
    if status == 200 and isinstance(info, dict):
        d = info.get("info") or {}
        if d:
            gauge("box_info", "Box model, hardware and firmware", [(
                {"model": str(d.get("modelName", "?")),
                 "hardware": str(d.get("hardwareVersion", "?")),
                 "firmware": str(d.get("softwareVersion", "?"))}, 1)])

    status, state = read(AUTH_ROUTES["state"], authenticated=True)
    if status == 200 and isinstance(state, dict):
        cm = state.get("cablemodem") or {}
        if num(cm.get("upTime")) is not None:
            gauge("box_uptime_seconds", "Cable modem uptime (going back = restart)",
                  [({}, num(cm.get("upTime")))])
        if cm.get("status"):
            gauge("box_operational", "1 if the modem is in the 'operational' state",
                  [({}, 1 if str(cm.get("status")) == "operational" else 0)])
        if cm.get("docsisVersion"):
            gauge("box_docsis_info", "DOCSIS version and service state", [(
                {"version": str(cm.get("docsisVersion")),
                 "service": str(cm.get("serviceStatus", "?"))}, 1)])

    status, hosts = read(AUTH_ROUTES["hosts"], authenticated=True)
    if status == 200 and isinstance(hosts, dict):
        hosts_list = hosts.get("hosts")
        # The response nests "hosts" twice: {hosts: {hosts: [...] }}, seen for real.
        if isinstance(hosts_list, dict):
            hosts_list = hosts_list.get("hosts")
        if isinstance(hosts_list, list):
            # Sorted by MAC before the cap: without a stable order the retained slice would
            # change from one poll to the next and the "new device" rule would fire for nothing.
            hosts_list = sorted(hosts_list, key=lambda h: str(h.get("macAddress") or ""))
            configs = [(h.get("config") or {}) for h in hosts_list]
            connected = float(sum(1 for c in configs if c.get("connected")))
            # _known and not _total: by Prometheus convention _total is reserved for monotonic
            # counters, and this is a gauge.
            gauge("box_hosts_known", "Devices known to the box", [({}, float(len(configs)))])
            gauge("box_hosts_connected", "Devices connected to the LAN", [({}, connected)])
            # Capped: a chatty host table would explode the cardinality on Prometheus' side.
            entries, rssi, speed = [], [], []
            for h, c in zip(hosts_list[:64], configs[:64], strict=True):
                mac = str(h.get("macAddress") or "")
                ip = (c.get("ipv4") or {}).get("address") or ""
                if ip:
                    # The MAC is the stable identity: an IP changes with the DHCP lease.
                    entries.append(({"ip": str(ip), "mac": mac,
                                     "hostname": str(c.get("hostname") or "")[:40],
                                     "interface": str(c.get("interface") or "?")}, 1))
                # Per-device values: as gauges, never as labels — an RSSI changes every poll.
                wifi = c.get("wifi") or {}
                v = num(wifi.get("rssi"))
                if mac and v is not None:
                    rssi.append(({"mac": mac, "band": str(wifi.get("band") or "?")}, v))
                s = num(c.get("speed"))
                if mac and s is not None and s > 0:
                    speed.append(({"mac": mac}, s * 1e6))    # the box reports Mbit/s
            if entries:
                gauge("box_host_info", "Device seen by the box", entries)
            if rssi:
                gauge("box_host_rssi_dbm", "Wi-Fi signal received from the device by the box (dBm)", rssi)
            if speed:
                gauge("box_host_speed_bps", "Device link speed (bit/s)", speed)

    status, details = read(AUTH_ROUTES["loginstate"], authenticated=True)
    if status == 200 and isinstance(details, dict):
        d = details.get("loginDetails") or {}
        for key, name, help_text in (("numberOfContiguousFailures", "box_login_failures",
                                      "Consecutive login failures (lockout ahead if it climbs)"),
                                     ("lockoutTime", "box_login_lockout_seconds",
                                      "Remaining admin account lockout duration")):
            v = num(int(d[key])) if str(d.get(key, "")).lstrip("-").isdigit() else None
            if v is not None:
                gauge(name, help_text, [({}, v)])
    return m


def esc(v):
    # Prometheus exposition format: backslash and newline must be escaped, or a DHCP hostname
    # could forge a metric line.
    return str(v).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def render(m, duration):
    lines = ["# TYPE box_scrape_duration_seconds gauge",
             "box_scrape_duration_seconds %.3f" % duration,
             "# TYPE box_last_scrape_timestamp_seconds gauge",
             "box_last_scrape_timestamp_seconds %d" % int(time.time()),
             "# TYPE box_exporter_build_info gauge",
             'box_exporter_build_info{version="%s"} 1' % VERSION]
    for name in sorted(m):
        kind, help_text, samples = m[name]
        lines.append("# TYPE %s %s" % (name, kind))
        lines.append("# HELP %s %s" % (name, help_text))
        for labels, value in samples:
            # Labels sorted: deterministic output, two passes compare at a glance.
            label = ",".join('%s="%s"' % (k, esc(v)) for k, v in sorted(labels.items()))
            lines.append("%s{%s} %s" % (name, label, value) if label else "%s %s" % (name, value))
    return "\n".join(lines) + "\n"


class State:
    def __init__(self, box):
        self.box = box
        self.text = "# box_up 0\n"
        self.last = 0.0
        self.last_ok = 0.0             # last successful authenticated poll (local time for the page)
        self.paused_until = 0.0

    def paused(self):
        return time.time() < self.paused_until

    def pause(self, minutes):
        # Suspend authenticated polls until the deadline; returns the retained duration.
        minutes = max(0.0, min(float(minutes), PAUSE_MAX))
        self.paused_until = (time.time() + minutes * 60) if minutes > 0 else 0.0
        if minutes > 0:
            self.box.logout()          # frees the admin session on the box side
        else:
            self.box.drop_token()
        return minutes

    def loop(self):
        time.sleep(random.uniform(0, JITTER))
        while True:
            start = time.time()
            try:
                self.text = render(collect(self.box, without_session=self.paused()),
                                   time.time() - start)
                if self.box.token:
                    self.last_ok = time.time()
                remaining = max(0.0, self.paused_until - time.time())
                self.text += ("# TYPE box_paused gauge\nbox_paused %d\n"
                              "# TYPE box_pause_remaining_seconds gauge\n"
                              "box_pause_remaining_seconds %.0f\n"
                              % (1 if remaining > 0 else 0, remaining))
            except Exception as e:  # an exception here would kill the service: keep the hand
                self.text = render({"box_up": ("gauge", "1 if the box answers", [({}, 0)])}, 0)
                print("scrape failed:", e)
            self.last = time.time()
            # On-time cycle: a pass takes 4 to 14 s, and sleeping INTERVAL on top gave 74 s real
            # for a Prometheus scrape set to 60 s.
            time.sleep(max(0.0, INTERVAL - (self.last - start)))


MAX_CONN = 64
HTTP_TIMEOUT = int(os.environ.get("BOX_HTTP_TIMEOUT", "30"))


class LimitedServer(ThreadingHTTPServer):
    # At most MAX_CONN connections; beyond that, an immediate 503 without spawning a thread.
    request_queue_size = 128          # default 5: too small for a burst

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._conns = 0
        self._lock = threading.Lock()

    def process_request(self, request, client_address):
        with self._lock:
            if self._conns >= MAX_CONN:
                try:
                    request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\n"
                                    b"Retry-After: 2\r\nContent-Length: 0\r\n\r\n")
                except OSError:
                    pass
                self.shutdown_request(request)
                return
            self._conns += 1
        try:
            super().process_request(request, client_address)
        except Exception:                                         # noqa: BLE001
            with self._lock:
                self._conns -= 1
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._lock:
                self._conns -= 1


# Pause page in four languages: English by default, then French, German, Italian — the four
# languages used in Switzerland. The server renders the default language (readable without
# JavaScript) and the page switches in the browser; the choice is kept in local storage.
PAUSE_TEXT = {
    "en": {
        "title": "Box pause",
        "active": "Pause active —",
        "none": "No pause running",
        "resume": "Resume now",
        "restart": "Restart {n} min",
        "pause": "Pause {n} min",
        "default": "Default pause: {a} min (BOX_PAUSE_DEFAUT), ceiling {b} min (BOX_PAUSE_MAX). "
                   "Each button picks its own duration.",
        "conn_ok": "Exporter connected to the box — last successful poll at {t}.",
        "conn_only": "Exporter connected to the box.",
        "conn_wait": "Exporter not reconnected yet (box session busy?) — new try on each poll (60 s).",
        "conn_pause": "The exporter does not contact the box during the pause. At the end it "
                      "reconnects on the next poll (60 s at most).",
        "open": "Open the box",
        "close": "Close this page",
        "reminder": "— the box accepts only one admin session: pause the exporter before opening it.",
    },
    "fr": {
        "title": "Pause box",
        "active": "Pause active —",
        "none": "Aucune pause en cours",
        "resume": "Reprendre maintenant",
        "restart": "Relancer {n} min",
        "pause": "Pause {n} min",
        "default": "Pause par défaut : {a} min (variable BOX_PAUSE_DEFAUT), plafond {b} min "
                   "(BOX_PAUSE_MAX). Chaque bouton choisit sa durée.",
        "conn_ok": "Exporteur connecté à la box — dernier relevé réussi à {t}.",
        "conn_only": "Exporteur connecté à la box.",
        "conn_wait": "Exporteur pas encore reconnecté (session box occupée ?) — "
                     "nouvel essai à chaque relevé (60 s).",
        "conn_pause": "L'exporteur ne contacte pas la box pendant la pause. À la fin, il se "
                      "reconnecte au relevé suivant (60 s au plus).",
        "open": "Ouvrir la box",
        "close": "Fermer la page",
        "reminder": "— la box n'accepte qu'une session d'administration : mets l'exporteur en pause "
                    "avant de l'ouvrir.",
    },
    "de": {
        "title": "Box-Pause",
        "active": "Pause aktiv —",
        "none": "Keine Pause aktiv",
        "resume": "Jetzt fortsetzen",
        "restart": "Nochmals {n} Min.",
        "pause": "Pause {n} Min.",
        "default": "Standardpause: {a} Min. (BOX_PAUSE_DEFAUT), Maximum {b} Min. (BOX_PAUSE_MAX). "
                   "Jede Schaltfläche wählt ihre Dauer.",
        "conn_ok": "Exporter mit der Box verbunden — letzte erfolgreiche Abfrage um {t}.",
        "conn_only": "Exporter mit der Box verbunden.",
        "conn_wait": "Exporter noch nicht wieder verbunden (Box-Sitzung belegt?) — neuer "
                     "Versuch bei jeder Abfrage (60 s).",
        "conn_pause": "Der Exporter kontaktiert die Box während der Pause nicht. Danach verbindet "
                      "er sich bei der nächsten Abfrage wieder (höchstens 60 s).",
        "open": "Box öffnen",
        "close": "Diese Seite schließen",
        "reminder": "— die Box erlaubt nur eine Admin-Sitzung: pausiere den Exporter, bevor du sie "
                    "öffnest.",
    },
    "it": {
        "title": "Pausa box",
        "active": "Pausa attiva —",
        "none": "Nessuna pausa in corso",
        "resume": "Riprendi subito",
        "restart": "Riavvia {n} min",
        "pause": "Pausa {n} min",
        "default": "Pausa predefinita: {a} min (BOX_PAUSE_DEFAUT), massimo {b} min (BOX_PAUSE_MAX). "
                   "Ogni pulsante sceglie la sua durata.",
        "conn_ok": "Exporter connesso alla box — ultimo rilevamento riuscito alle {t}.",
        "conn_only": "Exporter connesso alla box.",
        "conn_wait": "Exporter non ancora riconnesso (sessione box occupata?) — nuovo tentativo "
                     "a ogni rilevamento (60 s).",
        "conn_pause": "L'exporter non contatta la box durante la pausa. Alla fine si riconnette al "
                      "rilevamento successivo (60 s al massimo).",
        "open": "Apri la box",
        "close": "Chiudi questa pagina",
        "reminder": "— la box accetta una sola sessione di amministrazione: metti l'exporter in "
                    "pausa prima di aprirla.",
    },
}


def pause_page(state):
    # /box-pause-ui (Dashy admin nav link): state, countdown computed in the browser (no periodic
    # request), connection state, and the buttons — 5 / 10 / 15 min or resume. A single reload
    # when the countdown ends.
    language = DEFAULT_LANGUAGE
    tr = PAUSE_TEXT[language]
    remaining = max(0.0, state.paused_until - time.time())
    end = state.paused_until if remaining > 0 else 0.0
    is_paused = remaining > 0.0
    if is_paused:
        state_line = ('<p class="state active"><span data-i18n="active">' + tr["active"]
                      + '</span> <span id="remaining">'
                      + "%d:%02d" % divmod(int(round(remaining)), 60) + "</span></p>")
        form = ('<form method="get" action="/pause">'
                '<button class="resume" name="minutes" value="0" data-i18n="resume">'
                + tr["resume"] + '</button>'
                '<button name="minutes" value="%g" data-i18n="restart" data-n="%g">'
                % (PAUSE_DEFAULT, PAUSE_DEFAULT)
                + tr["restart"].replace("{n}", "%g" % PAUSE_DEFAULT)
                + "</button></form>")
    else:
        state_line = '<p class="state"><span data-i18n="none">' + tr["none"] + "</span></p>"
        durations = sorted({PAUSE_DEFAULT, min(5.0, PAUSE_MAX), PAUSE_MAX})
        buttons = "".join(
            '<button%s name="minutes" value="%g" data-i18n="pause" data-n="%g">'
            % (' class="primary"' if d == PAUSE_DEFAULT else "", d, d)
            + tr["pause"].replace("{n}", "%g" % d)
            + "</button>"
            for d in durations)
        form = '<form method="get" action="/pause">' + buttons + "</form>"
    if is_paused:
        conn_key, when = "conn_pause", None
    elif getattr(state.box, "token", None):
        if getattr(state, "last_ok", 0):
            conn_key = "conn_ok"
            when = time.strftime("%H:%M:%S", time.localtime(state.last_ok))
        else:
            conn_key, when = "conn_only", None
    else:
        conn_key, when = "conn_wait", None
    conn_text = tr[conn_key].replace("{t}", when or "")
    conn_attr = ' data-t="%s"' % when if when else ""
    default_text = (tr["default"].replace("{a}", "%g" % PAUSE_DEFAULT)
                    .replace("{b}", "%g" % PAUSE_MAX))
    js = ("const T=" + json.dumps(PAUSE_TEXT, ensure_ascii=False) + ";"
          "const L=" + json.dumps(LANGUAGES) + ";const DEFAULT=" + json.dumps(language) + ";"
          "function txt(l,c){var t=(T[l]||{})[c];return t===undefined?(T.en[c]||''):t;}"
          "function apply(l){if(L.indexOf(l)<0){l='en';}"
          "document.documentElement.lang=l;document.title=txt(l,'title');"
          "var n=document.querySelectorAll('[data-i18n]');"
          "for(var i=0;i<n.length;i++){var e=n[i],s=txt(l,e.getAttribute('data-i18n'));"
          "if(e.getAttribute('data-t')!==null){s=s.replace('{t}',e.getAttribute('data-t'));}"
          "if(e.getAttribute('data-n')!==null){s=s.replace('{n}',e.getAttribute('data-n'));}"
          "if(e.getAttribute('data-a')!==null){s=s.replace('{a}',e.getAttribute('data-a'));}"
          "if(e.getAttribute('data-b')!==null){s=s.replace('{b}',e.getAttribute('data-b'));}"
          "e.textContent=s;}"
          "var b=document.querySelectorAll('.langs button');"
          "for(var j=0;j<b.length;j++){b[j].setAttribute('aria-pressed',"
          "String(b[j].getAttribute('data-lang')===l));}"
          "try{localStorage.setItem('box-pause-lang',l);}catch(e){}}"
          "var bs=document.querySelectorAll('.langs button');"
          "for(var k=0;k<bs.length;k++){bs[k].addEventListener('click',function(){"
          "apply(this.getAttribute('data-lang'));});}"
          "var saved=null;try{saved=localStorage.getItem('box-pause-lang');}catch(e){}"
          "apply(saved||DEFAULT);"
          "const end=" + repr(round(end, 1)) + ";"
          "function tick(){if(end<=0){return;}"
          "const el=document.getElementById('remaining');if(!el){return;}"
          "const r=Math.max(0,Math.round(end-Date.now()/1000));"
          "if(r<=0){location.reload();return;}"
          "const m=Math.floor(r/60),s=r%60;"
          "el.textContent=m+':'+String(s).padStart(2,'0');}"
          "tick();if(end>0)setInterval(tick,1000);")
    langs_html = "".join(
        '<button type="button" data-lang="%s" aria-pressed="%s">%s</button>'
        % (lang, "true" if lang == language else "false", lang.upper()) for lang in LANGUAGES)
    return ("<!doctype html><html lang=\"" + language + "\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<title>Box pause</title><style>"
            ":root{color-scheme:dark}"
            "body{margin:0;font:15px/1.5 system-ui,sans-serif;background:#0a0f13;color:#cfd6dc}"
            "main{max-width:34rem;margin:0 auto;padding:2rem 1rem}"
            ".header{display:flex;justify-content:space-between;align-items:center;gap:1rem;"
            "margin:0 0 1rem}"
            "h1{font-size:1.3rem;margin:0;color:#eaf1f5}"
            ".langs{display:flex;gap:4px}"
            ".langs button{border:1px solid transparent;background:none;color:#94a7b3;"
            "font-size:12px;padding:3px 7px;border-radius:6px;cursor:pointer}"
            ".langs button[aria-pressed=\"true\"]{color:#eaf1f5;"
            "border-color:rgba(255,255,255,.14)}"
            ".card{background:#131a1f;border:1px solid rgba(255,255,255,.06);border-radius:10px;"
            "padding:1rem 1.1rem;margin-bottom:1rem}"
            ".state{font-size:1.15rem;margin:0 0 .35rem;font-weight:600}"
            ".active{color:#00b0b9}"
            ".muted{color:#94a7b3;font-size:.86rem;margin:.35rem 0 0}"
            "form{display:flex;gap:.5rem;flex-wrap:wrap;margin:1rem 0 .3rem}"
            "button{font:inherit;padding:.5rem .9rem;border-radius:8px;"
            "border:1px solid rgba(255,255,255,.08);background:#131a1f;color:#cfd6dc;cursor:pointer}"
            "button:hover{border-color:rgba(0,176,185,.5);color:#fff}"
            "button.primary{border-color:#00b0b9;color:#00b0b9}"
            "button.resume{background:#00b0b9;border-color:#00b0b9;color:#06121a}"
            "a{color:#00b0b9}"
            "</style></head><body><main>"
            '<div class="header"><h1 data-i18n="title">' + tr["title"] + "</h1>"
            '<div class="langs" role="group" aria-label="Language">' + langs_html
            + "</div></div>"
            '<div class="card">' + state_line
            + '<p class="muted" id="link" data-i18n="' + conn_key + '"' + conn_attr + ">"
            + conn_text + "</p></div>"
            + form
            + '<p class="muted" data-i18n="default" data-a="%g" data-b="%g">%s</p>'
            % (PAUSE_DEFAULT, PAUSE_MAX, default_text)
            + '<p class="muted"><a href="' + esc(BOX) + '" target="_blank" rel="noopener" '
            'data-i18n="open">' + tr["open"] + '</a> \u00b7 '
            '<a href="#" onclick="window.close();return false;" data-i18n="close">'
            + tr["close"] + '</a> <span data-i18n="reminder">' + tr["reminder"] + "</span></p>"
            "</main><script>" + js + "</script></body></html>\n")


def make_server(state):
    class Handler(BaseHTTPRequestHandler):
        timeout = HTTP_TIMEOUT
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                body = ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
                        "<title>box-exporter</title></head><body><h1>box-exporter %s</h1><ul>"
                        "<li><a href=\"/metrics\">/metrics</a> — Prometheus / OpenMetrics metrics</li>"
                        "<li><a href=\"/healthz\">/healthz</a> — 200 if the last poll is younger "
                        "than three intervals</li></ul></body></html>\n" % VERSION).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
            elif self.path.startswith("/metrics"):
                body = state.text.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            elif self.path.startswith("/healthz"):
                fresh = time.time() - state.last < INTERVAL * 3
                body = b"ok\n" if fresh else b"stale\n"
                self.send_response(200 if fresh else 503)
                self.send_header("Content-Type", "text/plain")
            elif PAUSE_ENABLED and self.path.startswith("/box-pause-ui"):
                body = pause_page(state).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
            elif PAUSE_ENABLED and self.path.startswith("/pause"):
                # "Visit the box" button (toggle): without a parameter one click pauses for
                # 10 min and a second one resumes at once; ?minutes=N forces the duration
                # (N=0 resumes).
                q = parse_qs(urlparse(self.path).query)
                raw = (q.get("minutes") or [None])[0]
                if raw is None:
                    minutes = state.pause(0) if state.paused() else state.pause(PAUSE_DEFAULT)
                else:
                    try:
                        minutes = float(raw)
                    except (TypeError, ValueError):
                        minutes = PAUSE_DEFAULT
                    minutes = state.pause(minutes)
                if "text/html" in (self.headers.get("Accept") or ""):
                    # Navigation from the Dashy admin frame: back to the status page.
                    self.send_response(303)
                    self.send_header("Location", "/box-pause-ui")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if minutes > 0:
                    body = ("pause %g min: no authenticated request, automatic resume\n"
                            % minutes).encode()
                else:
                    body = b"resume now: pause cleared\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
            else:
                body = b"box-exporter: /, /metrics or /healthz\n"
                self.send_response(404)
                self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    return LimitedServer(("0.0.0.0", PORT), Handler)


MAC_MASK = re.compile(r"\b([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}\b")
TOKEN_MASK = re.compile(r'("(?:token|password|secret|passphrase|psk|key|wpa_?psk)"\s*:\s*)"[^"]*"', re.I)


def mask(obj):
    text = json.dumps(obj, ensure_ascii=False)
    text = MAC_MASK.sub("xx:xx:xx:xx:xx:xx", text)
    text = TOKEN_MASK.sub(r'\1"***"', text)
    return json.loads(text)


def discover(box, out):
    os.makedirs(out, exist_ok=True)
    print("login:", "ok" if box.login() else "failed (the rest will lack the private routes)")
    index = []
    for path in CANDIDATES:
        status, obj = box.get(path, authenticated=True)
        name = re.sub(r"[^a-z0-9]+", "-", path.strip("/").lower())[:60]
        entry = {"path": path, "status": status}
        if status == 200 and obj is not None:
            clean = mask(obj)
            with open(os.path.join(out, name + ".json"), "w", encoding="utf-8") as f:
                json.dump(clean, f, ensure_ascii=False, indent=1, sort_keys=True)
                f.write("\n")
            entry["file"] = name + ".json"
            entry["keys"] = sorted(clean.keys())[:12] if isinstance(clean, dict) else "(list)"
        index.append(entry)
        print("  %-3s %s" % (status, path))
    with open(os.path.join(out, "_index.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=1)
    print("report:", out)


def install_cleanup(box):
    # docker stop sends SIGTERM: give the admin session back instead of leaving it open on the
    # box for the next container, which then gets 503 for ~10 min (measured 2026-12-31).
    def release(*_):
        box.logout()
        os._exit(0)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, release)


def main():
    p = argparse.ArgumentParser(description="Metrics exporter for the Sunrise Connect Box 3 (Prometheus / OpenMetrics text format)")
    p.add_argument("--une-passe", action="store_true", help="one poll on stdout, then exit")
    p.add_argument("--decouverte", action="store_true", help="JSON dump of the candidate routes")
    a = p.parse_args()

    box = Box()
    if a.decouverte:
        discover(box, os.path.join(DATA, "decouverte"))
        return 0
    if a.une_passe:
        start = time.time()
        m = collect(box)
        sys.stdout.write(render(m, time.time() - start))
        return 0

    init_tls()
    state = State(box)
    threading.Thread(target=state.loop, daemon=True).start()
    print("box-exporter on :%d · box %s · interval %.0f s" % (PORT, BOX, INTERVAL))
    install_cleanup(box)
    make_server(state).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
