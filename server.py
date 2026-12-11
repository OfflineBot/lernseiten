#!/usr/bin/env python3
"""Lernseiten: Aufgabenblätter als Webseiten, mit Benutzern, Teilen und MCP-Zugang.

Start lokal:   python3 server.py            ->  http://127.0.0.1:8770
Öffentlich:    docker compose --profile cloudflare up -d --build   (siehe README)
Start Docker:  docker compose up -d --build

  /login            anmelden oder registrieren
  /                 Übersicht: eigene, geteilte und globale Blätter
  /einstellungen    Format-Anleitung kopieren, Blatt einfügen, MCP-Zugang, Passwort
  /<slug>           ein Blatt (slugs sind global eindeutig)
  /mcp              MCP-Endpunkt (Streamable HTTP), Token: <passwort>_<username>

Umgebungsvariablen: HOST, PORT, PUBLIC_URL, DATEN_DIR, REGISTRIERUNG (offen|aus), TRUST_PROXY (0|1), BEISPIEL (0|1)
Ohne PUBLIC_URL wird die Adresse aus der Anfrage genommen (Host, bei TRUST_PROXY auch X-Forwarded-Proto/CF-Visitor),
also funktioniert die Seite auch hinter Cloudflare Tunnel oder einem anderen Proxy unter jeder Domain.

Daten (DATEN_DIR):
  nutzer.json                       Benutzer (PBKDF2-Hashes)
  blaetter/<slug>.md + <slug>.json  Blatt + Besitzer/Freigabe
  nutzer/<user>/anhaenge/*.md       Anhänge des Besitzers
  nutzer/<user>/antworten/*         Antworten je Blatt (json + lesbares md)
"""
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import shutil
import signal
import sys
import tempfile
import threading
import time
from datetime import datetime
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
VORLAGE = HERE / "vorlage"
DATEN = Path(os.environ.get("DATEN_DIR") or HERE / "daten").resolve()
BLAETTER = DATEN / "blaetter"
NUTZER_DIR = DATEN / "nutzer"
NUTZER_DATEI = DATEN / "nutzer.json"
GEHEIM_DATEI = DATEN / ".geheim"
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8770"))
PUBLIC_URL = (os.environ.get("PUBLIC_URL") or "").strip().rstrip("/")
REGISTRIERUNG = os.environ.get("REGISTRIERUNG", "offen").lower() not in ("aus", "0", "false", "nein")
TRUST_PROXY = os.environ.get("TRUST_PROXY", "0").lower() in ("1", "true", "ja")
BEISPIEL = os.environ.get("BEISPIEL", "0").lower() in ("1", "true", "ja")
HOST_RE = re.compile(r"^[A-Za-z0-9.\-]+(:\d{1,5})?$|^\[[0-9A-Fa-f:.]+\](:\d{1,5})?$")
_ANFRAGE = threading.local()


def base_url():
    """Öffentliche Adresse: PUBLIC_URL, sonst aus der laufenden Anfrage, sonst lokal."""
    return PUBLIC_URL or getattr(_ANFRAGE, "base", "") or f"http://127.0.0.1:{PORT}"
MAX_BODY = 4_000_000
_SEG = r"[a-z0-9][a-z0-9-]{0,40}"
SLUG_RE = re.compile(rf"^{_SEG}(?:/{_SEG}){{0,3}}$")   # Unterseiten: kurs/blatt-1 (bis 4 Ebenen)
ANHANG_RE = re.compile(rf"^{_SEG}$")
RESERVED_SEG = {"bearbeiten"}
USER_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,23}$")
RESERVED = {"api", "einstellungen", "lernstand", "login", "logout", "mcp", "neu", "static", "favicon.ico", "index.html", "robots.txt"}
RESERVED_USERS = {"system", "admin", "root"}
COOKIE = "lernseite_sitzung"
SITZUNG_TAGE = 30
PBKDF2_RUNDEN = 200_000
MIN_PASSWORT = 1
LOCK = threading.Lock()
MCP_VERSIONEN = ["2025-06-18", "2025-03-26", "2024-11-05"]

# ---------------------------------------------------------------- Markdown -> HTML

LANG_LABEL = {"sql": "SQL", "text": "Text", "java": "Java", "javascript": "JavaScript", "python": "Python"}
SQL_KW = set("""
SELECT FROM WHERE GROUP BY HAVING ORDER JOIN LEFT RIGHT INNER OUTER ON AS AND OR NOT IN IS NULL
INSERT INTO VALUES UPDATE SET DELETE CREATE REPLACE FUNCTION PROCEDURE RETURNS RETURN LANGUAGE
DECLARE BEGIN END IF THEN ELSIF ELSE TRIGGER BEFORE AFTER FOR EACH ROW STATEMENT EXECUTE OF
COUNT SUM AVG MIN MAX TRANSACTION ISOLATION LEVEL READ COMMITTED REPEATABLE COMMIT ROLLBACK
TABLE VIEW DEFAULT PRIMARY KEY FOREIGN REFERENCES CHECK DISTINCT BETWEEN LIKE CALL UNIQUE
ALTER ADD COLUMN CONSTRAINT INDEX DROP GRANT REVOKE ROLE USER WITH PASSWORD TO CASCADE OPTION
CURRENT_DATE CURRENT_TIMESTAMP DESC ASC LIMIT UNION EXCEPT INTERSECT EXISTS ALL ANY CASE WHEN
""".split())
CODE_KW = set("""
import public private protected class static void throws throw new return try catch finally
if else for while String int double boolean true false null this package
const let var function def elif in not and or None True False from as with lambda yield
""".split())
TOKEN_SQL = re.compile(r"(--[^\n]*)|('[^'\n]*')|(\$\$)|(\b\d+(?:\.\d+)?\b)|(\b[A-Za-z_][A-Za-z_0-9]*\b)")
TOKEN_CODE = re.compile(r"(//[^\n]*|#[^\n]*)|(\"[^\"\n]*\"|'[^'\n]*')|(\$\$)|(\b\d+(?:\.\d+)?\b)|(\b[A-Za-z_][A-Za-z_0-9]*\b)")
MARKER = re.compile(r"^\s*<!--\s*(schema|anhang|ref):\s*(.*?)\s*-->\s*$")
SOLUTION = re.compile(r"^\*\*Lösung:?\*\*:?\s*$")


def esc(s):
    return html.escape(s, quote=False)


def highlight(code, lang):
    if lang not in ("sql", "java", "javascript", "python"):
        return esc(code)
    rx = TOKEN_SQL if lang == "sql" else TOKEN_CODE
    kws = SQL_KW if lang == "sql" else CODE_KW
    out, pos = [], 0
    for m in rx.finditer(code):
        out.append(esc(code[pos:m.start()]))
        tok = m.group(0)
        if lang != "python" and m.group(1) and tok.startswith("#"):
            out.append(esc(tok))
        elif m.group(1):
            out.append(f'<span class="c">{esc(tok)}</span>')
        elif m.group(2):
            out.append(f'<span class="s">{esc(tok)}</span>')
        elif m.group(3):
            out.append(f'<span class="k">{esc(tok)}</span>')
        elif m.group(4):
            out.append(f'<span class="n">{esc(tok)}</span>')
        elif (tok.upper() if lang == "sql" else tok) in kws:
            out.append(f'<span class="k">{esc(tok)}</span>')
        else:
            out.append(esc(tok))
        pos = m.end()
    out.append(esc(code[pos:]))
    return "".join(out)


def inline(text):
    out = []
    for p in re.split(r"(`[^`]+`)", text):
        if len(p) >= 2 and p.startswith("`") and p.endswith("`"):
            out.append("<code>" + esc(p[1:-1]) + "</code>")
        else:
            s = esc(p)
            s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
            s = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<em>\1</em>", s)
            s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
            out.append(s)
    return "".join(out)


def table(rows):
    rows = [r for r in rows if not re.match(r"^\|[\s\-:|]+\|$", r)]
    cells = [[c.strip() for c in re.split(r"(?<!\\)\|", r.strip().strip("|"))] for r in rows]
    head, body = cells[0], cells[1:]
    h = "" if all(not c for c in head) else \
        "<thead><tr>" + "".join(f"<th>{inline(c)}</th>" for c in head) + "</tr></thead>"
    b = "".join("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>" for r in body)
    return f'<div class="tbl"><table>{h}<tbody>{b}</tbody></table></div>'


def is_block_start(line):
    s = line.strip()
    return (s.startswith("```") or s.startswith("|") or s == "---" or s.startswith("#### ")
            or re.match(r"^\d+\.\s", s) or s.startswith("- ") or s.startswith("* "))


def render(lines):
    out, i, n = [], 0, len(lines)
    while i < n:
        s = lines[i].strip()
        if not s or s == "---":
            i += 1
            continue
        if s.startswith("#### "):
            out.append(f'<h3 class="sec">{inline(s[5:])}</h3>')
            i += 1
            continue
        m = re.match(r"^(`{3,})(\w*)\s*$", s)
        if m:
            fence, lang = m.group(1), m.group(2) or "text"
            j, buf = i + 1, []
            while j < n and lines[j].strip() != fence:
                buf.append(lines[j])
                j += 1
            out.append(f'<pre class="code" data-lang="{esc(lang)}"><code>'
                       f'{highlight(chr(10).join(buf).strip(chr(10)), lang)}</code></pre>')
            i = j + 1
            continue
        if s.startswith("|"):
            rows = []
            while i < n and lines[i].strip().startswith("|"):
                rows.append(lines[i].strip())
                i += 1
            out.append(table(rows))
            continue
        if re.match(r"^\d+\.\s", s):
            items = []
            while i < n and re.match(r"^\d+\.\s", lines[i].strip()):
                items.append(re.sub(r"^\d+\.\s+", "", lines[i].strip()))
                i += 1
            out.append("<ol>" + "".join(f"<li>{inline(x)}</li>" for x in items) + "</ol>")
            continue
        if s.startswith("- ") or s.startswith("* "):
            items = []
            while i < n and (lines[i].strip().startswith("- ") or lines[i].strip().startswith("* ")):
                items.append(lines[i].strip()[2:])
                i += 1
            out.append("<ul>" + "".join(f"<li>{inline(x)}</li>" for x in items) + "</ul>")
            continue
        buf = []
        while i < n and lines[i].strip() and not is_block_start(lines[i]):
            buf.append(lines[i].strip())
            i += 1
        text = " ".join(buf)
        cls = ' class="cap"' if re.fullmatch(r"\*\*[^*]+\*\*", text) else ""
        out.append(f"<p{cls}>{inline(text)}</p>")
    return "\n".join(out)


# ---------------------------------------------------------------- Dateien

def atomic_write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=path.suffix)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return default


class Bereich:
    """Der persönliche Datenbereich eines Benutzers."""

    def __init__(self, user):
        self.user = user
        self.base = NUTZER_DIR / user
        self.anhaenge = self.base / "anhaenge"
        self.antworten = self.base / "antworten"
        self.einstellungen_datei = self.base / "einstellungen.json"

    def einstellungen(self):
        return read_json(self.einstellungen_datei, {})

    def speichere_einstellungen(self, daten):
        atomic_write(self.einstellungen_datei, json.dumps(daten, ensure_ascii=False, indent=1))


# ---------------------------------------------------------------- Lernstand (optional, wie der noodle tracker)

LERNSTAND_MAX = 50000
MODUL_RE = re.compile(r"^[^\x00-\x1f/]{1,80}$")
ARTEN = {"meine": "meine", "mine": "meine", "ki": "ki", "ai": "ki"}


class LernstandFehler(Exception):
    pass


def _ls_datei(user):
    return NUTZER_DIR / user / "lernstand.json"


def ls_laden(user):
    d = read_json(_ls_datei(user), {})
    if not isinstance(d, dict):
        d = {}
    d.setdefault("regeln", {})
    d.setdefault("allgemein", {})
    d.setdefault("module", {})
    return d


def ls_aktiv(user):
    """Lernstand in Übersicht und Lernen-KI zeigen? Aus, bis der Benutzer ihn einschaltet oder etwas einträgt."""
    return Bereich(user).einstellungen().get("lernstand") is True


def ls_aktiv_setzen(user, an):
    with LOCK:
        b = Bereich(user)
        e = b.einstellungen()
        e["lernstand"] = bool(an)
        b.speichere_einstellungen(e)
    return {"ok": True, "aktiv": bool(an)}


def _ls_name(name):
    return " ".join(str(name or "").split())


def _ls_key(d, name):
    """Vorhandene Schreibweise wiederverwenden (Groß/Klein egal), damit sich Module nicht aufspalten."""
    for k in d["module"]:
        if k.lower() == name.lower():
            return k
    return None


def _ls_note(entry, art):
    n = entry.get(art) or {}
    return {"text": n.get("text", ""), "t": n.get("t", ""), "v": n.get("v", 0)}


def ls_lesen(user, modul=None):
    d = ls_laden(user)
    name = _ls_name(modul)
    if not name:
        entry, k = d["allgemein"], None
    else:
        k = _ls_key(d, name)
        if k is None:
            vorhanden = ", ".join(sorted(d["module"], key=str.lower)) or "noch keine"
            raise LernstandFehler(f"Kein Modul „{name}“. Vorhanden: {vorhanden}. Neu anlegen: einfach hineinschreiben.")
        entry = d["module"][k]
    return {"modul": k, "meine": _ls_note(entry, "meine"), "ki": _ls_note(entry, "ki")}


def _ls_schreiben_ende(user, d):
    atomic_write(_ls_datei(user), json.dumps(d, ensure_ascii=False, indent=1))
    b = Bereich(user)
    e = b.einstellungen()
    if "lernstand" not in e:          # erster Eintrag schaltet ein, solange der Benutzer nie entschieden hat
        e["lernstand"] = True
        b.speichere_einstellungen(e)


def ls_schreiben(user, modul, art, text, v_alt=None):
    """Ersetzt eine Notiz. Ohne modul: die allgemeine Notiz. v_alt: Stand, den der Schreiber kannte (Konflikt sonst)."""
    art = ARTEN.get(str(art or "").strip().lower())
    if not art:
        raise LernstandFehler("art muss „ki“ oder „meine“ sein.")
    text = str(text or "").replace("\r\n", "\n")
    if len(text) > LERNSTAND_MAX:
        raise LernstandFehler(f"Zu lang (höchstens {LERNSTAND_MAX} Zeichen).")
    name = _ls_name(modul)
    if name and not MODUL_RE.match(name):
        raise LernstandFehler("Modulname: 1–80 Zeichen, ohne /.")
    with LOCK:
        d = ls_laden(user)
        if name:
            k = _ls_key(d, name) or name
            entry = d["module"].setdefault(k, {})
        else:
            k, entry = None, d["allgemein"]
        alt = _ls_note(entry, art)
        if v_alt is not None and int(v_alt or 0) != alt["v"]:
            return {"ok": False, "konflikt": True, "modul": k, "art": art, "aktuell": alt,
                    "error": "Inzwischen von woanders geändert."}
        neu = {"text": text, "t": datetime.now().isoformat(timespec="seconds"), "v": alt["v"] + 1}
        entry[art] = neu
        _ls_schreiben_ende(user, d)
    return {"ok": True, "modul": k, "art": art, **neu}


def ls_regeln_setzen(user, text, v_alt=None):
    text = str(text or "").replace("\r\n", "\n")[:LERNSTAND_MAX]
    with LOCK:
        d = ls_laden(user)
        alt = {"text": "", "t": "", "v": 0, **d["regeln"]}
        if v_alt is not None and int(v_alt or 0) != alt["v"]:
            return {"ok": False, "konflikt": True, "aktuell": alt, "error": "Inzwischen von woanders geändert."}
        d["regeln"] = {"text": text, "t": datetime.now().isoformat(timespec="seconds"), "v": alt["v"] + 1}
        _ls_schreiben_ende(user, d)
    return {"ok": True, **d["regeln"]}


def ls_modul(user, aktion, modul, neuer_name=None):
    name, neu = _ls_name(modul), _ls_name(neuer_name)
    with LOCK:
        d = ls_laden(user)
        k = _ls_key(d, name) if name else None
        if aktion == "neu":
            if not MODUL_RE.match(name):
                return {"ok": False, "error": "Modulname: 1–80 Zeichen, ohne /."}
            if k:
                return {"ok": False, "error": f"Das Modul „{k}“ gibt es schon."}
            d["module"][name] = {}
            k = name
        elif k is None:
            return {"ok": False, "error": f"Kein Modul „{name}“."}
        elif aktion == "umbenennen":
            if not MODUL_RE.match(neu):
                return {"ok": False, "error": "Modulname: 1–80 Zeichen, ohne /."}
            ziel = _ls_key(d, neu)
            if ziel and ziel != k:
                return {"ok": False, "error": f"Das Modul „{ziel}“ gibt es schon."}
            d["module"] = {(neu if m == k else m): v for m, v in d["module"].items()}
            k = neu
        elif aktion == "loeschen":
            d["module"].pop(k)
        else:
            return {"ok": False, "error": "Unbekannte Aktion."}
        _ls_schreiben_ende(user, d)
    return {"ok": True, "modul": k}


def ls_uebersicht(user, mit_text=True):
    d = ls_laden(user)
    def notiz(entry, art):
        n = _ls_note(entry, art)
        return n if mit_text else {"t": n["t"], "leer": not n["text"].strip()}
    module = [{"name": k, "meine": notiz(v, "meine"), "ki": notiz(v, "ki")}
              for k, v in sorted(d["module"].items(), key=lambda kv: kv[0].lower())]
    return {"aktiv": ls_aktiv(user), "regeln": {"text": "", "t": "", "v": 0, **d["regeln"]},
            "allgemein": {"meine": _ls_note(d["allgemein"], "meine"), "ki": _ls_note(d["allgemein"], "ki")},
            "module": module}


def lernstand_anleitung(user):
    return (f"Lernstand von „{user}“: was er in jedem Modul (Fach) kann und was nicht. Pro Modul zwei Notizen, "
            f"dazu eine allgemeine Notiz (ohne modul) und Regeln. Nur Markdown, keine Punkte, keine Historie.\n"
            f"1) lernstand_start zuerst, jedes Mal: Regeln, allgemeine Notiz, Module. Die Regeln sind die Anweisung "
            f"des Benutzers (wie streng, was „kann ich“ heißt, wie die KI-Notiz aussehen soll) und gehen allem hier vor.\n"
            f"2) „meine“ schreibt der Benutzer: seine Einschätzung in seinen Worten. Ernst nehmen; schreiben nur mit "
            f"Text, den er wörtlich vorgibt oder diktiert, nie umformulieren. Widerspricht sie der KI-Notiz, sag es ihm.\n"
            f"3) „ki“ ist deine Notiz: was du aus der Arbeit mit ihm schließt. Aktuell halten: lernstand_lesen, Änderung "
            f"einarbeiten (was weiter stimmt, bleibt; Themen zwischen „sitzt“ und „wackelt“ verschieben), ganze Notiz mit "
            f"lernstand_schreiben zurück (Schreiben ersetzt). Ohne Regeln dieser Aufbau: „## Sitzt“, „## Wackelt / geht "
            f"oft schief“, „## Als Nächstes üben“, je Punkt mit kurzem Beleg. Aus Belegen schreiben (gelöste Aufgaben, "
            f"Fehler, Fragen), nicht raten; kurz und konkret; in der Sprache des Benutzers.\n"
            f"Allgemeine Notiz (modul weglassen): was für alle Fächer gilt, z. B. Prüfungsphase, Prioritäten, wie er "
            f"lernt. Modulnamen: immer dieselbe Schreibweise, vorhandene aus lernstand_start wiederverwenden. Module "
            f"löschen oder Regeln ändern nur auf ausdrücklichen Wunsch. Am Ende einer Lernsitzung anbieten, die "
            f"KI-Notiz des Moduls zu aktualisieren. Webseite: {base_url()}/einstellungen/lernstand")


MODUL_PROP = {"type": "string", "description": "Modul (Fach), freier Name, z. B. „Datenbanken“. Weglassen = allgemeine Notiz. "
                                               "Vorhandene Schreibweise wiederverwenden (Groß/Klein egal)."}
LERNSTAND_TOOLS = [
    {"name": "lernstand_start",
     "description": "ZUERST aufrufen, jedes Mal: Regeln des Benutzers, allgemeine Notiz (beide Arten) und alle Module "
                    "mit Datum der letzten Änderung.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "lernstand_lesen",
     "description": "Beide Notizen eines Moduls (meine = vom Benutzer, ki = deine), mit Stand. Ohne modul: die allgemeine Notiz.",
     "inputSchema": {"type": "object", "properties": {"modul": MODUL_PROP}}},
    {"name": "lernstand_schreiben",
     "description": "Ersetzt eine Notiz komplett (vorher lesen und die Änderung einarbeiten). art=\"ki\": deine Notiz. "
                    "art=\"meine\": nur mit Text, den der Benutzer wörtlich vorgibt. Ein neues Modul entsteht beim "
                    "ersten Schreiben. Ohne modul: allgemeine Notiz.",
     "inputSchema": {"type": "object", "properties": {
         "modul": MODUL_PROP,
         "art": {"type": "string", "enum": ["ki", "meine"]},
         "markdown": {"type": "string", "description": "Die ganze Notiz als Markdown."}},
         "required": ["art", "markdown"]}},
    {"name": "lernstand_regeln_setzen",
     "description": "Ersetzt die Regeln (wie die KI den Lernstand führen soll). Nur mit Text des Benutzers; vorher "
                    "lernstand_start lesen und das Ganze zurückschicken.",
     "inputSchema": {"type": "object", "properties": {"markdown": {"type": "string"}}, "required": ["markdown"]}},
    {"name": "lernstand_modul_umbenennen",
     "description": "Benennt ein Modul um (z. B. um zwei Schreibweisen zu vereinheitlichen).",
     "inputSchema": {"type": "object", "properties": {"modul": MODUL_PROP, "neuer_name": {"type": "string"}},
                     "required": ["modul", "neuer_name"]}},
    {"name": "lernstand_modul_loeschen",
     "description": "Löscht ein Modul mit beiden Notizen. Nur auf ausdrücklichen Wunsch des Benutzers.",
     "inputSchema": {"type": "object", "properties": {"modul": MODUL_PROP}, "required": ["modul"]}},
]
for _t in LERNSTAND_TOOLS:
    _t["annotations"] = {"readOnlyHint": _t["name"] in ("lernstand_start", "lernstand_lesen"),
                         "destructiveHint": _t["name"] == "lernstand_modul_loeschen", "openWorldHint": False}
LERNSTAND_NAMEN = {t["name"] for t in LERNSTAND_TOOLS}


def ls_mcp_call(user, name, args):
    j = lambda o: json.dumps(o, ensure_ascii=False, indent=1)
    try:
        if name == "lernstand_start":
            u = ls_uebersicht(user)
            return j({"benutzer": user, "regeln": u["regeln"]["text"] or "(keine Regeln: Standard aus der Anleitung)",
                      "allgemein": {"meine": u["allgemein"]["meine"]["text"], "ki": u["allgemein"]["ki"]["text"]},
                      "module": [{"name": m["name"], "meine_geaendert": m["meine"]["t"] or "nie",
                                  "ki_geaendert": m["ki"]["t"] or "nie"} for m in u["module"]]}), False
        if name == "lernstand_lesen":
            r = ls_lesen(user, args.get("modul"))
            return j({"modul": r["modul"] or "(allgemein)",
                      "meine": r["meine"]["text"] or "(leer)", "meine_geaendert": r["meine"]["t"] or "nie",
                      "ki": r["ki"]["text"] or "(leer)", "ki_geaendert": r["ki"]["t"] or "nie"}), False
        if name == "lernstand_schreiben":
            r = ls_schreiben(user, args.get("modul"), args.get("art"), args.get("markdown", ""))
            return j({**r, "modul": r["modul"] or "(allgemein)"}), not r["ok"]
        if name == "lernstand_regeln_setzen":
            r = ls_regeln_setzen(user, args.get("markdown", ""))
            return j({"ok": r["ok"], "t": r.get("t")}), not r["ok"]
        if name == "lernstand_modul_umbenennen":
            r = ls_modul(user, "umbenennen", args.get("modul"), args.get("neuer_name"))
            return j(r), not r["ok"]
        if name == "lernstand_modul_loeschen":
            r = ls_modul(user, "loeschen", args.get("modul"))
            return j(r), not r["ok"]
    except LernstandFehler as e:
        return str(e), True
    raise KeyError(name)


# ---------------------------------------------------------------- Blatt einlesen

class BlattFehler(Exception):
    pass


def clean_paste(text):
    """Entfernt einen umschließenden Codeblock und Text vor dem Kopf (beim Einfügen aus dem Chat)."""
    text = text.replace("\r\n", "\n").strip("\n")
    lines = text.split("\n")
    m = re.match(r"^(`{3,}|~{3,})\w*\s*$", lines[0].strip()) if lines else None
    if m and len(lines) > 1 and lines[-1].strip() == m.group(1):
        lines = lines[1:-1]
    text = "\n".join(lines).strip("\n")
    if not text.startswith("---"):
        m = re.search(r"(?m)^---\s*\n(?:[^\n]*\n){0,8}?slug\s*:", text)
        if m:
            text = text[m.start():]
    return text + "\n"


def frontmatter(text):
    text = text.replace("\r\n", "\n")
    meta = {}
    if text.startswith("---"):
        end = re.search(r"(?m)^---\s*$", text[3:])
        if not end:
            raise BlattFehler("Der Kopf (zwischen den beiden ---) wird nicht geschlossen.")
        head, text = text[3:3 + end.start()], text[3 + end.end():]
        for line in head.split("\n"):
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip().lower()] = v.strip().strip('"').strip("'")
    return meta, text


def take_markers(lines):
    schema, refs, rest = [], [], []
    for line in lines:
        m = MARKER.match(line)
        if m:
            vals = [v.strip() for v in m.group(2).split(",") if v.strip()]
            (refs if m.group(1) == "ref" else schema).extend(vals)
        else:
            rest.append(line)
    return rest, schema, refs


MAX_FELDER = 12


def split_solution(lines):
    """Aufgabentext und Antwortfelder. Jeder Codeblock nach **Lösung:** ist ein Feld; die Zeile ```sql (1)
    gibt Sprache und Bezeichnung. None statt Feldern: Erklärungsseite."""
    idx = next((k for k, l in enumerate(lines) if SOLUTION.match(l.strip())), None)
    if idx is None:
        return lines, None
    question, rest = lines[:idx], lines[idx + 1:]
    fields, k = [], 0
    while k < len(rest) and len(fields) < MAX_FELDER:
        m = re.match(r"^`{3,}", rest[k].strip())
        if not m:
            k += 1
            continue
        fence = m.group(0)
        info = rest[k].strip()[len(fence):].strip()
        lang, label = re.match(r"^([A-Za-z0-9_+#-]*)\s*(.*)$", info).groups()
        end = next((j for j in range(k + 1, len(rest)) if rest[j].strip() == fence), len(rest))
        tpl = "\n".join(rest[k + 1:end]).strip("\n")
        fields.append({"lang": (lang or "text").lower(), "label": label.strip()[:60],
                       "template": tpl + "\n" if tpl.strip() else ""})
        k = end + 1
    return question, fields or [{"lang": "text", "label": "", "template": ""}]


def slug_fehler(slug):
    """Leerer Text, wenn der slug benutzt werden darf; sonst die Fehlermeldung."""
    if not SLUG_RE.match(slug or "-"):
        return (f"Ungültiger slug „{slug}“: a–z, 0–9 und -, Unterseiten mit / (z. B. kurs/blatt-1), "
                f"je Teil höchstens 41 Zeichen, höchstens 4 Ebenen.")
    teile = slug.split("/")
    if teile[0] in RESERVED or any(t in RESERVED_SEG for t in teile):
        return f"Der slug „{slug}“ ist reserviert."
    return ""


def anhang_pfad(owner, name):
    return NUTZER_DIR / owner / "anhaenge" / f"{name}.md"


def parse_anhang(owner, name, text=None):
    if not ANHANG_RE.match(name):
        raise BlattFehler(f"Ungültiger Anhang-Name „{name}“: nur a–z, 0–9 und -.")
    if text is None:
        path = anhang_pfad(owner, name)
        if not path.exists():
            raise BlattFehler(f"Anhang „{name}“ fehlt. Beim Speichern als „anhang“ mitgeben.")
        text = path.read_text(encoding="utf-8")
    tables, cur, buf = {}, None, []
    for line in text.replace("\r\n", "\n").split("\n"):
        m = re.match(r"^## (.+)$", line)
        if m:
            if cur:
                tables[cur] = render(buf)
            cur, buf = m.group(1).strip(), []
        elif cur:
            buf.append(line)
    if cur:
        tables[cur] = render(buf)
    return tables


def parse_blatt(text, owner, slug=None, anhang_text=None):
    meta, body = frontmatter(text)
    slug = (slug or meta.get("slug") or "").strip().lower()
    if slug_fehler(slug):
        raise BlattFehler(slug_fehler(slug))
    title = meta.get("title") or meta.get("titel") or slug
    subtitle = meta.get("subtitle") or meta.get("untertitel") or ""
    anhang_name = meta.get("anhang", "").lower()
    anhang = parse_anhang(owner, anhang_name, anhang_text) if anhang_name else {}

    mains, part = [], title
    for line in body.split("\n"):
        if line.startswith("# "):
            part = line[2:].strip()
            continue
        m = re.match(r"^## ([A-Za-z]{1,3}\d+)\s+[–—-]\s+(.+)$", line)
        if m:
            mains.append({"part": part, "id": m.group(1), "title": m.group(2).strip(), "lines": []})
        elif line.startswith("## "):
            mains.append({"part": part, "id": f"T{len(mains) + 1}", "title": line[3:].strip(), "lines": []})
        elif mains:
            mains[-1]["lines"].append(line)
    if not mains:
        raise BlattFehler("Keine Themen gefunden: Jedes Thema beginnt mit „## A1 – Titel“.")

    pages, used = [], set()

    def uid(pid):
        base, k = pid, 2
        while pid in used:
            pid, k = f"{base}-{k}", k + 1
        used.add(pid)
        return pid

    def page(mn, pid, label, sub, intro, intro_md, lines):
        lines, schema, refs = take_markers(lines)
        q, fields = split_solution(lines)
        learn = fields is None
        pid = uid(pid)
        fields = fields or []
        for n, f in enumerate(fields, 1):
            # ein Feld: Antwort unter der Aufgaben-ID (wie bisher); mehrere: A1.2#1, A1.2#2 …
            f["id"] = pid if len(fields) == 1 else f"{pid}#{n}"
            f["label"] = f["label"] if len(fields) > 1 and f["label"] else (f"({n})" if len(fields) > 1 else "")
            f["langLabel"] = LANG_LABEL.get(f["lang"], f["lang"])
        pages.append({"part": mn["part"], "partTitle": mn["part"], "main": mn["id"], "mainTitle": mn["title"],
                      "id": pid, "label": label, "sub": sub, "intro": intro,
                      "question": render(q), "fields": fields,
                      "lang": fields[0]["lang"] if fields else "text",
                      "template": fields[0]["template"] if fields else "", "learn": learn, "_schema": schema, "_refs": refs,
                      "_qmd": "\n".join(q).strip(), "_intro_md": intro_md})

    for mn in mains:
        body_l = mn["lines"]
        subs = [i for i, l in enumerate(body_l) if l.startswith("### ")]
        if not subs:
            page(mn, mn["id"], mn["id"], "", "", "", body_l)
            continue
        intro_lines = take_markers(body_l[:subs[0]])[0]
        intro, intro_md = render(intro_lines), "\n".join(intro_lines).strip()
        for k, (a, b) in enumerate(zip(subs, subs[1:] + [len(body_l)]), 1):
            h = body_l[a][4:].strip()
            mid = re.escape(mn["id"])
            if h.lower().startswith("erklärung"):
                pid, label, sub = f"{mn['id']}.E", f"{mn['id']} {h}", "E"
            elif re.match(rf"^{mid}\s*(\w)\)$", h):
                x = re.match(rf"^{mid}\s*(\w)\)$", h).group(1)
                pid, label, sub = mn["id"] + x, f"{mn['id']} {x})", x
            elif re.match(rf"^{mid}\.(\d+)$", h):
                x = re.match(rf"^{mid}\.(\d+)$", h).group(1)
                pid, label, sub = f"{mn['id']}.{x}", h, x
            else:
                pid, label, sub = f"{mn['id']}.{k}", h, str(k)
            page(mn, pid, label, sub, intro, intro_md, body_l[a + 1:b])

    by_id = {p["id"]: p for p in pages}
    for p in pages:
        p["refs"] = [{"label": by_id[r]["label"], "html": by_id[r]["question"]}
                     for r in p.pop("_refs") if r in by_id and r != p["id"]]
        names = p.pop("_schema")
        missing = [t for t in names if t not in anhang]
        if missing:
            raise BlattFehler(f"{p['label']}: Anhang-Abschnitt „{', '.join(missing)}“ gibt es nicht.")
        p["schema"] = [{"name": t, "html": anhang[t]} for t in names]
        p["langLabel"] = LANG_LABEL.get(p["lang"], p["lang"])
    return {"slug": slug, "title": title, "subtitle": subtitle,
            "beschreibung": meta.get("beschreibung") or meta.get("description") or "",
            "anhang_name": anhang_name,
            "pages": pages, "schema": [{"name": k, "html": v} for k, v in anhang.items()],
            "tasks": sum(1 for p in pages if not p["learn"])}


# ---------------------------------------------------------------- Blätter, Besitz und Freigabe

_CACHE = {}


def meta_lesen(slug):
    m = read_json(BLAETTER / f"{slug}.json", {})
    meta = {"owner": m.get("owner") or "system", "sichtbarkeit": m.get("sichtbarkeit", "privat"),
            "geteilt": list(m.get("geteilt", [])), "erstellt": m.get("erstellt", "")}
    meta["bearbeiten"] = bool(m.get("bearbeiten"))
    if isinstance(m.get("quelle"), dict):
        meta["quelle"] = {"slug": str(m["quelle"].get("slug", "")), "owner": str(m["quelle"].get("owner", ""))}
    return meta


def meta_schreiben(slug, meta):
    atomic_write(BLAETTER / f"{slug}.json", json.dumps(meta, ensure_ascii=False, indent=1))


def alle_slugs():
    out = []
    for f in BLAETTER.rglob("*.md"):
        s2 = f.relative_to(BLAETTER).with_suffix("").as_posix()
        if SLUG_RE.match(s2):
            out.append(s2)
    return sorted(out)


def namensraum_besitzer(slug, user):
    """Gehört der oberste Teil des slugs (z. B. „kurs“ bei „kurs/blatt-1“) schon jemand anderem? Dann dessen Name."""
    kopf = slug.split("/")[0]
    for s2 in alle_slugs():
        if s2 == kopf or s2.startswith(kopf + "/"):
            o = meta_lesen(s2)["owner"]
            if o != user:
                return o
    return None


def leere_ordner_weg(path, bis):
    """Entfernt leer gewordene Unterordner (nach Löschen/Umbenennen von Unterseiten)."""
    d = path.parent
    while d != bis and bis in d.parents:
        try:
            d.rmdir()
        except OSError:
            break
        d = d.parent


def blatt_laden(slug):
    """Liefert {"blatt", "meta", "file"} oder {"error", "meta", "file"}; None, wenn es den slug nicht gibt."""
    f = BLAETTER / f"{slug}.md"
    if not SLUG_RE.match(slug) or not f.exists():
        return None
    meta = meta_lesen(slug)
    try:
        text = f.read_text(encoding="utf-8")
        name = frontmatter(text)[0].get("anhang", "").lower()
        ap = anhang_pfad(meta["owner"], name) if name and ANHANG_RE.match(name) else None
        key = (f.stat().st_mtime_ns, meta["owner"], ap.stat().st_mtime_ns if ap and ap.exists() else 0)
        hit = _CACHE.get(slug)
        if hit and hit[0] == key:
            b = hit[1]
        else:
            b = parse_blatt(text, meta["owner"], slug=slug)
            _CACHE[slug] = (key, b)
        return {"blatt": b, "meta": meta, "file": f}
    except Exception as e:
        return {"error": str(e) if isinstance(e, BlattFehler) else f"Lesefehler: {e}", "meta": meta, "file": f}


def darf_sehen(user, meta):
    return meta["owner"] == user or meta["sichtbarkeit"] == "global" or user in meta["geteilt"]


def darf_bearbeiten(user, meta):
    """Besitzer immer; andere, wenn der Besitzer „andere dürfen bearbeiten“ eingeschaltet hat und sie es sehen."""
    return meta["owner"] == user or (meta.get("bearbeiten", False) and darf_sehen(user, meta))


def alle_benutzer():
    return sorted(n for n in lade_nutzer() if n not in RESERVED_USERS)


def nutzer_existiert(user):
    return user in lade_nutzer()


def namen_pruefen(namen, ich):
    """Prüft eine Liste von Benutzernamen fürs Teilen. Liefert (gültige, Fehlertext)."""
    if isinstance(namen, str):
        namen = re.split(r"[,\s]+", namen)
    namen = sorted({str(n).strip().lower() for n in (namen or []) if str(n).strip()})
    alle = lade_nutzer()
    fehlt = [n for n in namen if n not in alle]
    if fehlt:
        return [], f"Diese Benutzer gibt es nicht: {', '.join(fehlt)}."
    return [n for n in namen if n != ich], ""


def blatt_import(user, markdown, anhang="", save=False, overwrite=False, sichtbarkeit=None, teilen_mit=None,
                 andere_bearbeiten=None):
    """Prüft (und speichert) ein Blatt. Gemeinsam für Webseite und MCP."""
    text = clean_paste(str(markdown or ""))
    anhang_text = clean_paste(str(anhang)) if str(anhang or "").strip() else None
    try:
        kopf_slug = frontmatter(text)[0].get("slug", "").strip().lower()
    except BlattFehler as e:
        return {"ok": False, "error": str(e)}
    if SLUG_RE.match(kopf_slug or "-") and (BLAETTER / f"{kopf_slug}.md").exists():
        m0 = meta_lesen(kopf_slug)
        if m0["owner"] != user and darf_bearbeiten(user, m0):  # fremdes Blatt, Bearbeiten erlaubt: nur Inhalt
            if save and not overwrite:
                return {"ok": False, "exists": True, "slug": kopf_slug, "owner": m0["owner"],
                        "error": f"„{kopf_slug}“ gehört {m0['owner']}; du darfst es bearbeiten (zum Ersetzen: überschreiben)."}
            r = blatt_inhalt_speichern(user, kopf_slug, text, anhang_text, save=save)
            return {**r, "bearbeitbar": True} if r.get("ok") and not save else r
    try:
        if not frontmatter(text)[0].get("slug"):
            raise BlattFehler("Im Kopf fehlt „slug: …“.")
        b = parse_blatt(text, user, anhang_text=anhang_text)
        if sichtbarkeit not in (None, "", "privat", "global"):
            raise BlattFehler("sichtbarkeit muss „privat“ oder „global“ sein.")
        neu_geteilt, fehler = namen_pruefen(teilen_mit, user) if teilen_mit else ([], "")
        if fehler:
            raise BlattFehler(fehler)
    except BlattFehler as e:
        return {"ok": False, "error": str(e)}
    slug = b["slug"]
    with LOCK:
        exists = (BLAETTER / f"{slug}.md").exists()
        meta = meta_lesen(slug) if exists else None
        info = {"ok": True, "slug": slug, "title": b["title"], "pages": len(b["pages"]), "tasks": b["tasks"],
                "exists": exists, "anhang": b["anhang_name"], "url": f"{base_url()}/{slug}"}
        ns = None if exists else namensraum_besitzer(slug, user)
        if ns:
            frei = freier_slug(f"{user}-{slug.replace('/', '-')}")
            return {**info, "ok": False, "fremd": True, "vorschlag": frei,
                    "error": f"Der Bereich „{slug.split('/')[0]}/…“ gehört {ns}. Bitte einen anderen slug wählen, "
                             f"z. B. „{frei}“."}
        if exists and meta["owner"] != user:
            frei = freier_slug(slug)
            return {**info, "ok": False, "fremd": True, "vorschlag": frei,
                    "error": f"Der slug „{slug}“ ist schon vergeben. Bitte einen anderen wählen, z. B. „{frei}“."}
        if not save:
            return info
        if exists and not overwrite:
            return {**info, "ok": False, "error": f"Du hast schon ein Blatt mit dem slug „{slug}“ "
                                                  f"(zum Ersetzen: überschreiben)."}
    with LOCK:
        meta = meta or {"owner": user, "sichtbarkeit": "privat", "geteilt": [],
                        "erstellt": datetime.now().isoformat(timespec="seconds")}
        if sichtbarkeit:
            meta["sichtbarkeit"] = sichtbarkeit
        if andere_bearbeiten is not None:
            meta["bearbeiten"] = bool(andere_bearbeiten)
        meta["geteilt"] = sorted(set(meta["geteilt"]) | set(neu_geteilt))
        if b["anhang_name"] and anhang_text:
            atomic_write(anhang_pfad(user, b["anhang_name"]), anhang_text)
        atomic_write(BLAETTER / f"{slug}.md", text)
        meta_schreiben(slug, meta)
    return {**info, "saved": True, "sichtbarkeit": meta["sichtbarkeit"], "geteilt": meta["geteilt"],
            "andere_bearbeiten": meta.get("bearbeiten", False)}


def anhang_anderswo(owner, name, slug):
    """Andere Blätter desselben Besitzers, die denselben Anhang benutzen."""
    out = []
    for s2 in alle_slugs():
        if s2 == slug or meta_lesen(s2)["owner"] != owner:
            continue
        try:
            if frontmatter((BLAETTER / f"{s2}.md").read_text(encoding="utf-8"))[0].get("anhang", "").lower() == name:
                out.append(s2)
        except (OSError, BlattFehler):
            pass
    return out


def blatt_inhalt_speichern(user, slug, markdown, anhang=None, save=True):
    """Ersetzt den Inhalt eines Blatts (Besitzer oder Bearbeiter). slug und Freigabe bleiben."""
    e = blatt_laden(slug)
    if not e or not darf_bearbeiten(user, e["meta"]):
        return {"ok": False, "error": f"Du darfst das Blatt „{slug}“ nicht bearbeiten."}
    owner = e["meta"]["owner"]
    try:
        text = frontmatter_setzen(clean_paste(str(markdown or "")), slug=slug)
        anhang_text = clean_paste(str(anhang)) if str(anhang or "").strip() else None
        b = parse_blatt(text, owner, slug=slug, anhang_text=anhang_text)
    except (BlattFehler, AttributeError) as ex:
        return {"ok": False, "error": str(ex) if isinstance(ex, BlattFehler) else "Der Kopf (---) wird nicht geschlossen."}
    info = {"ok": True, "slug": slug, "title": b["title"], "pages": len(b["pages"]), "tasks": b["tasks"],
            "exists": True, "anhang": b["anhang_name"], "url": f"{base_url()}/{slug}", "owner": owner}
    if b["anhang_name"] and anhang_text and owner != user:
        andere = anhang_anderswo(owner, b["anhang_name"], slug)
        if andere:
            return {**info, "ok": False, "error": f"Der Anhang „{b['anhang_name']}“ wird auch von anderen Blättern "
                                                  f"von {owner} benutzt ({', '.join(andere)}); nur {owner} kann ihn ändern."}
    if not save:
        return info
    with LOCK:
        if b["anhang_name"] and anhang_text:
            atomic_write(anhang_pfad(owner, b["anhang_name"]), anhang_text)
        atomic_write(BLAETTER / f"{slug}.md", text)
        _CACHE.pop(slug, None)
    meta = meta_lesen(slug)
    return {**info, "saved": True, "sichtbarkeit": meta["sichtbarkeit"], "geteilt": meta["geteilt"],
            "andere_bearbeiten": meta.get("bearbeiten", False)}


def blatt_freigeben(user, slug, sichtbarkeit=None, teilen_mit=None, nicht_mehr_teilen_mit=None,
                    geteilt=None, andere_bearbeiten=None):
    e = blatt_laden(slug)
    if not e or e["meta"]["owner"] != user:
        return {"ok": False, "error": f"Du hast kein Blatt mit dem slug „{slug}“."}
    if sichtbarkeit not in (None, "", "privat", "global"):
        return {"ok": False, "error": "sichtbarkeit muss „privat“ oder „global“ sein."}
    dazu, fehler = namen_pruefen(teilen_mit, user) if teilen_mit else ([], "")
    if fehler:
        return {"ok": False, "error": fehler}
    if geteilt is not None:
        liste, fehler = namen_pruefen(geteilt, user)
        if fehler:
            return {"ok": False, "error": fehler}
    weg = {str(n).strip().lower() for n in (re.split(r"[,\s]+", nicht_mehr_teilen_mit)
                                             if isinstance(nicht_mehr_teilen_mit, str) else nicht_mehr_teilen_mit or [])}
    with LOCK:
        meta = meta_lesen(slug)
        if sichtbarkeit:
            meta["sichtbarkeit"] = sichtbarkeit
        if andere_bearbeiten is not None:
            meta["bearbeiten"] = bool(andere_bearbeiten)
        basis = set(liste) if geteilt is not None else set(meta["geteilt"])
        meta["geteilt"] = sorted((basis | set(dazu)) - weg)
        meta_schreiben(slug, meta)
    return {"ok": True, "slug": slug, "sichtbarkeit": meta["sichtbarkeit"], "geteilt": meta["geteilt"],
            "andere_bearbeiten": meta["bearbeiten"], "url": f"{base_url()}/{slug}"}


def blatt_loeschen(user, slug):
    e = blatt_laden(slug)
    if not e or e["meta"]["owner"] != user:
        return {"ok": False, "error": f"Du hast kein Blatt mit dem slug „{slug}“."}
    with LOCK:
        for f in (BLAETTER / f"{slug}.md", BLAETTER / f"{slug}.json"):
            f.unlink(missing_ok=True)
        leere_ordner_weg(BLAETTER / f"{slug}.md", BLAETTER)
        for f in list(NUTZER_DIR.glob(f"*/antworten/{slug}.json")) + list(NUTZER_DIR.glob(f"*/antworten/{slug}_antworten.md")):
            f.unlink(missing_ok=True)
            leere_ordner_weg(f, NUTZER_DIR / f.relative_to(NUTZER_DIR).parts[0] / "antworten")
        _CACHE.pop(slug, None)
        for f in NUTZER_DIR.glob("*/einstellungen.json"):
            cfg = read_json(f, {})
            if slug in cfg.get("ausgeblendet", []):
                cfg["ausgeblendet"] = [x for x in cfg["ausgeblendet"] if x != slug]
                atomic_write(f, json.dumps(cfg, ensure_ascii=False, indent=1))
    return {"ok": True, "slug": slug, "geloescht": True}


def frontmatter_setzen(text, **felder):
    """Setzt Felder im Kopf (---) eines Blatts; legt den Kopf an, wenn er fehlt."""
    text = text.replace("\r\n", "\n")
    head, rest = [], text
    if text.startswith("---"):
        end = re.search(r"(?m)^---\s*$", text[3:])
        head, rest = text[3:3 + end.start()].strip("\n").split("\n"), text[3 + end.end():]
    for k, v in felder.items():
        for i, line in enumerate(head):
            if ":" in line and line.split(":", 1)[0].strip().lower() == k:
                head[i] = f"{k}: {v}"
                break
        else:
            head.append(f"{k}: {v}")
    return "---\n" + "\n".join(l for l in head if l.strip()) + "\n---\n\n" + rest.lstrip("\n")


def freier_slug(basis, user=None):
    basis = re.sub(r"-+", "-", re.sub(r"[^a-z0-9/-]+", "-", str(basis).lower()))
    teile = [t.strip("-")[:38].strip("-") for t in basis.split("/") if t.strip("-")][:4] or ["kopie"]
    for n in range(1, 100):
        letzte = teile[-1] if n == 1 else f"{teile[-1][:38 - len(str(n))]}-{n}"
        kandidat = "/".join(teile[:-1] + [letzte])
        if (not slug_fehler(kandidat) and not (BLAETTER / f"{kandidat}.md").exists()
                and (user is None or not namensraum_besitzer(kandidat, user))):
            return kandidat
    return f"kopie-{secrets.token_hex(3)}"


def blatt_kopieren(user, slug, neuer_slug=None, titel=None):
    """Legt eine eigene, private Kopie eines sichtbaren Blatts an (mit Anhang und den eigenen Antworten)."""
    e = blatt_laden(slug)
    if not e or not darf_sehen(user, e["meta"]) or "error" in e:
        return {"ok": False, "error": f"Kein Blatt mit dem slug „{slug}“."}
    neuer_slug = str(neuer_slug or "").strip().strip("/").lower() or freier_slug(f"{slug.replace('/', '-')}-{user}", user)
    text = e["file"].read_text(encoding="utf-8")
    owner = e["meta"]["owner"]
    felder = {"slug": neuer_slug}
    if titel:
        felder["title"] = str(titel).strip()[:200]
    anhang_text = ""
    name = frontmatter(text)[0].get("anhang", "").lower()
    if name and ANHANG_RE.match(name) and anhang_pfad(owner, name).exists():
        anhang_text = anhang_pfad(owner, name).read_text(encoding="utf-8")
        mein = anhang_pfad(user, name)
        if owner != user and mein.exists() and mein.read_text(encoding="utf-8") != anhang_text:
            felder["anhang"] = neuer_slug.replace("/", "-")[:41].strip("-")  # eigener Anhang gleichen Namens bleibt
    r = blatt_import(user, frontmatter_setzen(text, **felder), anhang_text, save=True)
    if not r.get("ok"):
        return r
    with LOCK:
        meta = meta_lesen(neuer_slug)
        meta["quelle"] = {"slug": slug, "owner": owner}
        meta_schreiben(neuer_slug, meta)
        alt = load_answers(user, slug).get("answers", {})
        ziel = Bereich(user).antworten / f"{neuer_slug}.json"
        if alt and not ziel.exists():
            atomic_write(ziel, json.dumps({"answers": alt, "saved": datetime.now().isoformat(timespec="seconds")},
                                          ensure_ascii=False, indent=1))
    return {**r, "kopie_von": slug, "antworten_uebernommen": len(alt)}


def blatt_umbenennen(user, slug, neuer_slug):
    """Gibt einem eigenen Blatt eine neue Adresse; Antworten aller Benutzer ziehen mit."""
    e = blatt_laden(slug)
    if not e or e["meta"]["owner"] != user:
        return {"ok": False, "error": f"Du hast kein Blatt mit dem slug „{slug}“."}
    neuer_slug = str(neuer_slug or "").strip().strip("/").lower()
    if slug_fehler(neuer_slug):
        return {"ok": False, "error": slug_fehler(neuer_slug)}
    ns = namensraum_besitzer(neuer_slug, user)
    if ns:
        return {"ok": False, "error": f"Der Bereich „{neuer_slug.split('/')[0]}/…“ gehört {ns}."}
    if neuer_slug == slug:
        return {"ok": True, "slug": slug, "url": f"{base_url()}/{slug}"}
    with LOCK:
        if (BLAETTER / f"{neuer_slug}.md").exists():
            frei = freier_slug(neuer_slug)
            return {"ok": False, "vorschlag": frei,
                    "error": f"Der slug „{neuer_slug}“ ist schon vergeben, z. B. „{frei}“ wäre frei."}
        atomic_write(BLAETTER / f"{neuer_slug}.md", frontmatter_setzen(e["file"].read_text(encoding="utf-8"), slug=neuer_slug))
        meta_schreiben(neuer_slug, meta_lesen(slug))
        for d in NUTZER_DIR.iterdir():
            for alt, neu in ((f"{slug}.json", f"{neuer_slug}.json"), (f"{slug}_antworten.md", f"{neuer_slug}_antworten.md")):
                src = d / "antworten" / alt
                if src.exists():
                    dst = d / "antworten" / neu
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    src.replace(dst)
                    leere_ordner_weg(src, d / "antworten")
        for f in NUTZER_DIR.glob("*/einstellungen.json"):
            cfg = read_json(f, {})
            if slug in cfg.get("ausgeblendet", []):
                cfg["ausgeblendet"] = sorted({neuer_slug if x == slug else x for x in cfg["ausgeblendet"]})
                atomic_write(f, json.dumps(cfg, ensure_ascii=False, indent=1))
        (BLAETTER / f"{slug}.md").unlink(missing_ok=True)
        (BLAETTER / f"{slug}.json").unlink(missing_ok=True)
        leere_ordner_weg(BLAETTER / f"{slug}.md", BLAETTER)
        _CACHE.pop(slug, None)
    return {"ok": True, "slug": neuer_slug, "alt": slug, "url": f"{base_url()}/{neuer_slug}"}


def slug_pruefen(user, slug):
    slug = str(slug or "").strip().strip("/").lower()
    if slug_fehler(slug):
        return {"slug": slug, "gueltig": False, "frei": False,
                "vorschlag": freier_slug(slug or "blatt", user), "hinweis": slug_fehler(slug)}
    e = blatt_laden(slug)
    ns = None if e else namensraum_besitzer(slug, user)
    if ns:
        return {"slug": slug, "gueltig": True, "frei": False, "bereich_von": ns,
                "vorschlag": freier_slug(f"{user}-{slug.replace('/', '-')}", user),
                "hinweis": f"Der Bereich „{slug.split('/')[0]}/…“ gehört {ns}."}
    if not e:
        return {"slug": slug, "gueltig": True, "frei": True, "url": f"{base_url()}/{slug}"}
    eigenes = e["meta"]["owner"] == user
    return {"slug": slug, "gueltig": True, "frei": False, "eigenes": eigenes,
            **({"hinweis": "Dein eigenes Blatt: mit ueberschreiben=true ersetzen."} if eigenes
               else {"vorschlag": freier_slug(slug)})}


def blatt_ausblenden(user, slug, einblenden=False):
    """Blendet ein fremdes (geteiltes oder globales) Blatt in der eigenen Übersicht aus oder wieder ein."""
    e = blatt_laden(slug)
    if not einblenden and (not e or not darf_sehen(user, e["meta"])):
        return {"ok": False, "error": f"Kein Blatt mit dem slug „{slug}“."}
    if e and e["meta"]["owner"] == user:
        return {"ok": False, "error": "Eigene Blätter kann man nicht ausblenden, nur löschen."}
    b = Bereich(user)
    with LOCK:
        cfg = b.einstellungen()
        weg = set(cfg.get("ausgeblendet", []))
        (weg.discard if einblenden else weg.add)(slug)
        cfg["ausgeblendet"] = sorted(weg)
        b.speichere_einstellungen(cfg)
    return {"ok": True, "slug": slug, "ausgeblendet": not einblenden}


def antworten_zuruecksetzen(user, slug):
    """Löscht die eigenen Antworten zu einem Blatt. Die Generation verhindert, dass alte Browser-Stände sie zurückholen."""
    e = blatt_laden(slug)
    if not e or not darf_sehen(user, e["meta"]) or "error" in e:
        return {"ok": False, "error": f"Kein Blatt mit dem slug „{slug}“."}
    with LOCK:
        gen = int(load_answers(user, slug).get("gen", 0)) + 1
        atomic_write(Bereich(user).antworten / f"{slug}.json",
                     json.dumps({"answers": {}, "gen": gen, "saved": datetime.now().isoformat(timespec="seconds")},
                                ensure_ascii=False, indent=1))
        write_markdown(user, e["blatt"], {})
    return {"ok": True, "slug": slug, "gen": gen}


def antworten_mergen(user, blatt, slug, neu, gen):
    """Führt Antworten pro Aufgabe zusammen (neuester Zeitstempel gewinnt). Liefert die aktuelle Generation
    oder None, wenn der Browser einen veralteten Stand (vor dem Zurücksetzen) schickt."""
    with LOCK:
        alt = load_answers(user, slug)
        aktuell = int(alt.get("gen", 0))
        if gen < aktuell:
            return None, aktuell
        merged = dict(alt.get("answers", {}))
        for k, v in neu.items():
            if k not in merged or v["t"] >= int(merged[k].get("t", 0)):
                merged[k] = v
        atomic_write(Bereich(user).antworten / f"{slug}.json",
                     json.dumps({"answers": merged, "gen": aktuell, "saved": datetime.now().isoformat(timespec="seconds")},
                                ensure_ascii=False, indent=1))
        write_markdown(user, blatt, merged)
    return merged, aktuell


# ---------------------------------------------------------------- Antworten

def is_answered(text, template):
    return bool(text.strip()) and text.strip() != template.strip()


def felder_beantwortet(p, answers):
    return [is_answered(answers.get(f["id"], {}).get("text", ""), f["template"]) for f in p["fields"]]


def task_done(p, answers):
    """Beantwortet, wenn alle Felder der Aufgabe ausgefüllt sind."""
    return not p["learn"] and all(felder_beantwortet(p, answers))


def antwort_md(p, answers):
    """Die Antworten einer Aufgabe als Markdown (bei mehreren Feldern mit deren Bezeichnung)."""
    out, mehrere = [], len(p["fields"]) > 1
    for f in p["fields"]:
        text = answers.get(f["id"], {}).get("text", "")
        if mehrere:
            out += [f"**{f['label']}**", ""]
        if is_answered(text, f["template"]):
            fence = "````" if "```" in text else "```"
            out += [fence + f["lang"], text.rstrip("\n"), fence, ""]
        else:
            out += ["_(leer)_", ""]
    return out


def load_answers(user, slug):
    return read_json(Bereich(user).antworten / f"{slug}.json", {"answers": {}})


def count_done(blatt, answers):
    return sum(1 for p in blatt["pages"] if task_done(p, answers))


def write_markdown(user, blatt, answers):
    tasks = [p for p in blatt["pages"] if not p["learn"]]
    now = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
    out = [f"# Antworten {blatt['title']}", "",
           f"Stand: {now} · beantwortet: {count_done(blatt, answers)} / {len(tasks)}", ""]
    part = None
    for p in tasks:
        if p["partTitle"] != part:
            part = p["partTitle"]
            out += ["---", "", f"# {part}", ""]
        out += [f"## {p['label']} – {p['mainTitle']}", ""]
        out += antwort_md(p, answers)
    atomic_write(Bereich(user).antworten / f"{blatt['slug']}_antworten.md", "\n".join(out))


def antworten_bericht(user, slug, von=None, nur_beantwortete=False):
    """Aufgaben samt Antworten als Markdown, zum Korrigieren durch eine KI."""
    e = blatt_laden(slug)
    if not e or not darf_sehen(user, e["meta"]):
        raise BlattFehler(f"Kein Blatt mit dem slug „{slug}“.")
    if "error" in e:
        raise BlattFehler(e["error"])
    von = (von or user).strip().lower()
    if von != user and not (e["meta"]["owner"] == user and von in e["meta"]["geteilt"]):
        raise BlattFehler("Fremde Antworten sieht nur der Besitzer, und nur von Benutzern, mit denen er das Blatt direkt geteilt hat.")
    b = e["blatt"]
    saved = load_answers(von, slug)
    ans = saved.get("answers", {})
    tasks = [p for p in b["pages"] if not p["learn"]]
    out = [f"# Antworten von {von}: {b['title']} (/{slug})", "",
           f"Gespeichert: {saved.get('saved') or 'noch nie'} · beantwortet: {count_done(b, ans)} / {len(tasks)}", ""]
    main = None
    for p in tasks:
        if nur_beantwortete and not any(felder_beantwortet(p, ans)):
            continue
        if p["main"] != main:
            main = p["main"]
            out += [f"## {p['main']} – {p['mainTitle']}", ""]
            if p["_intro_md"]:
                out += ["**Material zum Thema:**", "", p["_intro_md"], ""]
        out += [f"### {p['label']}", "", "**Aufgabe:**", "", p["_qmd"], "", "**Antwort:**", ""]
        out += antwort_md(p, ans)
    return "\n".join(out)


def uebersicht(user, bereich=None):
    """Alle Blätter, die der Benutzer sehen darf, gruppiert (optional nur unterhalb eines Bereichs)."""
    eigene, geteilt, global_, fehler, versteckt = [], [], [], [], []
    weg = set(Bereich(user).einstellungen().get("ausgeblendet", []))
    for slug in alle_slugs():
        if bereich and not (slug == bereich or slug.startswith(bereich + "/")):
            continue
        e = blatt_laden(slug)
        meta = e["meta"]
        if not darf_sehen(user, meta):
            continue
        if "error" in e:
            if meta["owner"] == user:
                fehler.append({"slug": slug, "error": e["error"]})
            continue
        b = e["blatt"]
        saved = load_answers(user, slug)
        item = {"slug": slug, "title": b["title"], "subtitle": b["subtitle"], "beschreibung": b["beschreibung"],
                "owner": meta["owner"], "sichtbarkeit": meta["sichtbarkeit"], "tasks": b["tasks"],
                "done": count_done(b, saved.get("answers", {})), "saved": saved.get("saved", ""),
                "url": f"{base_url()}/{slug}", "mtime": e["file"].stat().st_mtime,
                "bearbeitbar": darf_bearbeiten(user, meta), "andere_bearbeiten": meta.get("bearbeiten", False)}
        if meta.get("quelle"):
            item["quelle"] = meta["quelle"]
        if meta["owner"] == user:
            item["geteilt"] = meta["geteilt"]
            item["empfaenger"] = []
            for u in meta["geteilt"]:
                s = load_answers(u, slug)
                item["empfaenger"].append({"user": u, "done": count_done(b, s.get("answers", {})),
                                           "saved": s.get("saved", "")})
            eigene.append(item)
        elif slug in weg:
            versteckt.append(item)
        elif user in meta["geteilt"]:
            geteilt.append(item)
        else:
            global_.append(item)
    for lst in (eigene, geteilt, global_, versteckt):
        lst.sort(key=lambda x: -x["mtime"])
        for x in lst:
            x.pop("mtime")
    return {"eigene": eigene, "geteilt": geteilt, "global": global_, "ausgeblendet": versteckt, "fehler": fehler}


# ---------------------------------------------------------------- Benutzer, Sitzungen, Schutz

def lade_nutzer():
    return read_json(NUTZER_DATEI, {})


def pw_hash(pw, salt):
    return hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, PBKDF2_RUNDEN).hex()


def nutzer_anlegen(user, pw):
    with LOCK:
        nutzer = lade_nutzer()
        if user in nutzer:
            raise ValueError("Diesen Benutzernamen gibt es schon.")
        salt = secrets.token_bytes(16)
        nutzer[user] = {"salt": salt.hex(), "hash": pw_hash(pw, salt),
                        "angelegt": datetime.now().isoformat(timespec="seconds")}
        atomic_write(NUTZER_DATEI, json.dumps(nutzer, indent=1))
    for d in (Bereich(user).anhaenge, Bereich(user).antworten):
        d.mkdir(parents=True, exist_ok=True)


def passwort_setzen(user, pw):
    with LOCK:
        nutzer = lade_nutzer()
        salt = secrets.token_bytes(16)
        nutzer[user].update({"salt": salt.hex(), "hash": pw_hash(pw, salt)})
        atomic_write(NUTZER_DATEI, json.dumps(nutzer, indent=1))


def passwort_ok(user, pw):
    n = lade_nutzer().get(user)
    if not n:
        pw_hash(pw, b"\0" * 16)  # gleiche Rechenzeit wie bei einem echten Benutzer
        return False
    return hmac.compare_digest(n["hash"], pw_hash(pw, bytes.fromhex(n["salt"])))


_TOKEN_CACHE = {}


KI_RE = re.compile(r"^[\x21-\x7e]{1,100}$")   # sichtbare ASCII-Zeichen, kein Leerzeichen


def ki_schluessel(user):
    return (lade_nutzer().get(user) or {}).get("ki", "")


def ki_schluessel_setzen(user, schluessel=None):
    """Fester KI-Schlüssel des Benutzers (unabhängig vom Login-Passwort). None = zufällig erzeugen."""
    schluessel = secrets.token_urlsafe(18) if schluessel is None else str(schluessel).strip()
    if not KI_RE.match(schluessel):
        return {"ok": False, "error": "KI-Schlüssel: 1–100 Zeichen, keine Leerzeichen, keine Umlaute."}
    with LOCK:
        nutzer = lade_nutzer()
        nutzer[user]["ki"] = schluessel
        atomic_write(NUTZER_DATEI, json.dumps(nutzer, indent=1))
    _TOKEN_CACHE.clear()
    return {"ok": True, "schluessel": schluessel}


def token_nutzer(token):
    """MCP-Token <schlüssel>_<username> prüfen. Ist kein KI-Schlüssel gesetzt, gilt das Login-Passwort.
    Liefert den Benutzernamen oder None."""
    if "_" not in token:
        return None
    pw, user = token.rsplit("_", 1)
    n = lade_nutzer().get(user)
    if not n or not pw:
        return None
    if n.get("ki"):
        return user if secrets.compare_digest(pw.encode("utf-8"), n["ki"].encode("utf-8")) else None
    key = hashlib.sha256(token.encode("utf-8")).hexdigest()
    if _TOKEN_CACHE.get(key) == n["hash"]:
        return user
    if passwort_ok(user, pw):
        _TOKEN_CACHE[key] = n["hash"]
        return user
    return None


_FEHLVERSUCHE = {}


def gesperrt(key, limit=10, fenster=600):
    now = time.time()
    lst = [t for t in _FEHLVERSUCHE.get(key, []) if now - t < fenster]
    _FEHLVERSUCHE[key] = lst
    return len(lst) >= limit


def fehlversuch(key):
    _FEHLVERSUCHE.setdefault(key, []).append(time.time())


GEHEIM = b""


def geheimnis():
    if not GEHEIM_DATEI.exists():
        atomic_write(GEHEIM_DATEI, secrets.token_hex(32))
    return GEHEIM_DATEI.read_text(encoding="utf-8").strip().encode()


def sitzung_wert(user):
    stamp = lade_nutzer()[user]["hash"][:8]  # Passwortwechsel beendet alte Sitzungen
    msg = f"{user}:{int(time.time()) + SITZUNG_TAGE * 86400}:{stamp}"
    return msg + ":" + hmac.new(GEHEIM, msg.encode(), "sha256").hexdigest()


def sitzung_nutzer(cookie_header):
    if not cookie_header:
        return None
    try:
        user, exp, stamp, sig = SimpleCookie(cookie_header)[COOKIE].value.split(":")
        msg = f"{user}:{exp}:{stamp}"
        if not hmac.compare_digest(sig, hmac.new(GEHEIM, msg.encode(), "sha256").hexdigest()):
            return None
        n = lade_nutzer().get(user)
        if int(exp) < time.time() or not n or n["hash"][:8] != stamp:
            return None
        return user
    except Exception:
        return None


def cookie_header(value, max_age):
    c = f"{COOKIE}={value}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Lax"
    return c + "; Secure" if base_url().startswith("https://") else c


# ---------------------------------------------------------------- Seiten

def json_script(obj):
    return json.dumps(obj, ensure_ascii=False).replace("<", "\\u003c")


ICONS = {"/favicon.ico": ("favicon.ico", "image/x-icon"), "/favicon.svg": ("favicon.svg", "image/svg+xml"),
         "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png"),
         "/icon-192.png": ("icon-192.png", "image/png"), "/icon-512.png": ("icon-512.png", "image/png")}
ICON_LINKS = ('<link rel="icon" href="/favicon.ico" sizes="32x32">\n'
              '<link rel="icon" href="/favicon.svg" type="image/svg+xml">\n'
              '<link rel="apple-touch-icon" href="/apple-touch-icon.png">\n')


def vorlage(name):
    text = (VORLAGE / name).read_text(encoding="utf-8")
    return (text.replace("__CSS__", (VORLAGE / "basis.css").read_text(encoding="utf-8"))
            .replace("__TEILEN_JS__", (VORLAGE / "teilen.js").read_text(encoding="utf-8"))
            .replace("</head>", ICON_LINKS + "</head>", 1))


def page_blatt(user, e):
    b, meta = e["blatt"], e["meta"]
    pages = [{k: v for k, v in p.items() if not k.startswith("_")} for p in b["pages"]]
    sub = b["subtitle"]
    if meta["owner"] != user:
        sub = (sub + " · " if sub else "") + f"von {meta['owner']}"
    eltern = b["slug"].rsplit("/", 1)[0] if "/" in b["slug"] else ""
    cfg = {"kw": {"sql": sorted(SQL_KW), "code": sorted(CODE_KW)},
           "api": f"/api/{b['slug']}/answers", "key": f"{user}.{b['slug']}.v1", "file": b["slug"].replace("/", "_"),
           "title": b["title"], "subtitle": sub,
           "link": {"href": f"/{eltern}/", "text": f"/{eltern}"} if eltern else {"href": "/", "text": "Übersicht"},
           "slug": b["slug"], "edit": darf_bearbeiten(user, meta), "owner": meta["owner"] == user}
    tpl = (VORLAGE / "blatt.html").read_text(encoding="utf-8").replace("</head>", ICON_LINKS + "</head>", 1)
    return (tpl.replace("__TITLE__", html.escape(b["title"]))
            .replace("__CONFIG__", json_script(cfg)).replace("__DATA__", json_script({"pages": pages, "schema": b["schema"]})))


def page_start(user, bereich=None):
    return vorlage("start.html").replace("__DATA__", json_script({**uebersicht(user, bereich), "user": user,
                                                                  "bereich": bereich, "lernstand": ls_aktiv(user)}))


def page_neu(user):
    data = {"format": (VORLAGE / "format.md").read_text(encoding="utf-8"), "user": user, "public": base_url(),
            "regeln": Bereich(user).einstellungen().get("regeln", ""), "reserviert": sorted(RESERVED),
            "eigene": [x["slug"] for x in uebersicht(user)["eigene"]], "benutzer": alle_benutzer()}
    return vorlage("neu.html").replace("__DATA__", json_script(data))


def page_einstellungen(user, tab="ki"):
    data = {"user": user, "tab": tab, "ls": ls_uebersicht(user), "public": base_url(), "min": MIN_PASSWORT, "mcp": f"{base_url()}/mcp",
            "mcp_ls": f"{base_url()}/lernstand/mcp", "schluessel": ki_schluessel(user),
            "vorschlag": secrets.token_urlsafe(18), "lernstand": ls_aktiv(user)}
    return vorlage("einstellungen.html").replace("__DATA__", json_script(data))


def page_bearbeiten(user, e):
    meta = e["meta"]
    text = e["file"].read_text(encoding="utf-8")
    name = frontmatter(text)[0].get("anhang", "").lower() if "error" not in e else ""
    ap = anhang_pfad(meta["owner"], name) if name and ANHANG_RE.match(name) else None
    slug = e["file"].relative_to(BLAETTER).with_suffix("").as_posix()
    data = {"user": user, "slug": slug, "public": base_url(), "markdown": text,
            "titel": e["blatt"]["title"] if "blatt" in e else slug,
            "anhang_name": name, "anhang": ap.read_text(encoding="utf-8") if ap and ap.exists() else "",
            "owner": meta["owner"], "ich_besitzer": meta["owner"] == user, "sichtbarkeit": meta["sichtbarkeit"],
            "geteilt": meta["geteilt"], "andere_bearbeiten": meta.get("bearbeiten", False),
            "quelle": meta.get("quelle"), "benutzer": alle_benutzer(), "reserviert": sorted(RESERVED),
            "fehler": e.get("error", "")}
    return vorlage("bearbeiten.html").replace("__DATA__", json_script(data))


def page_login():
    return vorlage("login.html").replace("__DATA__", json_script({"min": MIN_PASSWORT, "registrierung": REGISTRIERUNG}))


# ---------------------------------------------------------------- MCP

DEFAULT_REGELN = ("- Kein Multiple Choice.\n"
                  "- Keine Tipps, Hinweise oder Warnungen in den Aufgaben: nur die Aufgabe selbst und das nötige Material.\n"
                  "- Ganze Sätze. Jede Aufgabe ist für sich verständlich und sagt klar, welche Ausgabe erwartet wird.")
SLUG_PROP = {"type": "string", "description": "Adresse des Blatts (a–z, 0–9, -; Unterseiten mit /, z. B. kurs/blatt-1)."}
NAMEN_PROP = {"type": "array", "items": {"type": "string"}, "description": "Benutzernamen."}

MCP_TOOLS = [
    {"name": "format_anleitung",
     "description": "Liefert die Format-Anleitung für Aufgabenblätter und die Aufgaben-Regeln des Benutzers. "
                    "Vor dem ersten blatt_speichern lesen.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "blaetter_auflisten",
     "description": "Listet alle Blätter, die der Benutzer sehen darf: eigene (mit Freigabe und Fortschritt der "
                    "Empfänger), mit ihm geteilte, globale und ausgeblendete, jeweils mit Adresse und eigenem Fortschritt.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "benutzer_auflisten",
     "description": "Listet alle Benutzernamen (zum Teilen mit teilen_mit/geteilt).",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "blatt_lesen",
     "description": "Liefert den Markdown-Quelltext eines sichtbaren Blatts (eigen, geteilt oder global), am Ende "
                    "gefolgt vom Anhang, falls es einen gibt. Damit kann man dem Benutzer bei den Aufgaben helfen "
                    "oder das Blatt bearbeiten.",
     "inputSchema": {"type": "object", "properties": {"slug": SLUG_PROP}, "required": ["slug"]}},
    {"name": "blatt_speichern",
     "description": "Prüft ein Blatt im Format aus format_anleitung und speichert es. slugs sind global eindeutig: "
                    "Ist der slug schon von jemand anderem belegt, kommt ein Fehler und ein anderer slug muss gewählt "
                    "werden. Neue Blätter sind privat, außer sichtbarkeit/teilen_mit sagen etwas anderes. Ein fremdes "
                    "Blatt, bei dem „andere dürfen bearbeiten“ an ist, lässt sich mit ueberschreiben=true im Inhalt ändern "
                    "(Freigabe bleibt beim Besitzer).",
     "inputSchema": {"type": "object", "properties": {
         "markdown": {"type": "string", "description": "Die komplette Datei im Format aus format_anleitung."},
         "slug": {"type": "string", "description": "Optional: Adresse (a–z, 0–9, -; Unterseiten mit /, z. B. kurs/blatt-1); ersetzt den slug im Kopf."},
         "titel": {"type": "string", "description": "Optional: Titel; ersetzt title im Kopf."},
         "untertitel": {"type": "string", "description": "Optional: Untertitel; ersetzt subtitle im Kopf."},
         "anhang": {"type": "string", "description": "Optional: Inhalt der Anhang-Datei, wenn der Kopf „anhang: name“ enthält."},
         "ueberschreiben": {"type": "boolean", "description": "true ersetzt ein eigenes Blatt mit gleichem slug. "
                                                               "Antworten bleiben erhalten."},
         "nur_pruefen": {"type": "boolean", "description": "true prüft nur und speichert nichts."},
         "sichtbarkeit": {"type": "string", "enum": ["privat", "global"],
                          "description": "global = für alle angemeldeten Benutzer sichtbar."},
         "teilen_mit": NAMEN_PROP,
         "andere_bearbeiten": {"type": "boolean", "description": "true: alle, die das Blatt sehen, dürfen den Inhalt bearbeiten."}},
         "required": ["markdown"]}},
    {"name": "slug_pruefen",
     "description": "Prüft, ob ein slug gültig und noch frei ist; schlägt sonst einen freien vor.",
     "inputSchema": {"type": "object", "properties": {"slug": SLUG_PROP}, "required": ["slug"]}},
    {"name": "blatt_umbenennen",
     "description": "Gibt einem eigenen Blatt eine neue Adresse (slug). Antworten aller Benutzer und Freigaben ziehen mit; "
                    "die alte Adresse ist danach frei.",
     "inputSchema": {"type": "object", "properties": {
         "slug": SLUG_PROP, "neuer_slug": {"type": "string", "description": "Die neue Adresse."}},
         "required": ["slug", "neuer_slug"]}},
    {"name": "blatt_freigeben",
     "description": "Ändert die Freigabe eines eigenen Blatts: an Benutzer schicken, Freigabe entziehen, "
                    "global (öffentlich für alle Benutzer) oder privat stellen, Bearbeiten durch andere erlauben.",
     "inputSchema": {"type": "object", "properties": {
         "slug": SLUG_PROP,
         "sichtbarkeit": {"type": "string", "enum": ["privat", "global"]},
         "teilen_mit": NAMEN_PROP,
         "nicht_mehr_teilen_mit": NAMEN_PROP,
         "geteilt": {**NAMEN_PROP, "description": "Optional: die komplette neue Empfängerliste (ersetzt die alte)."},
         "andere_bearbeiten": {"type": "boolean", "description": "true: alle, die das Blatt sehen, dürfen den Inhalt bearbeiten."}},
         "required": ["slug"]}},
    {"name": "blatt_loeschen",
     "description": "Löscht ein eigenes Blatt samt allen Antworten dazu. Der slug wird wieder frei.",
     "inputSchema": {"type": "object", "properties": {"slug": SLUG_PROP}, "required": ["slug"]}},
    {"name": "blatt_kopieren",
     "description": "Legt eine eigene, private Kopie eines sichtbaren Blatts an (z. B. eines geteilten oder globalen), "
                    "die man dann ändern, weiterschicken oder global stellen kann. Anhang und die eigenen Antworten "
                    "werden mitkopiert.",
     "inputSchema": {"type": "object", "properties": {
         "slug": SLUG_PROP,
         "neuer_slug": {"type": "string", "description": "Optional: Adresse der Kopie (Standard: <slug>-<benutzer>)."},
         "titel": {"type": "string", "description": "Optional: neuer Titel."}},
         "required": ["slug"]}},
    {"name": "blatt_ausblenden",
     "description": "Blendet ein geteiltes oder globales Blatt in der eigenen Übersicht aus (oder mit einblenden=true "
                    "wieder ein). Das Blatt selbst bleibt bestehen.",
     "inputSchema": {"type": "object", "properties": {
         "slug": SLUG_PROP,
         "einblenden": {"type": "boolean", "description": "true blendet es wieder ein."}},
         "required": ["slug"]}},
    {"name": "antworten_zuruecksetzen",
     "description": "Löscht die eigenen Antworten zu einem Blatt, um es neu zu lösen. Nur auf ausdrücklichen Wunsch.",
     "inputSchema": {"type": "object", "properties": {"slug": SLUG_PROP}, "required": ["slug"]}},
    {"name": "antworten_lesen",
     "description": "Liefert Aufgaben mit Antworten als Markdown, zum Korrigieren oder um den Lernstand zu sehen. "
                    "Ohne „benutzer“ die eigenen Antworten, bei jedem sichtbaren Blatt (eigene, geteilte, öffentliche). "
                    "Ohne „slug“: die eigenen Antworten aus ALLEN Blättern, in denen der Benutzer etwas ausgefüllt hat "
                    "(nur beantwortete Aufgaben). Der Besitzer eines Blatts kann auch die Antworten der Benutzer lesen, "
                    "mit denen er es direkt geteilt hat.",
     "inputSchema": {"type": "object", "properties": {
         "slug": {"type": "string", "description": "Adresse des Blatts; weglassen für alle Blätter. Mit „kurs/“ am Ende: alle Blätter unter kurs/."},
         "benutzer": {"type": "string", "description": "Optional: wessen Antworten (Standard: die eigenen)."},
         "nur_beantwortete": {"type": "boolean", "description": "true lässt leere Aufgaben weg."}}}},
]


NUR_LESEN = {"format_anleitung", "blaetter_auflisten", "blatt_lesen", "slug_pruefen", "benutzer_auflisten", "antworten_lesen"}
LOESCHT = {"blatt_loeschen", "antworten_zuruecksetzen"}
for _t in MCP_TOOLS:
    _t["annotations"] = {"readOnlyHint": _t["name"] in NUR_LESEN, "destructiveHint": _t["name"] in LOESCHT,
                         "openWorldHint": False}


def mcp_format(user):
    text = (VORLAGE / "format.md").read_text(encoding="utf-8").split("\n## Ausgabe", 1)[0]
    repl = {"{{TITEL}}": "nach Wunsch des Benutzers", "{{SLUG}}": "mein-blatt", "{{UNTERTITEL}}": "kurzer Untertitel",
            "{{INHALT}}": "nach Wunsch des Benutzers",
            "{{ERKLAERUNG}}": "Erklärungsseiten (`### Erklärung`) nur, wenn der Benutzer sie möchte.",
            "{{REGELN}}": Bereich(user).einstellungen().get("regeln") or DEFAULT_REGELN,
            "{{ADRESSE}}": base_url()}
    for k, v in repl.items():
        text = text.replace(k, v)
    return (text.rstrip() + "\n\n## Speichern\n\nÜbergib die komplette Datei als `markdown` an das Tool "
            "`blatt_speichern` (einen Anhang als `anhang`). slugs sind global eindeutig: einen sprechenden, "
            "eindeutigen slug wählen (a–z, 0–9, -). Zusammengehörige Blätter als Unterseiten anlegen, z. B. "
            "statistik/blatt-1, statistik/blatt-2: sie erscheinen dann gruppiert, und /statistik/ zeigt alle. Der oberste "
            "Teil (statistik) gehört dem, der ihn zuerst benutzt. Ist ein slug vergeben, einen anderen nehmen.\n")


def mcp_anleitung(user):
    return (f"Lernseiten ({base_url()}): Aufgabenblätter als Webseiten. Angemeldet als „{user}“. Du kannst alles "
            f"selbst erledigen, der Benutzer muss nichts auf der Webseite tun.\n"
            f"Neues Blatt: 1) format_anleitung lesen (Format und Regeln des Benutzers). 2) Blatt nach Wunsch des "
            f"Benutzers schreiben; einen sprechenden slug wählen und mit slug_pruefen prüfen (slugs sind für alle "
            f"Benutzer eindeutig). 3) blatt_speichern mit markdown und slug; veröffentlichen gleich dabei: "
            f"sichtbarkeit=\"global\" für alle Benutzer, teilen_mit=[namen] für bestimmte Benutzer, sonst privat. "
            f"4) Dem Benutzer die Adresse aus der Antwort ({base_url()}/<slug>) nennen. Benutzernamen fürs Teilen: "
            f"benutzer_auflisten. Zusammengehörige Blätter als Unterseiten: kurs/blatt-1, kurs/blatt-2 "
            f"(gruppiert; {base_url()}/kurs/ zeigt alle).\n"
            f"Hilfe beim Lösen: Blätter, die mit dem Benutzer geteilt oder global sind, mit blatt_lesen holen und seine "
            f"Antworten mit antworten_lesen; die Aufgaben-Nummern (z. B. A1.2) stehen im Blatt.\n"
            f"Ändern: blatt_lesen, anpassen, blatt_speichern mit ueberschreiben=true (Antworten bleiben, solange die "
            f"Aufgaben-Nummern gleich bleiben); geht bei eigenen Blättern und bei fremden mit „andere dürfen bearbeiten“. Bearbeiten durch andere erlauben: blatt_freigeben mit andere_bearbeiten=true. Adresse ändern: blatt_umbenennen. Freigabe ändern oder entziehen: "
            f"blatt_freigeben. Blätter anderer als eigene Kopie: blatt_kopieren. Überblick: blaetter_auflisten. "
            f"Korrigieren: antworten_lesen (eigene oder die der Empfänger). Lernstand über alles: antworten_lesen ohne "
            f"slug liefert die eigenen Antworten aus allen Blättern (eigene, geteilte, öffentliche), mit slug=\"kurs/\" "
            f"alle unter kurs/. Löschen nur auf ausdrücklichen Wunsch.")


def j(obj):
    return json.dumps(obj, ensure_ascii=False, indent=1)


def mcp_call(user, name, args):
    """Führt ein Tool aus. Liefert (text, is_error)."""
    slug = str(args.get("slug", "")).strip().strip("/").lower()
    if name == "format_anleitung":
        return mcp_format(user), False
    if name == "blaetter_auflisten":
        return j({"benutzer": user, **uebersicht(user)}), False
    if name == "benutzer_auflisten":
        return j({"benutzer": alle_benutzer(), "ich": user}), False
    if name == "blatt_lesen":
        e = blatt_laden(slug)
        if not e or not darf_sehen(user, e["meta"]):
            return f"Kein Blatt mit dem slug „{slug}“.", True
        text = e["file"].read_text(encoding="utf-8")
        meta = e["meta"]
        kopf = (f"<!-- Besitzer: {meta['owner']} · Sichtbarkeit: {meta['sichtbarkeit']} · "
                f"du darfst bearbeiten: {'ja' if darf_bearbeiten(user, meta) else 'nein'} -->\n")
        name_a = frontmatter(text)[0].get("anhang", "").lower()
        ap = anhang_pfad(meta["owner"], name_a) if name_a and ANHANG_RE.match(name_a) else None
        if ap and ap.exists():
            text += f"\n\n<!-- ===== Anhang „{name_a}“ (beim Speichern als anhang übergeben) ===== -->\n" + ap.read_text(encoding="utf-8")
        return kopf + text, False
    if name == "slug_pruefen":
        return j(slug_pruefen(user, slug)), False
    if name == "blatt_umbenennen":
        r = blatt_umbenennen(user, slug, args.get("neuer_slug"))
        return j(r), not r["ok"]
    if name == "blatt_speichern":
        md = args.get("markdown", "")
        felder = {k: str(args[a]).strip() for a, k in (("slug", "slug"), ("titel", "title"), ("untertitel", "subtitle"))
                  if str(args.get(a) or "").strip()}
        if felder:
            try:
                md = frontmatter_setzen(clean_paste(str(md)), **felder)
            except AttributeError:
                return "Der Kopf (zwischen den beiden ---) wird nicht geschlossen.", True
        r = blatt_import(user, md, args.get("anhang", ""),
                         save=not args.get("nur_pruefen"), overwrite=bool(args.get("ueberschreiben")),
                         sichtbarkeit=args.get("sichtbarkeit"), teilen_mit=args.get("teilen_mit"),
                         andere_bearbeiten=args.get("andere_bearbeiten"))
        return j(r), not r["ok"]
    if name == "blatt_freigeben":
        r = blatt_freigeben(user, slug, args.get("sichtbarkeit"), args.get("teilen_mit"),
                            args.get("nicht_mehr_teilen_mit"), args.get("geteilt"), args.get("andere_bearbeiten"))
        return j(r), not r["ok"]
    if name == "blatt_loeschen":
        r = blatt_loeschen(user, slug)
        return j(r), not r["ok"]
    if name == "blatt_kopieren":
        r = blatt_kopieren(user, slug, args.get("neuer_slug"), args.get("titel"))
        return j(r), not r["ok"]
    if name == "blatt_ausblenden":
        r = blatt_ausblenden(user, slug, bool(args.get("einblenden")))
        return j(r), not r["ok"]
    if name == "antworten_zuruecksetzen":
        r = antworten_zuruecksetzen(user, slug)
        return j(r), not r["ok"]
    if name == "antworten_lesen" and (not slug or str(args.get("slug", "")).strip().endswith("/")):
        if args.get("benutzer") and str(args["benutzer"]).strip().lower() != user:
            return "Antworten anderer gibt es nur pro Blatt (mit slug).", True
        bereich = slug.strip("/") or None
        d = uebersicht(user, bereich)
        teile = [antworten_bericht(user, b["slug"], nur_beantwortete=True)
                 for k in ("eigene", "geteilt", "global", "ausgeblendet") for b in d[k] if b["done"]]
        if not teile:
            return "Noch keine Antworten" + (f" unter /{bereich}/." if bereich else "."), False
        return f"{len(teile)} Blätter mit Antworten.\n\n" + "\n\n---\n\n".join(teile), False
    if name == "antworten_lesen":
        try:
            return antworten_bericht(user, slug, args.get("benutzer"), bool(args.get("nur_beantwortete"))), False
        except BlattFehler as e:
            return str(e), True
    raise KeyError(name)


def mcp_handle(user, msg, nur_lernstand=False):
    """Beantwortet eine JSON-RPC-Nachricht. None bei Benachrichtigungen.
    nur_lernstand: Verbindung über /lernstand/mcp, nur die Lernstand-Tools (geht auch ohne Blätter)."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    if "id" not in msg:
        return None
    mid, method, params = msg["id"], msg["method"], msg.get("params") or {}

    def ok(result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def err(code, text):
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}

    mit_ls = nur_lernstand or ls_aktiv(user)
    if method == "initialize":
        want = params.get("protocolVersion")
        if nur_lernstand:
            info, anleitung = {"name": "lernstand", "version": "1.0"}, lernstand_anleitung(user)
        else:
            info = {"name": "lernseiten", "version": "1.0"}
            anleitung = mcp_anleitung(user) + (
                "\n\nLERNSTAND (eingeschaltet): " + lernstand_anleitung(user) + "\nNach dem Korrigieren von Antworten "
                "anbieten, die KI-Notiz des passenden Moduls zu aktualisieren; die Antworten sind Belege." if mit_ls else "")
        return ok({"protocolVersion": want if want in MCP_VERSIONEN else MCP_VERSIONEN[0],
                   "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": info, "instructions": anleitung})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": LERNSTAND_TOOLS if nur_lernstand else MCP_TOOLS + (LERNSTAND_TOOLS if mit_ls else [])})
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        args = args if isinstance(args, dict) else {}
        try:
            if name in LERNSTAND_NAMEN:
                if not mit_ls:
                    raise KeyError(name)
                text, is_error = ls_mcp_call(user, name, args)
            elif nur_lernstand:
                raise KeyError(name)
            else:
                text, is_error = mcp_call(user, name, args)
        except KeyError:
            return err(-32602, f"Unbekanntes Tool: {name}")
        return ok({"content": [{"type": "text", "text": text}], "isError": is_error})
    return err(-32601, f"Methode nicht unterstützt: {method}")


# ---------------------------------------------------------------- HTTP

SICHERHEIT = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin", "X-Frame-Options": "DENY"}


class Handler(BaseHTTPRequestHandler):
    server_version = "Lernseiten"
    sys_version = ""

    def log_message(self, fmt, *args):
        pass

    def client_ip(self):
        if TRUST_PROXY:
            if self.headers.get("CF-Connecting-IP"):
                return self.headers["CF-Connecting-IP"].strip()
            if self.headers.get("X-Forwarded-For"):
                return self.headers["X-Forwarded-For"].split(",")[0].strip()
        return self.client_address[0]

    def setze_basis(self):
        """Merkt sich für diese Anfrage die öffentliche Adresse (für Links, Cookies und die Origin-Prüfung)."""
        host = (self.headers.get("X-Forwarded-Host") if TRUST_PROXY else None) or self.headers.get("Host") or ""
        host = host.split(",")[0].strip()
        if not HOST_RE.match(host):
            host = f"127.0.0.1:{PORT}"
        https = TRUST_PROXY and ("https" in self.headers.get("X-Forwarded-Proto", "").lower()
                                 or '"https"' in self.headers.get("CF-Visitor", "").lower())
        _ANFRAGE.base = f"{'https' if https else 'http'}://{host}"
        _ANFRAGE.host = host.lower()

    def origin_ok(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True
        erlaubt = {_ANFRAGE.host, f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
        if PUBLIC_URL:
            erlaubt.add(urlsplit(PUBLIC_URL).netloc.lower())
        return urlsplit(origin).netloc.lower() in erlaubt

    def send(self, code, body, ctype="application/json; charset=utf-8", headers=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if "Cache-Control" not in (headers or {}):
            self.send_header("Cache-Control", "no-store")
        for k, v in {**SICHERHEIT, **(headers or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, code, obj, headers=None):
        self.send(code, json.dumps(obj, ensure_ascii=False), headers=headers)

    def page(self, text, code=200):
        self.send(code, text, "text/html; charset=utf-8")

    def redirect(self, to):
        self.send(302, b"", "text/plain", {"Location": to})

    def user(self):
        return sitzung_nutzer(self.headers.get("Cookie"))

    def do_GET(self):
        self.setze_basis()
        path = self.path.split("?", 1)[0].split("#", 1)[0]
        if path in ICONS:
            datei, typ = ICONS[path]
            f = VORLAGE / "icons" / datei
            if f.exists():
                return self.send(200, f.read_bytes(), typ, {"Cache-Control": "public, max-age=604800"})
            return self.send(204, b"", typ)
        if path == "/robots.txt":
            return self.send(200, "User-agent: *\nDisallow: /\n", "text/plain; charset=utf-8")
        if path in ("/mcp", "/lernstand/mcp"):
            return self.send(405, '{"error": "nur POST"}', headers={"Allow": "POST"})
        user = self.user()
        if path.rstrip("/") == "/login":
            return self.redirect("/") if user else self.page(page_login())
        if not user:
            if path.startswith("/api/"):
                return self.send_json(401, {"error": "nicht angemeldet"})
            nxt = re.match(r"^/(?!/)[a-z0-9/-]*$", path)
            return self.redirect("/login" + (f"?next={path}" if nxt and path != "/" else ""))
        if path in ("/", "/index.html"):
            return self.page(page_start(user))
        m = re.match(r"^/einstellungen(?:/(ki|lernstand|konto))?/?$", path)
        if m:
            return self.page(page_einstellungen(user, m.group(1) or "ki"))
        if path.rstrip("/") == "/neu":
            return self.page(page_neu(user))
        if path == "/api/benutzer":
            return self.send_json(200, {"benutzer": alle_benutzer()})
        if path.rstrip("/") == "/lernstand":
            return self.redirect("/einstellungen/lernstand")
        if path == "/api/lernstand":
            return self.send_json(200, ls_uebersicht(user))
        m = re.match(r"^/([a-z0-9/-]+?)/bearbeiten/?$", path)
        if m:
            e = blatt_laden(m.group(1)) if SLUG_RE.match(m.group(1)) else None
            if e and darf_bearbeiten(user, e["meta"]):
                return self.page(page_bearbeiten(user, e))
            return self.page(f"<p>Du darfst „{esc(m.group(1))}“ nicht bearbeiten. Mit „Übernehmen“ in der Übersicht "
                             f"bekommst du eine eigene Kopie.</p><p><a href=\"/\">Zur Übersicht</a></p>", 403)
        m = re.match(r"^/api/([a-z0-9/-]+)/answers$", path)
        if m:
            return self.send_json(200, load_answers(user, m.group(1)) if SLUG_RE.match(m.group(1)) else {"answers": {}})
        slug = path.strip("/").lower()
        e = blatt_laden(slug) if SLUG_RE.match(slug) else None
        # /kurs/ (mit Schrägstrich) zeigt immer den Bereich; /kurs nur, wenn es kein Blatt „kurs“ gibt
        if SLUG_RE.match(slug) and (path.endswith("/") or not (e and darf_sehen(user, e["meta"]))):
            d = uebersicht(user, slug)
            if any(d[k] for k in ("eigene", "geteilt", "global", "ausgeblendet")):
                return self.page(page_start(user, slug))  # Bereichsseite: alle Unterseiten
        if e and darf_sehen(user, e["meta"]):
            if "error" in e:
                return self.page(f"<p>Das Blatt „{esc(slug)}“ ist nicht lesbar: {esc(e['error'])}</p>"
                                 f"<p><a href=\"/\">Zur Übersicht</a></p>", 500)
            return self.page(page_blatt(user, e))
        self.page(f"<p>Kein Blatt „{esc(slug)}“.</p><p><a href=\"/\">Zur Übersicht</a></p>", 404)

    def read_body(self, origin_pruefen=True):
        if origin_pruefen and not self.origin_ok():
            raise PermissionError
        if "application/json" not in self.headers.get("Content-Type", ""):
            raise ValueError("content-type")
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            raise ValueError("size")
        return json.loads(self.rfile.read(length))

    def do_DELETE(self):
        self.send(405, '{"error": "nicht unterstützt"}', headers={"Allow": "POST"})

    def do_POST(self):
        self.setze_basis()
        path = self.path.split("?", 1)[0]
        try:
            payload = self.read_body(origin_pruefen=path not in ("/mcp", "/lernstand/mcp"))
        except PermissionError:
            return self.send_json(403, {"error": "origin"})
        except Exception:
            return self.send_json(400, {"error": "bad request"})

        if path in ("/mcp", "/lernstand/mcp"):
            return self.mcp(payload, nur_lernstand=path == "/lernstand/mcp")
        if not isinstance(payload, dict):
            return self.send_json(400, {"error": "bad request"})
        if path in ("/api/login", "/api/registrieren"):
            return self.login(payload, neu=path.endswith("registrieren"))
        if path == "/api/logout":
            return self.send_json(200, {"ok": True}, {"Set-Cookie": cookie_header("", 0)})

        user = self.user()
        if not user:
            return self.send_json(401, {"error": "nicht angemeldet"})
        if path in ("/api/blatt/pruefen", "/api/blatt/speichern"):
            return self.send_json(200, blatt_import(
                user, payload.get("markdown", ""), payload.get("anhang", ""), save=path.endswith("speichern"),
                overwrite=bool(payload.get("overwrite")), sichtbarkeit=payload.get("sichtbarkeit"),
                teilen_mit=payload.get("teilen_mit"), andere_bearbeiten=payload.get("andere_bearbeiten")))
        if path == "/api/blatt/inhalt":
            return self.send_json(200, blatt_inhalt_speichern(user, str(payload.get("slug", "")).lower(),
                                                              payload.get("markdown", ""), payload.get("anhang"),
                                                              save=not payload.get("nur_pruefen")))
        if path == "/api/blatt/umbenennen":
            return self.send_json(200, blatt_umbenennen(user, str(payload.get("slug", "")).lower(), payload.get("neuer_slug")))
        if path == "/api/blatt/freigeben":
            return self.send_json(200, blatt_freigeben(user, str(payload.get("slug", "")), payload.get("sichtbarkeit"),
                                                       payload.get("teilen_mit"), payload.get("nicht_mehr_teilen_mit"),
                                                       payload.get("geteilt"), payload.get("andere_bearbeiten")))
        if path == "/api/blatt/loeschen":
            return self.send_json(200, blatt_loeschen(user, str(payload.get("slug", ""))))
        if path == "/api/blatt/kopieren":
            return self.send_json(200, blatt_kopieren(user, str(payload.get("slug", "")).lower(),
                                                      payload.get("neuer_slug"), payload.get("titel")))
        if path == "/api/blatt/ausblenden":
            return self.send_json(200, blatt_ausblenden(user, str(payload.get("slug", "")).lower(),
                                                        bool(payload.get("einblenden"))))
        m = re.match(r"^/api/([a-z0-9/-]+)/zuruecksetzen$", path)
        if m:
            return self.send_json(200, antworten_zuruecksetzen(user, m.group(1)))
        if path == "/api/einstellungen":
            b = Bereich(user)
            e = b.einstellungen()
            e["regeln"] = str(payload.get("regeln", ""))[:20000]
            b.speichere_einstellungen(e)
            return self.send_json(200, {"ok": True})
        if path.startswith("/api/lernstand/"):
            try:
                if path == "/api/lernstand/notiz":
                    return self.send_json(200, ls_schreiben(user, payload.get("modul"), payload.get("art"),
                                                            payload.get("text", ""), payload.get("v")))
                if path == "/api/lernstand/regeln":
                    return self.send_json(200, ls_regeln_setzen(user, payload.get("text", ""), payload.get("v")))
                if path == "/api/lernstand/modul":
                    return self.send_json(200, ls_modul(user, str(payload.get("aktion", "")), payload.get("modul"),
                                                        payload.get("neuer_name")))
                if path == "/api/lernstand/aktiv":
                    return self.send_json(200, ls_aktiv_setzen(user, bool(payload.get("an"))))
            except LernstandFehler as e:
                return self.send_json(200, {"ok": False, "error": str(e)})
            return self.send_json(404, {"error": "unbekannt"})
        if path == "/api/ki-schluessel":
            return self.send_json(200, ki_schluessel_setzen(user, None if payload.get("zufaellig") else payload.get("schluessel", "")))
        if path == "/api/passwort":
            alt, neu = str(payload.get("alt", "")), str(payload.get("neu", ""))
            if not passwort_ok(user, alt):
                return self.send_json(200, {"ok": False, "error": "Das bisherige Passwort stimmt nicht."})
            if len(neu) < MIN_PASSWORT:
                return self.send_json(200, {"ok": False, "error": f"Neues Passwort: mindestens {MIN_PASSWORT} Zeichen."})
            passwort_setzen(user, neu)
            return self.send_json(200, {"ok": True}, {"Set-Cookie": cookie_header(sitzung_wert(user), SITZUNG_TAGE * 86400)})

        m = re.match(r"^/api/([a-z0-9/-]+)/answers$", path)
        slug = m.group(1) if m else ""
        e = blatt_laden(slug) if m else None
        if not e or not darf_sehen(user, e["meta"]) or "error" in e:
            return self.send_json(404, {"error": "not found"})
        try:
            answers = payload["answers"]
            assert isinstance(answers, dict) and len(answers) <= 2000
            clean = {}
            for k, v in answers.items():
                assert isinstance(k, str) and isinstance(v, dict)
                clean[k[:80]] = {"text": str(v.get("text", ""))[:100000], "t": int(v.get("t", 0))}
            gen = int(payload.get("gen", 0))
        except Exception:
            return self.send_json(400, {"error": "bad request"})
        merged, aktuell = antworten_mergen(user, e["blatt"], slug, clean, gen)
        if merged is None:
            return self.send_json(409, {"ok": False, "zurueckgesetzt": True, "gen": aktuell})
        self.send_json(200, {"ok": True, "gen": aktuell})

    def login(self, payload, neu):
        user = str(payload.get("user", "")).strip().lower()
        pw = str(payload.get("passwort", ""))
        key = ("login", self.client_ip())
        if gesperrt(key):
            return self.send_json(200, {"ok": False, "error": "Zu viele Versuche. Bitte in 10 Minuten noch einmal."})
        if neu:
            if not REGISTRIERUNG:
                return self.send_json(200, {"ok": False, "error": "Registrierung ist ausgeschaltet."})
            if not USER_RE.match(user) or user in RESERVED_USERS:
                return self.send_json(200, {"ok": False, "error": "Benutzername: 2–24 Zeichen, nur a–z, 0–9 und -."})
            if len(pw) < MIN_PASSWORT:
                return self.send_json(200, {"ok": False, "error": f"Passwort: mindestens {MIN_PASSWORT} Zeichen."})
            try:
                nutzer_anlegen(user, pw)
            except ValueError as e:
                return self.send_json(200, {"ok": False, "error": str(e)})
        elif not (USER_RE.match(user) and passwort_ok(user, pw)):
            fehlversuch(key)
            time.sleep(0.4)
            return self.send_json(200, {"ok": False, "error": "Benutzername oder Passwort falsch."})
        self.send_json(200, {"ok": True, "user": user},
                       {"Set-Cookie": cookie_header(sitzung_wert(user), SITZUNG_TAGE * 86400)})

    def mcp(self, payload, nur_lernstand=False):
        key = ("mcp", self.client_ip())
        if gesperrt(key, limit=20):
            return self.send_json(429, {"jsonrpc": "2.0", "id": None,
                                        "error": {"code": -32001, "message": "Zu viele falsche Tokens. Bitte warten."}})
        auth = self.headers.get("Authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else self.headers.get("X-Token", "").strip()
        if not token and "?" in self.path:
            token = (parse_qs(self.path.split("?", 1)[1]).get("token") or [""])[0].strip()
        user = token_nutzer(token) if token else None
        if not user:
            fehlversuch(key)
            return self.send_json(401, {"jsonrpc": "2.0", "id": None,
                                        "error": {"code": -32001, "message": "Token fehlt oder falsch (Format: passwort_username)."}},
                                  {"WWW-Authenticate": 'Bearer realm="lernseiten"'})
        if isinstance(payload, list):
            replies = [r for r in (mcp_handle(user, m, nur_lernstand) for m in payload) if r is not None]
            return self.send_json(200, replies) if replies else self.send(202, b"", "text/plain")
        reply = mcp_handle(user, payload, nur_lernstand)
        if reply is None:
            return self.send(202, b"", "text/plain")
        self.send_json(200, reply)


def beispiel_anlegen():
    """BEISPIEL=1: legt beim ersten Start ein globales Beispielblatt an (Besitzer „system“).
    Sonst werden Blätter von „system“ (also ein früher angelegtes Beispiel) samt ihren Anhängen entfernt."""
    if not BEISPIEL:
        for slug in alle_slugs():
            e = blatt_laden(slug)
            if e and e["meta"]["owner"] == "system":
                blatt_loeschen("system", slug)
                print(f"Beispielblatt „{slug}“ entfernt (BEISPIEL=0)", flush=True)
        for f in (NUTZER_DIR / "system" / "anhaenge").glob("*.md"):
            f.unlink()
        for d in (NUTZER_DIR / "system" / "anhaenge", NUTZER_DIR / "system"):
            if d.is_dir() and not any(d.iterdir()):
                d.rmdir()
        return
    if alle_slugs():
        return
    start = VORLAGE / "start"
    src = start / "blaetter" / "beispiel.md"
    if not src.exists():
        return
    atomic_write(BLAETTER / "beispiel.md", src.read_text(encoding="utf-8"))
    for a in (start / "anhaenge").glob("*.md"):
        atomic_write(anhang_pfad("system", a.stem), a.read_text(encoding="utf-8"))
    meta_schreiben("beispiel", {"owner": "system", "sichtbarkeit": "global", "geteilt": [],
                                "erstellt": datetime.now().isoformat(timespec="seconds")})


if __name__ == "__main__":
    for d in (DATEN, BLAETTER, NUTZER_DIR):
        d.mkdir(parents=True, exist_ok=True)
    GEHEIM = geheimnis()
    beispiel_anlegen()
    print(f"Lernseiten auf {HOST}:{PORT} · öffentlich: {PUBLIC_URL or 'Adresse aus der Anfrage'} · "
          f"Proxy-Header: {'ja' if TRUST_PROXY else 'nein'} · Daten: {DATEN}", flush=True)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
