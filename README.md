# Lernseiten

Aufgabenblätter als Webseiten. Eine KI schreibt ein Blatt in einem festen Markdown-Format, die Seite zeigt es mit Seitenleiste, Erklärungsseiten und einem Eingabefeld pro Aufgabe an und speichert die Antworten automatisch. Mehrere Benutzer, Blätter teilen oder global stellen, alles auch per MCP.

Nur Python-Standardbibliothek, keine Abhängigkeiten.

## Öffentlich hosten über Cloudflare (empfohlen)

Mit einem Cloudflare Tunnel ist die Seite unter deiner Domain mit HTTPS erreichbar, ohne dass am Server oder Router ein Port offen sein muss.

1. Im Cloudflare-Dashboard: **Zero Trust → Networks → Tunnels → Create a tunnel → Cloudflared**, Namen vergeben, den angezeigten **Token** kopieren.
2. Im Tunnel unter **Public Hostname** eintragen: Subdomain und Domain (z. B. `lern.example.com`), Service **HTTP**, URL **`lernseiten:8770`**.
3. Auf dem Server:

   ```sh
   cp .env.example .env        # CLOUDFLARE_TUNNEL_TOKEN eintragen, TRUST_PROXY=1 steht schon drin
   docker compose --profile cloudflare up -d --build
   ```

4. `https://lern.example.com` öffnen und unter „Registrieren“ ein Konto anlegen. Danach bei Bedarf `REGISTRIERUNG=aus` setzen und `docker compose --profile cloudflare up -d` neu ausführen.

Die Domain muss nirgends sonst eingetragen werden: Die Seite nimmt ihre Adresse aus der Anfrage (Links, MCP-Befehle, Cookies mit `Secure`). Wer sie festlegen will, setzt `PUBLIC_URL`. Ist bei Cloudflare „Bot Fight Mode“ an, kann er MCP-Clients blockieren; dann für den Pfad `/mcp` eine WAF-Ausnahme anlegen.

## Coolify

1. In Coolify: **New Resource → Private Repository** (GitHub App oder Deploy Key), Branch `main`.
2. Build Pack **Docker Compose**, Docker Compose Location **`/docker-compose.coolify.yml`**.
3. Beim Service `lernseiten` als Domain **`https://lernen.example.com:8770`** eintragen (`:8770` ist der Port im Container) und deployen.
4. Bei Cloudflare die Subdomain auf den Coolify-Server zeigen lassen: entweder DNS-Eintrag (A-Record auf die Server-IP, Proxy an, SSL-Modus „Full“) oder über einen Cloudflare Tunnel, der auf Coolifys Proxy zeigt.

Die Daten liegen im Volume `lernseiten-daten` und bleiben bei neuen Deployments erhalten. `TRUST_PROXY=1` ist gesetzt; der Container hat keinen offenen Port, Zugriff nur über Coolifys Proxy.

## Andere Arten zu starten

**Lokal mit Docker**: `docker compose up -d --build`, dann http://127.0.0.1:8770.

**Eigener Server mit Domain und Let's Encrypt**: In `.env` `DOMAIN` und `TRUST_PROXY=1` setzen, die Domain per DNS auf den Server zeigen lassen, dann `docker compose --profile https up -d --build`. Caddy holt das Zertifikat automatisch (Ports 80 und 443 müssen frei sein).

**Läuft `cloudflared` schon auf dem Rechner** (eigener Tunnel ohne das Compose-Profil): `docker compose up -d --build` mit `TRUST_PROXY=1`, im Tunnel als Service `http://localhost:8770` eintragen.

**Ohne Docker**: `python3 server.py` (Python 3.9 oder neuer). `HOST=0.0.0.0` macht ihn im Netz erreichbar.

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
| `PUBLIC_URL` | leer | feste öffentliche Adresse; leer = aus der Anfrage (Domain hinter Cloudflare/Proxy) |
| `REGISTRIERUNG` | `offen` | `aus` sperrt neue Konten |
| `TRUST_PROXY` | `0` | `1` hinter Cloudflare oder einem Reverse Proxy (IP aus `CF-Connecting-IP`/`X-Forwarded-For`, https aus `X-Forwarded-Proto`) |
| `BEISPIEL` | `1` | globales Beispielblatt beim ersten Start |
| `HOST`, `PORT` | `127.0.0.1`, `8770` | Bindung des Servers (im Container `0.0.0.0`) |
| `BIND`, `HOST_PORT` | `127.0.0.1`, `8770` | Port auf dem Host (nur Compose). `0.0.0.0` = im ganzen Netz |
| `CLOUDFLARE_TUNNEL_TOKEN` | leer | Token für das Profil `cloudflare` |
| `DOMAIN` | leer | Domain für das Profil `https` (Caddy) |
| `DATEN_DIR` | `./daten` | Datenordner (im Container das Volume `/data`) |

Daten: `nutzer.json` (PBKDF2-Hashes), `blaetter/<slug>.md` + `.json` (Besitzer, Freigabe), `nutzer/<name>/anhaenge/`, `nutzer/<name>/antworten/` (JSON und lesbares Markdown). Für ein Backup reicht das Volume `daten`.

## Sicherheit

- Passwörter werden mit PBKDF2-SHA256 gespeichert. Der MCP-Token enthält das Passwort: hier kein Passwort verwenden, das woanders auch gilt.
- Im Internet nur mit HTTPS betreiben (Profil `cloudflare` oder `https`). Nach dem Anlegen der Konten kann `REGISTRIERUNG=aus` gesetzt werden.
- Mit `TRUST_PROXY=1` den Host-Port auf `127.0.0.1` lassen: Der Tunnel erreicht den Container über das Docker-Netz, und von außen kann niemand die Proxy-Header fälschen.
- Fehlversuche beim Anmelden und bei MCP-Tokens werden pro IP gebremst (hinter Cloudflare über `CF-Connecting-IP`).
- Gedacht für kleine Gruppen (eingebauter `ThreadingHTTPServer`).
