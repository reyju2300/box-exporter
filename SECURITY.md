# Security

[English](SECURITY.md) · [Français](SECURITY.fr.md) · [Deutsch](SECURITY.de.md) · [Italiano](SECURITY.it.md)

## Reporting a vulnerability

Do not open a public issue. Use the **"Report a vulnerability"** button on the *Security* tab of
this repository (GitHub Private Vulnerability Reporting): the report stays private and becomes a
discussion.

Please include: the box firmware version, the model, the command or request that reproduces it,
and what you observe.

## Scope

This repository contains the exporter only. Vulnerabilities in the Sunrise Connect Box 3 firmware
itself are outside the project's remit; report them to the operator or the manufacturer.

## Operational best practices

- `/metrics` exposes the LAN inventory (IPs, MACs, hostnames): do not expose it to the Internet.
- `/pause` and `/box-pause-ui` are not authenticated: protect them with a proxy if the exporter is
  not on a trusted network.
- The admin password file must be readable by the exporter only (`chmod 600`).
