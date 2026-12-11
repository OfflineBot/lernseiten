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

Umgebungsvariablen: HOST, PORT, PUBLIC_URL, DATEN_DIR, REGISTRIERUNG (offen|aus), TRUST_PROXY (0|1), BEISPIEL (1|0)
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
import tempfile
import threading
import time
from datetime import datetime
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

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
BEISPIEL = os.environ.get("BEISPIEL", "1").lower() not in ("0", "false", "nein")
HOST_RE = re.compile(r"^[A-Za-z0-9.\-]+(:\d{1,5})?$|^\[[0-9A-Fa-f:.]+\](:\d{1,5})?$")
_ANFRAGE = threading.local()


def base_url():
    """Öffentliche Adresse: PUBLIC_URL, sonst aus der laufenden Anfrage, sonst lokal."""
    return PUBLIC_URL or getattr(_ANFRAGE, "base", "") or f"http://127.0.0.1:{PORT}"
MAX_BODY = 4_000_000
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
USER_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,23}$")
RESERVED = {"api", "einstellungen", "login", "logout", "mcp", "static", "favicon.ico", "index.html", "robots.txt"}
RESERVED_USERS = {"system", "admin", "root"}
COOKIE = "lernseite_sitzung"
SITZUNG_TAGE = 30
PBKDF2_RUNDEN = 200_000
MIN_PASSWORT = 8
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
TOKEN_CODE = re.compile(r"(//[^\n]*|#[^\n]*)|(\"[^\"\n]*\")|(\$\$)|(\b\d+(?:\.\d+)?\b)|(\b[A-Za-z_][A-Za-z_0-9]*\b)")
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
        elif tok in kws:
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


def split_solution(lines):
    idx = next((k for k, l in enumerate(lines) if SOLUTION.match(l.strip())), None)
    if idx is None:
        return lines, None, None
    question, rest = lines[:idx], lines[idx + 1:]
    start = next((k for k, l in enumerate(rest) if re.match(r"^`{3,}", l.strip())), None)
    if start is None:
        return question, "text", ""
    fence = re.match(r"^`{3,}", rest[start].strip()).group(0)
    lang = rest[start].strip()[len(fence):].strip() or "text"
    end = next((k for k in range(start + 1, len(rest)) if rest[k].strip() == fence), len(rest))
    template = "\n".join(rest[start + 1:end]).strip("\n")
    return question, lang, (template + "\n" if template.strip() else "")


def anhang_pfad(owner, name):
    return NUTZER_DIR / owner / "anhaenge" / f"{name}.md"


def parse_anhang(owner, name, text=None):
    if not SLUG_RE.match(name):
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
    if not SLUG_RE.match(slug or "-"):
        raise BlattFehler(f"Ungültiger slug „{slug}“: nur a–z, 0–9 und -, höchstens 41 Zeichen.")
    if slug in RESERVED:
        raise BlattFehler(f"Der slug „{slug}“ ist reserviert.")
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
        q, lang, tpl = split_solution(lines)
        learn = tpl is None
        pages.append({"part": mn["part"], "partTitle": mn["part"], "main": mn["id"], "mainTitle": mn["title"],
                      "id": uid(pid), "label": label, "sub": sub, "intro": intro,
                      "question": render(q), "lang": "text" if learn else lang,
                      "template": "" if learn else tpl, "learn": learn, "_schema": schema, "_refs": refs,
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
    return {"owner": m.get("owner") or "system", "sichtbarkeit": m.get("sichtbarkeit", "privat"),
            "geteilt": list(m.get("geteilt", [])), "erstellt": m.get("erstellt", "")}


def meta_schreiben(slug, meta):
    atomic_write(BLAETTER / f"{slug}.json", json.dumps(meta, ensure_ascii=False, indent=1))


def alle_slugs():
    return sorted(f.stem for f in BLAETTER.glob("*.md") if SLUG_RE.match(f.stem))


def blatt_laden(slug):
    """Liefert {"blatt", "meta", "file"} oder {"error", "meta", "file"}; None, wenn es den slug nicht gibt."""
    f = BLAETTER / f"{slug}.md"
    if not SLUG_RE.match(slug) or not f.exists():
        return None
    meta = meta_lesen(slug)
    try:
        text = f.read_text(encoding="utf-8")
        name = frontmatter(text)[0].get("anhang", "").lower()
        ap = anhang_pfad(meta["owner"], name) if name and SLUG_RE.match(name) else None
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


def blatt_import(user, markdown, anhang="", save=False, overwrite=False, sichtbarkeit=None, teilen_mit=None):
    """Prüft (und speichert) ein Blatt. Gemeinsam für Webseite und MCP."""
    text = clean_paste(str(markdown or ""))
    anhang_text = clean_paste(str(anhang)) if str(anhang or "").strip() else None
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
        if exists and meta["owner"] != user:
            return {**info, "ok": False, "fremd": True,
                    "error": f"Der slug „{slug}“ ist schon vergeben. Bitte einen anderen wählen."}
        if not save:
            return info
        if exists and not overwrite:
            return {**info, "ok": False, "error": f"Du hast schon ein Blatt mit dem slug „{slug}“ "
                                                  f"(zum Ersetzen: überschreiben)."}
        meta = meta or {"owner": user, "sichtbarkeit": "privat", "geteilt": [],
                        "erstellt": datetime.now().isoformat(timespec="seconds")}
        if sichtbarkeit:
            meta["sichtbarkeit"] = sichtbarkeit
        meta["geteilt"] = sorted(set(meta["geteilt"]) | set(neu_geteilt))
        if b["anhang_name"] and anhang_text:
            atomic_write(anhang_pfad(user, b["anhang_name"]), anhang_text)
        atomic_write(BLAETTER / f"{slug}.md", text)
        meta_schreiben(slug, meta)
    return {**info, "saved": True, "sichtbarkeit": meta["sichtbarkeit"], "geteilt": meta["geteilt"]}


def blatt_freigeben(user, slug, sichtbarkeit=None, teilen_mit=None, nicht_mehr_teilen_mit=None):
    e = blatt_laden(slug)
    if not e or e["meta"]["owner"] != user:
        return {"ok": False, "error": f"Du hast kein Blatt mit dem slug „{slug}“."}
    if sichtbarkeit not in (None, "", "privat", "global"):
        return {"ok": False, "error": "sichtbarkeit muss „privat“ oder „global“ sein."}
    dazu, fehler = namen_pruefen(teilen_mit, user) if teilen_mit else ([], "")
    if fehler:
        return {"ok": False, "error": fehler}
    weg = {str(n).strip().lower() for n in (re.split(r"[,\s]+", nicht_mehr_teilen_mit)
                                             if isinstance(nicht_mehr_teilen_mit, str) else nicht_mehr_teilen_mit or [])}
    with LOCK:
        meta = meta_lesen(slug)
        if sichtbarkeit:
            meta["sichtbarkeit"] = sichtbarkeit
        meta["geteilt"] = sorted((set(meta["geteilt"]) | set(dazu)) - weg)
        meta_schreiben(slug, meta)
    return {"ok": True, "slug": slug, "sichtbarkeit": meta["sichtbarkeit"], "geteilt": meta["geteilt"]}


def blatt_loeschen(user, slug):
    e = blatt_laden(slug)
    if not e or e["meta"]["owner"] != user:
        return {"ok": False, "error": f"Du hast kein Blatt mit dem slug „{slug}“."}
    with LOCK:
        for f in (BLAETTER / f"{slug}.md", BLAETTER / f"{slug}.json"):
            f.unlink(missing_ok=True)
        for f in list(NUTZER_DIR.glob(f"*/antworten/{slug}.json")) + list(NUTZER_DIR.glob(f"*/antworten/{slug}_antworten.md")):
            f.unlink(missing_ok=True)
        _CACHE.pop(slug, None)
    return {"ok": True, "slug": slug, "geloescht": True}


# ---------------------------------------------------------------- Antworten

def is_answered(text, template):
    return bool(text.strip()) and text.strip() != template.strip()


def load_answers(user, slug):
    return read_json(Bereich(user).antworten / f"{slug}.json", {"answers": {}})


def count_done(blatt, answers):
    return sum(1 for p in blatt["pages"] if not p["learn"]
               and is_answered(answers.get(p["id"], {}).get("text", ""), p["template"]))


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
        text = answers.get(p["id"], {}).get("text", "")
        if is_answered(text, p["template"]):
            fence = "````" if "```" in text else "```"
            out += [fence + p["lang"], text.rstrip("\n"), fence, ""]
        else:
            out += ["_(leer)_", ""]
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
        text = ans.get(p["id"], {}).get("text", "")
        done = is_answered(text, p["template"])
        if nur_beantwortete and not done:
            continue
        if p["main"] != main:
            main = p["main"]
            out += [f"## {p['main']} – {p['mainTitle']}", ""]
            if p["_intro_md"]:
                out += ["**Material zum Thema:**", "", p["_intro_md"], ""]
        out += [f"### {p['label']}", "", "**Aufgabe:**", "", p["_qmd"], "", "**Antwort:**", ""]
        if done:
            fence = "````" if "```" in text else "```"
            out += [fence + p["lang"], text.rstrip("\n"), fence, ""]
        else:
            out += ["_(leer)_", ""]
    return "\n".join(out)


def uebersicht(user):
    """Alle Blätter, die der Benutzer sehen darf, gruppiert."""
    eigene, geteilt, global_, fehler = [], [], [], []
    for slug in alle_slugs():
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
                "url": f"{base_url()}/{slug}", "mtime": e["file"].stat().st_mtime}
        if meta["owner"] == user:
            item["geteilt"] = meta["geteilt"]
            item["empfaenger"] = []
            for u in meta["geteilt"]:
                s = load_answers(u, slug)
                item["empfaenger"].append({"user": u, "done": count_done(b, s.get("answers", {})),
                                           "saved": s.get("saved", "")})
            eigene.append(item)
        elif user in meta["geteilt"]:
            geteilt.append(item)
        else:
            global_.append(item)
    for lst in (eigene, geteilt, global_):
        lst.sort(key=lambda x: -x["mtime"])
        for x in lst:
            x.pop("mtime")
    return {"eigene": eigene, "geteilt": geteilt, "global": global_, "fehler": fehler}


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


def token_nutzer(token):
    """MCP-Token im Format <passwort>_<username> prüfen. Liefert den Benutzernamen oder None."""
    if "_" not in token:
        return None
    pw, user = token.rsplit("_", 1)
    n = lade_nutzer().get(user)
    if not n or not pw:
        return None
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
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")


def vorlage(name):
    text = (VORLAGE / name).read_text(encoding="utf-8")
    return text.replace("__CSS__", (VORLAGE / "basis.css").read_text(encoding="utf-8"))


def page_blatt(user, e):
    b, meta = e["blatt"], e["meta"]
    pages = [{k: v for k, v in p.items() if not k.startswith("_")} for p in b["pages"]]
    sub = b["subtitle"]
    if meta["owner"] != user:
        sub = (sub + " · " if sub else "") + f"von {meta['owner']}"
    cfg = {"api": f"/api/{b['slug']}/answers", "key": f"{user}.{b['slug']}.v1", "file": b["slug"],
           "title": b["title"], "subtitle": sub, "link": {"href": "/", "text": "Übersicht"}}
    tpl = (VORLAGE / "blatt.html").read_text(encoding="utf-8")
    return (tpl.replace("__TITLE__", html.escape(b["title"]))
            .replace("__CONFIG__", json_script(cfg)).replace("__DATA__", json_script({"pages": pages, "schema": b["schema"]})))


def page_start(user):
    return vorlage("start.html").replace("__DATA__", json_script({**uebersicht(user), "user": user}))


def page_einstellungen(user):
    data = {"format": (VORLAGE / "format.md").read_text(encoding="utf-8"), "user": user, "public": base_url(),
            "regeln": Bereich(user).einstellungen().get("regeln", ""), "min": MIN_PASSWORT,
            "mcp": f"{base_url()}/mcp", "reserviert": sorted(RESERVED),
            "eigene": [x["slug"] for x in uebersicht(user)["eigene"]]}
    return vorlage("einstellungen.html").replace("__DATA__", json_script(data))


def page_login():
    return vorlage("login.html").replace("__DATA__", json_script({"min": MIN_PASSWORT, "registrierung": REGISTRIERUNG}))


# ---------------------------------------------------------------- MCP

DEFAULT_REGELN = ("- Kein Multiple Choice.\n"
                  "- Keine Tipps, Hinweise oder Warnungen in den Aufgaben: nur die Aufgabe selbst und das nötige Material.\n"
                  "- Ganze Sätze. Jede Aufgabe ist für sich verständlich und sagt klar, welche Ausgabe erwartet wird.")
SLUG_PROP = {"type": "string", "description": "Adresse des Blatts (a–z, 0–9, -)."}
NAMEN_PROP = {"type": "array", "items": {"type": "string"}, "description": "Benutzernamen."}

MCP_TOOLS = [
    {"name": "format_anleitung",
     "description": "Liefert die Format-Anleitung für Aufgabenblätter und die Aufgaben-Regeln des Benutzers. "
                    "Vor dem ersten blatt_speichern lesen.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "blaetter_auflisten",
     "description": "Listet alle Blätter, die der Benutzer sehen darf: eigene (mit Freigabe und Fortschritt der "
                    "Empfänger), mit ihm geteilte und globale, jeweils mit Adresse und eigenem Fortschritt.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "blatt_lesen",
     "description": "Liefert den Markdown-Quelltext eines sichtbaren Blatts.",
     "inputSchema": {"type": "object", "properties": {"slug": SLUG_PROP}, "required": ["slug"]}},
    {"name": "blatt_speichern",
     "description": "Prüft ein Blatt im Format aus format_anleitung und speichert es. slugs sind global eindeutig: "
                    "Ist der slug schon von jemand anderem belegt, kommt ein Fehler und ein anderer slug muss gewählt "
                    "werden. Neue Blätter sind privat, außer sichtbarkeit/teilen_mit sagen etwas anderes.",
     "inputSchema": {"type": "object", "properties": {
         "markdown": {"type": "string", "description": "Die komplette Datei inklusive Kopf (---, slug, title, …)."},
         "anhang": {"type": "string", "description": "Optional: Inhalt der Anhang-Datei, wenn der Kopf „anhang: name“ enthält."},
         "ueberschreiben": {"type": "boolean", "description": "true ersetzt ein eigenes Blatt mit gleichem slug. "
                                                               "Antworten bleiben erhalten."},
         "nur_pruefen": {"type": "boolean", "description": "true prüft nur und speichert nichts."},
         "sichtbarkeit": {"type": "string", "enum": ["privat", "global"],
                          "description": "global = für alle angemeldeten Benutzer sichtbar."},
         "teilen_mit": NAMEN_PROP},
         "required": ["markdown"]}},
    {"name": "blatt_freigeben",
     "description": "Ändert die Freigabe eines eigenen Blatts: an Benutzer schicken, Freigabe entziehen oder "
                    "global/privat stellen.",
     "inputSchema": {"type": "object", "properties": {
         "slug": SLUG_PROP,
         "sichtbarkeit": {"type": "string", "enum": ["privat", "global"]},
         "teilen_mit": NAMEN_PROP,
         "nicht_mehr_teilen_mit": NAMEN_PROP},
         "required": ["slug"]}},
    {"name": "blatt_loeschen",
     "description": "Löscht ein eigenes Blatt samt allen Antworten dazu. Der slug wird wieder frei.",
     "inputSchema": {"type": "object", "properties": {"slug": SLUG_PROP}, "required": ["slug"]}},
    {"name": "antworten_lesen",
     "description": "Liefert alle Aufgaben eines Blatts mit Antworten als Markdown, zum Korrigieren. Ohne „benutzer“ "
                    "die eigenen Antworten; der Besitzer eines Blatts kann auch die Antworten der Benutzer lesen, "
                    "mit denen er es direkt geteilt hat.",
     "inputSchema": {"type": "object", "properties": {
         "slug": SLUG_PROP,
         "benutzer": {"type": "string", "description": "Optional: wessen Antworten (Standard: die eigenen)."},
         "nur_beantwortete": {"type": "boolean", "description": "true lässt leere Aufgaben weg."}},
         "required": ["slug"]}},
]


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
            "eindeutigen slug wählen (a–z, 0–9, -). Ist er vergeben, einen anderen nehmen.\n")


def j(obj):
    return json.dumps(obj, ensure_ascii=False, indent=1)


def mcp_call(user, name, args):
    """Führt ein Tool aus. Liefert (text, is_error)."""
    slug = str(args.get("slug", "")).strip().lower()
    if name == "format_anleitung":
        return mcp_format(user), False
    if name == "blaetter_auflisten":
        return j({"benutzer": user, **uebersicht(user)}), False
    if name == "blatt_lesen":
        e = blatt_laden(slug)
        if not e or not darf_sehen(user, e["meta"]):
            return f"Kein Blatt mit dem slug „{slug}“.", True
        return e["file"].read_text(encoding="utf-8"), False
    if name == "blatt_speichern":
        r = blatt_import(user, args.get("markdown", ""), args.get("anhang", ""),
                         save=not args.get("nur_pruefen"), overwrite=bool(args.get("ueberschreiben")),
                         sichtbarkeit=args.get("sichtbarkeit"), teilen_mit=args.get("teilen_mit"))
        return j(r), not r["ok"]
    if name == "blatt_freigeben":
        r = blatt_freigeben(user, slug, args.get("sichtbarkeit"), args.get("teilen_mit"),
                            args.get("nicht_mehr_teilen_mit"))
        return j(r), not r["ok"]
    if name == "blatt_loeschen":
        r = blatt_loeschen(user, slug)
        return j(r), not r["ok"]
    if name == "antworten_lesen":
        try:
            return antworten_bericht(user, slug, args.get("benutzer"), bool(args.get("nur_beantwortete"))), False
        except BlattFehler as e:
            return str(e), True
    raise KeyError(name)


def mcp_handle(user, msg):
    """Beantwortet eine JSON-RPC-Nachricht. None bei Benachrichtigungen."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    if "id" not in msg:
        return None
    mid, method, params = msg["id"], msg["method"], msg.get("params") or {}

    def ok(result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def err(code, text):
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}

    if method == "initialize":
        want = params.get("protocolVersion")
        return ok({"protocolVersion": want if want in MCP_VERSIONEN else MCP_VERSIONEN[0],
                   "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": "lernseiten", "version": "1.0"},
                   "instructions": f"Lernseiten ({base_url()}), angemeldet als {user}. Neue Blätter: erst "
                                   f"format_anleitung lesen, dann blatt_speichern. Teilen: blatt_freigeben. "
                                   f"Ergebnisse: antworten_lesen."})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": MCP_TOOLS})
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        try:
            text, is_error = mcp_call(user, name, args if isinstance(args, dict) else {})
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
        if path == "/favicon.ico":
            return self.send(204, b"", "image/x-icon")
        if path == "/robots.txt":
            return self.send(200, "User-agent: *\nDisallow: /\n", "text/plain; charset=utf-8")
        if path == "/mcp":
            return self.send(405, '{"error": "nur POST"}', headers={"Allow": "POST"})
        user = self.user()
        if path.rstrip("/") == "/login":
            return self.redirect("/") if user else self.page(page_login())
        if not user:
            if path.startswith("/api/"):
                return self.send_json(401, {"error": "nicht angemeldet"})
            return self.redirect("/login" + (f"?next={path}" if SLUG_RE.match(path.strip("/")) else ""))
        if path in ("/", "/index.html"):
            return self.page(page_start(user))
        if path.rstrip("/") == "/einstellungen":
            return self.page(page_einstellungen(user))
        m = re.match(r"^/api/([a-z0-9-]+)/answers$", path)
        if m:
            return self.send_json(200, load_answers(user, m.group(1)) if SLUG_RE.match(m.group(1)) else {"answers": {}})
        slug = path.strip("/").lower()
        e = blatt_laden(slug) if SLUG_RE.match(slug) else None
        if e and darf_sehen(user, e["meta"]):
            if "error" in e:
                return self.page(f"<p>Das Blatt „{esc(slug)}“ ist nicht lesbar: {esc(e['error'])}</p>"
                                 f"<p><a href=\"/\">Zur Übersicht</a></p>", 500)
            return self.page(page_blatt(user, e))
        self.page(f"<p>Kein Blatt „{esc(slug)}“.</p><p><a href=\"/\">Zur Übersicht</a></p>", 404)

    def read_body(self):
        if not self.origin_ok():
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
            payload = self.read_body()
        except PermissionError:
            return self.send_json(403, {"error": "origin"})
        except Exception:
            return self.send_json(400, {"error": "bad request"})

        if path == "/mcp":
            return self.mcp(payload)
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
                teilen_mit=payload.get("teilen_mit")))
        if path == "/api/blatt/freigeben":
            return self.send_json(200, blatt_freigeben(user, str(payload.get("slug", "")), payload.get("sichtbarkeit"),
                                                       payload.get("teilen_mit"), payload.get("nicht_mehr_teilen_mit")))
        if path == "/api/blatt/loeschen":
            return self.send_json(200, blatt_loeschen(user, str(payload.get("slug", ""))))
        if path == "/api/einstellungen":
            b = Bereich(user)
            e = b.einstellungen()
            e["regeln"] = str(payload.get("regeln", ""))[:20000]
            b.speichere_einstellungen(e)
            return self.send_json(200, {"ok": True})
        if path == "/api/passwort":
            alt, neu = str(payload.get("alt", "")), str(payload.get("neu", ""))
            if not passwort_ok(user, alt):
                return self.send_json(200, {"ok": False, "error": "Das bisherige Passwort stimmt nicht."})
            if len(neu) < MIN_PASSWORT:
                return self.send_json(200, {"ok": False, "error": f"Neues Passwort: mindestens {MIN_PASSWORT} Zeichen."})
            passwort_setzen(user, neu)
            return self.send_json(200, {"ok": True}, {"Set-Cookie": cookie_header(sitzung_wert(user), SITZUNG_TAGE * 86400)})

        m = re.match(r"^/api/([a-z0-9-]+)/answers$", path)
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
        except Exception:
            return self.send_json(400, {"error": "bad request"})
        atomic_write(Bereich(user).antworten / f"{slug}.json",
                     json.dumps({"answers": clean, "saved": datetime.now().isoformat(timespec="seconds")},
                                ensure_ascii=False, indent=1))
        write_markdown(user, e["blatt"], clean)
        self.send_json(200, {"ok": True})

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

    def mcp(self, payload):
        key = ("mcp", self.client_ip())
        if gesperrt(key, limit=20):
            return self.send_json(429, {"jsonrpc": "2.0", "id": None,
                                        "error": {"code": -32001, "message": "Zu viele falsche Tokens. Bitte warten."}})
        auth = self.headers.get("Authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else self.headers.get("X-Token", "").strip()
        user = token_nutzer(token) if token else None
        if not user:
            fehlversuch(key)
            return self.send_json(401, {"jsonrpc": "2.0", "id": None,
                                        "error": {"code": -32001, "message": "Token fehlt oder falsch (Format: passwort_username)."}},
                                  {"WWW-Authenticate": 'Bearer realm="lernseiten"'})
        if isinstance(payload, list):
            replies = [r for r in (mcp_handle(user, m) for m in payload) if r is not None]
            return self.send_json(200, replies) if replies else self.send(202, b"", "text/plain")
        reply = mcp_handle(user, payload)
        if reply is None:
            return self.send(202, b"", "text/plain")
        self.send_json(200, reply)


def beispiel_anlegen():
    """Legt beim ersten Start ein globales Beispielblatt an (Besitzer „system“)."""
    if not BEISPIEL or alle_slugs():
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
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
