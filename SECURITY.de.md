# Sicherheit

[English](SECURITY.md) · [Français](SECURITY.fr.md) · [Deutsch](SECURITY.de.md) · [Italiano](SECURITY.it.md)

## Eine Schwachstelle melden

Öffne kein öffentliches Issue. Verwende die Schaltfläche **„Report a vulnerability"** auf dem
Reiter *Security* dieses Repositorys (GitHub Private Vulnerability Reporting): der Bericht bleibt
privat und wird zu einer Diskussion.

Bitte angeben: die Firmware-Version der Box, das Modell, den Befehl oder die Anfrage, die es
reproduziert, und was du beobachtest.

## Umfang

Dieses Repository enthält nur den Exporter. Schwachstellen in der Firmware der Sunrise Connect
Box 3 selbst liegen nicht in der Zuständigkeit des Projekts; sie gehören an den Betreiber oder den
Hersteller.

## Gute Betriebspraxis

- `/metrics` legt das LAN-Inventar offen (IPs, MACs, Hostnames): nicht ins Internet stellen.
- `/pause` und `/box-pause-ui` sind nicht authentifiziert: schütze sie mit einem Proxy, wenn der
  Exporter nicht in einem vertrauenswürdigen Netz steht.
- Die Datei mit dem Admin-Passwort darf nur für den Exporter lesbar sein (`chmod 600`).
