# Changelog

## Unreleased

- Docs: `/metrics` is described as serving the Prometheus text exposition format (the de-facto
  standard, carried on as OpenMetrics) and as readable by any compatible collector —
  Prometheus, VictoriaMetrics, Grafana Alloy / Mimir, OpenTelemetry Collector, Vector,
  Telegraf, the Datadog agent. README in four languages, module docstring, `--help` and the
  landing-page link; no behaviour change.

## 1.2.0 — 31 December 2026

First public release.

- DOCSIS metrics per channel (`power`, `snr`, `rxmer`, `frequency`, corrected / uncorrected
  errors, lock state) with the `channel_type` (sc_qam / ofdm / atdma / ofdma) and `modulation`
  labels; OFDM RxMER converted to dB.
- Box log by family (`box_events`) and by priority (`box_eventlog_entries`).
- LAN devices (`box_host_info`, `box_hosts_known`, `box_hosts_connected`), Wi-Fi RSSI
  (`box_host_rssi_dbm`) and link speed (`box_host_speed_bps`).
- Firmware, uptime, DOCSIS state, modem mode, provisioned rates, login data.
- "Visit the box" pause (`/pause`, `/box-pause-ui`), disableable with `BOX_PAUSE_ENABLE=0`;
  status page in four languages (English by default, `fr` / `de` / `it` through `BOX_LANGUE`),
  the browser remembers the choice.
- Box certificate pinned (trust-on-first-use), single session reused, 503 "session busy" kept
  apart from a wrong password, retry after the firmware's DOCSIS hiccup.
- `/`, `/metrics`, `/healthz`, `box_exporter_build_info{version}`; `HEALTHCHECK` in the image.
- 29 tests, no network; SIGTERM (docker stop) releases the admin session on the box before exit.
- Published image on GHCR: `ghcr.io/reyju2300/box-exporter:1.2.0` and `:latest` (built by the
  `image` workflow on the `v*` tag).
- Runtime image on `python:3.14-slim`, Debian updates applied at build, pip removed from the
  image (grype triage of 2026-12-31: 21 fixable advisories on 261, none High or Critical).
