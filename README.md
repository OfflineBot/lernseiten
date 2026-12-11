# Lernseiten

Aufgabenblätter als Webseiten. Eine KI schreibt ein Blatt in einem festen Markdown-Format, die Seite zeigt es mit Seitenleiste, Erklärungsseiten und einem Eingabefeld pro Aufgabe an und speichert die Antworten automatisch. Mehrere Benutzer, Blätter teilen oder global stellen, alles auch per MCP.

Nur Python-Standardbibliothek, keine Abhängigkeiten.

## Starten

**Docker (empfohlen)**

```sh
cp .env.example .env
docker compose up -d --build
```

Dann http://127.0.0.1:8770 öffnen und unter „Registrieren“ ein Konto anlegen.

**Mit HTTPS und eigener Domain**: In `.env` `DOMAIN`, `PUBLIC_URL=https://…` und `TRUST_PROXY=1` setzen, die Domain per DNS auf den Server zeigen lassen, dann:

```sh
docker compose --profile https up -d --build
```

Caddy holt das Zertifikat automatisch (Ports 80 und 443 müssen frei sein).

**Ohne Docker**: `python3 server.py` (Python 3.9 oder neuer).

## Benutzung

- **Neues Blatt**: Titel und Adresse eintragen, „Anleitung kopieren“, einer KI geben, ihre Antwort einfügen, „Speichern“. Das Blatt ist sofort unter `/<slug>` da.
- **Adressen (slugs) sind global eindeutig.** Wer einen slug zuerst belegt, dem gehört er.
- **Freigabe**: privat, an bestimmte Benutzer geschickt oder global für alle Angemeldeten. Wer ein Blatt direkt an jemanden schickt, sieht dessen Antworten; bei globalen Blättern nicht.
- **Antworten** speichert jede Person für sich, pro Aufgabe mit Zeitstempel, im Browser und auf dem Server.

## MCP

Endpunkt: `<PUBLIC_URL>/mcp` (Streamable HTTP). Token: `<passwort>_<username>` als Bearer-Token.

```sh
claude mcp add --transport http lernseiten https://lern.example.com/mcp \
  --header "Authorization: Bearer meinpasswort_anna"
```

Für Clients mit stdio (z. B. Claude Desktop) gibt es die Brücke `mcp_stdio.py`:

```json
{ "mcpServers": { "lernseiten": {
    "command": "python3", "args": ["/pfad/zu/lernseiten/mcp_stdio.py"],
    "env": { "LERNSEITEN_URL": "https://lern.example.com/mcp", "LERNSEITEN_TOKEN": "meinpasswort_anna" } } } }
```

| Tool | Zweck |
|---|---|
| `format_anleitung` | Format und die Aufgaben-Regeln des Benutzers |
| `blaetter_auflisten` | eigene, geteilte und globale Blätter mit Fortschritt (bei eigenen auch den der Empfänger) |
| `blatt_speichern` | anlegen oder ersetzen, gleich privat, global oder an Benutzer |
| `blatt_freigeben` | an Benutzer schicken, Freigabe entziehen, global/privat stellen |
| `blatt_lesen` | Markdown eines sichtbaren Blatts |
| `blatt_loeschen` | eigenes Blatt samt Antworten löschen |
| `antworten_lesen` | Aufgaben mit Antworten zum Korrigieren (eigene oder die der Empfänger) |

Die Einstellungsseite füllt die Befehle mit dem eigenen Token aus.

## Format

Die vollständige Anleitung steht in `vorlage/format.md` (die Einstellungsseite kopiert sie mit Titel, slug und Regeln ausgefüllt). Kurz:

````markdown
---
slug: statistik-1
title: Probeklausur Statistik
subtitle: Alle Themen gemischt
---

# Teil A – Grundlagen

## A1 – Mittelwerte

### Erklärung

Lernseite ohne Eingabefeld.

### A1.1

Aufgabentext.

**Lösung:**

```text
(1)

(2)
```
````

## Konfiguration

| Variable | Standard | Bedeutung |
|---|---|---|
| `PUBLIC_URL` | `http://127.0.0.1:8770` | öffentliche Adresse (Links, Cookies, Origin-Prüfung) |
| `REGISTRIERUNG` | `offen` | `aus` sperrt neue Konten |
| `TRUST_PROXY` | `0` | `1` hinter einem Reverse Proxy (IP aus `X-Forwarded-For`) |
| `BEISPIEL` | `1` | globales Beispielblatt beim ersten Start |
| `HOST`, `PORT` | `127.0.0.1`, `8770` | Bindung des Servers (im Container `0.0.0.0`) |
| `DATEN_DIR` | `./daten` | Datenordner (im Container das Volume `/data`) |

Daten: `nutzer.json` (PBKDF2-Hashes), `blaetter/<slug>.md` + `.json` (Besitzer, Freigabe), `nutzer/<name>/anhaenge/`, `nutzer/<name>/antworten/` (JSON und lesbares Markdown). Für ein Backup reicht das Volume `daten`.

## Sicherheit

- Passwörter werden mit PBKDF2-SHA256 gespeichert. Der MCP-Token enthält das Passwort: hier kein Passwort verwenden, das woanders auch gilt.
- Im Internet nur mit HTTPS betreiben (Profil `https`). Nach dem Anlegen der Konten kann `REGISTRIERUNG=aus` gesetzt werden.
- Fehlversuche beim Anmelden und bei MCP-Tokens werden pro IP gebremst.
- Gedacht für kleine Gruppen (eingebauter `ThreadingHTTPServer`).
