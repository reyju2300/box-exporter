# Sécurité

[English](SECURITY.md) · [Français](SECURITY.fr.md) · [Deutsch](SECURITY.de.md) · [Italiano](SECURITY.it.md)

## Signaler une vulnérabilité

N'ouvre pas d'issue publique. Utilise le formulaire **« Report a vulnerability »** de l'onglet
*Security* de ce dépôt (GitHub Private Vulnerability Reporting) : le rapport reste privé et
devient une discussion.

Merci d'inclure : la version du firmware de la box, le modèle, la commande ou la requête qui
reproduit, et ce que tu observes.

## Périmètre

Ce dépôt ne contient que l'exporteur. Les vulnérabilités du firmware de la Sunrise Connect Box 3
elle-même ne sont pas du ressort du projet ; signalement à l'opérateur ou au fabricant.

## Bonnes pratiques d'exploitation

- `/metrics` expose l'inventaire du LAN (IP, MAC, hostnames) : ne l'expose pas sur Internet.
- `/pause` et `/box-pause-ui` ne sont pas authentifiés : protège-les par un proxy si
  l'exporteur n'est pas sur un réseau de confiance.
- Le fichier du mot de passe admin doit être lisible de l'exporteur seul (`chmod 600`).
