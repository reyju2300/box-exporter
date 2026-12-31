# box-exporter — Sunrise Connect Box 3 (Prometheus / OpenMetrics)

[English](README.md) · **Français** · [Deutsch](README.de.md) · [Italiano](README.it.md)

Exporteur de métriques pour la **Sunrise Connect Box 3** (modem câble DOCSIS de Liberty Global,
firmware `LG-RDK`). Il publie le **format texte d'exposition Prometheus** (`0.0.4`) — le
standard de fait des points de métriques, dont la spécification se poursuit sous le nom
**OpenMetrics** (1.0, désormais portée dans le projet Prometheus) : `/metrics` est lisible tel
quel par **tout collecteur compatible** — Prometheus, VictoriaMetrics, Grafana Alloy / Mimir,
OpenTelemetry Collector (récepteur `prometheus`), Vector, Telegraf, l'agent Datadog… Rien
dans l'exporteur n'est lié à l'un d'eux.

**Zéro dépendance** : bibliothèque standard Python 3 uniquement — pas de `pip`, pas de client
tiers à suivre. Un service, un port : la page d'accueil `/`, `/metrics`, `/healthz`, et une page de pause.

> **Avertissement.** Projet **non officiel**, sans lien avec l'opérateur ni le fabricant.
> L'API REST de la box (`/rest/v1/…`) n'est **pas documentée** : routes et formats de réponse
> ont été relevés sur un modèle précis (voir [Compatibilité](#compatibilité)). Un firmware peut
> changer les routes, les noms de champs ou les seuils et casser l'exporteur — c'est le risque
> assumé, pas un bug isolé.

## Ce qu'il lit

| Route de la box | Authentification | Contenu |
|---|---|---|
| `/rest/v1/cablemodem/downstream` | aucune | canaux descendants : puissance, SNR, RxMER, fréquence, erreurs corrigées/non corrigées, verrouillage |
| `/rest/v1/cablemodem/upstream` | aucune | canaux montants : puissance, fréquence, timeouts T3/T4, verrouillage |
| `/rest/v1/cablemodem/serviceflows` | aucune | débits provisionnés par direction |
| `/rest/v1/cablemodem/eventlog` | aucune | journal (redémarrages, échecs de synchro, connexions GUI) |
| `/rest/v1/system/modemmode` | aucune | mode modem (bridge) |
| `/rest/v1/system/info` | **login** | modèle, matériel, firmware |
| `/rest/v1/cablemodem/state` | **login** | uptime, état DOCSIS, statut du service |
| `/rest/v1/network/hosts?connectedOnly=true` | **login** | appareils connus / connectés |
| `/rest/v1/user/login` (GET) | **login** | échecs de connexion contigus, durée de verrouillage |

Sans mot de passe (`BOX_SECRET` absent ou illisible), l'exporteur tourne quand même : les routes
publiques sortent, les séries privées disparaissent proprement au lieu de casser le scrape.

## Réponses HTTP de l'exporteur

| Route | Rôle |
|---|---|
| `/` | page d'accueil : version et liens |
| `/metrics` | exposition texte Prometheus / OpenMetrics — relit le dernier relevé gardé en mémoire, ne touche pas la box |
| `/healthz` | `200 ok` si le dernier relevé date de moins de `3 × INTERVALLE`, sinon `503 stale` |
| `/pause` | **commutateur** : sans paramètre, bascule pause `BOX_PAUSE_DEFAUT` min ↔ reprise ; `?minutes=N` force la durée (plafond `BOX_PAUSE_MAX`, `N=0` reprend) |
| `/box-pause-ui` | page d'état de la pause (décompte, boutons 5 / 10 / 15 min, reprise, lien vers la box, en quatre langues) |

La pause **ferme la session d'administration côté box** (`DELETE /rest/v1/user/<userId>/token/<jeton>`)
puis suspend toute requête authentifiée : l'interface de la box redevient libre pour un humain.
Les routes publiques continuent (`box_up` reste à 1) et l'exporteur se reconnecte seul à l'échéance.

![Page de pause, en français](captures/pause-ui-fr.png)

## Variables d'environnement

| Variable | Défaut | Rôle |
|---|---|---|
| `BOX_URL` | `https://192.168.1.1` | adresse de la box. HTTPS obligatoire en pratique : le mot de passe du login est en POST JSON |
| `PORT` | `9706` | port d'écoute de l'exporteur |
| `INTERVALLE` | `60` | période visée entre deux relevés — le sleep vaut `INTERVALLE − durée du relevé`, donc 60 s réelles (un relevé prend 4 à 14 s) |
| `BOX_SECRET` | `/run/secrets/box_admin` | fichier contenant le mot de passe admin, sur une seule ligne |
| `DATA` | `/data` | dossier persistant : certificat épinglé (`box-cert.pem`), sorties de `--decouverte` |
| `BOX_PAUSE_DEFAUT` | `10` | durée de pause par défaut, en minutes |
| `BOX_PAUSE_MAX` | `15` | plafond de pause, en minutes |
| `BOX_HTTP_TIMEOUT` | `30` | délai par connexion HTTP entrante (secondes) |
| `BOX_PAUSE_ENABLE` | `1` | `0` retire `/pause` et `/box-pause-ui` — pour un exporteur exposé sans proxy authentifiant |
| `BOX_LANGUE` | `en` | langue servie par la page de pause : `en`, `fr`, `de` ou `it` (le sélecteur de la page reste disponible, choix mémorisé par le navigateur) |

## Métriques exposées

- **Disponibilité** : `box_up` (1 si moins de deux routes publiques en échec après reprise),
  `box_routes_failed` (0 à 5), `box_route_ok{route}`, `box_scrape_duration_seconds`,
  `box_last_scrape_timestamp_seconds`, `box_exporter_build_info{version}`
- **Descendant** : `box_downstream_{power_dbmv,snr_db,rxmer_db,frequency_hz,corrected_total,uncorrected_total,locked}{channel,channel_type,modulation}`
- **Montant** : `box_upstream_{power_dbmv,frequency_hz,t3_timeouts_total,t4_timeouts_total,locked}{channel,channel_type,modulation}`
- **Service flows** : `box_serviceflow_max_bps{direction}`, `box_serviceflow_count{direction}`
- **Journal** : `box_events{type="reboot|sync_failure|t3_timeout|dhcp_warning|firmware_update|login|autre"}`,
  `box_eventlog_entries{priority="alert|critical|error|warning|notice|autre"}`
- **Mode** : `box_modem_mode`
- **Derrière login** : `box_info{model,hardware,firmware}`, `box_uptime_seconds`, `box_operational`,
  `box_docsis_info{version,service}`, `box_hosts_known`, `box_hosts_connected`,
  `box_host_info{ip,mac,hostname,interface}` (plafonné à 64 appareils, trié par MAC),
  `box_host_rssi_dbm{mac,band}`, `box_host_speed_bps{mac}`,
  `box_login_failures`, `box_login_lockout_seconds`
- **Pause** : `box_paused` (1 pendant une pause), `box_pause_remaining_seconds`

Conventions : le suffixe `_total` est réservé aux compteurs monotones (`box_hosts_known`, pas
`box_hosts_total`) ; les unités sont en suffixe (`_seconds`, `_hz`, `_bps`, `_db`, `_dbmv`, `_dbm`) ;
une valeur qui change à chaque relevé n'est jamais une étiquette. `channel_type` (sc_qam / ofdm /
atdma / ofdma) est l'étiquette sur laquelle filtrer les seuils — jamais un numéro de canal, qui
change au redémarrage. Le RxMER des canaux OFDM, que le firmware donne en dixièmes de dB (410), est
ramené en dB (41,0) pour tenir dans la même série que les canaux QAM.

## Installation

Les images publiées sont sur GHCR : `docker pull ghcr.io/reyju2300/box-exporter:1.2.0` (ou `:latest`).
L'exemple de compose ci-dessous l'utilise ; remplace `image:` par `build: .` pour construire en local.

### Avec Docker Compose

1. Préparer les dossiers et le secret (le mot de passe n'est **jamais** dans l'image ni dans le
   compose) :

   ```sh
   mkdir -p secrets data
   printf '%s\n' 'mot-de-passe-admin-de-la-box' > secrets/box_admin
   chmod 600 secrets/box_admin
   ```

2. Copier les exemples et ajuster :

   ```sh
   cp docker-compose.example.yml docker-compose.yml
   cp .env.example .env
   ```

3. Donner `secrets/box_admin` et `data/` à l'utilisateur du conteneur. Compose monte un
   `secrets: file:` comme un **bind mount** : le propriétaire et le mode de l'hôte s'appliquent.
   Avec `user: "1000:1000"` dans le compose :

   ```sh
   chown 1000:1000 secrets/box_admin data
   ```

   Un fichier `root:root 600` est illisible pour le conteneur : l'exporteur le dit dans ses logs
   (« secret unreadable (permissions) ») au lieu de faire croire qu'il n'y a pas de login.

4. Démarrer :

   ```sh
   docker compose up -d
   ```

### Sans Docker

```sh
BOX_URL=https://192.168.1.1 BOX_SECRET=./secrets/box_admin DATA=./data python3 box_exporter.py
```

### Prometheus et autres collecteurs compatibles

```yaml
scrape_configs:
  - job_name: 'box-exporter'
    scrape_interval: 60s
    static_configs:
      - targets: ['box-exporter:9706']
```

Le même point de collecte marche tel quel depuis VictoriaMetrics (`vmagent`), Grafana Alloy
(`prometheus.scrape`), l'OpenTelemetry Collector (récepteur `prometheus`) ou tout autre
collecteur qui lit le format : seule l'adresse `box-exporter:9706` compte.

## Modes en ligne de commande

```sh
box_exporter.py                 # service : boucle de fond + /metrics, /healthz, /pause
box_exporter.py --une-passe     # un relevé sur stdout, puis sortie (test, cron)
box_exporter.py --decouverte    # login + dump JSON des routes candidates dans $DATA/decouverte
```

`--decouverte` masque les secrets et les MAC avant d'écrire : c'est l'outil à lancer sur une box
d'un autre firmware pour voir quelles routes existent et à quoi ressemblent les réponses.

## Comportement — notes mesurées

Ce que l'exporteur fait vient de mesures, pas d'hypothèses :

- **Une seule session d'administration à la fois.** Un scrape qui se reconnecterait à chaque
  passage empêcherait l'interface web de la box de s'ouvrir. L'exporteur garde une session, la
  réutilise, et ne se reconnecte que sur un `401`.
- **Verrouillage du compte admin** après des échecs répétés : deux échecs de mot de passe par
  heure au maximum, puis retrait d'une heure (`bloque_jusqua`).
- **`503` au login = session occupée par un humain**, pas un mauvais mot de passe : rien n'est
  compté, l'exporteur retente au relevé suivant. Seul un `401` incrémente le compteur d'échecs.
- **Lenteur** : un relevé complet prend 4 à 12 s (une route lente par cycle, au hasard) → d'où
  l'intervalle de 60 s et un `/metrics` qui ne fait que relire la mémoire.
- **Hoquet DOCSIS** : le sous-système `cablemodem` du firmware se fige 5 à 6 s toutes les ~21 s
  (TCP 0 s, TLS ~0,05 s ; `/` et `/system/modemmode` jamais affectés). D'où `TIMEOUT = 20 s`, une
  **seule** reprise tardive après 6,5 s (retenter tout de suite retomberait dans la fenêtre), et
  `box_up = 1` tant que **moins de deux** routes publiques échouent.
- **Canaux OFDM** : leurs compteurs d'erreurs et leur puissance ne sont pas comparables aux
  canaux QAM (milliards d'erreurs « corrigées », puissance à plusieurs centaines de dBmV) —
  à exclure des seuils d'alerte, par l'étiquette `channel_type`.
- **Une série par direction** pour les service flows (plusieurs flux coexistent, dont un flux de
  management) : deux échantillons de mêmes étiquettes font rejeter le scrape entier.
- **Certificat auto-signé épinglé** (trust-on-first-use) : au premier démarrage, le certificat
  présenté par la box est retenu dans `$DATA/box-cert.pem`, puis vérifié comme une AC à chaque
  requête. Sans cet épinglage, un client du LAN pourrait se faire passer pour la box pendant le
  POST de login et capter le mot de passe admin. Si le certificat change (firmware, box
  remplacée), les relevés échouent et le log dit de supprimer `$DATA/box-cert.pem` pour
  ré-accepter.
- **Échappement Prometheus** des étiquettes (`\`, `\n`, `"`) : un hostname DHCP ne peut pas
  fabriquer une fausse ligne de métrique. 64 connexions entrantes au plus, timeout 30 s.

- **Arrêt propre** : SIGTERM ou SIGINT ferme la session d'administration sur la box avant de
  sortir — un rebuild ne laisse pas le conteneur suivant attendre un 503.

## Sécurité et exposition

- `/metrics` contient les **IP, MAC et hostnames du LAN** (`box_host_info`) : ne l'expose pas sur
  Internet. Place l'exporteur dans un réseau dédié ou derrière un proxy authentifiant.
- `/pause` et `/box-pause-ui` ne sont **pas authentifiés** : n'importe qui pouvant les joindre
  peut suspendre la collecte jusqu'à `BOX_PAUSE_MAX` minutes. À protéger (reverse proxy) si
  l'exporteur n'est pas sur un réseau de confiance, ou à retirer avec `BOX_PAUSE_ENABLE=0`.
- Le mot de passe transite en HTTPS vers la box ; l'exporteur ne l'écrit jamais dans ses logs.

## Tests

```sh
python3 tests/test_box_exporter.py
```

29 tests, sans réseau (la box est remplacée par des réponses figées) : absence de série
dupliquée, maximum par direction, tri des canaux, type de canal et normalisation du RxMER,
familles et priorités d'événements, hôtes (tri par MAC, RSSI, débit de lien), box injoignable,
login absent, `401` sans reprise, hoquet DOCSIS, seuil de deux routes, partie privée, échappement
des étiquettes, masquage de `--decouverte`, pause (jeton lâché, borne, commutateur, page d'état,
`DELETE` réel de la session), `503` vs `401`, page d'accueil, pause désactivable, quatre
langues de la page de pause.

## Compatibilité

Relevé et testé sur :

| Modèle | Firmware | Date |
|---|---|---|
| `F3896LG` | `LG-RDK_14.12.3-2603.5` | décembre 2026 |

Un autre firmware, un autre modèle : ouvre une issue avec la sortie de `--decouverte` (elle est
déjà masquée) pour l'ajouter ici.

## Contribuer

- Un autre firmware ou une autre box : ouvre une issue avec la sortie de `--decouverte` (déjà
  masquée) et le modèle exact.
- Une correction : `python3 tests/test_box_exporter.py` doit rester vert, et un comportement
  nouveau vient avec son test. Le code reste sans dépendance externe (bibliothèque standard).

## Licence

[MIT](LICENSE).