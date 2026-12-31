# box-exporter — Sunrise Connect Box 3 (Prometheus / OpenMetrics)

[English](README.md) · [Français](README.fr.md) · [Deutsch](README.de.md) · **Italiano**

Exporter di metriche per la **Sunrise Connect Box 3** (modem via cavo DOCSIS di Liberty Global,
firmware `LG-RDK`). Pubblica il **formato testuale Prometheus** (`0.0.4`) — lo standard de
facto dei punti metriche, la cui specifica continua come **OpenMetrics** (1.0, oggi mantenuta
nel progetto Prometheus): `/metrics` si legge così com'è con **qualsiasi collector
compatibile** — Prometheus, VictoriaMetrics, Grafana Alloy / Mimir, OpenTelemetry Collector
(receiver `prometheus`), Vector, Telegraf, l'agente Datadog… Nulla nell'exporter è legato a
uno di essi.

**Zero dipendenze**: solo la libreria standard di Python 3 — niente `pip`, nessun client di terzi
da seguire. Un servizio, una porta: pagina iniziale `/`, `/metrics`, `/healthz` e una pagina di
pausa.

> **Avvertenza.** Progetto **non ufficiale**, senza legame con l'operatore né con il produttore.
> L'API REST della box (`/rest/v1/…`) **non è documentata**: rotte e formati delle risposte sono
> stati rilevati su un modello preciso (vedi [Compatibilità](#compatibilità)). Un firmware può
> cambiare rotte, nomi dei campi o soglie e rompere l'exporter — è il rischio accettato, non un
> bug isolato.

## Cosa legge

| Rotta della box | Autenticazione | Contenuto |
|---|---|---|
| `/rest/v1/cablemodem/downstream` | nessuna | canali discendenti: potenza, SNR, RxMER, frequenza, errori corretti/non corretti, blocco |
| `/rest/v1/cablemodem/upstream` | nessuna | canali ascendenti: potenza, frequenza, timeout T3/T4, blocco |
| `/rest/v1/cablemodem/serviceflows` | nessuna | velocità fornite per direzione |
| `/rest/v1/cablemodem/eventlog` | nessuna | registro eventi (riavvii, errori di sincronizzazione, accessi alla GUI) |
| `/rest/v1/system/modemmode` | nessuna | modalità modem (bridge) |
| `/rest/v1/system/info` | **login** | modello, hardware, firmware |
| `/rest/v1/cablemodem/state` | **login** | uptime, stato DOCSIS, stato del servizio |
| `/rest/v1/network/hosts?connectedOnly=true` | **login** | dispositivi conosciuti / collegati |
| `/rest/v1/user/login` (GET) | **login** | accessi falliti consecutivi, durata del blocco |

Senza password (`BOX_SECRET` assente o illeggibile) l'exporter gira comunque: le rotte pubbliche
escono, le serie private scompaiono in modo pulito invece di rompere lo scrape.

## Risposte HTTP dell'exporter

| Rotta | Ruolo |
|---|---|
| `/` | pagina iniziale: versione e link |
| `/metrics` | esposizione testuale Prometheus / OpenMetrics — rilegge l'ultimo rilevamento tenuto in memoria, non tocca la box |
| `/healthz` | `200 ok` se l'ultimo rilevamento ha meno di `3 × INTERVALLE`, altrimenti `503 stale` |
| `/pause` | **interruttore**: senza parametro alterna pausa `BOX_PAUSE_DEFAUT` min ↔ ripresa; `?minutes=N` impone la durata (massimo `BOX_PAUSE_MAX`, `N=0` riprende) |
| `/box-pause-ui` | pagina di stato della pausa (conto alla rovescia, pulsanti 5 / 10 / 15 min, ripresa, link alla box, in quattro lingue) |

La pausa **chiude la sessione di amministrazione sulla box** (`DELETE /rest/v1/user/<userId>/token/<token>`)
poi sospende ogni richiesta autenticata: l'interfaccia della box torna libera per una persona. Le
rotte pubbliche continuano (`box_up` resta 1) e l'exporter si riconnette da solo alla scadenza.

![La pagina di pausa, in italiano](captures/pause-ui-it.png)

## Variabili d'ambiente

| Variabile | Predefinito | Ruolo |
|---|---|---|
| `BOX_URL` | `https://192.168.1.1` | indirizzo della box. HTTPS obbligatorio in pratica: la password del login viene inviata in POST JSON |
| `PORT` | `9706` | porta di ascolto dell'exporter |
| `INTERVALLE` | `60` | periodo mirato tra due rilevamenti — la pausa vale `INTERVALLE − durata del rilevamento`, quindi 60 s reali (un rilevamento dura 4 a 14 s) |
| `BOX_SECRET` | `/run/secrets/box_admin` | file con la password di amministrazione, su una sola riga |
| `DATA` | `/data` | cartella persistente: certificato bloccato (`box-cert.pem`), uscite di `--decouverte` |
| `BOX_PAUSE_DEFAUT` | `10` | durata predefinita della pausa, in minuti |
| `BOX_PAUSE_MAX` | `15` | durata massima della pausa, in minuti |
| `BOX_HTTP_TIMEOUT` | `30` | tempo massimo per connessione HTTP in arrivo (secondi) |
| `BOX_PAUSE_ENABLE` | `1` | `0` rimuove `/pause` e `/box-pause-ui` — per un exporter esposto senza proxy di autenticazione |
| `BOX_LANGUE` | `en` | lingua servita dalla pagina di pausa: `en`, `fr`, `de` o `it` (il selettore della pagina resta disponibile, scelta memorizzata dal browser) |

## Metriche esposte

- **Disponibilità**: `box_up` (1 se meno di due rotte pubbliche falliscono dopo il nuovo tentativo), `box_routes_failed` (0 a 5), `box_route_ok{route}`, `box_scrape_duration_seconds`, `box_last_scrape_timestamp_seconds`, `box_exporter_build_info{version}`
- **Discendente**: `box_downstream_{power_dbmv,snr_db,rxmer_db,frequency_hz,corrected_total,uncorrected_total,locked}{channel,channel_type,modulation}`
- **Ascendente**: `box_upstream_{power_dbmv,frequency_hz,t3_timeouts_total,t4_timeouts_total,locked}{channel,channel_type,modulation}`
- **Service flow**: `box_serviceflow_max_bps{direction}`, `box_serviceflow_count{direction}`
- **Registro**: `box_events{type="reboot|sync_failure|t3_timeout|dhcp_warning|firmware_update|login|autre"}`, `box_eventlog_entries{priority="alert|critical|error|warning|notice|autre"}`
- **Modalità**: `box_modem_mode`
- **Dietro login**: `box_info{model,hardware,firmware}`, `box_uptime_seconds`, `box_operational`, `box_docsis_info{version,service}`, `box_hosts_known`, `box_hosts_connected`, `box_host_info{ip,mac,hostname,interface}` (limitato a 64 dispositivi, ordinato per MAC), `box_host_rssi_dbm{mac,band}`, `box_host_speed_bps{mac}`, `box_login_failures`, `box_login_lockout_seconds`
- **Pausa**: `box_paused` (1 durante una pausa), `box_pause_remaining_seconds`

Convenzioni: il suffisso `_total` è riservato ai contatori monotoni (`box_hosts_known`, non
`box_hosts_total`); le unità stanno nel suffisso (`_seconds`, `_hz`, `_bps`, `_db`, `_dbmv`, `_dbm`);
un valore che cambia a ogni rilevamento non è mai un'etichetta. `channel_type` (sc_qam / ofdm /
atdma / ofdma) è l'etichetta su cui filtrare le soglie — mai un numero di canale, che cambia al
riavvio. L'RxMER dei canali OFDM, che il firmware dà in decimi di dB (410), viene riportato in dB
(41,0) per stare nella stessa serie dei canali QAM.

## Installazione

Le immagini pubblicate sono su GHCR: `docker pull ghcr.io/reyju2300/box-exporter:1.2.0` (o `:latest`).
L'esempio Compose qui sotto la usa; sostituisci `image:` con `build: .` per costruire in locale.

### Con Docker Compose

1. Preparare le cartelle e il segreto (la password non è **mai** nell'immagine né nel compose):

   ```sh
   mkdir -p secrets data
   printf '%s\n' 'password-amministrazione-della-box' > secrets/box_admin
   chmod 600 secrets/box_admin
   ```

2. Copiare gli esempi e adattare:

   ```sh
   cp docker-compose.example.yml docker-compose.yml
   cp .env.example .env
   ```

3. Dare `secrets/box_admin` e `data/` all'utente del contenitore. Compose monta `secrets: file:`
   come **bind mount**: valgono proprietario e permessi dell'host. Con `user: "1000:1000"` nel
   compose:

   ```sh
   chown 1000:1000 secrets/box_admin data
   ```

   Un file `root:root 600` è illeggibile per il contenitore: l'exporter lo dice nei suoi log
   ("secret unreadable (permissions)") invece di far credere che non ci sia login.

4. Avviare:

   ```sh
   docker compose up -d
   ```

### Senza Docker

```sh
BOX_URL=https://192.168.1.1 BOX_SECRET=./secrets/box_admin DATA=./data python3 box_exporter.py
```

### Prometheus e altri collector compatibili

```yaml
scrape_configs:
  - job_name: 'box-exporter'
    scrape_interval: 60s
    static_configs:
      - targets: ['box-exporter:9706']
```

Lo stesso endpoint funziona così com'è da VictoriaMetrics (`vmagent`), Grafana Alloy
(`prometheus.scrape`), l'OpenTelemetry Collector (receiver `prometheus`) o qualsiasi altro
collector che legge il formato: conta solo l'indirizzo `box-exporter:9706`.

## Modalità a riga di comando

```sh
box_exporter.py                 # servizio: ciclo in background + /metrics, /healthz, /pause
box_exporter.py --une-passe     # un rilevamento su stdout, poi esce (test, cron)
box_exporter.py --decouverte    # login + dump JSON delle rotte candidate in $DATA/decouverte
```

`--decouverte` maschera segreti e indirizzi MAC prima di scrivere: è lo strumento da lanciare su
una box con un altro firmware per vedere quali rotte esistono e come sono fatte le risposte.

## Comportamento — note misurate

Quello che l'exporter fa viene da misure, non da supposizioni:

- **Una sola sessione di amministrazione alla volta.** Uno scrape che si riconnettesse a ogni
  passaggio impedirebbe di aprire l'interfaccia web della box. L'exporter tiene una sessione, la
  riusa e si riconnette solo su un `401`.
- **Blocco dell'account admin** dopo errori ripetuti: al massimo due password sbagliate all'ora,
  poi un'ora di attesa (`bloque_jusqua`).
- **`503` al login = sessione occupata da una persona**, non una password sbagliata: nulla viene
  contato, l'exporter riprova al rilevamento successivo. Solo un `401` incrementa il contatore degli
  errori.
- **Lentezza**: un rilevamento completo richiede 4 a 12 s (una rotta lenta per ciclo, a caso) →
  da qui l'intervallo di 60 s e un `/metrics` che rilegge solo la memoria.
- **Singhiozzo DOCSIS**: il sottosistema `cablemodem` del firmware si blocca per 5 a 6 s ogni ~21 s
  (TCP 0 s, TLS ~0,05 s; `/` e `/system/modemmode` mai toccati). Da qui `TIMEOUT = 20 s`, un
  **unico** nuovo tentativo tardivo dopo 6,5 s (riprovare subito ricadrebbe nella finestra), e
  `box_up = 1` finché falliscono **meno di due** rotte pubbliche.
- **Canali OFDM**: i loro contatori di errori e la loro potenza non sono confrontabili con i canali
  QAM (miliardi di errori "corretti", potenza a diverse centinaia di dBmV) — da escludere dalle
  soglie di allarme, tramite l'etichetta `channel_type`.
- **Una serie per direzione** per i service flow (più flussi coesistono, tra cui un flusso di
  gestione): due campioni con le stesse etichette fanno rifiutare l'intero scrape a Prometheus.
- **Certificato auto-firmato bloccato** (trust-on-first-use): al primo avvio il certificato
  presentato dalla box viene salvato in `$DATA/box-cert.pem`, poi verificato come CA a ogni
  richiesta. Senza questo blocco, un client della LAN potrebbe spacciarsi per la box durante il
  POST di login e catturare la password di amministrazione. Se il certificato cambia (firmware, box
  sostituita), i rilevamenti falliscono e il log dice di eliminare `$DATA/box-cert.pem` per
  accettarlo di nuovo.
- **Escape Prometheus** delle etichette (`\`, `\n`, `"`): un hostname DHCP non può fabbricare una
  falsa riga di metrica. Al massimo 64 connessioni in arrivo, timeout 30 s.

- **Arresto pulito**: SIGTERM o SIGINT chiude la sessione di amministrazione sulla box prima di
  uscire — un rebuild non lascia il contenitore successivo in attesa di un 503.

## Sicurezza ed esposizione

- `/metrics` contiene l'**inventario della LAN** (IP, MAC, hostname tramite `box_host_info`): non
  esporlo su Internet. Metti l'exporter in una rete dedicata o dietro un proxy di autenticazione.
- `/pause` e `/box-pause-ui` non sono **autenticati**: chiunque li raggiunga può sospendere la
  raccolta fino a `BOX_PAUSE_MAX` minuti. Proteggili (reverse proxy) se l'exporter non è su una rete
  fidata, o rimuovili con `BOX_PAUSE_ENABLE=0`.
- La password viaggia in HTTPS verso la box; l'exporter non la scrive mai nei suoi log.

## Test

```sh
python3 tests/test_box_exporter.py
```

29 test, senza rete (la box è sostituita da risposte fisse): nessuna serie duplicata, massimo per
direzione, ordine dei canali, tipo di canale e normalizzazione dell'RxMER, famiglie e priorità degli
eventi, dispositivi (ordine per MAC, RSSI, velocità del link), box irraggiungibile, login assente,
`401` senza nuovo tentativo, singhiozzo DOCSIS, soglia di due rotte, parte privata, escape delle
etichette, mascheramento di `--decouverte`, pausa (token rilasciato, limite, interruttore, pagina di
stato, `DELETE` reale della sessione), `503` contro `401`, pagina iniziale, pausa disattivabile,
quattro lingue della pagina di pausa.

## Compatibilità

Rilevato e testato su:

| Modello | Firmware | Data |
|---|---|---|
| `F3896LG` | `LG-RDK_14.12.3-2603.5` | dicembre 2026 |

Un altro firmware, un altro modello: apri una issue con l'uscita di `--decouverte` (è già mascherata)
per aggiungerlo qui.

## Contribuire

- Un altro firmware o un'altra box: apri una issue con l'uscita di `--decouverte` (già mascherata) e
  il modello esatto.
- Una correzione: `python3 tests/test_box_exporter.py` deve restare verde, e ogni nuovo
  comportamento arriva con il suo test. Il codice resta senza dipendenze esterne (libreria
  standard).

## Licenza

[MIT](LICENSE).
