# box-exporter — Sunrise Connect Box 3 (Prometheus / OpenMetrics)

**English** · [Français](README.fr.md) · [Deutsch](README.de.md) · [Italiano](README.it.md)

Metrics exporter for the **Sunrise Connect Box 3** (Liberty Global DOCSIS cable modem,
firmware `LG-RDK`). It serves the **Prometheus text exposition format** (`0.0.4`) — the
de-facto standard for metrics endpoints, carried on as the **OpenMetrics** specification
(1.0, now maintained inside the Prometheus project) — so `/metrics` can be read as is by
**any compatible collector**: Prometheus, VictoriaMetrics, Grafana Alloy / Mimir,
OpenTelemetry Collector (`prometheus` receiver), Vector, Telegraf, the Datadog agent…
Nothing in the exporter is tied to one of them.

**Zero dependencies**: Python 3 standard library only — no `pip`, no third-party client to
track. One service, one port: landing page `/`, `/metrics`, `/healthz`, and a pause page.

> **Disclaimer.** **Unofficial** project, with no link to the operator or the manufacturer.
> The box's REST API (`/rest/v1/…`) is **undocumented**: routes and response formats were
> measured on one specific model (see [Compatibility](#compatibility)). A firmware update can
> change routes, field names or thresholds and break the exporter — that is the accepted risk,
> not an isolated bug.

## What it reads

| Box route | Authentication | Content |
|---|---|---|
| `/rest/v1/cablemodem/downstream` | none | downstream channels: power, SNR, RxMER, frequency, corrected/uncorrected errors, lock state |
| `/rest/v1/cablemodem/upstream` | none | upstream channels: power, frequency, T3/T4 timeouts, lock state |
| `/rest/v1/cablemodem/serviceflows` | none | provisioned rates per direction |
| `/rest/v1/cablemodem/eventlog` | none | event log (restarts, sync failures, GUI logins) |
| `/rest/v1/system/modemmode` | none | modem mode (bridge) |
| `/rest/v1/system/info` | **login** | model, hardware, firmware |
| `/rest/v1/cablemodem/state` | **login** | uptime, DOCSIS state, service status |
| `/rest/v1/network/hosts?connectedOnly=true` | **login** | known / connected hosts |
| `/rest/v1/user/login` (GET) | **login** | consecutive login failures, lockout duration |

Without a password (`BOX_SECRET` missing or unreadable) the exporter still runs: public routes
are published, private series disappear cleanly instead of breaking the scrape.

## Exporter HTTP responses

| Route | Role |
|---|---|
| `/` | landing page: version and links |
| `/metrics` | Prometheus / OpenMetrics text exposition — re-reads the last poll kept in memory, does not touch the box |
| `/healthz` | `200 ok` if the last poll is younger than `3 × INTERVALLE`, otherwise `503 stale` |
| `/pause` | **toggle**: with no parameter, switches pause for `BOX_PAUSE_DEFAUT` min ↔ resume; `?minutes=N` forces the duration (ceiling `BOX_PAUSE_MAX`, `N=0` resumes) |
| `/box-pause-ui` | pause status page (countdown, 5 / 10 / 15 min buttons, resume, link to the box, in four languages) |

The pause **closes the admin session on the box side** (`DELETE /rest/v1/user/<userId>/token/<token>`)
then suspends every authenticated request: the box UI is free for a human again. Public routes
keep flowing (`box_up` stays 1) and the exporter reconnects on its own when time is up.

![The pause page, in English](captures/pause-ui-en.png)

## Environment variables

| Variable | Default | Role |
|---|---|---|
| `BOX_URL` | `https://192.168.1.1` | box address. HTTPS in practice: the login password is sent as a JSON POST |
| `PORT` | `9706` | exporter listen port |
| `INTERVALLE` | `60` | target period between two polls — the sleep is `INTERVALLE − poll duration`, so 60 s for real (a poll takes 4 to 14 s) |
| `BOX_SECRET` | `/run/secrets/box_admin` | file holding the admin password, on one line |
| `DATA` | `/data` | persistent folder: pinned certificate (`box-cert.pem`), `--decouverte` output |
| `BOX_PAUSE_DEFAUT` | `10` | default pause duration, in minutes |
| `BOX_PAUSE_MAX` | `15` | pause ceiling, in minutes |
| `BOX_HTTP_TIMEOUT` | `30` | timeout per incoming HTTP connection (seconds) |
| `BOX_PAUSE_ENABLE` | `1` | `0` removes `/pause` and `/box-pause-ui` — for an exporter exposed without an authenticating proxy |
| `BOX_LANGUE` | `en` | language served by the pause page: `en`, `fr`, `de` or `it` (the page's own selector stays available, the choice is remembered by the browser) |

## Metrics exposed

- **Availability**: `box_up` (1 if fewer than two public routes fail after retry),
  `box_routes_failed` (0 to 5), `box_route_ok{route}`, `box_scrape_duration_seconds`,
  `box_last_scrape_timestamp_seconds`, `box_exporter_build_info{version}`
- **Downstream**: `box_downstream_{power_dbmv,snr_db,rxmer_db,frequency_hz,corrected_total,uncorrected_total,locked}{channel,channel_type,modulation}`
- **Upstream**: `box_upstream_{power_dbmv,frequency_hz,t3_timeouts_total,t4_timeouts_total,locked}{channel,channel_type,modulation}`
- **Service flows**: `box_serviceflow_max_bps{direction}`, `box_serviceflow_count{direction}`
- **Event log**: `box_events{type="reboot|sync_failure|t3_timeout|dhcp_warning|firmware_update|login|autre"}`,
  `box_eventlog_entries{priority="alert|critical|error|warning|notice|autre"}`
- **Mode**: `box_modem_mode`
- **Behind login**: `box_info{model,hardware,firmware}`, `box_uptime_seconds`, `box_operational`,
  `box_docsis_info{version,service}`, `box_hosts_known`, `box_hosts_connected`,
  `box_host_info{ip,mac,hostname,interface}` (capped at 64 devices, sorted by MAC),
  `box_host_rssi_dbm{mac,band}`, `box_host_speed_bps{mac}`,
  `box_login_failures`, `box_login_lockout_seconds`
- **Pause**: `box_paused` (1 during a pause), `box_pause_remaining_seconds`

Conventions: the `_total` suffix is reserved for monotonic counters (`box_hosts_known`, not
`box_hosts_total`); units are suffixes (`_seconds`, `_hz`, `_bps`, `_db`, `_dbmv`, `_dbm`); a value
that changes on every poll is never a label. `channel_type` (sc_qam / ofdm / atdma / ofdma) is
the label to filter thresholds on — never a channel number, which changes on restart. The RxMER of
OFDM channels, which the firmware gives in tenths of a dB (410), is converted to dB (41.0) so that
it fits in the same series as QAM channels.

## Installation

Published images live on GHCR: `docker pull ghcr.io/reyju2300/box-exporter:1.2.0` (or `:latest`).
The compose example below uses it; replace `image:` by `build: .` to build locally instead.

### With Docker Compose

1. Prepare the folders and the secret (the password is **never** in the image or the compose file):

   ```sh
   mkdir -p secrets data
   printf '%s\n' 'box-admin-password' > secrets/box_admin
   chmod 600 secrets/box_admin
   ```

2. Copy the examples and adjust:

   ```sh
   cp docker-compose.example.yml docker-compose.yml
   cp .env.example .env
   ```

3. Give `secrets/box_admin` and `data/` to the container user. Compose mounts a `secrets: file:`
   as a **bind mount**: the host owner and mode apply. With `user: "1000:1000"` in the compose
   file:

   ```sh
   chown 1000:1000 secrets/box_admin data
   ```

   A `root:root 600` file is unreadable for the container: the exporter says so in its logs
   ("secret unreadable (permissions)") instead of making you believe there is no login.

4. Start:

   ```sh
   docker compose up -d
   ```

### Without Docker

```sh
BOX_URL=https://192.168.1.1 BOX_SECRET=./secrets/box_admin DATA=./data python3 box_exporter.py
```

### Prometheus and other compatible collectors

```yaml
scrape_configs:
  - job_name: 'box-exporter'
    scrape_interval: 60s
    static_configs:
      - targets: ['box-exporter:9706']
```

The same endpoint works unchanged from VictoriaMetrics (`vmagent`), Grafana Alloy
(`prometheus.scrape`), the OpenTelemetry Collector (`prometheus` receiver) or any other
collector that reads the format: only the address `box-exporter:9706` matters.

## Command-line modes

```sh
box_exporter.py                 # service: background loop + /metrics, /healthz, /pause
box_exporter.py --une-passe     # one poll on stdout, then exit (test, cron)
box_exporter.py --decouverte    # login + JSON dump of candidate routes into $DATA/decouverte
```

`--decouverte` masks secrets and MAC addresses before writing: that is the tool to run on a box
with another firmware to see which routes exist and what the responses look like.

## Behaviour — measured notes

What the exporter does comes from measurements, not assumptions:

- **A single admin session at a time.** A scrape reconnecting on every pass would prevent the
  box's web UI from opening. The exporter keeps one session, reuses it, and reconnects only on a
  `401`.
- **Admin account lockout** after repeated failures: two wrong passwords per hour at most, then
  a one-hour back-off (`bloque_jusqua`).
- **`503` on login = session busy with a human**, not a wrong password: nothing is counted, the
  exporter retries on the next poll. Only a `401` increments the failure counter.
- **Slowness**: a full poll takes 4 to 12 s (one slow route per cycle, at random) → hence the
  60 s interval and a `/metrics` that only re-reads memory.
- **DOCSIS hiccup**: the firmware's `cablemodem` subsystem freezes for 5 to 6 s about every 21 s
  (TCP 0 s, TLS ~0.05 s; `/` and `/system/modemmode` never affected). Hence `TIMEOUT = 20 s`, a
  **single** late retry after 6.5 s (retrying at once would fall back into the window), and
  `box_up = 1` as long as **fewer than two** public routes fail.
- **OFDM channels**: their error counters and power are not comparable to QAM channels (billions
  of "corrected" errors, power at several hundred dBmV) — exclude them from alert thresholds via
  the `channel_type` label.
- **One series per direction** for service flows (several flows coexist, including a management
  flow): two samples with the same labels make Prometheus reject the whole scrape.
- **Pinned self-signed certificate** (trust-on-first-use): on first start, the certificate
  presented by the box is kept in `$DATA/box-cert.pem`, then verified as a CA on every request.
  Without that pin, a LAN client could impersonate the box during the login POST and capture the
  admin password. If the certificate changes (firmware, box replaced), polls fail and the log says
  to delete `$DATA/box-cert.pem` to accept the new one.
- **Prometheus escaping** of labels (`\`, `\n`, `"`): a DHCP hostname cannot forge a metric line.
  At most 64 incoming connections, 30 s timeout.

- **Clean stop**: SIGTERM or SIGINT closes the admin session on the box before exiting — a
  container rebuild does not leave the next one waiting on 503.

## Security and exposure

- `/metrics` contains the **LAN inventory** (IPs, MACs, hostnames via `box_host_info`): do not
  expose it to the Internet. Put the exporter on a dedicated network or behind an authenticating
  proxy.
- `/pause` and `/box-pause-ui` are **not authenticated**: anyone who can reach them can suspend
  collection for up to `BOX_PAUSE_MAX` minutes. Protect them (reverse proxy) if the exporter is
  not on a trusted network, or remove them with `BOX_PAUSE_ENABLE=0`.
- The password travels over HTTPS to the box; the exporter never writes it to its logs.

## Tests

```sh
python3 tests/test_box_exporter.py
```

29 tests, no network (the box is replaced by frozen responses): no duplicate series, maximum per
direction, channel ordering, channel type and RxMER normalisation, event families and priorities,
hosts (MAC ordering, RSSI, link speed), unreachable box, missing login, `401` without retry, DOCSIS
hiccup, two-route threshold, private part, label escaping, `--decouverte` masking, pause (token
released, bound, toggle, status page, real session `DELETE`), `503` vs `401`, landing page,
disableable pause, four page languages.

## Compatibility

Measured and tested on:

| Model | Firmware | Date |
|---|---|---|
| `F3896LG` | `LG-RDK_14.12.3-2603.5` | December 2026 |

Another firmware, another model: open an issue with the output of `--decouverte` (already masked)
to add it here.

## Contributing

- Another firmware or another box: open an issue with the output of `--decouverte` (already
  masked) and the exact model.
- A fix: `python3 tests/test_box_exporter.py` must stay green, and any new behaviour comes with
  its test. The code stays free of external dependencies (standard library).

## License

[MIT](LICENSE).
