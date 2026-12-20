# Technische Spezifikation: AO3 HTML-to-EPUB Konverter

## 1. Projektziel & Übersicht
Eine leichtgewichtige, selbstgehostete Web-Anwendung, die von Archive of Our Own (AO3) heruntergeladene HTML-Dateien in sauber formatierte EPUB3-Dateien (inkl. Inhaltsverzeichnis und Metadaten) umwandelt. Die Anwendung ist primär für den reibungslosen Import in **Apple Bücher** (über iOS-Kurzbefehl oder mobiles Safari-Web-UI) konzipiert und wird über **Coolify** betrieben.

Alle erfolgreich erstellten EPUB-Dateien werden dauerhaft in einem persistenten `archives`-Volume gespeichert.

---

## 2. Tech-Stack & Architektur

* **Backend & Web-UI:** Python 3.12+ mit **FastHTML** (basiert auf Starlette/Uvicorn)
* **HTML-Parsing (Metadaten):** `beautifulsoup4` + `lxml`
* **EPUB-Konvertierung:** `pandoc` (System-Binary im Container, kein schwergewichtiges Calibre)
* **Deployment:** Docker / `docker-compose.yml` optimiert für **Coolify** (Traefik-Proxy-Integration, Healthcheck, persistentes Volume)

### Geplante Projektstruktur
```text
ao3-to-epub/
├── app.py                 # FastHTML-App, Routing, Konvertierungs- & Archiv-Logik
├── requirements.txt       # Python-Abhängigkeiten
├── Dockerfile             # Multi-stage oder schlankes Debian-slim / Alpine Image inkl. pandoc
├── docker-compose.yml     # Coolify-optimierte Compose-Konfiguration
└── SPECS.md               # Diese Spezifikation
```

---

## 3. Funktionale Anforderungen

### 3.1 Endpunkte
1. **`GET /`** – Minimales, mobilfreundliches Web-UI:
   * Datei-Upload-Formular (`accept=".html,.htm"`) für die direkte Nutzung im mobilen Safari.
   * Optionale Übersicht der zuletzt archivierten EPUBs aus dem `archives`-Volume mit direktem Download-Link (praktisch zum erneuten Herunterladen auf andere Geräte).
2. **`POST /convert`** – Konvertierungs-Endpunkt (für Web-UI & iOS-Kurzbefehl):
   * Akzeptiert `multipart/form-data` mit dem Feld `file`.
   * Validiert Dateigröße (Standard-Limit: `25 MB`, konfigurierbar über ENV `MAX_UPLOAD_MB`).
   * Extrahiert Metadaten aus dem AO3-HTML.
   * Konvertiert HTML → EPUB3 via `pandoc`.
   * Speichert das Ergebnis atomar im `archives`-Volume.
   * Gibt die `.epub`-Datei direkt als HTTP-Response (`application/epub+zip`, `Content-Disposition: attachment`) zurück.
3. **`GET /archives/{filename}`** – Direktdownload einer bereits archivierten EPUB-Datei (mit Path-Traversal-Schutz).
4. **`GET /health`** – Healthcheck-Endpunkt für Coolify (gibt HTTP `200 OK` + `{"status": "ok"}` zurück).

### 3.2 AO3-Metadaten-Extraktion
AO3-HTML-Downloads besitzen eine konsistente Struktur im `<div id="preface">` bzw. `<div class="meta">`. Vor dem `pandoc`-Aufruf werden folgende Felder via BeautifulSoup ausgelesen:
* **Titel:** `h1` (Fallback: bereinigter Dateiname der hochgeladenen HTML-Datei)
* **Autor:** `a[rel="author"]` oder `.byline` (Fallback: `"Unknown Author"`)
* **Sprache:** `lang`-Attribut oder Metadaten-Feld (Fallback: `"en"`)

### 3.3 Pandoc-Konvertierung
Aufruf als Subprocess mit Timeout (`60s`) und strikter Isolation:
```bash
pandoc input.html \
  -f html \
  -t epub3 \
  --sandbox \
  --toc \
  --split-level=2 \
  --metadata title="<TITEL>" \
  --metadata author="<AUTOR>" \
  --metadata lang="<SPRACHE>" \
  -o output.epub
```
* **`--sandbox`:** Verhindert, dass `pandoc` externe Ressourcen (z. B. verlinkte Bilder in Fics) nachlädt → eliminiert SSRF-Risiken und verhindert Timeouts bei toten Bild-URLs.
* **`--split-level=2`:** Trennt Kapitel sauber anhand der AO3-`<h2>`-Überschriften auf, sodass Apple Bücher ein korrektes Inhaltsverzeichnis und Kapitelumbrüche anzeigt.

---

## 4. Persistenz (`archives`-Volume)

* **Mountpoint im Container:** `/app/archives` (konfigurierbar über ENV `ARCHIVE_DIR`).
* **Dateinamens-Schema:** `<Sanitized_Title> - <Sanitized_Author>.epub`
  * Bereinigung: Nur alphanumerische Zeichen, Umlaute, Leerzeichen, `-` und `_`; maximale Länge 150 Zeichen.
  * **Kollisionsbehandlung:** Existiert eine Datei mit identischem Namen bereits (z. B. bei einem Update einer laufenden Geschichte mit neuen Kapiteln), wird ein Zeitstempel angehängt (`<Titel> - <Autor>_YYYYMMDD-HHMMSS.epub`), sodass keine ältere Version versehentlich überschrieben wird.
* **Atomares Schreiben:** `pandoc` schreibt zunächst in ein temporäres Verzeichnis (`tempfile.TemporaryDirectory()`). Erst bei `returncode == 0` wird die fertige `.epub`-Datei in `/app/archives` verschoben (`shutil.move`). Fehlgeschlagene Konvertierungen hinterlassen keine defekten Dateien im Archiv.

---

## 5. Sicherheit & Nicht-funktionale Anforderungen

* **Non-Root Container:** Der Prozess im Container läuft unter einem dedizierten Non-Root-User (`appuser`, UID 1000). Das Verzeichnis `/app/archives` muss für diesen User beschreibbar sein.
* **Upload-Limit:** Harte Begrenzung im Backend (`25 MB`) zur Vermeidung von OOM-Abstürzen.
* **Path-Traversal-Schutz:** Beim Abruf von `/archives/{filename}` wird `Path(filename).name` erzwungen und geprüft, ob der aufgelöste Pfad innerhalb von `ARCHIVE_DIR` liegt.
* **Zugriffsschutz (Optional):** Da Coolify Traefik nutzt, kann die Instanz bei Bedarf direkt in der Coolify-UI über Basic-Auth oder ein privates Netzwerk (Tailscale/VPN) abgesichert werden.

---

## 6. Deployment mit Coolify

### 6.1 Dockerfile-Spezifikation
* Basis-Image: `python:3.12-slim` (empfohlen statt Alpine, da `lxml` und `pandoc` dort ohne langes Kompilieren sofort als fertige Pakete/Wheels vorliegen).
* Systempakete: `pandoc`, `curl` (für Healthcheck).
* Port: `8000`.

### 6.2 Coolify-optimierte `docker-compose.yml`
Coolify erkennt automatisch `SERVICE_FQDN_*`-Variablen für das automatische Routing & SSL (Let's Encrypt) über Traefik und bindet benannte Volumes persistent ein. Es werden bewusst **keine** Host-Ports (`ports:`) fest gebunden, um Port-Konflikte auf dem Coolify-Host zu vermeiden.

```yaml
services:
  ao3-epub:
    build:
      context: .
      dockerfile: Dockerfile
    restart: unless-stopped
    environment:
      - SERVICE_FQDN_AO3_EPUB_8000
      - ARCHIVE_DIR=/app/archives
      - MAX_UPLOAD_MB=25
      - TZ=Europe/Vienna
    volumes:
      - archives:/app/archives
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8000/health"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 10s

volumes:
  archives:
    driver: local
```

**Hinweise zur Einrichtung in Coolify:**
1. Neues Projekt / neue Ressource vom Typ **Docker Compose** (aus Git-Repository) anlegen.
2. In den Einstellungen der Service-Ressource die gewünschte Domain hinterlegen (wird automatisch auf `SERVICE_FQDN_AO3_EPUB_8000` gemappt).
3. Coolify legt das benannte Volume `archives` automatisch persistent auf dem Host an; es bleibt über Redeployments hinweg erhalten.

---

## 7. Client-Integration (iOS-Kurzbefehl)

Für den 1-Tap-Workflow auf dem iPhone/iPad:
1. **Trigger:** Im Share-Sheet anzeigen für Typ **Dateien** (bzw. Safari-Downloads).
2. **Aktion 1:** *Inhalte von URL abrufen*
   * URL: `https://<deine-coolify-domain>/convert`
   * Methode: `POST`
   * Anfragetext: `Formular`
   * Schlüssel: `file` → Wert: `Kurzbefehlseingabe` (Typ: Datei)
3. **Aktion 2:** *In Bücher öffnen* (Eingabe: Ergebnis aus Aktion 1)