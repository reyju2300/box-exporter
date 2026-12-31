#!/usr/bin/env python3
"""Tests for box_exporter.py — no network: the box is replaced by frozen responses.

The test that matters is `test_no_duplicate_series`: two samples with the same labels make
Prometheus reject the whole scrape, and nothing shows in the container logs.
"""
import importlib.util
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("bx", os.path.join(HERE, "..", "box_exporter.py"))
bx = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bx)

DOWNSTREAM = {"downstream": {"channels": [
    {"channelId": 3, "channelType": "sc_qam", "frequency": 138000000, "modulation": "qam_256",
     "power": 7.8, "snr": 42, "rxMer": 39, "correctedErrors": 0, "uncorrectedErrors": 0, "lockStatus": True},
    {"channelId": 1, "channelType": "sc_qam", "frequency": 122000000, "modulation": "qam_256",
     "power": 8.9, "snr": 42, "rxMer": 38, "correctedErrors": 12, "uncorrectedErrors": 0, "lockStatus": True},
    # Real OFDM channel: RxMER 410 = 41.0 dB (tenths of dB from the firmware), 4096-QAM.
    {"channelId": 32, "channelType": "ofdm", "frequency": 706000000, "modulation": "qam_4096",
     "power": 1.1, "snr": 39, "rxMer": 410, "correctedErrors": 3395740611, "uncorrectedErrors": 0, "lockStatus": True},
]}}
UPSTREAM = {"upstream": {"channels": [
    {"channelId": 9, "channelType": "atdma", "frequency": 37300000, "lockStatus": True, "power": 44.3,
     "modulation": "qam_64", "t1Timeout": 0, "t2Timeout": 0, "t3Timeout": 1, "t4Timeout": 0},
    {"channelId": 11, "channelType": "ofdma", "frequency": 30000000, "lockStatus": True, "power": 39.0,
     "modulation": "qam_128", "t3Timeout": 0, "t4Timeout": 0},
]}}
FLOWS = {"serviceFlows": [
    {"serviceFlow": {"direction": "downstream", "maxTrafficRate": 2625000000}},
    {"serviceFlow": {"direction": "downstream", "maxTrafficRate": 128000}},
    {"serviceFlow": {"direction": "downstream", "maxTrafficRate": 82500000}},
    {"serviceFlow": {"direction": "upstream", "maxTrafficRate": 110000000}},
]}
JOURNAL = {"eventlog": [
    {"priority": "critical", "time": "2026-12-02T03:52:04Z", "message": "Cable Modem Reboot because of - Software_Upgrade"},
    {"priority": "critical", "time": "2026-12-02T03:52:05Z", "message": "SYNC Timing Synchronization failure - Failed to acquire QAM/QPSK symbol timing"},
    {"priority": "critical", "time": "2026-11-04T04:19:44Z", "message": "SYNC Timing Synchronization failure - Failed to acquire FEC framing"},
    {"priority": "critical", "time": "2026-12-10T10:08:00Z", "message": "Started Unicast Maintenance Ranging - No Response received - T3 time-out"},
    {"priority": "error", "time": "2026-12-26T23:24:00Z", "message": "DHCP RENEW WARNING - Field invalid in response v4 option"},
    {"priority": "alert", "time": "2026-12-02T03:49:00Z", "message": "SW download Successful - Via NMS"},
    {"priority": "notice", "time": "2026-12-06T14:11:59Z", "message": "GUI Login Status - Login Success from LAN interface"},
    {"priority": "notice", "time": "2026-12-06T14:00:00Z", "message": "Cable Modem Status - Registration Complete"},
]}
MODE = {"modemmode": {"enable": False}}
# Real shapes seen on the box on 2026-12-06 (see data/decouverte in the stack).
INFO = {"info": {"modelName": "F3896LG", "hardwareVersion": "1.2",
                 "softwareVersion": "LG-RDK_14.12.3-2603.5"}}
STATE = {"cablemodem": {"status": "operational", "upTime": 385653, "docsisVersion": "3.1",
                        "serviceStatus": "full_service_both"}}
HOSTS = {"hosts": {"hosts": [
    {"macAddress": "aa:bb:cc:dd:ee:02",     # deliberately before ee:01: sorting by MAC must fix it
     "config": {"connected": False, "hostname": "", "interface": "wifi", "speed": 2268.47,
                "ipv4": {"address": "10.13.13.2"},
                "wifi": {"band": "band5g", "rssi": -45}}},
    {"macAddress": "aa:bb:cc:dd:ee:01",
     "config": {"connected": True, "hostname": "NAS1-JRLab", "interface": "ethernet", "speed": 1000,
                "ipv4": {"address": "192.168.1.137"}}},
]}}
LOGIN = {"loginDetails": {"lockoutTime": "0", "numberOfContiguousFailures": "3"}}


def fake_box(routes=None, unreachable=False, private=False):
    table = {bx.PUBLIC_ROUTES["downstream"]: DOWNSTREAM, bx.PUBLIC_ROUTES["upstream"]: UPSTREAM,
             bx.PUBLIC_ROUTES["serviceflows"]: FLOWS, bx.PUBLIC_ROUTES["eventlog"]: JOURNAL,
             bx.PUBLIC_ROUTES["modemmode"]: MODE}
    if private:
        table.update({bx.AUTH_ROUTES["info"]: INFO, bx.AUTH_ROUTES["state"]: STATE,
                      bx.AUTH_ROUTES["hosts"]: HOSTS, bx.AUTH_ROUTES["loginstate"]: LOGIN})
    table.update(routes or {})

    def get(path, authenticated=False):
        if unreachable:
            return 0, None
        return (200, table[path]) if path in table else (401, None)

    box = bx.Box(secret="/nonexistent")
    box.get = get
    return box


def hiccupping_box(stuck_route, routes=None):
    """Healthy public routes except one that times out on the first call then answers 200:
    reproduces the 5 to 6 s DOCSIS freeze measured on 2026-12-10. The call counter proves the
    retry happened."""
    box = fake_box(routes=routes)
    healthy = box.get
    calls = {"n": 0}

    def get(path, authenticated=False):
        if path == bx.PUBLIC_ROUTES[stuck_route]:
            calls["n"] += 1
            if calls["n"] == 1:
                return 0, None      # first try: cut by the freeze window
        return healthy(path, authenticated)

    box.get = get
    box.calls = calls
    return box


def parse_samples(text):
    """(name, labels) of every sample, to detect duplicates."""
    series, duplicates = [], []
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        m = re.match(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{(.*)\})?\s+\S+$', line)
        if not m:
            continue
        key = (m.group(1), m.group(3) or "")
        if key in series:
            duplicates.append(key)
        series.append(key)
    return series, duplicates


class Exposition(unittest.TestCase):
    def setUp(self):
        # The retry delay targets the real firmware; in tests it would only wait.
        self._delay = bx.RETRY_DELAY
        bx.RETRY_DELAY = 0

    def tearDown(self):
        bx.RETRY_DELAY = self._delay

    def test_no_duplicate_series(self):
        text = bx.render(bx.collect(fake_box()), 1.0)
        series, duplicates = parse_samples(text)
        self.assertEqual(duplicates, [], "duplicate series: %s" % duplicates)
        self.assertGreater(len(series), 20)

    def test_flows_one_series_per_direction(self):
        text = bx.render(bx.collect(fake_box()), 1.0)
        lines = [line for line in text.splitlines() if line.startswith("box_serviceflow_max_bps{")]
        self.assertEqual(len(lines), 2)
        self.assertIn('box_serviceflow_max_bps{direction="downstream"} 2625000000.0', lines)
        self.assertIn('box_serviceflow_max_bps{direction="upstream"} 110000000.0', lines)

    def test_channels_sorted(self):
        text = bx.render(bx.collect(fake_box()), 1.0)
        channels = [line.split('channel="')[1].split('"')[0]
                    for line in text.splitlines() if line.startswith("box_downstream_snr_db{")]
        self.assertEqual(channels, ["1", "3", "32"])

    def test_events(self):
        types = bx.event_families(JOURNAL["eventlog"])
        self.assertEqual(types, {"reboot": 1, "sync_failure": 2, "t3_timeout": 1,
                                 "dhcp_warning": 1, "firmware_update": 1, "login": 1, "autre": 1})

    def test_priorities(self):
        p = bx.priorities(JOURNAL["eventlog"])
        self.assertEqual(p, {"alert": 1, "critical": 4, "error": 1, "warning": 0, "notice": 2, "autre": 0})

    def test_channel_type_and_rxmer_normalised(self):
        """The channel type is a label (thresholds filter on it), and the OFDM RxMER (410)
        comes out in dB like the QAM ones (39) — one unit per series."""
        text = bx.render(bx.collect(fake_box()), 1.0)
        self.assertIn('box_downstream_snr_db{channel="32",channel_type="ofdm",modulation="qam_4096"} 39.0', text)
        self.assertIn('box_downstream_rxmer_db{channel="3",channel_type="sc_qam",modulation="qam_256"} 39.0', text)
        self.assertIn('box_downstream_rxmer_db{channel="32",channel_type="ofdm",modulation="qam_4096"} 41.0', text)
        self.assertIn('box_upstream_power_dbmv{channel="11",channel_type="ofdma",modulation="qam_128"} 39.0', text)

    def test_build_info(self):
        text = bx.render(bx.collect(fake_box()), 1.0)
        self.assertIn('box_exporter_build_info{version="%s"} 1' % bx.VERSION, text)

    def test_unreachable_box(self):
        text = bx.render(bx.collect(fake_box(unreachable=True)), 0.0)
        self.assertIn("box_up 0", text)
        self.assertNotIn("box_downstream_snr_db", text)

    def test_missing_login_breaks_nothing(self):
        """Without a secret the private routes answer 401: the rest must come out anyway."""
        text = bx.render(bx.collect(fake_box()), 1.0)
        self.assertIn("box_up 1", text)
        self.assertNotIn("box_info", text)
        self.assertNotIn("box_hosts_known", text)

    def test_401_does_not_trigger_retry(self):
        """A 401 is a firm answer: no 6.5 s wait on every cycle when there is no secret."""
        calls = []
        box = fake_box()
        healthy = box.get

        def get(path, authenticated=False):
            calls.append(path)
            return healthy(path, authenticated)

        box.get = get
        bx.collect(box)
        self.assertEqual(len(calls), len(set(calls)),
                         "a route was called twice: %s" % calls)

    def test_docsis_hiccup_does_not_mute_box(self):
        """The measured freeze hits one route: after the retry the box is still up."""
        box = hiccupping_box("downstream")
        text = bx.render(bx.collect(box), 1.0)
        self.assertEqual(box.calls["n"], 2, "the late retry did not happen")
        self.assertIn("box_up 1", text)
        self.assertIn("box_routes_failed 0.0", text)
        self.assertIn('box_route_ok{route="downstream"} 1', text)
        # DOCSIS metrics are published despite the initial hiccup.
        self.assertIn("box_downstream_snr_db", text)

    def test_two_failed_routes_make_box_mute(self):
        """A box really down fails everywhere; the threshold is two routes."""
        box = fake_box()
        healthy = box.get

        def get(path, authenticated=False):
            if path in (bx.PUBLIC_ROUTES["downstream"], bx.PUBLIC_ROUTES["upstream"]):
                return 0, None
            return healthy(path, authenticated)

        box.get = get
        text = bx.render(bx.collect(box), 1.0)
        self.assertIn("box_up 0", text)
        self.assertIn("box_routes_failed 2.0", text)
        self.assertNotIn("box_downstream_snr_db", text)

    def test_one_failed_route_stays_online(self):
        """A route that resists both tries leaves the box online: the others still measure."""
        box = fake_box()
        healthy = box.get

        def get(path, authenticated=False):
            if path == bx.PUBLIC_ROUTES["eventlog"]:
                return 0, None
            return healthy(path, authenticated)

        box.get = get
        text = bx.render(bx.collect(box), 1.0)
        self.assertIn("box_up 1", text)
        self.assertIn("box_routes_failed 1.0", text)
        self.assertIn('box_route_ok{route="eventlog"} 0', text)
        self.assertIn("box_downstream_snr_db", text)

    def test_private_part(self):
        text = bx.render(bx.collect(fake_box(private=True)), 1.0)
        self.assertIn('box_info{firmware="LG-RDK_14.12.3-2603.5",hardware="1.2",model="F3896LG"} 1', text)
        self.assertIn("box_uptime_seconds 385653.0", text)
        self.assertIn("box_operational 1", text)
        self.assertIn('box_docsis_info{service="full_service_both",version="3.1"} 1', text)
        self.assertIn("box_hosts_known 2.0", text)
        self.assertNotIn("box_hosts_total", text)
        self.assertIn("box_hosts_connected 1.0", text)
        self.assertIn('box_host_info{hostname="NAS1-JRLab",interface="ethernet",ip="192.168.1.137",'
                      'mac="aa:bb:cc:dd:ee:01"} 1', text)
        # Sorted by MAC: ee:01 before ee:02 despite the response order.
        self.assertLess(text.index('mac="aa:bb:cc:dd:ee:01"'), text.index('mac="aa:bb:cc:dd:ee:02"'))
        self.assertIn('box_host_rssi_dbm{band="band5g",mac="aa:bb:cc:dd:ee:02"} -45.0', text)
        self.assertIn('box_host_speed_bps{mac="aa:bb:cc:dd:ee:01"} 1000000000.0', text)
        self.assertIn('box_host_speed_bps{mac="aa:bb:cc:dd:ee:02"} 2268470000.0', text)
        self.assertIn("box_login_failures 3.0", text)
        self.assertIn("box_login_lockout_seconds 0.0", text)

    def test_labels_escaped(self):
        # A DHCP hostname with a newline must not forge a metric line.
        m = {"box_x": ("gauge", "help", [({"hostname": "a\nbox_up 0"}, 1)])}
        text = bx.render(m, 0.1)
        self.assertIn('box_x{hostname="a\\nbox_up 0"} 1', text)
        self.assertFalse([line for line in text.splitlines() if line.startswith("box_up")])

    def test_mask_extended(self):
        r = bx.mask({"wifi": {"passphrase": "secret-1", "ssid": "maison"},
                     "token": "abc", "mac": "aa:bb:cc:dd:ee:01"})
        self.assertEqual(r["wifi"]["passphrase"], "***")
        self.assertEqual(r["wifi"]["ssid"], "maison")
        self.assertEqual(r["token"], "***")
        self.assertEqual(r["mac"], "xx:xx:xx:xx:xx:xx")


class Pause(unittest.TestCase):
    """'Visit the box' pause: the admin session is released, public routes carry on."""

    def test_poll_without_session_skips_private_routes(self):
        box = fake_box(private=True)
        calls = []
        healthy = box.get

        def get(path, authenticated=False):
            calls.append((path, authenticated))
            return healthy(path, authenticated)

        box.get = get
        text = bx.render(bx.collect(box, without_session=True), 1.0)
        self.assertIn("box_up 1", text)
        self.assertIn("box_downstream_snr_db", text)
        self.assertNotIn("box_hosts_known", text)
        self.assertNotIn("box_info", text)
        self.assertEqual([c for c in calls if c[1]], [], "private route called during a pause")

    def test_pause_drops_token_and_is_bounded(self):
        box = fake_box()
        box.token = "abc"
        state = bx.State(box)
        self.assertFalse(state.paused())
        self.assertEqual(state.pause(10), 10)
        self.assertTrue(state.paused())
        self.assertIsNone(box.token)
        self.assertEqual(state.pause(99), bx.PAUSE_MAX)
        self.assertEqual(state.pause(0), 0)
        self.assertFalse(state.paused())

    def test_pause_endpoint(self):
        import threading
        import urllib.request
        state = bx.State(fake_box())
        port = bx.PORT
        bx.PORT = 0
        try:
            srv = bx.make_server(state)
        finally:
            bx.PORT = port
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = "http://127.0.0.1:%d" % srv.server_address[1]
            body = urllib.request.urlopen(base + "/pause?minutes=3", timeout=5).read().decode()
            self.assertIn("pause 3 min", body)
            self.assertTrue(state.paused())
            # An unreadable value must not break the button: falls back to the default
            body = urllib.request.urlopen(base + "/pause?minutes=abc", timeout=5).read().decode()
            self.assertIn("pause %g min" % bx.PAUSE_DEFAULT, body)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_pause_endpoint_is_a_toggle(self):
        """No parameter: first click = 10 min pause, second click = immediate resume."""
        import threading
        import urllib.request
        state = bx.State(fake_box())
        port = bx.PORT
        bx.PORT = 0
        try:
            srv = bx.make_server(state)
        finally:
            bx.PORT = port
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = "http://127.0.0.1:%d" % srv.server_address[1]
            body = urllib.request.urlopen(base + "/pause", timeout=5).read().decode()
            self.assertIn("pause 10 min", body)
            self.assertTrue(state.paused())
            body = urllib.request.urlopen(base + "/pause", timeout=5).read().decode()
            self.assertIn("resume", body)
            self.assertFalse(state.paused())
            body = urllib.request.urlopen(base + "/pause", timeout=5).read().decode()
            self.assertIn("pause 10 min", body)
            self.assertTrue(state.paused())
        finally:
            srv.shutdown()
            srv.server_close()

    def test_logout_really_closes_session_on_box(self):
        """The pause calls DELETE /rest/v1/user/<id>/token/<token>: the session is closed."""
        calls = []

        class Reply:
            status = 204

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b""

        def fake_urlopen(req, timeout=None, context=None):
            calls.append((req.get_method(), req.full_url, req.get_header("Authorization")))
            return Reply()

        box = fake_box()
        box.token = "tok123"
        box.user_id = 7
        real = bx.urllib.request.urlopen
        bx.urllib.request.urlopen = fake_urlopen
        try:
            self.assertTrue(box.logout())
        finally:
            bx.urllib.request.urlopen = real
        self.assertIsNone(box.token)
        self.assertEqual(len(calls), 1)
        method, url, auth = calls[0]
        self.assertEqual(method, "DELETE")
        self.assertTrue(url.endswith("/rest/v1/user/7/token/tok123"), url)
        self.assertEqual(auth, "Bearer tok123")

    def test_login_503_does_not_block_whereas_401_does(self):
        """503 = box session busy with a human: nothing is counted, no back-off.
        401 = wrong password: two failures -> one hour back-off."""
        import tempfile
        import time
        f = tempfile.NamedTemporaryFile("w", delete=False)
        f.write("password")
        f.close()
        box = bx.Box(secret=f.name)

        def urlopen_503(req, timeout=None, context=None):
            raise bx.urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", None, None)

        real = bx.urllib.request.urlopen
        try:
            bx.urllib.request.urlopen = urlopen_503
            self.assertFalse(box.login())
            self.assertFalse(box.login())
            self.assertEqual(box.login_failures, 0)
            self.assertEqual(box.locked_until, 0.0)

            def urlopen_401(req, timeout=None, context=None):
                raise bx.urllib.error.HTTPError(req.full_url, 401, "Unauthorized", None, None)
            bx.urllib.request.urlopen = urlopen_401
            self.assertFalse(box.login())
            self.assertEqual(box.login_failures, 1)
            self.assertFalse(box.login())
            self.assertEqual(box.login_failures, 2)
            self.assertGreater(box.locked_until, time.time())
        finally:
            bx.urllib.request.urlopen = real
            os.unlink(f.name)

    def test_status_page(self):
        """The status page shows inactive / active and the toggle link to /pause."""
        import threading
        import urllib.request
        state = bx.State(fake_box())
        port = bx.PORT
        bx.PORT = 0
        try:
            srv = bx.make_server(state)
        finally:
            bx.PORT = port
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = "http://127.0.0.1:%d" % srv.server_address[1]
            html = urllib.request.urlopen(base + "/box-pause-ui", timeout=5).read().decode()
            self.assertIn("No pause running", html)
            self.assertIn('action="/pause"', html)
            self.assertIn("Pause 10 min", html)
            for lang in ("en", "fr", "de", "it"):
                self.assertIn('data-lang="%s"' % lang, html)
            state.pause(5)
            html = urllib.request.urlopen(base + "/box-pause-ui", timeout=5).read().decode()
            self.assertIn("Pause active", html)
            self.assertIn("Resume now", html)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_browser_toggle_redirects_to_status_page(self):
        """Accept: text/html (click in the frame) -> 303 to /box-pause-ui instead of text."""
        import threading
        import urllib.request
        state = bx.State(fake_box())
        port = bx.PORT
        bx.PORT = 0
        try:
            srv = bx.make_server(state)
        finally:
            bx.PORT = port
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None

        opener = urllib.request.build_opener(NoRedirect)
        try:
            base = "http://127.0.0.1:%d" % srv.server_address[1]
            req = urllib.request.Request(base + "/pause", headers={"Accept": "text/html"})
            with self.assertRaises(bx.urllib.error.HTTPError) as ctx:
                opener.open(req, timeout=5)
            self.assertEqual(ctx.exception.code, 303)
            self.assertEqual(ctx.exception.headers.get("Location"), "/box-pause-ui")
            self.assertTrue(state.paused())
        finally:
            srv.shutdown()
            srv.server_close()


class Languages(unittest.TestCase):
    """Pause page in four languages: same keys everywhere, served language set by BOX_LANGUE."""

    def test_four_languages_same_keys(self):
        self.assertEqual(set(bx.PAUSE_TEXT), {"en", "fr", "de", "it"})
        ref = set(bx.PAUSE_TEXT["en"])
        for lang, tx in bx.PAUSE_TEXT.items():
            self.assertEqual(set(tx), ref, "different keys in %s" % lang)
            for key, v in tx.items():
                self.assertTrue(str(v).strip(), "%s.%s empty" % (lang, key))

    def test_default_language_served(self):
        real = bx.DEFAULT_LANGUAGE
        bx.DEFAULT_LANGUAGE = "de"
        try:
            html = bx.pause_page(bx.State(fake_box()))
        finally:
            bx.DEFAULT_LANGUAGE = real
        self.assertIn('<html lang="de">', html)
        self.assertIn("Keine Pause aktiv", html)
        self.assertIn('data-lang="de" aria-pressed="true"', html)


class Signal(unittest.TestCase):
    """docker stop sends SIGTERM: the admin session is released before exiting."""

    def test_sigterm_releases_the_session(self):
        import signal as sg
        box = fake_box()
        calls = []
        box.logout = lambda: calls.append("logout") or True
        real_exit = bx.os._exit
        real_term = sg.getsignal(sg.SIGTERM)
        real_int = sg.getsignal(sg.SIGINT)
        bx.os._exit = lambda code: calls.append(("exit", code))
        try:
            bx.install_cleanup(box)
            sg.raise_signal(sg.SIGTERM)
            sg.raise_signal(sg.SIGINT)
        finally:
            sg.signal(sg.SIGTERM, real_term)
            sg.signal(sg.SIGINT, real_int)
            bx.os._exit = real_exit
        self.assertEqual(calls, ["logout", ("exit", 0), "logout", ("exit", 0)])


class Standard(unittest.TestCase):
    """Conventions and switches: landing page, disableable pause."""

    def _get(self, path, enabled=True):
        import threading
        import urllib.error
        import urllib.request
        state = bx.State(fake_box())
        port = bx.PORT
        bx.PORT = 0
        real = bx.PAUSE_ENABLED
        bx.PAUSE_ENABLED = enabled
        try:
            srv = bx.make_server(state)
        finally:
            bx.PORT = port
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = "http://127.0.0.1:%d" % srv.server_address[1]
            try:
                with urllib.request.urlopen(base + path, timeout=5) as r:
                    return r.status, r.read().decode()
            except urllib.error.HTTPError as e:
                return e.code, ""
        finally:
            srv.shutdown()
            srv.server_close()
            bx.PAUSE_ENABLED = real

    def test_landing_page(self):
        code, body = self._get("/")
        self.assertEqual(code, 200)
        self.assertIn("box-exporter", body)
        self.assertIn("/metrics", body)

    def test_pause_can_be_disabled(self):
        self.assertEqual(self._get("/pause?minutes=3", enabled=False)[0], 404)
        self.assertEqual(self._get("/box-pause-ui", enabled=False)[0], 404)
        self.assertEqual(self._get("/pause?minutes=3")[0], 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
