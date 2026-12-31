#!/usr/bin/env python3
"""Exporteur Prometheus pour les box câbles Liberty Global (Sunrise Connect Box 3, firmware LG-RDK).

Projet non officiel : l'API REST de la box n'est pas documentée et peut changer à chaque firmware.
Modes : (défaut) boucle de fond + /metrics et /healthz sur $PORT ; --une-passe (relevé sur stdout) ;
--decouverte (JSON des routes candidates dans /data/decouverte, secrets masqués).
"""
import argparse
import hashlib
import json
import os
import random
import re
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
# 60 s : mesuré, un passage complet prend 4 à 12 s sur cette box (une route lente par cycle,
# au hasard) ; sonder plus vite ne gagne rien et use le petit serveur HTTP de l'équipement.
INTERVALLE = float(os.environ.get("INTERVALLE", "60"))
SECRET = os.environ.get("BOX_SECRET", "/run/secrets/box_admin")
DATA = os.environ.get("DATA", "/data")
# 20 s : le sous-système DOCSIS du firmware se fige 5 à 6 s toutes les ~21 s, relevé le
# 2026-12-10 ; 12 s coupait le cycle en plein hoquet et fabriquait un faux « box muette ».
TIMEOUT = 20
# Réessai tardif : un hoquet dure >= 5 s, une reprise immédiate retomberait dedans. Attendre
# 6,5 s coûte ~6 s une fois par cycle dans le pire cas, et laisse passer la fenêtre.
PAUSE_REESSAI = 6.5
# Pause « visite box » (GET /pause?minutes=N, défaut 10, plafond 15) : la box n'accepte
# qu'une session d'administration à la fois, et elle n'a pas de route de déconnexion
# (/rest/v1/user/logout rend 404) — la session expire seule. Pendant la pause, aucune route
# authentifiée n'est appelée et le jeton est lâché : la session cesse d'être entretenue.
# Les routes publiques continuent (box_up reste à 1) : la règle « exporteur muet » (for: 15m)
# ne sonne pas, et le plafond de 15 min garde une marge.
PAUSE_DEFAUT = float(os.environ.get("BOX_PAUSE_DEFAUT", "10"))
PAUSE_MAX = float(os.environ.get("BOX_PAUSE_MAX", "15"))
# Pause visite : active par défaut (seul moyen de libérer la session d'administration de la box).
# BOX_PAUSE_ENABLE=0 retire /pause et /box-pause-ui — pour qui expose l'exporteur sans proxy.
PAUSE_ACTIF = os.environ.get("BOX_PAUSE_ENABLE", "1").strip().lower() not in ("0", "false", "no", "off")
# Langue par défaut de la page de pause (en / fr / de / it), réglée par BOX_LANGUE dans le compose ;
# le sélecteur de la page reste disponible par-dessus et son choix est mémorisé par le navigateur.
LANGUES = ("en", "fr", "de", "it")
LANGUE_DEFAUT = os.environ.get("BOX_LANGUE", "en").strip().lower()
if LANGUE_DEFAUT not in LANGUES:
    LANGUE_DEFAUT = "en"
# Jitter au démarrage : deux exporteurs redémarrés ensemble ne tapent pas la box à la même seconde.
JITTER = 5.0

# Certificat auto-signé de la box : on le retient au premier contact (BOX_CERT_PIN) et le contexte
# le vérifie ensuite comme une AC. Sans cet épinglage, un client du LAN peut se faire passer pour
# la box pendant le POST de login et capter le mot de passe admin.
SSL = ssl.create_default_context()
SSL.check_hostname = False            # le certificat ne porte pas l'IP ; la chaîne épinglée suffit
SSL.verify_mode = ssl.CERT_NONE       # levé par init_tls() dès que l'empreinte est connue
CERT_PIN = os.path.join(DATA, "box-cert.pem")


def _cert_brut():
    """DER du certificat présenté par la box, ou b'' si elle ne répond pas."""
    import socket
    hote = BOX.split("//")[-1].split("/")[0].split(":")[0]
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((hote, 443), timeout=5) as brut:
            with ctx.wrap_socket(brut, server_hostname=hote) as tls:
                return tls.getpeercert(binary_form=True) or b""
    except (OSError, ssl.SSLError):
        return b""


def init_tls():
    """Épingle le certificat : premier contact → BOX_CERT_PIN ; ensuite vérification à chaque requête."""
    der = _cert_brut()
    if der and not os.path.exists(CERT_PIN):
        try:
            os.makedirs(DATA, exist_ok=True)
            with open(CERT_PIN, "w", encoding="ascii") as f:
                f.write(ssl.DER_cert_to_PEM_cert(der))
        except OSError as e:
            print("certificat impossible à épingler :", e)
    if os.path.exists(CERT_PIN):
        try:
            SSL.load_verify_locations(cafile=CERT_PIN)
        except (OSError, ssl.SSLError) as e:
            print("certificat épinglé illisible :", e)
            return
        SSL.verify_mode = ssl.CERT_REQUIRED
        if der:
            with open(CERT_PIN, encoding="ascii") as f:
                pin = ssl.PEM_cert_to_DER_cert(f.read())
            if der != pin:
                print("ATTENTION : le certificat de la box a changé — supprimer %s pour le ré-accepter" % CERT_PIN)
    if der:
        print("certificat de la box : sha256 %s" % hashlib.sha256(der).hexdigest()[:32])

ROUTES_PUBLIQUES = {
    "downstream": "/rest/v1/cablemodem/downstream",
    "upstream": "/rest/v1/cablemodem/upstream",
    "serviceflows": "/rest/v1/cablemodem/serviceflows",
    "eventlog": "/rest/v1/cablemodem/eventlog",
    "modemmode": "/rest/v1/system/modemmode",
}
ROUTES_AUTH = {
    "info": "/rest/v1/system/info",
    "state": "/rest/v1/cablemodem/state",
    "hosts": "/rest/v1/network/hosts?connectedOnly=true",
    "loginstate": "/rest/v1/user/login",
}
# Candidats de la découverte : le mapping fin se décide sur le JSON réel, pas sur une supposition.
CANDIDATS = ["/rest/v1/system/info", "/rest/v1/system/state", "/rest/v1/system/firmware",
             "/rest/v1/cablemodem/state", "/rest/v1/network/hosts?connectedOnly=true",
             "/rest/v1/network/hosts", "/rest/v1/network/wan", "/rest/v1/wan/status",
             "/rest/v1/firewall/portforward", "/rest/v1/firewall/dmz",
             "/rest/v1/system/leds", "/rest/v1/system/update", "/rest/v1/user/login",
             "/rest/v1/dhcp/lease", "/rest/v1/system/modemmode"]


class Box:
    """Session unique et réutilisée ; on ne se reconnecte que sur un 401."""

    def __init__(self, secret=SECRET):
        self.secret = secret
        self.jeton = None
        self.userId = None
        self.echecs_login = 0
        self.occupee_signale = False
        self.bloque_jusqua = 0.0
        self.deja_signale = False

    def _lire_secret(self):
        try:
            with open(self.secret, encoding="utf-8") as f:
                return f.read().strip()
        except FileNotFoundError:
            return ""
        except PermissionError:
            # Cas muet classique : le fichier existe mais l'utilisateur qui fait tourner
            # l'exporteur n'a pas le droit de le lire (propriétaire root, mode 600). Sans ce
            # message, on croirait simplement qu'il n'y a pas de login.
            if not self.deja_signale:
                print("secret illisible (permissions) :", self.secret,
                      "— donner le fichier à l'uid:gid de l'exporteur (chown)")
                self.deja_signale = True
            return ""

    def connecte(self):
        return bool(self.jeton)

    def oublier_jeton(self):
        """Lâche le jeton : plus aucune requête authentifiée jusqu'au prochain login."""
        self.jeton = None
        self.userId = None

    def deconnecter(self):
        """Ferme la session côté box puis oublie le jeton.

        Route relevée dans le bundle de l'interface le 2026-12-28 :
        DELETE /rest/v1/user/<userId>/token/<jeton> -> 204. Sans elle, la session restait
        ouverte côté box jusqu'à son expiration par inactivité — l'interface restait bloquée
        (« quelqu'un est déjà connecté ») même exporteur arrêté."""
        jeton, uid = self.jeton, self.userId
        self.jeton = None
        self.userId = None
        if not jeton or not uid:
            return False
        req = urllib.request.Request(
            BOX + "/rest/v1/user/%s/token/%s" % (uid, jeton), method="DELETE",
            headers={"Authorization": "Bearer " + jeton, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT, context=SSL) as r:
                return r.status in (200, 204)
        except (urllib.error.HTTPError, urllib.error.URLError, OSError) as e:
            print("déconnexion box :", e)
            return False

    def login(self):
        if time.time() < self.bloque_jusqua:
            return False
        motdepasse = self._lire_secret()
        if not motdepasse:
            return False
        corps = json.dumps({"password": motdepasse}).encode()
        req = urllib.request.Request(BOX + "/rest/v1/user/login", data=corps, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT, context=SSL) as r:
                cree = json.loads(r.read().decode())["created"]
            self.jeton = cree["token"]
            self.userId = cree.get("userId")
            self.echecs_login = 0
            self.occupee_signale = False
            return True
        except urllib.error.HTTPError as e:
            self.jeton = None
            if e.code == 503:
                # 503 = session d'administration occupée par un humain (la box n'en accepte
                # qu'une). Ce n'est pas un échec de mot de passe : on ne compte rien et on
                # retente au relevé suivant (60 s). Compter un 503 comme un échec mettait
                # l'exporteur en retrait une heure, deux heures de cécité au total si
                # l'onglet de la box était fermé sans déconnexion (mesuré le 28.12).
                if not self.occupee_signale:
                    print("login différé : session box occupée (503) — nouvel essai au prochain relevé")
                    self.occupee_signale = True
                return False
            self.echecs_login += 1
            # Deux échecs par heure au maximum : au-delà, la box verrouille le compte admin.
            if self.echecs_login >= 2:
                self.bloque_jusqua = time.time() + 3600
                print("login refusé (%s x%d) — nouvelle tentative dans 1 h" % (e.code, self.echecs_login))
            return False
        except (urllib.error.URLError, OSError, KeyError, ValueError) as e:
            self.jeton = None
            print("login impossible :", e)
            return False

    def get(self, chemin, authentifie=False):
        """(statut, objet JSON ou None). Rejoue une fois après login sur 401."""
        for essai in (1, 2):
            entetes = {"Accept": "application/json"}
            if self.jeton:
                entetes["Authorization"] = "Bearer " + self.jeton
            req = urllib.request.Request(BOX + chemin, headers=entetes)
            try:
                with urllib.request.urlopen(req, timeout=TIMEOUT, context=SSL) as r:
                    return r.status, json.loads(r.read().decode() or "{}")
            except urllib.error.HTTPError as e:
                if e.code == 401 and authentifie and self.login() and essai == 1:
                    continue
                return e.code, None
            except (urllib.error.URLError, OSError, ValueError):
                return 0, None
        return 401, None


def canaux(liste):
    """Triés par numéro de canal : la table Grafana se lit dans l'ordre du spectre."""
    return sorted(liste, key=lambda c: (c.get("channelId") is None, c.get("channelId") or 0))


def etiquettes_canal(c):
    """Identité d'un canal : numéro, type et modulation. Le type (sc_qam / ofdm / atdma / ofdma)
    est ce sur quoi les seuils filtrent : les canaux OFDM portent des compteurs d'une autre nature
    (milliards d'erreurs corrigées, RxMER en dixièmes) — un numéro de canal en dur casse dès que
    la box renumérote ses canaux."""
    return {"channel": str(c.get("channelId")),
            "channel_type": str(c.get("channelType") or "?"),
            "modulation": str(c.get("modulation") or "?")}


def nombre(valeur):
    return float(valeur) if isinstance(valeur, (int, float)) else None


def evenements(journal):
    """Compte les familles d'événements : c'est ce qui se met en alerte, pas la ligne brute.
    L'ordre des tests compte : « Reboot because of - Software_Upgrade » est un redémarrage, pas
    une mise à jour."""
    types = {"reboot": 0, "sync_failure": 0, "t3_timeout": 0, "dhcp_warning": 0,
             "firmware_update": 0, "login": 0, "autre": 0}
    for e in journal or []:
        texte = str(e.get("message", "")).lower()
        if "reboot" in texte:
            types["reboot"] += 1
        elif "sync timing synchronization" in texte or "fec framing" in texte:
            types["sync_failure"] += 1
        elif "t3 time-out" in texte or "t3 timeout" in texte:
            types["t3_timeout"] += 1
        elif "dhcp" in texte:
            types["dhcp_warning"] += 1
        elif "sw download" in texte or "software_upgrade" in texte:
            types["firmware_update"] += 1
        elif "login" in texte:
            types["login"] += 1
        else:
            types["autre"] += 1
    return types


PRIORITES = ("alert", "critical", "error", "warning", "notice")


def priorites(journal):
    """Lignes du journal par priorité (le champ `priority` de la box, ignoré jusqu'ici)."""
    p = {k: 0 for k in PRIORITES + ("autre",)}
    for e in journal or []:
        k = str(e.get("priority", "")).lower()
        p[k if k in PRIORITES else "autre"] += 1
    return p


def releve(box, sans_session=False):
    """Un passage complet : {métrique: (type, aide, [(étiquettes, valeur)])}."""
    m = {}

    def jauge(nom, aide, echantillons):
        m[nom] = ("gauge", aide, echantillons)

    def compteur(nom, aide, echantillons):
        m[nom] = ("counter", aide, echantillons)

    # Lecture d'une route publique, avec une seule reprise tardive : le hoquet du firmware dure
    # 5 à 6 s, donc on attend qu'il soit passé au lieu de retenter dans la fenêtre. Le nombre
    # d'échecs réels (après reprise) décide ensuite de box_up.
    etats_route = []

    def lire(route, authentifie=False):
        statut, objet = box.get(route, authentifie=authentifie)
        # Seuls un timeout (0) et un 5xx valent une reprise : un 401/404 est une réponse ferme,
        # attendre 6,5 s pour la même réponse ne ferait qu'allonger le cycle.
        if statut == 0 or statut >= 500:
            time.sleep(PAUSE_REESSAI)
            statut, objet = box.get(route, authentifie=authentifie)
        if not authentifie:
            etats_route.append((route, statut == 200))
        return statut, objet

    statut, ds = lire(ROUTES_PUBLIQUES["downstream"])
    statut_us, us = lire(ROUTES_PUBLIQUES["upstream"])
    statut_sf, sf = lire(ROUTES_PUBLIQUES["serviceflows"])
    statut_ev, ev = lire(ROUTES_PUBLIQUES["eventlog"])
    statut_mm, mm = lire(ROUTES_PUBLIQUES["modemmode"])

    echecs = sum(1 for _, ok in etats_route if not ok)
    # « La box répond » se mesure au nombre de routes en échec, pas à l'absence de tout hoquet.
    # Une box réellement coupée échoue sur les cinq ; une box saine qui hoquette en perd une.
    en_ligne = echecs < 2

    jauge("box_up", "1 si la box répond encore (moins de deux routes publiques en échec)",
          [({}, 1 if en_ligne else 0)])
    jauge("box_routes_failed", "Routes publiques en échec après reprise (0 à 5)",
          [({}, float(echecs))])
    jauge("box_route_ok", "1 si la route a répondu 200 après reprise",
          [({"route": r.split("/")[-1]}, 1 if ok else 0) for r, ok in etats_route])
    if not en_ligne:
        return m

    desc = canaux((ds or {}).get("downstream", {}).get("channels") or [])
    for cle, nom, aide in (("power", "box_downstream_power_dbmv", "Puissance descendante"),
                           ("snr", "box_downstream_snr_db", "SNR descendant"),
                           ("rxMer", "box_downstream_rxmer_db", "RxMER descendant"),
                           ("frequency", "box_downstream_frequency_hz", "Fréquence du canal"),
                           ("correctedErrors", "box_downstream_corrected_total", "Erreurs corrigées"),
                           ("uncorrectedErrors", "box_downstream_uncorrected_total", "Erreurs non corrigées")):
        ech = []
        for c in desc:
            v = nombre(c.get(cle))
            if v is None:
                continue
            # Le firmware donne le RxMER des canaux OFDM en dixièmes de dB (410 = 41,0 dB) et
            # celui des canaux QAM en dB : sans normalisation, 410 et 39 vivent dans la même série.
            if cle == "rxMer" and c.get("channelType") == "ofdm":
                v = v / 10.0
            ech.append((etiquettes_canal(c), v))
        if ech:
            (compteur if cle.endswith("Errors") else jauge)(nom, aide, ech)
    jauge("box_downstream_locked", "1 si le canal descendant est verrouillé",
          [(etiquettes_canal(c), 1 if c.get("lockStatus") else 0) for c in desc])

    mont = canaux((us or {}).get("upstream", {}).get("channels") or [])
    for cle, nom, aide in (("power", "box_upstream_power_dbmv", "Puissance montante"),
                           ("frequency", "box_upstream_frequency_hz", "Fréquence montante"),
                           ("t3Timeout", "box_upstream_t3_timeouts_total", "Timeouts T3 (ranging)"),
                           ("t4Timeout", "box_upstream_t4_timeouts_total", "Timeouts T4")):
        ech = []
        for c in mont:
            v = nombre(c.get(cle))
            if v is not None:
                ech.append((etiquettes_canal(c), v))
        if ech:
            (compteur if "Timeout" in cle else jauge)(nom, aide, ech)
    jauge("box_upstream_locked", "1 si le canal montant est verrouillé",
          [(etiquettes_canal(c), 1 if c.get("lockStatus") else 0) for c in mont])

    # Une série par direction, et le maximum : plusieurs flux coexistent (dont le management à
    # 128 kbit/s) et deux échantillons de mêmes étiquettes feraient rejeter le scrape entier.
    par_direction = {}
    for f in (sf or {}).get("serviceFlows") or []:
        s = f.get("serviceFlow", {})
        v = nombre(s.get("maxTrafficRate"))
        if v is None:
            continue
        d = str(s.get("direction"))
        par_direction[d] = max(par_direction.get(d, 0.0), v)
    jauge("box_serviceflow_max_bps", "Débit maximal provisionné par direction",
          [({"direction": d}, v) for d, v in sorted(par_direction.items())])
    jauge("box_serviceflow_count", "Nombre de flux provisionnés par direction",
          [({"direction": d}, float(sum(1 for f in (sf or {}).get("serviceFlows") or []
                                     if str(f.get("serviceFlow", {}).get("direction")) == d)))
           for d in sorted(par_direction)])

    journal = (ev or {}).get("eventlog")
    jauge("box_events", "Événements présents dans le journal, par famille",
          [({"type": t}, float(n)) for t, n in evenements(journal).items()])
    jauge("box_eventlog_entries", "Lignes présentes dans le journal, par priorité",
          [({"priority": p}, float(n)) for p, n in priorites(journal).items()])

    mode = (mm or {}).get("modemmode", {}).get("enable")
    jauge("box_modem_mode", "1 si la box est en mode modem (bridge)", [({}, 1 if mode else 0)])

    # Pendant une pause « visite box » : rien derrière login, aucune requête authentifiée.
    if sans_session:
        return m

    # Partie derrière login : absente ou en erreur, ces séries disparaissent sans casser le reste.
    # Formes réelles constatées sur la Sunrise Connect Box 3 (F3896LG, LG-RDK 14.12.3) le 2026-12-06.
    statut_info, info = lire(ROUTES_AUTH["info"], authentifie=True)
    if statut_info == 200 and isinstance(info, dict):
        d = info.get("info") or {}
        if d:
            jauge("box_info", "Modèle, matériel et firmware de la box", [(
                {"model": str(d.get("modelName", "?")),
                 "hardware": str(d.get("hardwareVersion", "?")),
                 "firmware": str(d.get("softwareVersion", "?"))}, 1)])

    statut_etat, etat = lire(ROUTES_AUTH["state"], authentifie=True)
    if statut_etat == 200 and isinstance(etat, dict):
        cm = etat.get("cablemodem") or {}
        if nombre(cm.get("upTime")) is not None:
            jauge("box_uptime_seconds", "Uptime du modem câble (recule = redémarrage)",
                  [({}, nombre(cm.get("upTime")))])
        if cm.get("status"):
            jauge("box_operational", "1 si le modem est dans l'état « operational »",
                  [({}, 1 if str(cm.get("status")) == "operational" else 0)])
        if cm.get("docsisVersion"):
            jauge("box_docsis_info", "Version DOCSIS et état du service", [(
                {"version": str(cm.get("docsisVersion")),
                 "service": str(cm.get("serviceStatus", "?"))}, 1)])

    statut_hosts, hosts = lire(ROUTES_AUTH["hosts"], authentifie=True)
    if statut_hosts == 200 and isinstance(hosts, dict):
        liste = hosts.get("hosts")
        # La réponse imbrique deux fois « hosts » : {hosts: {hosts: [...] }}, constaté au réel.
        if isinstance(liste, dict):
            liste = liste.get("hosts")
        if isinstance(liste, list):
            # Triée par MAC avant le plafond : sans ordre stable, la tranche retenue changerait
            # d'un relevé à l'autre et la règle « nouvel appareil » sonnerait pour rien.
            liste = sorted(liste, key=lambda h: str(h.get("macAddress") or ""))
            configs = [(h.get("config") or {}) for h in liste]
            connectes = float(sum(1 for c in configs if c.get("connected")))
            # _known et non _total : en conventions Prometheus le suffixe _total est réservé
            # aux compteurs monotones, et ceci est une jauge.
            jauge("box_hosts_known", "Appareils connus de la box", [({}, float(len(configs)))])
            jauge("box_hosts_connected", "Appareils connectés au LAN", [({}, connectes)])
            # Plafonné : une table d'hôtes bavarde ferait exploser la cardinalité côté Prometheus.
            ech, rssi, debit = [], [], []
            for h, c in zip(liste[:64], configs[:64]):
                mac = str(h.get("macAddress") or "")
                ip = (c.get("ipv4") or {}).get("address") or ""
                if ip:
                    # La MAC est l'identité stable : une IP change au bail DHCP, la MAC non.
                    ech.append(({"ip": str(ip), "mac": mac,
                                 "hostname": str(c.get("hostname") or "")[:40],
                                 "interface": str(c.get("interface") or "?")}, 1))
                # Valeurs par appareil : en jauge, jamais en étiquette — un RSSI change à chaque relevé.
                wifi = c.get("wifi") or {}
                v = nombre(wifi.get("rssi"))
                if mac and v is not None:
                    rssi.append(({"mac": mac, "band": str(wifi.get("band") or "?")}, v))
                s = nombre(c.get("speed"))
                if mac and s is not None and s > 0:
                    debit.append(({"mac": mac}, s * 1e6))    # la box donne des Mbit/s
            if ech:
                jauge("box_host_info", "Appareil vu par la box", ech)
            if rssi:
                jauge("box_host_rssi_dbm", "Signal Wi-Fi reçu de l'appareil par la box (dBm)", rssi)
            if debit:
                jauge("box_host_speed_bps", "Débit du lien de l'appareil (bit/s)", debit)

    statut_login, details = lire(ROUTES_AUTH["loginstate"], authentifie=True)
    if statut_login == 200 and isinstance(details, dict):
        d = details.get("loginDetails") or {}
        for cle, nom, aide in (("numberOfContiguousFailures", "box_login_failures",
                                "Échecs de connexion contigus (verrouillage à venir si ça monte)"),
                               ("lockoutTime", "box_login_lockout_seconds",
                                "Durée de verrouillage restante du compte admin")):
            v = nombre(int(d[cle])) if str(d.get(cle, "")).lstrip("-").isdigit() else None
            if v is not None:
                jauge(nom, aide, [({}, v)])
    return m


def esc(v):
    # Format d'exposition Prometheus : backslash et saut de ligne doivent être échappés, sans quoi
    # un hostname DHCP peut fabriquer une fausse ligne de métrique.
    return str(v).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def rendre(m, duree):
    lignes = ["# TYPE box_scrape_duration_seconds gauge",
              "box_scrape_duration_seconds %.3f" % duree,
              "# TYPE box_last_scrape_timestamp_seconds gauge",
              "box_last_scrape_timestamp_seconds %d" % int(time.time()),
              "# TYPE box_exporter_build_info gauge",
              'box_exporter_build_info{version="%s"} 1' % VERSION]
    for nom in sorted(m):
        type_, aide, echantillons = m[nom]
        lignes.append("# TYPE %s %s" % (nom, type_))
        lignes.append("# HELP %s %s" % (nom, aide))
        for etiquettes, valeur in echantillons:
            # Étiquettes triées : sortie déterministe, et deux passages se comparent à l'œil.
            etiquette = ",".join('%s="%s"' % (k, esc(v)) for k, v in sorted(etiquettes.items()))
            lignes.append("%s{%s} %s" % (nom, etiquette, valeur) if etiquette else "%s %s" % (nom, valeur))
    return "\n".join(lignes) + "\n"


class Etat:
    def __init__(self, box):
        self.box = box
        self.texte = "# box_up 0\n"
        self.dernier = 0.0
        self.dernier_ok = 0.0          # dernier relevé authentifié réussi (heure locale de la page)
        self.pause_jusqua = 0.0

    def en_pause(self):
        return time.time() < self.pause_jusqua

    def pause(self, minutes):
        """Suspend les relevés authentifiés jusqu'à l'échéance ; rend la durée retenue."""
        minutes = max(0.0, min(float(minutes), PAUSE_MAX))
        self.pause_jusqua = (time.time() + minutes * 60) if minutes > 0 else 0.0
        if minutes > 0:
            self.box.deconnecter()          # libère la session d'administration côté box
        else:
            self.box.oublier_jeton()
        return minutes

    def boucle(self):
        time.sleep(random.uniform(0, JITTER))
        while True:
            debut = time.time()
            try:
                self.texte = rendre(releve(self.box, sans_session=self.en_pause()),
                                    time.time() - debut)
                if self.box.jeton:
                    self.dernier_ok = time.time()
                reste = max(0.0, self.pause_jusqua - time.time())
                self.texte += ("# TYPE box_paused gauge\nbox_paused %d\n"
                               "# TYPE box_pause_remaining_seconds gauge\n"
                               "box_pause_remaining_seconds %.0f\n"
                               % (1 if reste > 0 else 0, reste))
            except Exception as e:  # une exception ici tuerait le service : on garde la main
                self.texte = rendre({"box_up": ("gauge", "1 si la box répond", [({}, 0)])}, 0)
                print("relevé en échec :", e)
            self.dernier = time.time()
            # Cycle à l'heure : un passage dure 4 à 14 s, et le sleep d'INTERVALLE en plus
            # donnait 74 s réelles pour un scrape Prometheus réglé à 60 s.
            time.sleep(max(0.0, INTERVALLE - (self.dernier - debut)))


MAX_CONN = 64
CONN_TIMEOUT = int(os.environ.get("BOX_HTTP_TIMEOUT", "30"))


class LimitedServer(ThreadingHTTPServer):
    """MAX_CONN connexions au plus ; au-delà, 503 immédiat sans créer de thread."""
    request_queue_size = 128          # défaut 5 : trop petit pour une rafale

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._conns = 0
        self._sec = threading.Lock()

    def process_request(self, request, client_address):
        with self._sec:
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
            with self._sec:
                self._conns -= 1
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._sec:
                self._conns -= 1


# Page de pause en quatre langues : anglais par défaut, puis français, allemand, italien — les
# quatre langues d'usage en Suisse. Le serveur rend l'anglais (lisible sans JavaScript) et la
# page bascule côté navigateur ; le choix est mémorisé dans le stockage local.
TEXTES_PAUSE = {
    "en": {
        "titre": "Box pause",
        "active": "Pause active —",
        "aucune": "No pause running",
        "reprendre": "Resume now",
        "relancer": "Restart {n} min",
        "pauser": "Pause {n} min",
        "defaut": "Default pause: {a} min (BOX_PAUSE_DEFAUT), ceiling {b} min (BOX_PAUSE_MAX). "
                  "Each button picks its own duration.",
        "conn_ok": "Exporter connected to the box — last successful poll at {t}.",
        "conn_seul": "Exporter connected to the box.",
        "conn_attente": "Exporter not reconnected yet (box session busy?) — new try on each poll (60 s).",
        "conn_pause": "The exporter does not contact the box during the pause. At the end it "
                      "reconnects on the next poll (60 s at most).",
        "ouvrir": "Open the box",
        "fermer": "Close this page",
        "rappel": "— the box accepts only one admin session: pause the exporter before opening it.",
    },
    "fr": {
        "titre": "Pause box",
        "active": "Pause active —",
        "aucune": "Aucune pause en cours",
        "reprendre": "Reprendre maintenant",
        "relancer": "Relancer {n} min",
        "pauser": "Pause {n} min",
        "defaut": "Pause par défaut : {a} min (variable BOX_PAUSE_DEFAUT), plafond {b} min "
                  "(BOX_PAUSE_MAX). Chaque bouton choisit sa durée.",
        "conn_ok": "Exporteur connecté à la box — dernier relevé réussi à {t}.",
        "conn_seul": "Exporteur connecté à la box.",
        "conn_attente": "Exporteur pas encore reconnecté (session box occupée ?) — "
                        "nouvel essai à chaque relevé (60 s).",
        "conn_pause": "L'exporteur ne contacte pas la box pendant la pause. À la fin, il se "
                      "reconnecte au relevé suivant (60 s au plus).",
        "ouvrir": "Ouvrir la box",
        "fermer": "Fermer la page",
        "rappel": "— la box n'accepte qu'une session d'administration : mets l'exporteur en pause "
                  "avant de l'ouvrir.",
    },
    "de": {
        "titre": "Box-Pause",
        "active": "Pause aktiv —",
        "aucune": "Keine Pause aktiv",
        "reprendre": "Jetzt fortsetzen",
        "relancer": "Nochmals {n} Min.",
        "pauser": "Pause {n} Min.",
        "defaut": "Standardpause: {a} Min. (BOX_PAUSE_DEFAUT), Maximum {b} Min. (BOX_PAUSE_MAX). "
                  "Jede Schaltfläche wählt ihre Dauer.",
        "conn_ok": "Exporter mit der Box verbunden — letzte erfolgreiche Abfrage um {t}.",
        "conn_seul": "Exporter mit der Box verbunden.",
        "conn_attente": "Exporter noch nicht wieder verbunden (Box-Sitzung belegt?) — neuer "
                        "Versuch bei jeder Abfrage (60 s).",
        "conn_pause": "Der Exporter kontaktiert die Box während der Pause nicht. Danach verbindet "
                      "er sich bei der nächsten Abfrage wieder (höchstens 60 s).",
        "ouvrir": "Box öffnen",
        "fermer": "Diese Seite schließen",
        "rappel": "— die Box erlaubt nur eine Admin-Sitzung: pausiere den Exporter, bevor du sie "
                  "öffnest.",
    },
    "it": {
        "titre": "Pausa box",
        "active": "Pausa attiva —",
        "aucune": "Nessuna pausa in corso",
        "reprendre": "Riprendi subito",
        "relancer": "Riavvia {n} min",
        "pauser": "Pausa {n} min",
        "defaut": "Pausa predefinita: {a} min (BOX_PAUSE_DEFAUT), massimo {b} min (BOX_PAUSE_MAX). "
                  "Ogni pulsante sceglie la sua durata.",
        "conn_ok": "Exporter connesso alla box — ultimo rilevamento riuscito alle {t}.",
        "conn_seul": "Exporter connesso alla box.",
        "conn_attente": "Exporter non ancora riconnesso (sessione box occupata?) — nuovo tentativo "
                        "a ogni rilevamento (60 s).",
        "conn_pause": "L'exporter non contatta la box durante la pausa. Alla fine si riconnette al "
                      "rilevamento successivo (60 s al massimo).",
        "ouvrir": "Apri la box",
        "fermer": "Chiudi questa pagina",
        "rappel": "— la box accetta una sola sessione di amministrazione: metti l'exporter in "
                  "pausa prima di aprirla.",
    },
}


def page_pause(etat):
    """Page « Pause box » (lien de navigation du Dashy admin → /box-pause-ui), en quatre langues.
    Montre l'état de la pause avec son décompte (calculé par le navigateur, aucune requête
    périodique), l'état de la connexion de l'exporteur à la box, et les boutons : durées de
    pause (5 / 10 / 15 min, la valeur par défaut est réglable par BOX_PAUSE_DEFAUT) ou
    reprise immédiate. Un rechargement unique à l'échéance du compte à rebours."""
    langue = LANGUE_DEFAUT
    tr = TEXTES_PAUSE[langue]
    reste = max(0.0, etat.pause_jusqua - time.time())
    fin = etat.pause_jusqua if reste > 0 else 0.0
    en_pause = reste > 0.0
    if en_pause:
        ligne_etat = ('<p class="etat actif"><span data-i18n="active">' + tr["active"]
                      + '</span> <span id="reste">'
                      + "%d:%02d" % divmod(int(round(reste)), 60) + "</span></p>")
        texte_form = ('<form method="get" action="/pause">'
                      '<button class="reprend" name="minutes" value="0" data-i18n="reprendre">'
                      + tr["reprendre"] + '</button>'
                      '<button name="minutes" value="%g" data-i18n="relancer" data-n="%g">'
                      % (PAUSE_DEFAUT, PAUSE_DEFAUT)
                      + tr["relancer"].replace("{n}", "%g" % PAUSE_DEFAUT)
                      + "</button></form>")
    else:
        ligne_etat = ('<p class="etat"><span data-i18n="aucune">' + tr["aucune"] + "</span></p>")
        durees = sorted({PAUSE_DEFAUT, min(5.0, PAUSE_MAX), PAUSE_MAX})
        boutons = "".join(
            '<button%s name="minutes" value="%g" data-i18n="pauser" data-n="%g">'
            % (' class="principal"' if d == PAUSE_DEFAUT else "", d, d)
            + tr["pauser"].replace("{n}", "%g" % d)
            + "</button>"
            for d in durees)
        texte_form = '<form method="get" action="/pause">' + boutons + "</form>"
    if en_pause:
        cle_conn, quand = "conn_pause", None
    elif getattr(etat.box, "jeton", None):
        if getattr(etat, "dernier_ok", 0):
            cle_conn = "conn_ok"
            quand = time.strftime("%H:%M:%S", time.localtime(etat.dernier_ok))
        else:
            cle_conn, quand = "conn_seul", None
    else:
        cle_conn, quand = "conn_attente", None
    texte_conn = tr[cle_conn].replace("{t}", quand or "")
    attrs_conn = ' data-t="%s"' % quand if quand else ""
    defaut_texte = (tr["defaut"].replace("{a}", "%g" % PAUSE_DEFAUT)
                    .replace("{b}", "%g" % PAUSE_MAX))
    js = ("const T=" + json.dumps(TEXTES_PAUSE, ensure_ascii=False) + ";"
          "const L=" + json.dumps(LANGUES) + ";const DEFAUT=" + json.dumps(langue) + ";"
          "function txt(l,c){var t=(T[l]||{})[c];return t===undefined?(T.en[c]||''):t;}"
          "function appliquer(l){if(L.indexOf(l)<0){l='en';}"
          "document.documentElement.lang=l;document.title=txt(l,'titre');"
          "var n=document.querySelectorAll('[data-i18n]');"
          "for(var i=0;i<n.length;i++){var e=n[i],s=txt(l,e.getAttribute('data-i18n'));"
          "if(e.getAttribute('data-t')!==null){s=s.replace('{t}',e.getAttribute('data-t'));}"
          "if(e.getAttribute('data-n')!==null){s=s.replace('{n}',e.getAttribute('data-n'));}"
          "if(e.getAttribute('data-a')!==null){s=s.replace('{a}',e.getAttribute('data-a'));}"
          "if(e.getAttribute('data-b')!==null){s=s.replace('{b}',e.getAttribute('data-b'));}"
          "e.textContent=s;}"
          "var b=document.querySelectorAll('.langues button');"
          "for(var j=0;j<b.length;j++){b[j].setAttribute('aria-pressed',"
          "String(b[j].getAttribute('data-langue')===l));}"
          "try{localStorage.setItem('box-pause-langue',l);}catch(e){}}"
          "var bs=document.querySelectorAll('.langues button');"
          "for(var k=0;k<bs.length;k++){bs[k].addEventListener('click',function(){"
          "appliquer(this.getAttribute('data-langue'));});}"
          "var choisi=null;try{choisi=localStorage.getItem('box-pause-langue');}catch(e){}"
          "appliquer(choisi||DEFAUT);"
          "const fin=" + repr(round(fin, 1)) + ";"
          "function maj(){if(fin<=0){return;}"
          "const el=document.getElementById('reste');if(!el){return;}"
          "const r=Math.max(0,Math.round(fin-Date.now()/1000));"
          "if(r<=0){location.reload();return;}"
          "const m=Math.floor(r/60),s=r%60;"
          "el.textContent=m+':'+String(s).padStart(2,'0');}"
          "maj();if(fin>0)setInterval(maj,1000);")
    langues_html = "".join(
        '<button type="button" data-langue="%s" aria-pressed="%s">%s</button>'
        % (l, "true" if l == langue else "false", l.upper()) for l in LANGUES)
    return ("<!doctype html><html lang=\"" + langue + "\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<title>Box pause</title><style>"
            ":root{color-scheme:dark}"
            "body{margin:0;font:15px/1.5 system-ui,sans-serif;background:#0a0f13;color:#cfd6dc}"
            "main{max-width:34rem;margin:0 auto;padding:2rem 1rem}"
            ".tete{display:flex;justify-content:space-between;align-items:center;gap:1rem;"
            "margin:0 0 1rem}"
            "h1{font-size:1.3rem;margin:0;color:#eaf1f5}"
            ".langues{display:flex;gap:4px}"
            ".langues button{border:1px solid transparent;background:none;color:#94a7b3;"
            "font-size:12px;padding:3px 7px;border-radius:6px;cursor:pointer}"
            ".langues button[aria-pressed=\"true\"]{color:#eaf1f5;"
            "border-color:rgba(255,255,255,.14)}"
            ".carte{background:#131a1f;border:1px solid rgba(255,255,255,.06);border-radius:10px;"
            "padding:1rem 1.1rem;margin-bottom:1rem}"
            ".etat{font-size:1.15rem;margin:0 0 .35rem;font-weight:600}"
            ".actif{color:#00b0b9}"
            ".secondaire{color:#94a7b3;font-size:.86rem;margin:.35rem 0 0}"
            "form{display:flex;gap:.5rem;flex-wrap:wrap;margin:1rem 0 .3rem}"
            "button{font:inherit;padding:.5rem .9rem;border-radius:8px;"
            "border:1px solid rgba(255,255,255,.08);background:#131a1f;color:#cfd6dc;cursor:pointer}"
            "button:hover{border-color:rgba(0,176,185,.5);color:#fff}"
            "button.principal{border-color:#00b0b9;color:#00b0b9}"
            "button.reprend{background:#00b0b9;border-color:#00b0b9;color:#06121a}"
            "a{color:#00b0b9}"
            "</style></head><body><main>"
            '<div class="tete"><h1 data-i18n="titre">' + tr["titre"] + "</h1>"
            '<div class="langues" role="group" aria-label="Language">' + langues_html
            + "</div></div>"
            '<div class="carte">' + ligne_etat
            + '<p class="secondaire" id="lien" data-i18n="' + cle_conn + '"' + attrs_conn + ">"
            + texte_conn + "</p></div>"
            + texte_form
            + '<p class="secondaire" data-i18n="defaut" data-a="%g" data-b="%g">%s</p>'
            % (PAUSE_DEFAUT, PAUSE_MAX, defaut_texte)
            + '<p class="secondaire"><a href="' + esc(BOX) + '" target="_blank" rel="noopener" '
            'data-i18n="ouvrir">' + tr["ouvrir"] + '</a> \u00b7 '
            '<a href="#" onclick="window.close();return false;" data-i18n="fermer">'
            + tr["fermer"] + '</a> <span data-i18n="rappel">' + tr["rappel"] + "</span></p>"
            "</main><script>" + js + "</script></body></html>\n")


def serveur(etat):
    class Gestion(BaseHTTPRequestHandler):
        timeout = CONN_TIMEOUT
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                corps = ("<!doctype html><html lang=\"fr\"><head><meta charset=\"utf-8\">"
                         "<title>box-exporter</title></head><body><h1>box-exporter %s</h1><ul>"
                         "<li><a href=\"/metrics\">/metrics</a> — métriques Prometheus</li>"
                         "<li><a href=\"/healthz\">/healthz</a> — 200 si le dernier relevé a moins "
                         "de trois intervalles</li></ul></body></html>\n" % VERSION).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
            elif self.path.startswith("/metrics"):
                corps = etat.texte.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            elif self.path.startswith("/healthz"):
                frais = time.time() - etat.dernier < INTERVALLE * 3
                corps = b"ok\n" if frais else b"stale\n"
                self.send_response(200 if frais else 503)
                self.send_header("Content-Type", "text/plain")
            elif PAUSE_ACTIF and self.path.startswith("/box-pause-ui"):
                corps = page_pause(etat).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
            elif PAUSE_ACTIF and self.path.startswith("/pause"):
                # Bouton « visite box » (commutateur) : sans paramètre, un clic met en pause
                # 10 min et un second clic reprend aussitôt ; ?minutes=N force la durée
                # (N=0 = reprendre).
                q = parse_qs(urlparse(self.path).query)
                brut = (q.get("minutes") or [None])[0]
                if brut is None:
                    minutes = etat.pause(0) if etat.en_pause() else etat.pause(PAUSE_DEFAUT)
                else:
                    try:
                        minutes = float(brut)
                    except (TypeError, ValueError):
                        minutes = PAUSE_DEFAUT
                    minutes = etat.pause(minutes)
                if "text/html" in (self.headers.get("Accept") or ""):
                    # Navigation depuis l'iframe du Dashy admin : on revient sur la page d'état.
                    self.send_response(303)
                    self.send_header("Location", "/box-pause-ui")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if minutes > 0:
                    corps = ("pause %g min : aucune requête authentifiée, reprise automatique\n"
                             % minutes).encode()
                else:
                    corps = b"reprise immediate : plus de pause\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
            else:
                corps = b"box-exporter : /, /metrics ou /healthz\n"
                self.send_response(404)
                self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(corps)))
            self.end_headers()
            self.wfile.write(corps)

        def log_message(self, *a):
            pass

    return LimitedServer(("0.0.0.0", PORT), Gestion)


MASQUE_MAC = re.compile(r"\b([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}\b")
MASQUE_TOKEN = re.compile(r'("(?:token|password|secret|passphrase|psk|key|wpa_?psk)"\s*:\s*)"[^"]*"', re.I)


def masquer(objet):
    texte = json.dumps(objet, ensure_ascii=False)
    texte = MASQUE_MAC.sub("xx:xx:xx:xx:xx:xx", texte)
    texte = MASQUE_TOKEN.sub(r'\1"***"', texte)
    return json.loads(texte)


def decouverte(box, sortie):
    """Écrit le JSON de chaque route candidate : le mapping se décide sur du réel."""
    os.makedirs(sortie, exist_ok=True)
    print("login :", "ok" if box.login() else "impossible (le reste sortira sans les routes privées)")
    index = []
    for chemin in CANDIDATS:
        statut, objet = box.get(chemin, authentifie=True)
        nom = re.sub(r"[^a-z0-9]+", "-", chemin.strip("/").lower())[:60]
        entree = {"chemin": chemin, "statut": statut}
        if statut == 200 and objet is not None:
            propre = masquer(objet)
            with open(os.path.join(sortie, nom + ".json"), "w", encoding="utf-8") as f:
                json.dump(propre, f, ensure_ascii=False, indent=1, sort_keys=True)
                f.write("\n")
            entree["fichier"] = nom + ".json"
            entree["cles"] = sorted(propre.keys())[:12] if isinstance(propre, dict) else "(liste)"
        index.append(entree)
        print("  %-3s %s" % (statut, chemin))
    with open(os.path.join(sortie, "_index.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=1)
    print("rapport :", sortie)


def main():
    p = argparse.ArgumentParser(description="Exporteur Prometheus pour Sunrise Connect Box 3")
    p.add_argument("--une-passe", action="store_true", help="un relevé sur stdout puis sortie")
    p.add_argument("--decouverte", action="store_true", help="dump JSON des routes candidates")
    a = p.parse_args()

    box = Box()
    if a.decouverte:
        decouverte(box, os.path.join(DATA, "decouverte"))
        return 0
    if a.une_passe:
        debut = time.time()
        m = releve(box)
        sys.stdout.write(rendre(m, time.time() - debut))
        return 0

    init_tls()
    etat = Etat(box)
    threading.Thread(target=etat.boucle, daemon=True).start()
    print("box-exporter sur :%d · box %s · intervalle %.0f s" % (PORT, BOX, INTERVALLE))
    serveur(etat).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
