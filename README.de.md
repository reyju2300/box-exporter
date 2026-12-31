# box-exporter — Sunrise Connect Box 3 (Prometheus / OpenMetrics)

[English](README.md) · [Français](README.fr.md) · **Deutsch** · [Italiano](README.it.md)

Metrik-Exporter für die **Sunrise Connect Box 3** (DOCSIS-Kabelmodem von Liberty Global,
Firmware `LG-RDK`). Er liefert das **Prometheus-Textformat** (`0.0.4`) — der De-facto-Standard
für Metrik-Endpunkte, dessen Spezifikation als **OpenMetrics** (1.0, inzwischen im
Prometheus-Projekt gepflegt) fortgeführt wird: `/metrics` lässt sich unverändert von **jedem
kompatiblen Collector** lesen — Prometheus, VictoriaMetrics, Grafana Alloy / Mimir,
OpenTelemetry Collector (`prometheus`-Receiver), Vector, Telegraf, der Datadog-Agent… Nichts
im Exporter ist an einen davon gebunden.

**Keine Abhängigkeiten**: nur die Python-3-Standardbibliothek — kein `pip`, kein fremder Client
zu pflegen. Ein Dienst, ein Port: Startseite `/`, `/metrics`, `/healthz` und eine Pausenseite.

> **Hinweis.** **Inoffizielles** Projekt, ohne Verbindung zum Betreiber oder zum Hersteller.
> Die REST-API der Box (`/rest/v1/…`) ist **nicht dokumentiert**: Routen und Antwortformate wurden
> an einem konkreten Modell gemessen (siehe [Kompatibilität](#kompatibilität)). Eine Firmware kann
> Routen, Feldnamen oder Schwellen ändern und den Exporter brechen — das ist das bewusst
> eingegangene Risiko, kein Einzelfehler.

## Was er liest

| Route der Box | Authentifizierung | Inhalt |
|---|---|---|
| `/rest/v1/cablemodem/downstream` | keine | Downstream-Kanäle: Leistung, SNR, RxMER, Frequenz, korrigierte/nicht korrigierte Fehler, Sperrstatus |
| `/rest/v1/cablemodem/upstream` | keine | Upstream-Kanäle: Leistung, Frequenz, T3/T4-Timeouts, Sperrstatus |
| `/rest/v1/cablemodem/serviceflows` | keine | bereitgestellte Raten je Richtung |
| `/rest/v1/cablemodem/eventlog` | keine | Ereignisprotokoll (Neustarts, Synchronisationsfehler, GUI-Anmeldungen) |
| `/rest/v1/system/modemmode` | keine | Modem-Modus (Bridge) |
| `/rest/v1/system/info` | **Login** | Modell, Hardware, Firmware |
| `/rest/v1/cablemodem/state` | **Login** | Uptime, DOCSIS-Zustand, Dienststatus |
| `/rest/v1/network/hosts?connectedOnly=true` | **Login** | bekannte / verbundene Geräte |
| `/rest/v1/user/login` (GET) | **Login** | aufeinanderfolgende Fehlanmeldungen, Sperrdauer |

Ohne Passwort (`BOX_SECRET` fehlt oder ist unlesbar) läuft der Exporter trotzdem: die öffentlichen
Routen werden veröffentlicht, die privaten Serien verschwinden sauber, statt den Scrape zu
brechen.

## HTTP-Antworten des Exporters

| Route | Aufgabe |
|---|---|
| `/` | Startseite: Version und Links |
| `/metrics` | Prometheus-/OpenMetrics-Textformat — liest die letzte im Speicher gehaltene Abfrage erneut, die Box bleibt unberührt |
| `/healthz` | `200 ok`, wenn die letzte Abfrage jünger als `3 × INTERVALLE` ist, sonst `503 stale` |
| `/pause` | **Umschalter**: ohne Parameter schaltet er Pause `BOX_PAUSE_DEFAUT` Min. ↔ Fortsetzung; `?minutes=N` erzwingt die Dauer (Grenze `BOX_PAUSE_MAX`, `N=0` setzt fort) |
| `/box-pause-ui` | Statusseite der Pause (Countdown, Schaltflächen 5 / 10 / 15 Min., Fortsetzen, Link zur Box, in vier Sprachen) |

Die Pause **schließt die Admin-Sitzung auf der Box** (`DELETE /rest/v1/user/<userId>/token/<token>`)
und stellt danach jede authentifizierte Anfrage ein: die Benutzeroberfläche der Box ist wieder für
einen Menschen frei. Die öffentlichen Routen laufen weiter (`box_up` bleibt 1) und der Exporter
verbindet sich zum Ablauf der Zeit von selbst wieder.

![Die Pausenseite, auf Deutsch](captures/pause-ui-de.png)

## Umgebungsvariablen

| Variable | Standard | Aufgabe |
|---|---|---|
| `BOX_URL` | `https://192.168.1.1` | Adresse der Box. HTTPS praktisch Pflicht: das Login-Passwort geht als JSON-POST hinaus |
| `PORT` | `9706` | Port, auf dem der Exporter lauscht |
| `INTERVALLE` | `60` | Zielabstand zwischen zwei Abfragen — die Pause ist `INTERVALLE − Dauer der Abfrage`, also echte 60 s (eine Abfrage dauert 4 bis 14 s) |
| `BOX_SECRET` | `/run/secrets/box_admin` | Datei mit dem Admin-Passwort, einzeilig |
| `DATA` | `/data` | dauerhafter Ordner: angeheftetes Zertifikat (`box-cert.pem`), Ausgaben von `--decouverte` |
| `BOX_PAUSE_DEFAUT` | `10` | Standarddauer der Pause, in Minuten |
| `BOX_PAUSE_MAX` | `15` | Höchstdauer der Pause, in Minuten |
| `BOX_HTTP_TIMEOUT` | `30` | Zeitgrenze je eingehender HTTP-Verbindung (Sekunden) |
| `BOX_PAUSE_ENABLE` | `1` | `0` entfernt `/pause` und `/box-pause-ui` — für einen ohne Proxy exponierten Exporter |
| `BOX_LANGUE` | `en` | Sprache der Pausenseite: `en`, `fr`, `de` oder `it` (die Sprachauswahl der Seite bleibt verfügbar, der Browser merkt sich die Wahl) |

## Veröffentlichte Metriken

- **Verfügbarkeit**: `box_up` (1, wenn nach einem Wiederholungsversuch weniger als zwei öffentliche Routen scheitern), `box_routes_failed` (0 bis 5), `box_route_ok{route}`, `box_scrape_duration_seconds`, `box_last_scrape_timestamp_seconds`, `box_exporter_build_info{version}`
- **Downstream**: `box_downstream_{power_dbmv,snr_db,rxmer_db,frequency_hz,corrected_total,uncorrected_total,locked}{channel,channel_type,modulation}`
- **Upstream**: `box_upstream_{power_dbmv,frequency_hz,t3_timeouts_total,t4_timeouts_total,locked}{channel,channel_type,modulation}`
- **Service Flows**: `box_serviceflow_max_bps{direction}`, `box_serviceflow_count{direction}`
- **Protokoll**: `box_events{type="reboot|sync_failure|t3_timeout|dhcp_warning|firmware_update|login|autre"}`, `box_eventlog_entries{priority="alert|critical|error|warning|notice|autre"}`
- **Modus**: `box_modem_mode`
- **Hinter dem Login**: `box_info{model,hardware,firmware}`, `box_uptime_seconds`, `box_operational`, `box_docsis_info{version,service}`, `box_hosts_known`, `box_hosts_connected`, `box_host_info{ip,mac,hostname,interface}` (auf 64 Geräte begrenzt, nach MAC sortiert), `box_host_rssi_dbm{mac,band}`, `box_host_speed_bps{mac}`, `box_login_failures`, `box_login_lockout_seconds`
- **Pause**: `box_paused` (1 während einer Pause), `box_pause_remaining_seconds`

Konventionen: das Suffix `_total` ist monotonen Zählern vorbehalten (`box_hosts_known`, nicht
`box_hosts_total`); Einheiten stehen im Suffix (`_seconds`, `_hz`, `_bps`, `_db`, `_dbmv`, `_dbm`);
ein Wert, der sich bei jeder Abfrage ändert, ist nie ein Label. `channel_type` (sc_qam / ofdm /
atdma / ofdma) ist das Label, an dem Schwellen filtern — nie eine Kanalnummer, die sich beim
Neustart ändert. Der RxMER der OFDM-Kanäle, den die Firmware in Zehnteln eines dB angibt (410),
wird in dB umgerechnet (41,0), damit er in dieselbe Serie wie die QAM-Kanäle passt.

## Installation

Veröffentlichte Images liegen auf GHCR: `docker pull ghcr.io/reyju2300/box-exporter:1.2.0` (oder `:latest`).
Das Compose-Beispiel unten nutzt es; für einen lokalen Build `image:` durch `build: .` ersetzen.

### Mit Docker Compose

1. Ordner und Geheimnis vorbereiten (das Passwort steht **nie** im Image oder im Compose):

   ```sh
   mkdir -p secrets data
   printf '%s\n' 'admin-passwort-der-box' > secrets/box_admin
   chmod 600 secrets/box_admin
   ```

2. Beispiele kopieren und anpassen:

   ```sh
   cp docker-compose.example.yml docker-compose.yml
   cp .env.example .env
   ```

3. `secrets/box_admin` und `data/` dem Container-Benutzer geben. Compose bindet `secrets: file:`
   als **Bind-Mount** ein: Eigentümer und Rechte des Hosts gelten. Mit `user: "1000:1000"` im
   Compose:

   ```sh
   chown 1000:1000 secrets/box_admin data
   ```

   Eine Datei `root:root 600` ist für den Container unlesbar: der Exporter sagt es in seinen Logs
   ("secret unreadable (permissions)"), statt glauben zu machen, es gäbe kein Login.

4. Starten:

   ```sh
   docker compose up -d
   ```

### Ohne Docker

```sh
BOX_URL=https://192.168.1.1 BOX_SECRET=./secrets/box_admin DATA=./data python3 box_exporter.py
```

### Prometheus und andere kompatible Collectoren

```yaml
scrape_configs:
  - job_name: 'box-exporter'
    scrape_interval: 60s
    static_configs:
      - targets: ['box-exporter:9706']
```

Derselbe Endpunkt funktioniert unverändert aus VictoriaMetrics (`vmagent`), Grafana Alloy
(`prometheus.scrape`), dem OpenTelemetry Collector (`prometheus`-Receiver) oder jedem anderen
Collector, der das Format liest: nur die Adresse `box-exporter:9706` zählt.

## Kommandozeilen-Modi

```sh
box_exporter.py                 # Dienst: Hintergrundschleife + /metrics, /healthz, /pause
box_exporter.py --une-passe     # eine Abfrage auf stdout, dann Ende (Test, cron)
box_exporter.py --decouverte    # Login + JSON-Ausgabe der Kandidatenrouten in $DATA/decouverte
```

`--decouverte` maskiert Geheimnisse und MAC-Adressen vor dem Schreiben: dieses Werkzeug läuft auf
einer Box mit anderer Firmware, um zu sehen, welche Routen es gibt und wie die Antworten aussehen.

## Verhalten — gemessene Notizen

Was der Exporter tut, stammt aus Messungen, nicht aus Annahmen:

- **Nur eine Admin-Sitzung zugleich.** Ein Scrape, das sich bei jedem Durchlauf neu anmeldet, würde
  verhindern, dass die Weboberfläche der Box geöffnet werden kann. Der Exporter hält eine Sitzung,
  verwendet sie wieder und meldet sich nur bei einem `401` neu an.
- **Sperre des Admin-Kontos** nach wiederholten Fehlern: höchstens zwei falsche Passwörter pro
  Stunde, danach eine Stunde Pause (`bloque_jusqua`).
- **`503` beim Login = Sitzung von einem Menschen belegt**, kein falsches Passwort: nichts wird
  gezählt, der Exporter versucht es bei der nächsten Abfrage erneut. Nur ein `401` erhöht den
  Fehlerzähler.
- **Langsamkeit**: eine vollständige Abfrage dauert 4 bis 12 s (eine langsame Route pro Runde,
  zufällig) → daher der 60-s-Abstand und ein `/metrics`, das nur den Speicher neu liest.
- **DOCSIS-Stockung**: das Subsystem `cablemodem` der Firmware friert etwa alle 21 s für 5 bis 6 s
  ein (TCP 0 s, TLS ~0,05 s; `/` und `/system/modemmode` nie betroffen). Daher `TIMEOUT = 20 s`,
  **ein einziger** später Versuch nach 6,5 s (ein sofortiger Versuch fiele wieder in das Fenster)
  und `box_up = 1`, solange **weniger als zwei** öffentliche Routen scheitern.
- **OFDM-Kanäle**: ihre Fehlerzähler und ihre Leistung sind mit QAM-Kanälen nicht vergleichbar
  (Milliarden „korrigierter" Fehler, Leistung bei mehreren hundert dBmV) — über das Label
  `channel_type` von Alarmschwellen auszuschließen.
- **Eine Serie pro Richtung** für Service Flows (mehrere Flüsse bestehen nebeneinander, darunter
  ein Management-Fluss): zwei Stichproben mit denselben Labels lassen Prometheus den ganzen Scrape
  verwerfen.
- **Angeheftetes selbstsigniertes Zertifikat** (Trust on first use): beim ersten Start wird das von
  der Box vorgelegte Zertifikat in `$DATA/box-cert.pem` abgelegt und danach bei jeder Anfrage als
  CA geprüft. Ohne dieses Anheften könnte ein Client im LAN sich während des Login-POST als Box
  ausgeben und das Admin-Passwort abfangen. Ändert sich das Zertifikat (Firmware, Box getauscht),
  scheitern die Abfragen und das Log sagt, `$DATA/box-cert.pem` zu löschen, um das neue zu
  akzeptieren.
- **Prometheus-Maskierung** der Labels (`\`, `\n`, `"`): ein DHCP-Hostname kann keine erfundene
  Metrikzeile bauen. Höchstens 64 eingehende Verbindungen, 30 s Zeitgrenze.

- **Sauberer Stopp**: SIGTERM oder SIGINT schließt die Admin-Sitzung auf der Box vor dem
  Beenden — ein Rebuild lässt den nächsten Container nicht auf 503 warten.

## Sicherheit und Exposition

- `/metrics` enthält das **LAN-Inventar** (IPs, MACs, Hostnames über `box_host_info`): nicht ins
  Internet stellen. Den Exporter in ein eigenes Netz oder hinter einen authentifizierenden Proxy
  legen.
- `/pause` und `/box-pause-ui` sind **nicht authentifiziert**: wer sie erreicht, kann die Erfassung
  bis zu `BOX_PAUSE_MAX` Minuten aussetzen. Schützen (Reverse Proxy), wenn der Exporter nicht in
  einem vertrauenswürdigen Netz steht, oder mit `BOX_PAUSE_ENABLE=0` entfernen.
- Das Passwort geht per HTTPS zur Box; der Exporter schreibt es nie in seine Logs.

## Tests

```sh
python3 tests/test_box_exporter.py
```

29 Tests, ohne Netz (die Box wird durch feste Antworten ersetzt): keine doppelte Serie, Maximum je
Richtung, Kanalsortierung, Kanaltyp und RxMER-Normalisierung, Ereignisfamilien und -prioritäten,
Geräte (MAC-Sortierung, RSSI, Link-Geschwindigkeit), nicht erreichbare Box, fehlendes Login, `401`
ohne Wiederholung, DOCSIS-Stockung, Schwelle von zwei Routen, privater Teil, Label-Maskierung,
`--decouverte`-Maskierung, Pause (Token freigegeben, Grenze, Umschalter, Statusseite, echtes
`DELETE` der Sitzung), `503` gegen `401`, Startseite, abschaltbare Pause, vier Sprachen der
Pausenseite.

## Kompatibilität

Gemessen und getestet auf:

| Modell | Firmware | Datum |
|---|---|---|
| `F3896LG` | `LG-RDK_14.12.3-2603.5` | Dezember 2026 |

Andere Firmware, anderes Modell: öffne ein Issue mit der Ausgabe von `--decouverte` (sie ist bereits
maskiert), um es hier aufzunehmen.

## Mitwirken

- Andere Firmware oder andere Box: öffne ein Issue mit der Ausgabe von `--decouverte` (bereits
  maskiert) und dem genauen Modell.
- Ein Fix: `python3 tests/test_box_exporter.py` muss grün bleiben, und jedes neue Verhalten kommt
  mit seinem Test. Der Code bleibt ohne externe Abhängigkeiten (Standardbibliothek).

## Lizenz

[MIT](LICENSE).
