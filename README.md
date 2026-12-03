# MESC Pyro Radar

Automatisches Recherche- und Benachrichtigungssystem für den YouTube-Kanal **MESC** (deutsche Feuerwerks-Nische):
überwacht das FEUERWERK.net-Forum, Händler-/Prospektseiten, Branchen-News und YouTube-Kanäle, bewertet Funde
(Regeln + kostenlose KI), erkennt Hype und schickt dir **Push-Nachrichten aufs Handy** – kostenlos, ohne eigene Domain, ohne eigenen Rechner.

> **Ehrlicher Stand vorab:** Parser, Scoring, Datenbank, Benachrichtigungs- und KI-Logik sind getestet (120 automatische Tests,
> siehe [Testmatrix](#testmatrix)). **Live-Zugriffe auf die Webseiten, ntfy, OpenRouter und GitHub Actions konnte ich in meiner
> Entwicklungsumgebung nicht ausführen** (Netzwerk gesperrt). Der erste echte Praxistest passiert bei dir – dafür gibt es
> die Befehle `test-notify` und `check-sources` (Schritt 9). Plane dafür 15 Minuten ein.

---

## Inhalt
1. [Was das System tut](#was-das-system-tut)
2. [Recherche-Ergebnisse (Stand 01.12.2026)](#recherche-ergebnisse)
3. [Architektur & warum sie die beste kostenlose Lösung ist](#architektur)
4. [Installation – Schritt für Schritt](#installation)
5. [Alle GitHub-Secrets (exakte Namen)](#secrets)
6. [Checkliste: Was du manuell tun musst](#checkliste)
7. [Bedienung: Keywords, Quellen, Intervall](#bedienung)
8. [Wie bewertet das System? (Scoring & Hype)](#scoring)
9. [Sicherheit](#sicherheit)
10. [Testmatrix](#testmatrix)
11. [Grenzen & bekannte Risiken](#grenzen)
12. [Projektstruktur](#struktur)

---

## Was das System tut

* Fragt alle 10 Minuten (best effort, siehe [Grenzen](#grenzen)) leichtgewichtig die Quellen ab – **RSS zuerst**, HTML nur wo nötig.
* Merkt sich alles in SQLite und verarbeitet nur **Neues oder wirklich Geändertes**.
* Unterscheidet **neuer Thread** · **neue Antworten** · **bearbeiteter Inhalt** · **wiederbelebter alter Thread** · **bereits bekannt**.
* Klassifiziert in 16 Kategorien (Mehrfachzuordnung), bewertet Relevanz (0–100) und Hype (0–100).
* Fragt eine **kostenlose** KI nur bei vielversprechenden Funden (Zusammenfassung, Fakt/Gerücht/Spekulation/Werbung/Meinung, Videochance).
  Ohne KI läuft alles regelbasiert weiter.
* Sendet Push-Nachrichten (ntfy; optional Telegram, Discord, Gmail) mit Priorität je nach Score und anklickbarem Link.
* Schickt **zweimal täglich (nach 08:00 und nach 20:00, Europe/Berlin)** einen deutschen Bericht („MESC DAILY PYRO INTELLIGENCE“) – der zweite enthält nur Neues seit dem ersten, optional mit KI-Einordnung. Gibt es nichts Wichtiges, steht das ausdrücklich drin.
* **Zielt auf „vor allen anderen“:** Turbo-Modus (Abfrage alle ~2 Min.), **Video-Chancen-Score** mit Konkurrenz-Check („hat schon jemand ein Video dazu?“), **[SCOOP]**-Meldungen, Video-**Briefing** (Hook, Stichpunkte, Prüfliste, Short-Idee), **Trend-Frühwarnung** und **Story-Deduplizierung** (kein doppelter Push für dieselbe Meldung).
* Wertet **PDF-Prospekte/Kataloge** aus (nur Text: Preise, Artikelnummern, Marken), verfolgt **Produkte quellenübergreifend** („Zena Fan Box“ im Forum *und* im Shop) und erkennt **erstmals gesehene Produkte**.

---

## Recherche-Ergebnisse

### FEUERWERK.net-Forum (feuerwerk-forum.de)
| Befund | Konsequenz |
|---|---|
| Software: **XenForo 1.x** (Footer „© 2010-2018 XenForo Ltd.“), URLs `/thema/<slug>.<id>/` | Thread-ID steigt mit der Erstellung → „neu“ vs. „wiederbelebt“ unterscheidbar |
| **RSS vorhanden**: global `/forum/-/index.rss`, außerdem pro Rubrik `/forum/<slug>.<id>/index.rss` (live abgerufen: global + „Prospekte, Werbung“) | Hauptquelle, ~25 zuletzt aktive Threads pro Abruf, sehr leicht |
| RSS-Feld `pubDate` = **Zeitpunkt der letzten Aktivität** (nicht Erstellung); `content:encoded` = Eröffnungsbeitrag; `dc:creator` = Thread-Ersteller; `slash:comments` = Antwortzahl (fehlt bei 0) | Antwort-Zuwachs messbar, daraus Reply-Velocity |
| **Keine Aufrufzahlen im RSS** | optional per HTML (Startseiten-Box „Aktuelle Themen“ zeigt Antworten + Aufrufe); best effort |
| Der RSS-Feed enthält auch uralte, wiederbelebte Threads (z. B. Thread-ID 22882) und Kleinanzeigen | „wiederbelebt“-Erkennung + Kleinanzeigen-Filter |
| `/tags/neuheiten/` lieferte beim Abruf einen **Client-Fehler** (Seite nicht abrufbar) | nicht verwendet; Neuheiten werden über Rubrik-Feeds, Keywords und die FEUERWERK-Datenbank abgedeckt |
| Das Forum verlinkt die **FEUERWERK-Datenbank** (`feuerwerk-datenbank.de/feuerwerk-neuheiten/2026`, `feuerwerk.net/datenbank/videos/new`) | als Link-Monitor eingetragen (`verified: false` – Abruf nicht testbar) |
| Prospekt-Rubrik enthält genau die Signale, die dich interessieren (Lidl/Hagebau/Müller/Thomas Philipps …) | Rubrik 107 mit Priorität 5 und 10-Min-Intervall |

### YouTube-Kanäle: Pyro Phoenix & PyroStop
**Ich konnte beide Kanäle selbst nicht verifizieren** (Websuche ohne belegbaren Treffer; YouTube-Feeds waren für mein Abruf-Werkzeug gesperrt). In `sources.yaml` sind zwei Channel-IDs **aus einer anderen Quelle** eingetragen
(`UC8zEy-DDF_vkrBe6HdUWlLg` = Pyro Phoenix, `UCB3taREyPtaqeAZDL_tTqHQ` = PyroStop). **Sie gelten als ungeprüft.** Der Schutz dagegen, dass dadurch ein falscher Kanal überwacht wird:
* Bei **jedem Abruf** muss der Kanaltitel im Feed zu `expected_title` („Pyro Phoenix“ bzw. „PyroStop“) passen – sonst wird der Kanal mit Fehlermeldung abgelehnt, nichts wird übernommen.
* `check-sources` und `resolve-channels` zeigen dir den echten Kanalnamen. Stimmt er nicht: Handle/ID in `sources.yaml` korrigieren.
* Technik (kein API-Key, kostenlos): öffentlicher Feed `https://www.youtube.com/feeds/videos.xml?channel_id=UC…` mit den neuesten ~15 Videos inkl. Aufrufzahl (Parser mit synthetischer Fixture getestet). Community-Posts sind per RSS nicht verfügbar → nicht unterstützt.

### Weitere Quellen
Alle in `config/sources.yaml`, jeweils mit `verified`-Flag und Notiz:
* **Forum-Rubriken** (Prospekte, Effekte/Technik, Einkaufslisten, Termine/Neuigkeiten, Sponsoren, Videosammlungen, Gesetze, **Feuerwerke/Events (Vorschießen)**, Ankündigungen, bvpk) – RSS. **Alle Rubrik-Links am 02.12.2026 live auf der Startseite exakt bestätigt**; einzeln abgerufen wurden nur der globale und der Prospekte-Feed. Die Startseite zeigt außerdem live Antworten *und* Aufrufe der neuesten Threads (Grundlage von `forum_html_home`).
* **Feuerwerksvitrine** (Neuheiten 2026, neueste Artikel, „Neues von uns“/Flyer, Kataloge, Vorschieß-Videos): Neuheiten-Seite **live abgerufen** – Produktkacheln mit Name, Hersteller, Preis, Seiten `?page=0..5`. Ideal für Produkt-Tracking. (Der CSS-Selektor wurde aus dem konvertierten Seiteninhalt abgeleitet, nicht gegen rohes HTML geprüft.)
* **FEUERWERK-Datenbank** (Neuheiten, neue Videos), **VPI-Pressemitteilungen**, YouTube FEUERWERKnet.
* **Such-RSS mit automatischem Jahr** (`{year}`/`{next_year}`): Feuerwerk-Neuheiten, Discounter-Prospekte (Lidl/Aldi/Kaufland/Norma/Penny/Thomas Philipps), Hersteller-Neuheiten, Böllerverbot/Recht.
* **Händler:** Hagebau, Müller, Sonderpreis Baumarkt, Franken Pyro, VLB, Röder (Shop + News). **Hersteller:** WECO, VPI.
* **Pyroland-Sitemap ist deaktiviert:** die Seite blockierte meinen Abruf per Bot-Erkennung. Zugriffssperren werden nicht umgangen.
* Für Funke, Argento, NICO, COMET, Lesli, Iskra, Albert, Klasek habe ich **keine verifizierbaren offiziellen URLs** gefunden → deaktivierte Vorlagen. Deren Ankündigungen laufen bis dahin über Forum, Shops und Suchen.
* Röder-News-URL, Händler-Seiten und Google-News: **nicht live geprüft** (`verified: false`). `check-sources` prüft alles für dich.

---

## Architektur

```
GitHub Actions (alle ~10 min)                      ┌──────────────────────────────┐
  └─ Python 3.12  ──►  Quellen abfragen            │ Quellen (sources.yaml)       │
        │              (robots.txt, Rate-Limit)  ◄─┤ Forum-RSS · YouTube-RSS ·    │
        │                                          │ News-RSS · HTML-Link-Diff    │
        ▼                                          └──────────────────────────────┘
  SQLite (Actions-Cache) ──► neu / Update / wiederbelebt / bekannt
        │
        ▼
  Klassifikation → Relevanz (Regeln) → Hype (Snapshots, Basislinie) → Cross-Source
        │
        ▼  nur vielversprechende Funde, gebündelt, Tagesbudget
  KI (OpenRouter, nur :free) ──► Fakt/Gerücht/Spekulation, Zusammenfassung, Videoidee
        │
        ▼
  Entscheidung (Schwellen, Limits, Dedup) ──► ntfy · Telegram · Discord · (Gmail-Fallback)
        │
        └─► Tagesbericht (deutsch) nach 08:00
```

### Hosting-Vergleich (Recherche 01.12.2026 – bitte vor wichtigen Entscheidungen selbst gegenprüfen, Konditionen ändern sich)
| | **GitHub Actions (öffentliches Repo)** | PythonAnywhere (Free) | Render (Free) |
|---|---|---|---|
| Kosten / Zahlungsmittel | 0 €, keine Karte nötig | 0 € | 0 €, aber s. u. |
| Ausführung | Cron ab **5 Min** Intervall; **Zeitplan kann sich verzögern oder ausfallen** (in Community-Berichten von Nov. 2026 mehrfach dokumentiert) | laut Anbieter für neue Free-Konten **keine geplanten Aufgaben** mehr | Free-Webdienste **schlafen nach 15 Min**; Cron-Jobs nicht kostenlos |
| Minuten | **unbegrenzt** für öffentliche Repos (private: 2.000 Min/Monat) | 100 CPU-Sek./Tag | – |
| Internet | frei | nur **Allowlist** von Domains | frei |
| Persistenz | Cache/Artefakte (kein Dauerspeicher) | Dateisystem | Free: flüchtig |
| Eignung | **gut** | ungeeignet | ungeeignet (Schlafmodus, kein Cron) |

**Entscheidung: GitHub Actions in einem öffentlichen Repository.** Einzig sinnvolle Option mit Intervall ≤15 Min bei 0 €.
Ein privates Repo hätte nur 2.000 Freiminuten/Monat (bei 10-Min-Takt und ca. 1–2 Min/Lauf – Schätzung – reicht das nicht; dann Intervall auf 60 Min stellen).
Öffentliches Repo ist unkritisch, weil **keine Secrets im Code** stehen (nur GitHub Secrets), der State im **privaten Actions-Cache** liegt
und die Konfiguration nur öffentliche Quellen/Keywords enthält. Bedenke: Logs öffentlicher Repos sind für jeden lesbar → sie enthalten nur Titel/URLs öffentlicher Funde; Secrets maskiert GitHub automatisch.

**Persistenz:** SQLite-Datei im **GitHub-Actions-Cache** (pro Lauf neuer Schlüssel `radar-state-<run_id>`, `restore-keys` holt den neuesten; die 2 neuesten bleiben, ältere werden gelöscht).
Gründe gegen Artefakte: In öffentlichen Repos sind Artefakte für jeden eingeloggten GitHub-Nutzer herunterladbar, der Cache nicht. Gegen Git-Commits: ständiger Commit-Lärm und öffentliche Daten.
**Risiko:** Caches können nach 7 Tagen ohne Zugriff oder bei Speicherdruck gelöscht werden. Dann startet das System mit leerer Datenbank – durch den **stillen Baseline-Modus** (erster Lauf einer Quelle merkt nur und sendet nichts) gibt es **keine Benachrichtigungsflut**, du verlierst nur Historie/Basislinien.

**Zeitplan-Abschaltung:** GitHub deaktiviert Zeitpläne öffentlicher Repos nach 60 Tagen ohne Repository-Aktivität. Der Workflow macht deshalb alle ~25 Tage einen Mini-Commit (`.github/heartbeat.txt`).
*Nicht live getestet – falls die Läufe trotzdem aufhören: Tab „Actions“ → Workflow → „Enable workflow“.*

### KI-Architektur (kostenlos, mit Sicherheitsnetz)
* **Dein aufgeladenes Guthaben ($20):** Kostenlose Modelle (`…:free`) sind bei Konten ohne gekauftes Guthaben auf **50 Anfragen/Tag** begrenzt, mit gekauftem Guthaben (ab $10) auf **1.000/Tag** (20/Min). Das System nutzt dein Guthaben **nur für dieses höhere Limit**: Es werden weiterhin **ausschließlich `:free`-Modelle** verwendet, das Guthaben bleibt unangetastet. Voreinstellung deshalb: Budget **600 Anfragen/Tag**, bis zu **6 Aufrufe à 4 Funde pro Lauf**, KI schon ab Regel-Score 35. OpenRouter meldet den Kontotyp (`is_free_tier`); diese Meldung hat Vorrang vor der Einstellung `account_has_credits` – ohne Guthaben fällt das Budget automatisch auf 40 zurück. Vorfilter, Batching und Cache bleiben aktiv, damit das Limit nie reißt. (Ein negativer Kontostand würde auch für `:free`-Modelle HTTP 402 auslösen – dann schaltet sich die KI ab.)
* *Bewusst nicht eingebaut:* Bezahlmodelle. Das wäre eine Änderung deiner 0-€-Vorgabe; sag Bescheid, wenn du für bessere Qualität ein günstiges Modell zulassen willst.
* Modellwahl **dynamisch** aus dem Live-Katalog: nur Modelle mit Preis 0 für Ein-/Ausgabe, nur `:free`-IDs bzw. der Router `openrouter/free`, keine Rerank-/Vision-/Coder-Modelle. Reihenfolge der Präferenz (Regex in `settings.yaml`): Qwen3-Instruct → gpt-oss-120b → NVIDIA Nemotron 3 (Super/Ultra) → Llama 3.3 70B → Mistral → Gemma. *Das ist eine begründete Annahme (Mehrsprachigkeit/JSON), kein eigener Benchmark – `python -m app ai-selftest` testet die Kandidaten praktisch (verbraucht Tagesbudget).* Primär + Fallback-Modell, Retry mit Backoff.
* **Nie bezahlt:** bezahlte `OPENROUTER_MODEL`-Werte werden verworfen; es wird nie ein `models`-Fallback-Array gesendet; bei HTTP 402 oder gemeldeten Kosten > 0 wird die KI sofort abgeschaltet; bei Tageslimit pausiert sie bis zum nächsten UTC-Tag.
* NVIDIA NIM direkt wurde nicht eingebaut (Zusatz-Konto/Key, Konditionen nicht verifiziert); Nemotron-Modelle sind über OpenRouter trotzdem wählbar.
* Hinweis: Bei kostenlosen Modellen können Anbieter Eingaben protokollieren/trainieren. Es werden nur öffentliche Forum-/Webinhalte gesendet, keine persönlichen Daten.

---

## Schneller als alle anderen: Turbo, Video-Chance, Scoop

### 1. Erkennungsgeschwindigkeit
| Modus | Typische Erkennung | Aufwand |
|---|---|---|
| Normal (Voreinstellung) | 10–30 Min. nach Veröffentlichung (GitHub-Zeitplan ist nicht pünktlich) | minimal |
| **Turbo** (`RADAR_LOOP_MINUTES=8`) | **ca. 2–4 Min.** für die „schnellen“ Quellen | ein Runner dauerhaft belegt |

Turbo-Modus: Jeder 10-Minuten-Lauf bleibt ~8 Minuten aktiv und fragt in dieser Zeit **nur die leichten Hauptquellen** (`fast: true`: Forum-Feeds für Prospekte/Effekte/Einkauf/Termine/Events, die Konkurrenz-Kanäle, „Neueste Artikel“ der Feuerwerksvitrine) alle **2 Minuten** erneut ab – mit ETag/If-Modified-Since, also nahezu ohne Last. Da der nächste Lauf sofort anschließt, entsteht fast lückenlose Überwachung. *(Werte sind theoretische Erwartungen; echte Zeiten misst der Tagesbericht als „Erkennungsverzögerung“.)*
* **Einschalten:** Repo → Settings → Secrets and variables → Actions → Reiter **Variables** → *New repository variable* `RADAR_LOOP_MINUTES` = `8`. **Ausschalten:** Variable löschen oder `0`. Einmalig testen: Run workflow → Feld `loop_minutes`.
* Läuft nur in der **Saison (15.10.–05.01.)**; außerhalb gilt automatisch der normale Takt (`settings.yaml → loop`).
* **Wichtig/ehrlich:** Nach meinem Kenntnisstand schließen die GitHub-Nutzungsbedingungen Nutzungen aus, die nichts mit dem Projekt des Repositorys zu tun haben (u. a. „serverless computing“). Geplante Abfragen sind verbreitet („git scraping“), ein Dauerlauf ist **grenzwertiger**. Deshalb ist Turbo **aus** und nur eine Option – Risiko (z. B. Drosselung) trägst du selbst, bitte die aktuellen Bedingungen prüfen. Der normale Takt ist unproblematisch.

### 2. Video-Chance (0–100) – getrennt vom Gesamtscore
Berechnet aus Gesamtscore, Themenart (Prospekt +15, Neuheit +12, Hersteller +10 …), **Alter des Fundes** (<30 Min. +12 … >24 h −10), **Konkurrenz-Check**, Hype und Wahrheitsstatus (Gerücht −8, Spekulation −12, Meinung −15).
* **Konkurrenz-Check** (bewusst ehrlich): (a) Videos der überwachten Kanäle zum selben Thema (Titel-/Produktabgleich), (b) **im Forum-Thread verlinkte YouTube-Videos** – Titel/Kanal werden über den öffentlichen oEmbed-Dienst nachgeschlagen (ohne API-Key; verbietet robots.txt das, steht „unbekannter Kanal“). Hat jemand schon ein Video: −20/−30 Punkte, kein Scoop. Ist **kein** Konkurrenzkanal konfiguriert/erreichbar, meldet das System „Konkurrenz-Check nicht möglich“ und behauptet **nie** „noch keiner dran“.
* **Zeitfenster** je Thema (Prospekt: Stunden · Neuheit: heute/24 h · Hersteller: 24–48 h · Recht: 1–3 Tage …), empfohlene **Formate** (Short, Prospekt-Check …) und eine **Prüfliste** („Gültigkeit/Preise gegenprüfen …“).
* **Push-Regeln:** Gesamtscore ≥ 75 **oder** Video-Chance ≥ 80 (bei Gesamtscore ≥ 55). Ab Video-Chance ≥ 82 **und** belegt kein Konkurrenzvideo: **`[SCOOP]`** im Titel, ntfy-Priorität 5.
* **Knopf „YouTube-Check (neueste)“** in jeder Nachricht: öffnet die YouTube-Suche nach dem Thema, sortiert nach Upload-Datum – in einem Tipp siehst du, ob jemand schneller war. *(Der Suchparameter `sp=CAI%253D` ist ein inoffizielles YouTube-Format und kann sich ändern; die Suche funktioniert dann trotzdem, nur unsortiert.)*

### 3. Video-Briefing
Für aussichtsreiche neue Funde liefert die KI zusätzlich **Hook, 3–5 belegbare Stichpunkte, Prüfpunkte vor der Veröffentlichung, Short-Idee und Thumbnail-Text**; alles wird bereinigt (keine Links/Markdown) und darf nur aus dem Fundtext stammen. Ohne KI entsteht ein regelbasiertes Briefing aus extrahierten Fakten (Prospekt-Preise, neue Produkte, Marken, Händler). Bei Video-Chance ≥ 80 steht es direkt in der Nachricht, sonst im Tagesbericht („Videochancen“).

### 4. Weniger Lärm, mehr Signal
* **Story-Deduplizierung:** Dieselbe Meldung aus einer zweiten Quelle (Forum + Shop + News) löst keinen zweiten Push aus – **außer** ein zuvor als Gerücht/Spekulation gemeldetes Thema ist jetzt bestätigt („BESTÄTIGT – zuvor gemeldet als Gerücht“).
* **Trend-Frühwarnung:** Taucht ein relevanter Begriff (Marke/Händler/Schlüsselwort/gelerntes Wort) plötzlich in ≥ 3 neuen Funden auf und ist ≥ 3× häufiger als im 7-Tage-Schnitt, kommt **`[TREND]`** (max. 1 pro Lauf, je Begriff 1× pro 24 h) – ein Signal für virale Themen, bevor ein einzelner Fund die Schwelle erreicht.
* Neue Quellen finden: `python -m app discover --url <Seite>` (in Actions: Run workflow → `discover` + Feld `url`) zeigt Feeds, Sitemaps (aus robots.txt), YouTube-Kanäle und PDF-Links samt Vorlage für `sources.yaml`.

---

## Zusammenführung mit der „Single-File“-Version aus dem anderen Chat

Ich habe die andere Datei geprüft und das Beste in dieses Projekt übernommen. Wichtig zu wissen (Prüfung teils live):

| Thema | Befund / Entscheidung |
|---|---|
| **Übernommen** | PDF-Prospekt-Auswertung (Preise/Artikelnummern/Marken, nur Text), Sitemap-Monitor, Produkt-Tracking über Quellen hinweg + „erstmals gesehen“, Saison-Intervalle (15.10.–05.01.), Such-RSS mit automatischem Jahr, Discounter-/Hersteller-Suchen, Quellen-Statistik (Ø Antwortzeit, Fehler, Funde), Alter-Grenze für Pushes (72 h), zweiter Bericht um 20:00 |
| Forum-RSS-URL `/forums/-/index.rss` | **funktioniert** (live geprüft, liefert denselben Feed wie `/forum/…`) |
| Antwortzahlen | Die andere Version liest `slash:comments` nie → `reply_count` bleibt 0, Reply-Dynamik/Hype/Update-Meldungen können beim Haupt-Feed nie auslösen. Hier gelöst |
| Forum-HTML-Selektoren | `.structItem--thread` und `/threads/` sind XenForo-2-Muster; das Forum nutzt `/thema/`. Die Tag-Seite war zudem nicht abrufbar → dort würde nichts gefunden |
| „Verified“ YouTube-IDs | Als verifiziert gekennzeichnet, aber **nicht belegbar** (bei mir nicht abrufbar). Hier nur als **ungeprüfte** Kandidaten mit Titel-Schutz |
| PDF-Links auf Seiten | Wurden dort gesammelt, aber nie geladen. Hier: neue PDFs werden (max. 2/Lauf, nie im Baseline-Lauf) ausgewertet |
| „JSON-LD“ | In der Beschreibung genannt, aber nicht implementiert → auch hier nicht |
| Baseline | Dort global („initialized“) → später hinzugefügte Quellen würden eine Meldungsflut auslösen. Hier pro Quelle |
| robots.txt, Rate-Limit, Größenlimit, Blockade-Erkennung | In der anderen Version nicht vorhanden. Hier Standard |
| Prompt-Injection | Dort nur ein `<untrusted_content>`-Tag (ein `</untrusted_content>` im Fremdtext bricht aus). Hier Nonce-Blöcke, Neutralisierung, Schema-Validierung, Link-Entfernung |
| KI-Last | Dort ein Aufruf pro Fund, bis 8/Lauf (bei 144 Läufen/Tag > 1.000). Hier Batching, Tagesbudget, Cache |
| Doppelte Meldungen | Dort können fehlgeschlagene Meldungen im Retry **und** im Hauptlauf doppelt gesendet werden. Hier ein Status je Fund |
| `canonicalize_url` | Dort werden `www.` und fast alle Query-Parameter entfernt (Shop-Seiten mit `?page=` verschmelzen). Hier nur Tracking-Parameter |
| Nur ntfy | Dort einziger Kanal. Hier modular (ntfy primär; Telegram/Discord/Gmail optional) |
| Tests | Dort keine. Hier 120 |

---

## Installation

> Voraussetzungen: ein GitHub-Konto (kostenlos), ein Handy. Kein Python auf deinem PC nötig, außer für Schritt 7 (Topic erzeugen – geht auch ohne, siehe dort).

### Schritt 1 – GitHub-Repository anlegen
1. Auf <https://github.com> einloggen → oben rechts **„+“ → New repository**.
2. Name z. B. `mesc-pyro-radar`, Sichtbarkeit **Public** (Begründung oben), *kein* README/Lizenz hinzufügen → **Create repository**.

### Schritt 2 – Projekt hochladen
**Variante A (Browser):** ZIP entpacken → im neuen Repo **„uploading an existing file“** → den **gesamten Inhalt** des Ordners `mesc-pyro-radar` per Drag & Drop hineinziehen. Wichtig: der versteckte Ordner **`.github`** muss mit hoch (im Datei-Explorer „Versteckte Dateien anzeigen“ aktivieren). Danach prüfen, dass im Repo `.github/workflows/monitor.yml` existiert → **Commit changes**.
**Variante B (Kommandozeile):**
```bash
cd mesc-pyro-radar
git init -b main && git add . && git commit -m "Initial"
git remote add origin https://github.com/<DEIN-NAME>/mesc-pyro-radar.git
git push -u origin main
```
Prüfe, dass **keine `.env`** hochgeladen wurde (steht in `.gitignore`).

### Schritt 3 – GitHub Actions aktivieren
Tab **Actions** → falls gefragt **„I understand my workflows, go ahead and enable them“**. Der Workflow heißt **MESC Pyro Radar**.

### Schritt 4 – OpenRouter-Key besorgen (kostenlos)
1. <https://openrouter.ai> → Konto → **Keys → Create Key** (kein Guthaben nötig). Key beginnt mit `sk-or-v1-…`.
2. Den Key nur als GitHub-Secret `OPENROUTER_API_KEY` eintragen (Schritt 8) – nirgends sonst. Ohne Key läuft das System regelbasiert (ohne KI-Zusammenfassungen).

### Schritt 5 – ntfy auf dem Handy installieren
* **Android:** „ntfy“ im Play Store oder F-Droid. **iOS:** „ntfy“ im App Store. **Desktop:** <https://ntfy.sh/app> im Browser öffnen, Benachrichtigungen erlauben.
* In der App **„+“ → Topic abonnieren** (Schritt 6/7 liefert den Namen), Server `ntfy.sh`.
* Android: Akku-Optimierung für ntfy ausschalten und ggf. „Sofortzustellung“ (Instant delivery) aktivieren, sonst kommen Meldungen verspätet.

### Schritt 6/7 – Sicheres ntfy-Topic erzeugen
**Warum:** Ein öffentliches ntfy-Topic kann **jeder lesen und beschreiben, der den Namen kennt**. Es ist dein „Passwort“. Nie etwas Erratbares wie `mesc` oder `feuerwerk` verwenden.

* Mit Python (lokal): `python -m app generate-topic` → z. B. `mesc-pyro-PJbukFGM9XU-iuRoDRW5ENg3rwBfKGQj`
* Ohne Python: im Passwort-Manager/Browser ein zufälliges Passwort mit **mind. 30 Zeichen** (Buchstaben+Ziffern) erzeugen und `mesc-pyro-` davorsetzen.
* **Nicht** in einem Actions-Lauf eines öffentlichen Repos erzeugen/ausgeben – die Logs sind öffentlich.
* Das System lehnt zu kurze/wortartige Topics selbst ab. Dieses Topic in der ntfy-App abonnieren und in Schritt 8 als Secret `NTFY_TOPIC` speichern.

### Schritt 8 – Secrets, YouTube-Kanäle
1. Repo → **Settings → Secrets and variables → Actions → New repository secret**. Mindestens: `NTFY_TOPIC`, `OPENROUTER_API_KEY` (Tabelle unten).
2. **YouTube-Kanäle prüfen/eintragen:** Für Pyro Phoenix und PyroStop sind **ungeprüfte** IDs vorbelegt (Titel-Schutz aktiv, siehe oben). Mit `resolve-channels` (Schritt 9) kontrollieren; falls falsch: Kanal auf YouTube öffnen, URL ansehen.
   * `https://www.youtube.com/@abc` → in `config/sources.yaml` beim Eintrag `yt_pyro_phoenix`/`yt_pyrostop` `handle: "abc"` setzen.
   * `https://www.youtube.com/channel/UC…` → `channel_id: "UC…"` setzen.
   * Bearbeiten direkt im Browser (Datei öffnen → Stift-Symbol → *Commit changes*). Danach Schritt 9, Befehl `resolve-channels`, und kontrollieren, dass der angezeigte Kanalname stimmt. Optional: eigener Kanal `yt_mesc` mit `enabled: true`.

### Schritt 9 – Ersten Lauf manuell starten (Praxistest!)
Tab **Actions → MESC Pyro Radar → Run workflow** und nacheinander (jeweils warten, bis der Lauf grün ist):
1. `test-notify` → du musst eine Testnachricht auf dem Handy erhalten. *(Wenn nicht: Topic in App und Secret identisch? Siehe Log.)*
2. `check-sources` → Tabelle aller Quellen: **OK** / **ÜBERSPRUNG** (Konfiguration/robots.txt) / **BLOCKIERT/FEHLER**. Fehlerhafte Quellen entweder korrigieren oder in `sources.yaml` mit `enabled: false` abschalten.
3. `resolve-channels` (wenn Handles eingetragen) → Kanalname prüfen.
4. `run` → erster Zyklus. **Er sendet bewusst nichts**: Der erste Lauf je Quelle ist der stille „Baseline“-Lauf (merkt sich den Ist-Stand, damit keine Flut alter Funde kommt). Echte Meldungen gibt es ab dem zweiten Lauf, sobald etwas Neues erscheint.
5. Optional `ai-models` (zeigt gewählte kostenlose Modelle) und `ai-selftest` (prüft JSON-Fähigkeit + Prompt-Injection-Resistenz, verbraucht ~2 Anfragen).

Danach läuft alles automatisch. **Optional:** Turbo-Modus einschalten (siehe oben: Variable `RADAR_LOOP_MINUTES` = `8`).

### Schritt 10 – Logs ansehen
Actions → Lauf anklicken → Job `monitor` → Schritt **„Monitor ausführen“** (Details) und Reiter **Summary** (Kurzübersicht: Quellen, neue Funde, Nachrichten, KI-Nutzung, gestörte Quellen).

### Schritt 11 – Keywords und Quellen ändern
* `config/keywords.yaml`: Marken, Händler, Begriffe, Kleinanzeigen-Filter, Kategorie-Regeln, **instant_alerts** (Muster, die einen Mindestscore garantieren). Das System **lernt zusätzlich** neue Begriffe: Wörter aus Titeln erfolgreicher Funde und KI-Vorschläge werden ab 3 Treffern als „aktiv“ gewertet (Speicher in der Datenbank).
* `config/sources.yaml`: neuen Eintrag kopieren/anpassen; `enabled`, `interval_minutes`, `priority`, `categories`, `keywords`, `extraction`. Kein Code nötig.
* `config/settings.yaml`: Schwellen (`notify_min_score`, Standard 75; auf 55 senken = auch „interessant“ pushen), Limits, KI-Budget, Tagesbericht-Uhrzeit.

### Schritt 12 – Intervall ändern
`.github/workflows/monitor.yml`, Zeile `cron:`. Aktuell `3,13,23,33,43,53 * * * *` (alle 10 Min, versetzt). Alle 15 Min: `7,22,37,52 * * * *`; stündlich: `7 * * * *`. Minimum bei GitHub: 5 Minuten.
Zusätzlich hat jede Quelle ein eigenes `interval_minutes` (Händlerseiten z. B. 120–240) – so werden Webseiten nicht unnötig belastet.

### Schritt 13 – Optionale Benachrichtigungskanäle
Nur nötige Secrets setzen; nicht konfigurierte Kanäle bleiben aus.
* **Telegram:** mit @BotFather einen Bot erstellen → `TELEGRAM_BOT_TOKEN`; dem Bot eine Nachricht schreiben, Chat-ID z. B. über `https://api.telegram.org/bot<TOKEN>/getUpdates` ablesen → `TELEGRAM_CHAT_ID`.
* **Gmail (Fallback):** Google-Konto → Sicherheit → 2-Schritt-Bestätigung an → **App-Passwörter** → neues erzeugen → `SMTP_EMAIL` (deine Adresse) + `SMTP_APP_PASSWORD` (16 Zeichen, **kein** normales Passwort). E-Mail wird standardmäßig **nur gesendet, wenn alle Push-Kanäle fehlschlagen**; `EMAIL_ALWAYS=true` (Secret) sendet immer zusätzlich. Der Tagesbericht geht in voller Länge per E-Mail, sofern konfiguriert.
* **Discord:** Kanal → Einstellungen → Integrationen → Webhooks → URL als `DISCORD_WEBHOOK_URL` (@-Erwähnungen sind technisch abgeschaltet).

---

## Secrets

| Secret (exakter Name) | Pflicht? | Zweck |
|---|---|---|
| `NTFY_TOPIC` | **ja** (für Push) | zufälliges Topic, Schritt 6/7 |
| `OPENROUTER_API_KEY` | empfohlen | KI-Analyse; ohne Key regelbasierter Modus |
| `NTFY_SERVER` | nein | Standard `https://ntfy.sh`; nur für selbst gehosteten Server |
| `NTFY_TOKEN` | nein | nur für geschützte ntfy-Server |
| `OPENROUTER_MODEL` | nein | festes Modell – **muss `:free` sein**, sonst wird es verworfen; leer = Auto |
| `OPENROUTER_FALLBACK_MODEL` | nein | festes Ersatzmodell (ebenfalls `:free`) |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | nein | Telegram |
| `SMTP_EMAIL`, `SMTP_APP_PASSWORD` | nein | Gmail-Fallback (App-Passwort) |
| `EMAIL_TO` | nein | Empfänger, Standard = `SMTP_EMAIL` |
| `DISCORD_WEBHOOK_URL` | nein | Discord |
| `NOTIFY_PROVIDERS` | nein | z. B. `ntfy,telegram` – schränkt Kanäle ein |

Nicht gesetzte Secrets sind für GitHub leere Strings und gelten im Programm als „nicht konfiguriert“.

---

## Checkliste

- [ ] GitHub-Konto, **öffentliches** Repo erstellt
- [ ] Projekt hochgeladen (inkl. `.github/workflows/monitor.yml`), keine `.env` dabei
- [ ] Actions aktiviert
- [ ] ntfy-App installiert, Android: Akku-Optimierung aus
- [ ] Zufälliges Topic erzeugt, in der App abonniert, als Secret `NTFY_TOPIC` gespeichert
- [ ] OpenRouter-Key erstellt, als Secret `OPENROUTER_API_KEY` gespeichert
- [ ] **Pyro Phoenix** und **PyroStop**: vorbelegte (ungeprüfte) IDs mit `resolve-channels`/`check-sources` kontrolliert – Kanalname stimmt? Sonst Handle/ID korrigieren
- [ ] Workflow manuell: `test-notify` → Nachricht kam an
- [ ] Workflow manuell: `check-sources` → defekte Quellen korrigiert oder abgeschaltet
- [ ] Workflow manuell: `run` (stiller Baseline-Lauf), danach läuft der Zeitplan
- [ ] Optional (Saison): Turbo-Modus – Variable `RADAR_LOOP_MINUTES` = `8` (Nutzungsbedingungen-Hinweis beachten)
- [ ] Optional: Hersteller-URLs (Funke, Argento, NICO, COMET, Lesli …) in `sources.yaml` ergänzt
- [ ] Optional: Telegram/Gmail/Discord
- [ ] Nach 1–2 Tagen in Actions prüfen: Läufe erscheinen regelmäßig? (Sonst: [Grenzen](#grenzen))

---

## Bedienung

| Befehl (lokal: `python -m app <befehl>`; in Actions: Run workflow) | Wirkung |
|---|---|
| `run` | ein Überwachungszyklus (macht der Zeitplan) |
| `test-notify` | Testnachricht an alle konfigurierten Kanäle |
| `generate-topic` | sicheres Topic (nur lokal verwenden!) |
| `check-sources` | alle Quellen live prüfen (robots.txt, Erreichbarkeit, Parsing) |
| `resolve-channels` | YouTube-Handles → Channel-IDs, Kanalnamen anzeigen |
| `digest [--send]` | Tagesbericht erzeugen / versenden |
| `ai-models`, `ai-selftest` | KI-Modelle anzeigen / praktisch testen |
| `discover --url …` | Feeds/Sitemaps/YouTube-Kanäle/PDF-Links einer Seite finden |
| `status` | Datenbank-, Quellen- (Läufe, Fehler, Ø Antwortzeit) und KI-Budget-Status |

Lokaler Betrieb: `pip install -r requirements.txt`, `.env.example` → `.env` ausfüllen, `python -m app run`. `--dry-run` sendet nichts.

---

## Scoring

**Gesamtscore (0–100):** `Relevanz + Hype-Bonus`. Relevanz führt, Hype hebt nur *relevante* Funde an (kein Hype-Spam bei Off-Topic).

| Score | Stufe | ntfy-Priorität | Verhalten |
|---|---|---|---|
| 90–100 | Breaking / extrem wichtig | 5 (dringend) | Push |
| 75–89 | Hohe Priorität | 4 | Push (Standardschwelle) |
| 55–74 | Interessant | 3 | Tagesbericht (Push per `notify_min_score: 55`) |
| 30–54 | Niedrig | 2 | nur Tagesbericht |
| 0–29 | Archiv | – | nur gespeichert |

**Relevanz (Regeln):** Quellenpriorität (×5) + stärkste Kategorie (z. B. Neuheit/Prospekt 35) + Marken/Händler/Schlüsselbegriffe + „neu entdeckt“ −/+ Abzüge für Kleinanzeigen/Off-Topic/Sponsoren-Werbung, dann skaliert (×0,75). Mit KI: 50 % Regeln + 50 % KI-Relevanz, danach **Abschläge für Unsicherheit** (Gerücht ×0,9, Spekulation ×0,85, Werbung ×0,75 – außer Prospekte, Meinung ×0,7, „schon weithin bekannt“ ×0,9, wiederbelebter alter Thread ×0,9). *Spekulation wird nie als bestätigt dargestellt; der Status steht in jeder Nachricht.* Treffer der `instant_alerts` (z. B. neuer Prospekt einer großen Kette) erhalten bei **neuen** Funden einen Mindestscore von 82.

**Hype (0–100) – Signale, nicht Gesamtwerte:**
* Maßstab: **Antwortgeschwindigkeit** (Antworten/Std.) im 6-Std.-Fenster gegenüber der **eigenen Basislinie** (90. Perzentil der letzten 14 Tage; bis genug Daten da sind: Standardwert 3/Std.). Aufrufgeschwindigkeit fließt ein, wenn per HTML gemessen.
* **Gemessenes Wachstum** (`measured_growth`): mind. zwei Snapshots über ≥ 20 Min. Ohne Messfenster: **Schätzung** (`signals_only`, gedämpft ×0,8) – in der Nachricht als „geschätzt“ gekennzeichnet.
* Ein uralter Thread mit 200.000 Aufrufen und aktuell null Aktivität bekommt **keinen Hype** (getestet). Gesamtwerte zählen höchstens klein und nur bei aktueller Aktivität.
* Bonus: verschiedene Autoren auf der letzten Seite, **gleiche Meldung in unabhängigen Quellen-Familien** (Forum + YouTube + News), „Konkurrenz hat es schon aufgegriffen“.
* Alter neuer Threads: konservativ die Lücke seit dem letzten Abruf der Quelle (ein Thread kann nicht älter sein) – verhindert überhöhten Hype bei wenigen Antworten.
* Produkt-Signale: dasselbe Produkt in mehreren Quellen-Familien zählt wie Cross-Source-Bestätigung; erstmals gesehene Produkte geben +6 Relevanz und eine Notiz „Neues Produkt“.
* YouTube: Aufrufe im Verhältnis zum Median des Kanals (Videos > 4 Tage alt) in den ersten 96 Std.

---

## Sicherheit

* Secrets nur als **GitHub Secrets** bzw. lokale `.env` (in `.gitignore`); kein Key im Code (ein Test prüft das). Log-Filter maskiert alle bekannten Secret-Werte; Fehlermeldungen der Provider enthalten nie Topic/Token/Webhook.
* ntfy-Topic wird auf Zufälligkeit geprüft (min. 16 Zeichen, nicht wortartig); ohne gültiges Topic wird nicht gesendet.
* **Prompt-Injection:** Scrape-Text ist unvertrauenswürdig: Steuerzeichen entfernt, Trennzeichen/Rollen-Tags neutralisiert, Fremdtext nur in zufällig markierten Blöcken, System-Prompt verbietet das Befolgen von Anweisungen im Text. KI-Ausgabe wird per Schema validiert (Enums, Längen), **Links/E-Mail-Adressen/Markdown werden entfernt**; die Ziel-URL einer Nachricht stammt immer aus der Datenbank, nie aus der KI. Die KI kann keine Aktionen auslösen – Benachrichtigungen entscheidet ausschließlich der Code. Discord-Erwähnungen sind deaktiviert.
* Höfliches Scraping: robots.txt-Prüfung (bei 5xx vorsichtshalber Verbot), Mindestabstand 2 s/Host, Request-Budget pro Host und Lauf, ETag/If-Modified-Since, Größenlimit, Timeouts, Retries mit Backoff, Quellen mit Dauerfehlern werden exponentiell seltener abgefragt (max. alle 6 Std.).
* **Keine Umgehung:** Bei 403/429 mit Cloudflare-/CAPTCHA-Merkmalen wird die Quelle 6 Std. pausiert und markiert – kein Umgehungsversuch, kein Login, keine Paywall. Heruntergeladene Dateien werden nie ausgeführt (PDFs werden nur verlinkt, nicht geladen).
* SQLite mit Transaktionen, Integritätsprüfung beim Start (defekte Datei wird gesichert, System startet im stillen Baseline-Modus neu).
* **Rechtlicher Hinweis:** robots.txt wird automatisch beachtet; die **AGB/Nutzungsbedingungen** der einzelnen Seiten habe ich nicht rechtlich geprüft. Prüfe sie bei Bedarf selbst, v. a. bei Händlerseiten, und schalte Quellen ggf. ab. Inhalte werden nur zur persönlichen Recherche ausgewertet und nicht weiterverbreitet.

---

## Testmatrix

Stand der Entwicklung: `python -m pytest` → **120 Tests bestanden**. „Gemockt“ = Test mit vorbereiteten Antworten (kein Netzwerk).

| Bereich | Status | Anmerkung |
|---|---|---|
| Forum-RSS-Parsing (`slash:comments`, Autor, Inhalt, YouTube-Links, Thread-ID) | ✅ **getestet mit echten Daten** | Auszug des Live-Feeds vom 01.12.2026 (per Web-Abruf erfasst) als Fixture |
| Forum-HTTP-Abruf aus GitHub-Actions-Netz | ⚠️ **ungetestet live** | Sandbox ohne Zugriff; `check-sources` prüft es bei dir |
| Forum-Thread-/Aufrufzahlen-HTML, „neueste Beiträge“ (Deep-Fetch) | 🧪 **nur gemockt** | synthetische Fixtures im XenForo-Stil; Selektoren **nicht** gegen Live-HTML geprüft, Fehler sind unkritisch (Fallback) |
| YouTube-RSS-Parsing, Kanaltitel-Prüfung | 🧪 **nur gemockt** | synthetische Fixture im bekannten Format, fiktiver Kanal |
| YouTube-Kanäle Pyro Phoenix / PyroStop | ❌ **nicht verifiziert** | brauchen deine Handle/ID-Eingabe |
| Generischer RSS, Link-Diff/Seitenänderung (Händler/Hersteller) | 🧪 gemockt | reale Zielseiten ungeprüft (`verified: false`) |
| Duplikat-Erkennung, neue Antworten, Bearbeitungen, wiederbelebte Threads | ✅ getestet (Mehrlauf-Szenario) | |
| Baseline-Modus, Update-Meldung, Cooldown, Tages-/Lauf-Limits, Sammelhinweis | ✅ getestet | |
| Klassifikation, Relevanz, Hype (gemessen vs. geschätzt, Altlast-Test), Cross-Source | ✅ getestet | Schwellen sind Startwerte – nach einigen Tagen an echten Meldungen nachjustieren |
| KI-Modellwahl (nur Preis 0, bezahlte Overrides verworfen), Fallback, Cache, Budget, Tageslimit, 402/Kosten-Abschaltung, Injection-Schutz | ✅ getestet (gemockt) | |
| KI-Aufrufe gegen echtes OpenRouter, Modell-Katalog | ⚠️ **ungetestet live** | benötigt deinen Key; `ai-models`/`ai-selftest` |
| ntfy-Payload, Priorität, Klick-Link, UTF-8, Topic-Prüfung, Secret-Schutz | ✅ getestet (gemockt) | |
| ntfy-Zustellung aufs Handy (Android/iOS/Desktop) | ⚠️ **braucht deine Einrichtung** | `test-notify` |
| Telegram, Discord, Gmail-SMTP | 🧪 gemockt | benötigen deine Zugangsdaten |
| SQLite: Migration, Persistenz, Rollback, Korruptions-Recovery, Pruning | ✅ getestet | |
| Fehlerisolation (kaputte Quelle stoppt Lauf nicht), Backoff, Systemhinweis | ✅ getestet | |
| Workflow-Konfiguration (Cron-Gültigkeit, Concurrency, Cache-Schritte, Secrets, keine Klartext-Keys) | ✅ statisch geprüft | **kein echter Lauf auf GitHub** |
| Heartbeat-Commit gegen 60-Tage-Abschaltung | ⚠️ ungetestet | |
| CLI-Lauf `python -m app run` (Forum-Fixture, Rest 404) | ✅ ausgeführt | Exit 0, Step-Summary geschrieben |
| PDF-Auswertung (Preise, Artikelnummern, Marken, Bild-PDF-Erkennung), PDF-Watch, Limit/Baseline-Schutz | 🧪 gemockt | handgebaute Test-PDFs; echte Prospekt-PDFs ungetestet (Layout-Extraktion kann variieren, kein OCR) |
| Sitemap (urlset + Index, neueste zuerst, DTD-Abwehr), Such-RSS mit Jahreswechsel (Berliner Zeit) | 🧪 gemockt | |
| Produkt-Tracking (Marke+Name, Artikelnummer, Cross-Source, „neu“) | ✅ getestet (gemockt) | Heuristik – bei Fehlerkennung `extract_products` in `app/intelligence/products.py` anpassen |
| Feuerwerksvitrine-Neuheiten: Seite live abgerufen, Kachel-Selektor + Preis | ⚠️ teilweise | Seite erreichbar; Selektor nur gegen synthetisches HTML getestet |
| Saison-Intervalle, Alert-Alter, Quellen-Statistik, zwei Berichtszeiten, KI-Einordnung im Bericht, Kontotyp-Budget | ✅ getestet (gemockt) | |
| **Kalibrierung auf echten Daten** (Feeds vom 01. und 02.12.2026) | ✅ | Smalltalk/Wetter/Kleinanzeigen < 30, Händler-Prospekt > Smalltalk, kein Push-Spam. Zwei echte Fehler dadurch gefunden (Alter neuer Threads, fehlendes „Interview“-Muster) |
| Turbo-Takt (Fast-Lane, 2-Min-Intervall, Backoff, Loop-Dauer/Saison/Deckel), Zyklus-Zusammenfassung | ✅ getestet (simulierte Zeit) | zwei Fehler dadurch gefunden (Toleranz hätte 2 Min. auf ~30 s verkürzt) |
| Video-Chance, Konkurrenz-Check (Kanal-Feed, im Thread eingebettetes Video via oEmbed), Scoop-Regeln, „Check nicht möglich“-Ehrlichkeit | ✅ getestet (gemockt) | oEmbed gegen echtes YouTube **ungetestet** |
| Briefing (KI + Fallback), Bereinigung, Story-Dedupe, Gerücht→bestätigt, Trend-Erkennung, ntfy-Buttons, Bericht „Videochancen“/Latenz, `discover` | ✅ getestet (gemockt) | |
| Fuzzing: alle 10 Scraper-Typen gegen kaputte/bösartige Antworten (Binärmüll, DTD/Entities, 200 kB, falsches Format) | ✅ | keine Ausnahme nach außen |
| Statische Prüfung: pyflakes (keine undefinierten Namen), **actionlint** auf beiden Workflows | ✅ | Workflow-Syntax/Ausdrücke formal korrekt; **echter Lauf auf GitHub weiterhin ungetestet** |
| Iframe-only-Videos in Forum-Posts | ✅ | Fehler gefunden: feedparser entfernt `<iframe>`; jetzt Extraktion aus Roh-XML |
| Pyroland, Röder-News, YouTube-Feeds | ❌ nicht abrufbar/verifizierbar | Pyroland blockt Bots (deaktiviert); Rest siehe oben |
| Community-Posts, Social-Media-Seiten, Cloudflare-geschützte Seiten | ❌ nicht unterstützt | |

---

## Grenzen

* **Echtzeit ist nicht garantiert.** GitHub führt Zeitpläne nach Kapazität aus: Verzögerungen von mehreren Minuten sind normal, bei hoher Last fallen Läufe aus (in Community-Berichten dokumentiert). Realistisch: Meldungen kommen **ca. 10–30 Minuten nach Veröffentlichung**, selten länger. Wenn dir das nicht reicht: kostenloser externer Auslöser (z. B. cron-job.org ruft die GitHub-API `workflow_dispatch` auf; erfordert ein feingranulares Token – eigenes Sicherheitsrisiko, nur bei Bedarf).
* **Scoop ≠ Garantie:** „Noch kein Konkurrenzvideo“ gilt nur für die **überwachten** Kanäle und im Thread verlinkte Videos – nicht für ganz YouTube. Der Knopf „YouTube-Check“ ist die schnelle Gegenprobe.
* **KI-Limit** (50/Tag ohne, 1.000/Tag mit gekauftem Guthaben; Budget 600) ⇒ nicht jeder Fund wird KI-analysiert (Priorisierung nach Regel-Score; nicht Analysiertes ist im Tagesbericht gekennzeichnet).
* ntfy.sh hat Ratenlimits für anonyme Nutzung (Details: docs.ntfy.sh); deshalb max. 30 Pushes/Tag und 5/Lauf, Überschuss wird zu einer Sammelnachricht.
* Das System kennt aus dem RSS nicht den *Inhalt* neuer Antworten; „neueste Beiträge“ werden nur bei heißen Threads best effort nachgeladen.
* Händler-/Hersteller-Seiten ändern ihr Layout; der Link-Diff-Ansatz ist robust, kann aber bei dynamischen (JavaScript-)Seiten nichts sehen – Playwright wurde bewusst nicht eingebaut.
* GitHub-Cache kann verloren gehen (siehe oben): Folge ist nur ein stiller Neuaufbau.
* Alle Schwellen/Gewichte sind begründete Startwerte; justiere `settings.yaml` nach den ersten Tagen.

---

## Struktur

```
mesc-pyro-radar/
├── .github/workflows/monitor.yml     Zeitplan, State-Cache, Heartbeat   (+ tests.yml: pytest bei Push)
├── app/
│   ├── main.py  pipeline.py  config.py  database.py  models.py
│   ├── scrapers/       forum.py  youtube.py  rss.py (+Such-RSS)  htmlwatch.py  sitemap.py  pdfwatch.py  manufacturers.py  retailers.py  discovery.py
│   ├── intelligence/   classifier.py  relevance.py  trend_analyzer.py  ai_analyzer.py  content_ideas.py  products.py  opportunity.py  emerging.py
│   ├── notifications/  base.py  ntfy.py  telegram.py  email.py  discord.py  manager.py
│   ├── reports/        daily_digest.py
│   └── utils/          http.py  logging.py  deduplication.py  helpers.py  pdftext.py  youtube_meta.py
│   (runner.py = Zyklus-/Turbo-Steuerung)
├── config/             sources.yaml  keywords.yaml  settings.yaml
├── tests/              120 Tests + Fixtures (inkl. echte Forum-Feeds vom 01./02.12.2026)
├── data/  reports/     Laufzeitdaten (nicht im Repo)
├── requirements.txt  requirements-dev.txt  .env.example  .gitignore  LICENSE  README.md
```

Lizenz: MIT.
