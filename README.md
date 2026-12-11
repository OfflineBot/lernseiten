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

- **Neues Blatt** (`/neu`): Anleitung kopieren, einer KI geben, Ergebnis einfügen, Freigabe wählen, speichern. Oder über **Einstellungen → KI-Zugang** (`/einstellungen`) die KI alles selbst machen lassen.
- **Adressen (slugs) sind global eindeutig.** Wer einen slug zuerst belegt, dem gehört er.
- **Unterseiten:** `statistik/blatt-1`, `statistik/blatt-2` (bis 4 Ebenen). Sie erscheinen in der Übersicht gruppiert (einklappbar, mit Gesamtfortschritt); `/statistik/` zeigt alle Blätter darunter. Der oberste Teil (`statistik`) gehört dem, der ihn zuerst benutzt; andere können darunter nichts anlegen. Gibt es auch ein Blatt `statistik`, zeigt `/statistik` das Blatt und `/statistik/` den Bereich.
- **Einstellungen pro Blatt** (`/<slug>/bearbeiten`, in der Übersicht „Einstellungen“):
  - Freigabe: *Nur ich*, *Bestimmte Benutzer* (Auswahl aus allen Benutzern) oder *Alle (öffentlich)*. Gilt sofort.
  - *Andere dürfen den Inhalt bearbeiten*: dann können alle, die das Blatt sehen, den Inhalt ändern. Freigabe, Adresse und Löschen bleiben beim Besitzer.
  - Inhalt im Browser bearbeiten (Antworten bleiben, solange die Aufgaben-Nummern gleich bleiben), Adresse ändern, löschen.
- **Löschen** entfernt das Blatt für alle. Wer es behalten will, **übernimmt** es vorher: eigene Kopie, die einem gehört und die man ändern, weitergeben oder veröffentlichen kann.
- **Ausblenden** nimmt fremde Blätter aus der eigenen Übersicht.
- **Antworten** speichert jede Person für sich, im Browser und auf dem Server; mehrere Geräte werden zusammengeführt. Wer ein Blatt direkt an jemanden schickt, sieht dessen Fortschritt und Antworten (bei öffentlichen Blättern nicht). **Neu beginnen** (Menü ⋯ auf dem Blatt) löscht die eigenen Antworten.
- **KI** (Knopf auf dem Blatt) kopiert eine Frage zur aktuellen Aufgabe für die eigene KI, auch bei Blättern, die man geschickt bekommen hat.
- **Eingabefeld immer sichtbar**: auf breiten Bildschirmen rechts neben der Aufgabe, sonst unten am Rand.
- Passwörter: mindestens 1 Zeichen.

## MCP

Einmal hinzufügen, dann erledigt die KI alles selbst: Blatt schreiben, slug wählen, speichern, für dich, bestimmte Benutzer oder alle veröffentlichen, ändern, umbenennen, korrigieren. Beispiel: „Mach mir eine Probeklausur zu Normalverteilungen unter statistik-probe und schick sie an anna und ben.“

Jeder Benutzer hat seinen eigenen Zugang: `<ki-schlüssel>_<username>`. Den **KI-Schlüssel** legt man unter **Einstellungen → KI-Zugang** (`/einstellungen`) fest oder lässt ihn erzeugen; er ist auf dem Server gespeichert, unabhängig vom Login-Passwort und jederzeit änderbar (alte Verbindungen werden dann ungültig). Solange keiner festgelegt ist, gilt das Login-Passwort. Die Seite füllt alle Befehle damit aus.

**Claude Code**

```sh
claude mcp add --transport http --scope user lernseiten https://lern.example.com/mcp \
  --header "Authorization: Bearer meinschluessel_anna"
```

**Claude.ai und Claude Desktop**: Einstellungen → Connectors → Eigenen Connector hinzufügen, als URL `https://lern.example.com/mcp?token=meinschluessel_anna` (Token URL-kodiert). Der Link enthält den Schlüssel.

**ChatGPT** (Web): [chatgpt.com/plugins](https://chatgpt.com/plugins) → **+** → **Add custom MCP server** → Name `Lernseiten`, unter **Connection** die URL `https://lern.example.com/mcp?token=meinschluessel_anna` → Authentication **No authentication** → **I understand and want to continue** → **Create as a plugin** → installieren → im Chat `@Lernseiten`. Laut OpenAI nur im Browser und für ChatGPT Business, Enterprise und Edu.

**Andere stdio-Clients**: Brücke `mcp_stdio.py`:

```json
{ "mcpServers": { "lernseiten": {
    "command": "python3", "args": ["/pfad/zu/lernseiten/mcp_stdio.py"],
    "env": { "LERNSEITEN_URL": "https://lern.example.com/mcp", "LERNSEITEN_TOKEN": "meinschluessel_anna" } } } }
```

| Tool | Zweck |
|---|---|
| `format_anleitung` | Format und die Aufgaben-Regeln des Benutzers |
| `blaetter_auflisten` | eigene, geteilte, globale und ausgeblendete Blätter mit Fortschritt (bei eigenen auch den der Empfänger) |
| `slug_pruefen` | ist ein slug gültig und frei? sonst Vorschlag |
| `blatt_speichern` | anlegen oder ersetzen (auch fremde mit Bearbeiten-Recht); slug, Titel, Sichtbarkeit, Empfänger, Bearbeiten-Recht als Parameter |
| `blatt_umbenennen` | neue Adresse; Antworten und Freigaben ziehen mit |
| `benutzer_auflisten` | alle Benutzernamen (zum Teilen) |
| `blatt_freigeben` | an Benutzer schicken, Liste ersetzen, Freigabe entziehen, öffentlich/privat, Bearbeiten durch andere erlauben |
| `blatt_kopieren` | sichtbares Blatt als eigene Kopie übernehmen (mit Anhang und eigenen Antworten) |
| `blatt_ausblenden` | geteiltes/globales Blatt aus der eigenen Übersicht nehmen oder zurückholen |
| `blatt_lesen` | Markdown eines sichtbaren Blatts samt Anhang (auch geteilte und öffentliche, z. B. um beim Lösen zu helfen) |
| `blatt_loeschen` | eigenes Blatt samt Antworten löschen |
| `antworten_lesen` | Aufgaben mit Antworten zum Korrigieren (eigene oder die der Empfänger); ohne slug die eigenen Antworten aus allen Blättern, mit `kurs/` alle darunter |
| `antworten_zuruecksetzen` | eigene Antworten löschen, um neu zu beginnen |

## Lernstand (optional)

Pro Benutzer, wie der noodle tracker: pro Modul (Fach) zwei Notizen, **meine** (eigene Einschätzung) und **ki** (was die KI aus der Arbeit schließt), dazu eine **allgemeine Notiz** und **Regeln** dafür, wie die KI den Lernstand führen soll. Seite: **Einstellungen → Lernstand** (`/einstellungen/lernstand`; lesen, bearbeiten, Module anlegen, umbenennen, löschen; Änderungen der KI erscheinen beim Zurückkehren in den Tab).

- **Unabhängig von den Blättern:** eigene MCP-Adresse `/lernstand/mcp` mit nur den Lernstand-Tools, gleicher Schlüssel. Geht auch, wenn man nie ein Blatt anlegt, z. B. für Lernen im Chat.
- **Optional:** Ist der Schalter dort an (der erste Eintrag schaltet ihn ein, solange man nie entschieden hat), bekommt auch die normale Verbindung `/mcp` die Lernstand-Tools. Aus: nur die Einstellungsseite und `/lernstand/mcp`.
- Gleichzeitiges Bearbeiten (Webseite und KI) wird erkannt; nichts wird still überschrieben.

| Tool | Zweck |
|------|-------|
| `lernstand_start` | Regeln, allgemeine Notiz und Module (zuerst aufrufen) |
| `lernstand_lesen` | beide Notizen eines Moduls; ohne Modul die allgemeine |
| `lernstand_schreiben` | Notiz ersetzen (`ki`, oder `meine` mit dem Text des Benutzers) |
| `lernstand_regeln_setzen` | Regeln ersetzen |
| `lernstand_modul_umbenennen`, `lernstand_modul_loeschen` | Module aufräumen |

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
| `BEISPIEL` | `0` | `1`: globales Beispielblatt beim ersten Start; `0`: ein früher angelegtes wird beim Start entfernt |
| `HOST`, `PORT` | `127.0.0.1`, `8770` | Bindung des Servers (im Container `0.0.0.0`) |
| `BIND`, `HOST_PORT` | `127.0.0.1`, `8770` | Port auf dem Host (nur Compose). `0.0.0.0` = im ganzen Netz |
| `CLOUDFLARE_TUNNEL_TOKEN` | leer | Token für das Profil `cloudflare` |
| `DOMAIN` | leer | Domain für das Profil `https` (Caddy) |
| `DATEN_DIR` | `./daten` | Datenordner (im Container das Volume `/data`) |

Daten: `nutzer.json` (PBKDF2-Hashes), `blaetter/<slug>.md` + `.json` (Besitzer, Freigabe), `nutzer/<name>/anhaenge/`, `nutzer/<name>/antworten/` (JSON und lesbares Markdown). Für ein Backup reicht das Volume `daten`.

## Sicherheit

- Passwörter werden mit PBKDF2-SHA256 gespeichert. Der MCP-Token enthält den KI-Schlüssel (oder, solange keiner festgelegt ist, das Passwort).
- Im Internet nur mit HTTPS betreiben (Profil `cloudflare` oder `https`). Nach dem Anlegen der Konten kann `REGISTRIERUNG=aus` gesetzt werden.
- Mit `TRUST_PROXY=1` den Host-Port auf `127.0.0.1` lassen: Der Tunnel erreicht den Container über das Docker-Netz, und von außen kann niemand die Proxy-Header fälschen.
- Fehlversuche beim Anmelden und bei MCP-Tokens werden pro IP gebremst (hinter Cloudflare über `CF-Connecting-IP`).
- Gedacht für kleine Gruppen (eingebauter `ThreadingHTTPServer`).
