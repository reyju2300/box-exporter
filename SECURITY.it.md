# Sicurezza

[English](SECURITY.md) · [Français](SECURITY.fr.md) · [Deutsch](SECURITY.de.md) · [Italiano](SECURITY.it.md)

## Segnalare una vulnerabilità

Non aprire una issue pubblica. Usa il modulo **«Report a vulnerability»** della scheda *Security*
di questo repository (GitHub Private Vulnerability Reporting): il rapporto resta privato e diventa
una discussione.

Grazie di includere: la versione del firmware della box, il modello, il comando o la richiesta che
lo riproduce, e quello che osservi.

## Perimetro

Questo repository contiene solo l'exporter. Le vulnerabilità del firmware della Sunrise Connect
Box 3 stessa non sono di competenza del progetto; vanno segnalate all'operatore o al produttore.

## Buone pratiche di esercizio

- `/metrics` espone l'inventario della LAN (IP, MAC, hostname): non esporlo su Internet.
- `/pause` e `/box-pause-ui` non sono autenticati: proteggili con un proxy se l'exporter non è su
  una rete fidata.
- Il file della password di amministrazione deve essere leggibile solo dall'exporter (`chmod 600`).
