# Journal des versions

## Non publié

- Documentation : `/metrics` présenté comme le format texte d'exposition Prometheus — le
  standard de fait, poursuivi sous le nom OpenMetrics — lisible tel quel par tout
  collecteur compatible (Prometheus, VictoriaMetrics, Grafana Alloy, OpenTelemetry
  Collector, Vector, Telegraf…).

## 1.2.0 — 31 décembre 2026

Première version publiée.

- Métriques DOCSIS par canal (`power`, `snr`, `rxmer`, `frequency`, erreurs corrigées / non
  corrigées, verrouillage) avec les étiquettes `channel_type` (sc_qam / ofdm / atdma / ofdma) et
  `modulation` ; RxMER OFDM ramené en dB.
- Journal de la box par famille (`box_events`) et par priorité (`box_eventlog_entries`).
- Appareils du LAN (`box_host_info`, `box_hosts_known`, `box_hosts_connected`), RSSI Wi-Fi
  (`box_host_rssi_dbm`) et débit de lien (`box_host_speed_bps`).
- Firmware, uptime, état DOCSIS, mode modem, débits provisionnés, données de login.
- Pause « visite box » (`/pause`, `/box-pause-ui`), désactivable par `BOX_PAUSE_ENABLE=0`.
- Certificat de la box épinglé (trust-on-first-use), session unique réutilisée, 503 « session
  occupée » distinct d'un échec de mot de passe, reprise après le hoquet DOCSIS du firmware.
- `/`, `/metrics`, `/healthz`, `box_exporter_build_info{version}` ; `HEALTHCHECK` dans l'image.
- 26 tests sans réseau.
