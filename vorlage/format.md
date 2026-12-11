Erstelle ein Aufgabenblatt als Markdown-Datei für meine lokale Lern-Website. Halte dich exakt an das Format unten: Die Website liest die Datei automatisch ein und macht daraus eine Seite mit Seitenleiste, einer Unterseite pro Aufgabe und einem Eingabefeld für meine Antwort.

## Was das Blatt enthalten soll

Titel: {{TITEL}}
Inhalt: {{INHALT}}
{{ERKLAERUNG}}

## Regeln für die Aufgaben

{{REGELN}}

## Format (genau so einhalten)

1. Kopf ganz oben in der Datei:

```
---
slug: {{SLUG}}
title: {{TITEL}}
subtitle: {{UNTERTITEL}}
beschreibung: ein Satz, worum es geht
---
```

Der slug bestimmt die Adresse der Seite (/{{SLUG}}) und bleibt genau so.

2. Abschnitte (gruppieren die Themen in der Seitenleiste): `# Teil A – Name`
3. Themen: `## A1 – Titel`. Die ID besteht aus 1–3 Buchstaben und einer Zahl, ist im Blatt eindeutig, danach folgen „ – “ und der Titel.
4. Unterseiten eines Themas, jeweils mit `###`:
   - `### Erklärung` ist eine Lernseite ohne Eingabefeld.
   - Aufgaben heißen `### A1.1`, `### A1.2`, … (oder `### A1 a)`, `### A1 b)`).
5. Jede Aufgabe: zuerst der Aufgabentext, dann eine eigene Zeile `**Lösung:**`, dann ein Codeblock. Dieser Codeblock ist mein Antwortfeld, sein Inhalt steht am Anfang im Eingabefeld: normalerweise leer lassen. Hat die Aufgabe mehrere Teilaufgaben mit getrennten Antworten (z. B. vier kurze Fragen, oder eine Abfrage und eine Begründung), dann pro Teilaufgabe ein eigener Codeblock direkt nacheinander, jeweils mit Sprache und Bezeichnung in der ersten Zeile, z. B. ```` ```sql (1) ```` und ```` ```text (2) ````: jeder wird ein eigenes Eingabefeld. Nur wenn das sinnvoll ist; eine zusammenhängende Antwort bleibt ein Feld. Baut die Aufgabe auf gegebenem Code auf (ergänzen, erweitern, korrigieren, umbauen), kommt genau dieser Ausgangscode in den Codeblock, damit ich ihn im Eingabefeld weiterbearbeite; im Aufgabentext muss er dann nicht noch einmal stehen. Keine Kommentare mit Hinweisen auf die Lösung hineinschreiben. Die Sprache des Codeblocks bestimmt die Hervorhebung: `text`, `sql`, `java`, `python` oder `javascript`.
6. Text zwischen `## A1 – …` und dem ersten `###` erscheint auf jeder Unterseite dieses Themas. Dort steht gemeinsames Material, das mehrere Aufgaben brauchen (z. B. eine Tabelle oder ein Szenario).
7. Erlaubtes Markdown: Absätze, `#### Zwischenüberschrift`, Tabellen mit Kopfzeile, Codeblöcke, flache Listen mit `-` oder `1.`, **fett**, *kursiv*, `code`. Nicht erlaubt: verschachtelte Listen, Zitate (>), Bilder, HTML, LaTeX. Formeln und Symbole als Unicode schreiben (π σ ∪ ∩ ≤ ≥ ≠ → ¬ ∧ ∨ ²).
8. Verweis: Die Zeile `<!-- ref: A1.1 -->` in einer Aufgabe blendet den Text von Aufgabe A1.1 mit ein.
9. Anhang (nur wenn Nachschlage-Material nötig ist, z. B. Datenbanktabellen): Im Kopf `anhang: name` ergänzen (a–z, 0–9, -). Den Anhang gibst du als zweite Datei aus, mit Abschnitten `## Abschnittsname` und darunter dem Inhalt (meist eine Tabelle). In einer Aufgabe blendet die Zeile `<!-- anhang: Abschnittsname, Abschnittsname -->` diese Abschnitte ein; der Knopf „Anhang“ zeigt alles.

## Kurzes Beispiel

````markdown
---
slug: beispiel
title: Beispielblatt
subtitle: Prozentrechnung
beschreibung: Zeigt, wie ein Blatt aufgebaut ist.
---

# Teil A – Grundlagen

## A1 – Prozente berechnen

### Erklärung

#### Das musst du wissen

- Prozentwert = Grundwert · Prozentsatz / 100
- Beispiel: 15 % von 80 € sind 80 · 15 / 100 = 12 €.

### A1.1

Ein Mantel kostet 120 €. Berechnen Sie den Preis nach einem Rabatt von 25 %. Geben Sie den Rechenweg und das Ergebnis an.

**Lösung:**

```text

```

### A1.2

Berechnen Sie (1) 8 % von 250 und (2) den Prozentsatz, den 45 von 300 ausmachen.

**Lösung:**

```text (1)
```

```text (2)
```
````

## Ausgabe

Gib die komplette Datei in einem einzigen Codeblock mit vier Backticks aus (````markdown … ````), ohne weiteren Text im Block. Falls du einen Anhang brauchst, gib ihn danach als zweiten Codeblock mit vier Backticks aus.
