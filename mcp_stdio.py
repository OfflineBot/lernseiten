#!/usr/bin/env python3
"""MCP-Brücke stdio -> HTTP für Clients ohne HTTP-Transport (z. B. Claude Desktop).

Umgebung:
  LERNSEITEN_URL    z. B. https://lern.example.com/mcp   (Standard: http://127.0.0.1:8770/mcp)
  LERNSEITEN_TOKEN  <passwort>_<username>
"""
import json
import os
import sys
import urllib.error
import urllib.request

URL = os.environ.get("LERNSEITEN_URL", "http://127.0.0.1:8770/mcp")
TOKEN = os.environ.get("LERNSEITEN_TOKEN", "")


def forward(raw):
    req = urllib.request.Request(URL, data=raw.encode("utf-8"), method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
        "Authorization": f"Bearer {TOKEN}"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return "" if r.status == 202 else r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.read().decode("utf-8", "replace")


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        mid = msg.get("id") if isinstance(msg, dict) else None
        try:
            out = forward(line)
        except Exception as e:  # Server nicht erreichbar
            out = json.dumps({"jsonrpc": "2.0", "id": mid,
                              "error": {"code": -32000, "message": f"Lernseiten nicht erreichbar: {e}"}})
        if not out.strip() or mid is None:
            continue
        try:
            reply = json.loads(out)
            if isinstance(reply, dict) and reply.get("id") is None:
                reply["id"] = mid
            out = json.dumps(reply, ensure_ascii=False)
        except ValueError:
            out = json.dumps({"jsonrpc": "2.0", "id": mid, "error": {"code": -32000, "message": out[:500]}})
        sys.stdout.write(out + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
