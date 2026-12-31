#!/usr/bin/env python3
"""Tests de box_exporter.py — aucun réseau : la box est remplacée par des réponses figées.

Le test qui compte est `test_pas_de_doublon` : deux échantillons de mêmes étiquettes font
rejeter le scrape entier par Prometheus, et ça ne se voit pas dans les logs du conteneur.
"""
import importlib.util
import os
import re
import unittest

ICI = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("bx", os.path.join(ICI, "..", "box_exporter.py"))
bx = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bx)

DESC = {"downstream": {"channels": [
    {"channelId": 3, "channelType": "sc_qam", "frequency": 138000000, "modulation": "qam_256",
     "power": 7.8, "snr": 42, "rxMer": 39, "correctedErrors": 0, "uncorrectedErrors": 0, "lockStatus": True},
    {"channelId": 1, "channelType": "sc_qam", "frequency": 122000000, "modulation": "qam_256",
     "power": 8.9, "snr": 42, "rxMer": 38, "correctedErrors": 12, "uncorrectedErrors": 0, "lockStatus": True},
    # Canal OFDM réel : RxMER 410 = 41,0 dB (dixièmes de dB chez le firmware), modulation 4096-QAM.
    {"channelId": 32, "channelType": "ofdm", "frequency": 706000000, "modulation": "qam_4096",
     "power": 1.1, "snr": 39, "rxMer": 410, "correctedErrors": 3395740611, "uncorrectedErrors": 0, "lockStatus": True},
]}}
MONT = {"upstream": {"channels": [
    {"channelId": 9, "channelType": "atdma", "frequency": 37300000, "lockStatus": True, "power": 44.3,
     "modulation": "qam_64", "t1Timeout": 0, "t2Timeout": 0, "t3Timeout": 1, "t4Timeout": 0},
    {"channelId": 11, "channelType": "ofdma", "frequency": 30000000, "lockStatus": True, "power": 39.0,
     "modulation": "qam_128", "t3Timeout": 0, "t4Timeout": 0},
]}}
FLUX = {"serviceFlows": [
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
# Formes réelles relevées sur la box le 2026-12-06 (voir data/decouverte côté stack).
INFO = {"info": {"modelName": "F3896LG", "hardwareVersion": "1.2",
                 "softwareVersion": "LG-RDK_14.12.3-2603.5"}}
ETAT = {"cablemodem": {"status": "operational", "upTime": 385653, "docsisVersion": "3.1",
                       "serviceStatus": "full_service_both"}}
HOSTS = {"hosts": {"hosts": [
    {"macAddress": "aa:bb:cc:dd:ee:02",     # volontairement avant ee:01 : le tri par MAC doit corriger
     "config": {"connected": False, "hostname": "", "interface": "wifi", "speed": 2268.47,
                "ipv4": {"address": "10.13.13.2"},
                "wifi": {"band": "band5g", "rssi": -45}}},
    {"macAddress": "aa:bb:cc:dd:ee:01",
     "config": {"connected": True, "hostname": "NAS1-JRLab", "interface": "ethernet", "speed": 1000,
                "ipv4": {"address": "192.168.1.137"}}},
]}}
LOGIN = {"loginDetails": {"lockoutTime": "0", "numberOfContiguousFailures": "3"}}


def faux_box(routes=None, injoignable=False, prive=False):
    table = {bx.ROUTES_PUBLIQUES["downstream"]: DESC, bx.ROUTES_PUBLIQUES["upstream"]: MONT,
             bx.ROUTES_PUBLIQUES["serviceflows"]: FLUX, bx.ROUTES_PUBLIQUES["eventlog"]: JOURNAL,
             bx.ROUTES_PUBLIQUES["modemmode"]: MODE}
    if prive:
        table.update({bx.ROUTES_AUTH["info"]: INFO, bx.ROUTES_AUTH["state"]: ETAT,
                      bx.ROUTES_AUTH["hosts"]: HOSTS, bx.ROUTES_AUTH["loginstate"]: LOGIN})
    table.update(routes or {})

    def get(chemin, authentifie=False):
        if injoignable:
            return 0, None
        return (200, table[chemin]) if chemin in table else (401, None)

    box = bx.Box(secret="/inexistant")
    box.get = get
    return box


def box_bruitee(route_en_hoquet, routes=None):
    """Box aux routes publiques saines, sauf une qui renvoie un timeout au premier appel
    puis 200 : reproduit le figeage de 5 à 6 s du sous-système DOCSIS mesuré le 2026-12-10.
    Le compteur d'appels permet de vérifier que la reprise a bien lieu."""
    box = faux_box(routes=routes)
    sain = box.get
    appels = {"n": 0}

    def get(chemin, authentifie=False):
        if chemin == bx.ROUTES_PUBLIQUES[route_en_hoquet]:
            appels["n"] += 1
            if appels["n"] == 1:
                return 0, None      # premier essai : coupé par la fenêtre de blocage
        return sain(chemin, authentifie)

    box.get = get
    box.appels = appels
    return box


def analyser(texte):
    """(nom, étiquettes) de chaque échantillon, pour détecter les doublons."""
    series, doublons = [], []
    for ligne in texte.splitlines():
        if not ligne or ligne.startswith("#"):
            continue
        m = re.match(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{(.*)\})?\s+\S+$', ligne)
        if not m:
            continue
        cle = (m.group(1), m.group(3) or "")
        if cle in series:
            doublons.append(cle)
        series.append(cle)
    return series, doublons


class Exposition(unittest.TestCase):
    def setUp(self):
        # La pause de reprise vise le vrai firmware ; en test elle ne servirait qu'à attendre.
        self._pause = bx.PAUSE_REESSAI
        bx.PAUSE_REESSAI = 0

    def tearDown(self):
        bx.PAUSE_REESSAI = self._pause

    def test_pas_de_doublon(self):
        texte = bx.rendre(bx.releve(faux_box()), 1.0)
        series, doublons = analyser(texte)
        self.assertEqual(doublons, [], "séries dupliquées : %s" % doublons)
        self.assertGreater(len(series), 20)

    def test_flux_une_serie_par_direction(self):
        texte = bx.rendre(bx.releve(faux_box()), 1.0)
        lignes = [l for l in texte.splitlines() if l.startswith("box_serviceflow_max_bps{")]
        self.assertEqual(len(lignes), 2)
        self.assertIn('box_serviceflow_max_bps{direction="downstream"} 2625000000.0', lignes)
        self.assertIn('box_serviceflow_max_bps{direction="upstream"} 110000000.0', lignes)

    def test_canaux_tries(self):
        texte = bx.rendre(bx.releve(faux_box()), 1.0)
        canaux = [l.split('channel="')[1].split('"')[0]
                  for l in texte.splitlines() if l.startswith("box_downstream_snr_db{")]
        self.assertEqual(canaux, ["1", "3", "32"])

    def test_evenements(self):
        types = bx.evenements(JOURNAL["eventlog"])
        self.assertEqual(types, {"reboot": 1, "sync_failure": 2, "t3_timeout": 1,
                                 "dhcp_warning": 1, "firmware_update": 1, "login": 1, "autre": 1})

    def test_priorites(self):
        p = bx.priorites(JOURNAL["eventlog"])
        self.assertEqual(p, {"alert": 1, "critical": 4, "error": 1, "warning": 0, "notice": 2, "autre": 0})

    def test_type_de_canal_et_rxmer_normalise(self):
        """Le type de canal est une étiquette (les seuils filtrent dessus), et le RxMER OFDM
        (410) sort en dB comme les QAM (39) — une seule unité par série."""
        texte = bx.rendre(bx.releve(faux_box()), 1.0)
        self.assertIn('box_downstream_snr_db{channel="32",channel_type="ofdm",modulation="qam_4096"} 39.0', texte)
        self.assertIn('box_downstream_rxmer_db{channel="3",channel_type="sc_qam",modulation="qam_256"} 39.0', texte)
        self.assertIn('box_downstream_rxmer_db{channel="32",channel_type="ofdm",modulation="qam_4096"} 41.0', texte)
        self.assertIn('box_upstream_power_dbmv{channel="11",channel_type="ofdma",modulation="qam_128"} 39.0', texte)

    def test_build_info(self):
        texte = bx.rendre(bx.releve(faux_box()), 1.0)
        self.assertIn('box_exporter_build_info{version="%s"} 1' % bx.VERSION, texte)

    def test_box_injoignable(self):
        texte = bx.rendre(bx.releve(faux_box(injoignable=True)), 0.0)
        self.assertIn("box_up 0", texte)
        self.assertNotIn("box_downstream_snr_db", texte)

    def test_login_absent_ne_casse_rien(self):
        """Sans secret, les routes privées rendent 401 : le reste doit sortir quand même."""
        texte = bx.rendre(bx.releve(faux_box()), 1.0)
        self.assertIn("box_up 1", texte)
        self.assertNotIn("box_info", texte)
        self.assertNotIn("box_hosts_known", texte)

    def test_401_ne_declenche_pas_de_reprise(self):
        """Un 401 est une réponse ferme : pas de pause de 6,5 s à chaque cycle hors secret."""
        appels = []
        box = faux_box()
        sain = box.get

        def get(chemin, authentifie=False):
            appels.append(chemin)
            return sain(chemin, authentifie)

        box.get = get
        bx.releve(box)
        self.assertEqual(len(appels), len(set(appels)),
                         "une route a été appelée deux fois : %s" % appels)

    def test_hoquet_docsis_ne_rend_pas_la_box_muette(self):
        """Le figeage mesuré frappe une route : après reprise, la box est toujours debout."""
        box = box_bruitee("downstream")
        texte = bx.rendre(bx.releve(box), 1.0)
        self.assertEqual(box.appels["n"], 2, "la reprise après pause n'a pas eu lieu")
        self.assertIn("box_up 1", texte)
        self.assertIn("box_routes_failed 0.0", texte)
        self.assertIn('box_route_ok{route="downstream"} 1', texte)
        # Les métriques DOCSIS sont bien publiées malgré le hoquet initial.
        self.assertIn("box_downstream_snr_db", texte)

    def test_deux_routes_en_echec_rendent_la_box_muette(self):
        """Une box réellement coupée échoue partout ; le seuil est à deux routes."""
        box = faux_box()
        sain = box.get

        def get(chemin, authentifie=False):
            if chemin in (bx.ROUTES_PUBLIQUES["downstream"], bx.ROUTES_PUBLIQUES["upstream"]):
                return 0, None
            return sain(chemin, authentifie)

        box.get = get
        texte = bx.rendre(bx.releve(box), 1.0)
        self.assertIn("box_up 0", texte)
        self.assertIn("box_routes_failed 2.0", texte)
        self.assertNotIn("box_downstream_snr_db", texte)

    def test_une_seule_route_en_echec_reste_en_ligne(self):
        """Une route qui résiste aux deux essais laisse la box en ligne : les autres mesurent."""
        box = faux_box()
        sain = box.get

        def get(chemin, authentifie=False):
            if chemin == bx.ROUTES_PUBLIQUES["eventlog"]:
                return 0, None
            return sain(chemin, authentifie)

        box.get = get
        texte = bx.rendre(bx.releve(box), 1.0)
        self.assertIn("box_up 1", texte)
        self.assertIn("box_routes_failed 1.0", texte)
        self.assertIn('box_route_ok{route="eventlog"} 0', texte)
        self.assertIn("box_downstream_snr_db", texte)

    def test_partie_privee(self):
        texte = bx.rendre(bx.releve(faux_box(prive=True)), 1.0)
        self.assertIn('box_info{firmware="LG-RDK_14.12.3-2603.5",hardware="1.2",model="F3896LG"} 1', texte)
        self.assertIn("box_uptime_seconds 385653.0", texte)
        self.assertIn("box_operational 1", texte)
        self.assertIn('box_docsis_info{service="full_service_both",version="3.1"} 1', texte)
        self.assertIn("box_hosts_known 2.0", texte)
        self.assertNotIn("box_hosts_total", texte)
        self.assertIn("box_hosts_connected 1.0", texte)
        self.assertIn('box_host_info{hostname="NAS1-JRLab",interface="ethernet",ip="192.168.1.137",'
                      'mac="aa:bb:cc:dd:ee:01"} 1', texte)
        # Tri par MAC : ee:01 avant ee:02 malgré l'ordre de la réponse.
        self.assertLess(texte.index('mac="aa:bb:cc:dd:ee:01"'), texte.index('mac="aa:bb:cc:dd:ee:02"'))
        self.assertIn('box_host_rssi_dbm{band="band5g",mac="aa:bb:cc:dd:ee:02"} -45.0', texte)
        self.assertIn('box_host_speed_bps{mac="aa:bb:cc:dd:ee:01"} 1000000000.0', texte)
        self.assertIn('box_host_speed_bps{mac="aa:bb:cc:dd:ee:02"} 2268470000.0', texte)
        self.assertIn("box_login_failures 3.0", texte)
        self.assertIn("box_login_lockout_seconds 0.0", texte)

    def test_etiquettes_echappees(self):
        # Un hostname DHCP avec saut de ligne ne doit pas fabriquer une fausse ligne de métrique.
        m = {"box_x": ("gauge", "aide", [({"hostname": "a\nbox_up 0"}, 1)])}
        texte = bx.rendre(m, 0.1)
        self.assertIn('box_x{hostname="a\\nbox_up 0"} 1', texte)
        self.assertFalse([l for l in texte.splitlines() if l.startswith("box_up")])

    def test_masquer_etendue(self):
        r = bx.masquer({"wifi": {"passphrase": "secret-1", "ssid": "maison"},
                        "token": "abc", "mac": "aa:bb:cc:dd:ee:01"})
        self.assertEqual(r["wifi"]["passphrase"], "***")
        self.assertEqual(r["wifi"]["ssid"], "maison")
        self.assertEqual(r["token"], "***")
        self.assertEqual(r["mac"], "xx:xx:xx:xx:xx:xx")


class Pause(unittest.TestCase):
    """Pause « visite box » : la session d'administration est lâchée, le public continue."""

    def test_releve_sans_session_ne_touche_pas_aux_routes_privees(self):
        box = faux_box(prive=True)
        appels = []
        sain = box.get

        def get(chemin, authentifie=False):
            appels.append((chemin, authentifie))
            return sain(chemin, authentifie)

        box.get = get
        texte = bx.rendre(bx.releve(box, sans_session=True), 1.0)
        self.assertIn("box_up 1", texte)
        self.assertIn("box_downstream_snr_db", texte)
        self.assertNotIn("box_hosts_known", texte)
        self.assertNotIn("box_info", texte)
        self.assertEqual([a for a in appels if a[1]], [], "route privée appelée en pause")

    def test_pause_lache_le_jeton_et_est_bornee(self):
        box = faux_box()
        box.jeton = "abc"
        etat = bx.Etat(box)
        self.assertFalse(etat.en_pause())
        self.assertEqual(etat.pause(10), 10)
        self.assertTrue(etat.en_pause())
        self.assertIsNone(box.jeton)
        self.assertEqual(etat.pause(99), bx.PAUSE_MAX)
        self.assertEqual(etat.pause(0), 0)
        self.assertFalse(etat.en_pause())

    def test_endpoint_pause(self):
        import threading
        import urllib.request
        etat = bx.Etat(faux_box())
        port = bx.PORT
        bx.PORT = 0
        try:
            srv = bx.serveur(etat)
        finally:
            bx.PORT = port
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = "http://127.0.0.1:%d" % srv.server_address[1]
            corps = urllib.request.urlopen(base + "/pause?minutes=3", timeout=5).read().decode()
            self.assertIn("pause 3 min", corps)
            self.assertTrue(etat.en_pause())
            # une valeur illisible ne doit pas casser le bouton : on retombe sur le défaut
            corps = urllib.request.urlopen(base + "/pause?minutes=abc", timeout=5).read().decode()
            self.assertIn("pause %g min" % bx.PAUSE_DEFAUT, corps)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_endpoint_pause_est_un_commutateur(self):
        """Sans paramètre : premier clic = pause 10 min, second clic = reprise immédiate."""
        import threading
        import urllib.request
        etat = bx.Etat(faux_box())
        port = bx.PORT
        bx.PORT = 0
        try:
            srv = bx.serveur(etat)
        finally:
            bx.PORT = port
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = "http://127.0.0.1:%d" % srv.server_address[1]
            corps = urllib.request.urlopen(base + "/pause", timeout=5).read().decode()
            self.assertIn("pause 10 min", corps)
            self.assertTrue(etat.en_pause())
            corps = urllib.request.urlopen(base + "/pause", timeout=5).read().decode()
            self.assertIn("reprise", corps)
            self.assertFalse(etat.en_pause())
            corps = urllib.request.urlopen(base + "/pause", timeout=5).read().decode()
            self.assertIn("pause 10 min", corps)
            self.assertTrue(etat.en_pause())
        finally:
            srv.shutdown()
            srv.server_close()

    def test_deconnecte_vraiment_la_session_cote_box(self):
        """La pause appelle DELETE /rest/v1/user/<id>/token/<jeton> : la session est fermée."""
        appels = []

        class Rep:
            status = 204

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b""

        def faux_urlopen(req, timeout=None, context=None):
            appels.append((req.get_method(), req.full_url, req.get_header("Authorization")))
            return Rep()

        box = faux_box()
        box.jeton = "tok123"
        box.userId = 7
        vrai = bx.urllib.request.urlopen
        bx.urllib.request.urlopen = faux_urlopen
        try:
            self.assertTrue(box.deconnecter())
        finally:
            bx.urllib.request.urlopen = vrai
        self.assertIsNone(box.jeton)
        self.assertEqual(len(appels), 1)
        methode, url, auth = appels[0]
        self.assertEqual(methode, "DELETE")
        self.assertTrue(url.endswith("/rest/v1/user/7/token/tok123"), url)
        self.assertEqual(auth, "Bearer tok123")

    def test_login_503_ne_bloque_pas_alors_que_401_bloque(self):
        """503 = session box occupée par un humain : rien n'est compté, pas de retrait.
        401 = mot de passe refusé : deux échecs → retrait d'une heure."""
        import tempfile
        import time
        f = tempfile.NamedTemporaryFile("w", delete=False)
        f.write("motdepasse")
        f.close()
        box = bx.Box(secret=f.name)

        def urlopen_503(req, timeout=None, context=None):
            raise bx.urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", None, None)

        vrai = bx.urllib.request.urlopen
        try:
            bx.urllib.request.urlopen = urlopen_503
            self.assertFalse(box.login())
            self.assertFalse(box.login())
            self.assertEqual(box.echecs_login, 0)
            self.assertEqual(box.bloque_jusqua, 0.0)

            def urlopen_401(req, timeout=None, context=None):
                raise bx.urllib.error.HTTPError(req.full_url, 401, "Unauthorized", None, None)
            bx.urllib.request.urlopen = urlopen_401
            self.assertFalse(box.login())
            self.assertEqual(box.echecs_login, 1)
            self.assertFalse(box.login())
            self.assertEqual(box.echecs_login, 2)
            self.assertGreater(box.bloque_jusqua, time.time())
        finally:
            bx.urllib.request.urlopen = vrai
            os.unlink(f.name)

    def test_page_etat_du_bouton(self):
        """La page d'état affiche inactive / active et le lien de bascule /box-pause."""
        import threading
        import urllib.request
        etat = bx.Etat(faux_box())
        port = bx.PORT
        bx.PORT = 0
        try:
            srv = bx.serveur(etat)
        finally:
            bx.PORT = port
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = "http://127.0.0.1:%d" % srv.server_address[1]
            html = urllib.request.urlopen(base + "/box-pause-ui", timeout=5).read().decode()
            self.assertIn("No pause running", html)
            self.assertIn('action="/pause"', html)
            self.assertIn("Pause 10 min", html)
            for l in ("en", "fr", "de", "it"):
                self.assertIn('data-langue="%s"' % l, html)
            etat.pause(5)
            html = urllib.request.urlopen(base + "/box-pause-ui", timeout=5).read().decode()
            self.assertIn("Pause active", html)
            self.assertIn("Resume now", html)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_bascule_depuis_un_navigateur_redirige_vers_la_page_etat(self):
        """Accept: text/html (clic dans l'iframe) → 303 vers /box-pause-ui au lieu du texte."""
        import threading
        import urllib.request
        etat = bx.Etat(faux_box())
        port = bx.PORT
        bx.PORT = 0
        try:
            srv = bx.serveur(etat)
        finally:
            bx.PORT = port
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        class SansRedirection(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None

        ouvreur = urllib.request.build_opener(SansRedirection)
        try:
            base = "http://127.0.0.1:%d" % srv.server_address[1]
            req = urllib.request.Request(base + "/pause", headers={"Accept": "text/html"})
            with self.assertRaises(bx.urllib.error.HTTPError) as ctx:
                ouvreur.open(req, timeout=5)
            self.assertEqual(ctx.exception.code, 303)
            self.assertEqual(ctx.exception.headers.get("Location"), "/box-pause-ui")
            self.assertTrue(etat.en_pause())
        finally:
            srv.shutdown()
            srv.server_close()


class Langues(unittest.TestCase):
    """Page de pause en quatre langues : mêmes clés partout, langue servie réglée par BOX_LANGUE."""

    def test_quatre_langues_memes_cles(self):
        self.assertEqual(set(bx.TEXTES_PAUSE), {"en", "fr", "de", "it"})
        ref = set(bx.TEXTES_PAUSE["en"])
        for l, tx in bx.TEXTES_PAUSE.items():
            self.assertEqual(set(tx), ref, "clés différentes en %s" % l)
            for cle, v in tx.items():
                self.assertTrue(str(v).strip(), "%s.%s vide" % (l, cle))

    def test_langue_servie_par_defaut(self):
        vrai = bx.LANGUE_DEFAUT
        bx.LANGUE_DEFAUT = "de"
        try:
            html = bx.page_pause(bx.Etat(faux_box()))
        finally:
            bx.LANGUE_DEFAUT = vrai
        self.assertIn('<html lang="de">', html)
        self.assertIn("Keine Pause aktiv", html)
        self.assertIn('data-langue="de" aria-pressed="true"', html)


class Standard(unittest.TestCase):
    """Conventions et interrupteurs : page d'accueil, pause désactivable."""

    def _get(self, chemin, actif=True):
        import threading
        import urllib.error
        import urllib.request
        etat = bx.Etat(faux_box())
        port = bx.PORT
        bx.PORT = 0
        vrai = bx.PAUSE_ACTIF
        bx.PAUSE_ACTIF = actif
        try:
            srv = bx.serveur(etat)
        finally:
            bx.PORT = port
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = "http://127.0.0.1:%d" % srv.server_address[1]
            try:
                with urllib.request.urlopen(base + chemin, timeout=5) as r:
                    return r.status, r.read().decode()
            except urllib.error.HTTPError as e:
                return e.code, ""
        finally:
            srv.shutdown()
            srv.server_close()
            bx.PAUSE_ACTIF = vrai

    def test_page_accueil(self):
        code, corps = self._get("/")
        self.assertEqual(code, 200)
        self.assertIn("box-exporter", corps)
        self.assertIn("/metrics", corps)

    def test_pause_desactivable(self):
        self.assertEqual(self._get("/pause?minutes=3", actif=False)[0], 404)
        self.assertEqual(self._get("/box-pause-ui", actif=False)[0], 404)
        self.assertEqual(self._get("/pause?minutes=3")[0], 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
