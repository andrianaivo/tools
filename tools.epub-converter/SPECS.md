# Technische Spezifikation: AO3 HTML-to-EPUB Konverter

## 1. Projektziel & Übersicht
Eine leichtgewichtige, selbstgehostete Web-Anwendung, die von Archive of Our Own (AO3) heruntergeladene HTML-Dateien in sauber formatierte EPUB3-Dateien (inkl. Inhaltsverzeichnis und Metadaten) umwandelt. Die Anwendung ist primär für den reibungslosen Import in **Apple Bücher** (über iOS-Kurzbefehl oder mobiles Safari-Web-UI) konzipiert und wird über **Coolify** betrieben.

Alle erfolgreich erstellten EPUB-Dateien werden dauerhaft in einem persistenten `archives`-Volume gespeichert.

---

## 2. Tech-Stack & Architektur

* **Backend & Web-UI:** Python 3.12+ mit **FastHTML** (basiert auf Starlette/Uvicorn)
* **HTML-Parsing (Metadaten):** `beautifulsoup4` + `lxml`
* **EPUB-Konvertierung:** `pandoc` (statisches Upstream-Binary aus `pandoc/minimal:3` per Multi-Stage-Dockerfile, kein schwergewichtiges Calibre)
* **Deployment:** Docker / `docker-compose.yml` optimiert für **Coolify** (Traefik-Proxy-Integration, Healthcheck, persistentes Volume) + `docker-compose.dev.yml` für lokale Entwicklung

### Projektstruktur
```text
tools.epub-converter/
├── app.py                   # FastHTML-App, Routing, Auth, Konvertierungs- & Archiv-Logik
├── requirements.txt         # Python-Abhängigkeiten
├── Dockerfile               # Multi-Stage (pandoc/minimal:3 + python:3.12-slim)
├── docker-compose.yml       # Coolify-optimierte Compose-Konfiguration
├── docker-compose.dev.yml   # Lokales Port-Override (via COMPOSE_FILE in .env)
├── .env.example             # Vorlage für Umgebungsvariablen
├── tests/test_app.py        # Automatisierte Unit- & End-to-End-Tests
├── README.md                # Nutzungs-, Deployment- & iOS-Kurzbefehl-Anleitung
└── SPECS.md                 # Diese Spezifikation
```

---

## 3. Funktionale Anforderungen

### 3.1 Endpunkte
1. **`GET /`** – Minimales, mobilfreundliches Web-UI (geschützt, wenn Auth aktiv):
   * Datei-Upload-Formular (`accept=".html,.htm,text/html"`) für die direkte Nutzung im mobilen Safari.
   * Übersicht der zuletzt archivierten EPUBs aus dem `archives`-Volume mit direktem Download-Link (praktisch zum erneuten Herunterladen auf andere Geräte).
   * Bei aktiver Authentifizierung: Anzeige des angemeldeten Benutzers inkl. Logout-Button.
2. **`POST /convert`** – Konvertierungs-Endpunkt (für Web-UI & iOS-Kurzbefehl; geschützt, wenn Auth aktiv):
   * Akzeptiert `multipart/form-data` mit dem Feld `file`.
   * Validiert Dateigröße (Standard-Limit: `25 MB`, konfigurierbar über ENV `MAX_UPLOAD_MB`).
   * Extrahiert Metadaten aus dem AO3-HTML.
   * Konvertiert HTML → EPUB3 via `pandoc`.
   * Speichert das Ergebnis atomar im `archives`-Volume.
   * Gibt die `.epub`-Datei direkt als HTTP-Response (`application/epub+zip`, `Content-Disposition: attachment`) zurück.
3. **`GET /archives/{filename}`** – Direktdownload einer bereits archivierten EPUB-Datei mit Path-Traversal-Schutz (geschützt, wenn Auth aktiv).
4. **`GET /login` & `POST /login`** – Mobilfreundliche Anmeldeseite für das Web-UI (setzt ein signiertes `HttpOnly`-Session-Cookie). Bei deaktivierter Auth erfolgt eine Weiterleitung auf `/`.
5. **`POST /logout`** – Löscht das Session-Cookie und leitet auf `/login` (bzw. `/`) weiter.
6. **`GET /health`** – Healthcheck-Endpunkt für Docker/Coolify (immer öffentlich, gibt HTTP `200 OK` + `{"status": "ok"}` zurück).

### 3.2 AO3-Metadaten-Extraktion
AO3-HTML-Downloads besitzen eine konsistente Struktur im `<div id="preface">` bzw. `<div class="meta">`. Vor dem `pandoc`-Aufruf werden folgende Felder via BeautifulSoup ausgelesen:
* **Titel:** `h1` (Fallback: bereinigter Dateiname der hochgeladenen HTML-Datei)
* **Autor:** `a[rel="author"]` (auch mehrere Co-Autoren) oder `.byline` (Fallback: `"Unknown Author"`)
* **Sprache:** AO3-Metadatenfeld (`Language` / `dd.language`, auf BCP-47 normalisiert), danach `lang`/`xml:lang`-Attribut oder `<meta>`-Tag (Fallback: `"en"`)

### 3.3 Pandoc-Konvertierung
Aufruf als Subprocess mit Timeout (`60s`, konfigurierbar über `PANDOC_TIMEOUT_SECONDS`) und strikter Isolation:
```bash
pandoc input.html \
  -f html-native_divs \
  -t epub3 \
  --sandbox \
  --toc \
  --split-level=2 \
  --metadata title="<TITEL>" \
  --metadata author="<AUTOR>" \
  --metadata lang="<SPRACHE>" \
  -o output.epub
```
* **`-f html-native_divs`:** Flacht AO3-Container-`<div>`s (wie `<div id="chapters">`) ab, damit Pandoc die darin enthaltenen `<h2>`-Kapitelüberschriften korrekt aufteilt und ins EPUB3-Inhaltsverzeichnis aufnimmt.
* **`--sandbox`:** Verhindert, dass `pandoc` externe Ressourcen (z. B. verlinkte Bilder in Fics) nachlädt → eliminiert SSRF-Risiken und verhindert Timeouts bei toten Bild-URLs.
* **`--split-level=2`:** Trennt Kapitel sauber anhand der AO3-`<h2>`-Überschriften auf, sodass Apple Bücher ein korrektes Inhaltsverzeichnis und Kapitelumbrüche anzeigt.

---

## 4. Persistenz (`archives`-Volume)

* **Mountpoint im Container:** `/app/archives` (konfigurierbar über ENV `ARCHIVE_DIR`).
* **Dateinamens-Schema:** `<Sanitized_Title> - <Sanitized_Author>.epub`
  * Bereinigung: Nur alphanumerische Zeichen, Umlaute (`äöüÄÖÜß`), Leerzeichen, `-` und `_`; maximale Länge 150 Zeichen.
  * **Kollisionsbehandlung:** Existiert eine Datei mit identischem Namen bereits (z. B. bei einem Update einer laufenden Geschichte mit neuen Kapiteln), wird ein Zeitstempel angehängt (`<Titel> - <Autor>_YYYYMMDD-HHMMSS.epub`), sodass keine ältere Version versehentlich überschrieben wird.
* **Atomares Schreiben:** `pandoc` schreibt zunächst in ein temporäres Verzeichnis (`tempfile.TemporaryDirectory()`). Erst bei `returncode == 0` wird die fertige `.epub`-Datei über eine Staging-Datei atomar in `/app/archives` veröffentlicht. Fehlgeschlagene Konvertierungen hinterlassen keine defekten Dateien im Archiv.

---

## 5. Sicherheit & Nicht-funktionale Anforderungen

* **Optionale In-App-Authentifizierung (Cookie + HTTP Basic Auth):**
  * Gesteuert über `AUTH_USERS` (kommagetrennte Liste `user:pass`, z. B. `alice:geheim,bob:pass2`). Ist `AUTH_USERS` leer oder nicht gesetzt, ist die Authentifizierung deaktiviert.
  * **Browser / Web-UI:** Anmeldung über `/login` erstellt ein HMAC-SHA256-signiertes Session-Cookie (`ao3_session`, `HttpOnly`, `SameSite=Lax`, `Secure` bei HTTPS). Lebensdauer konfigurierbar über `AUTH_COOKIE_DAYS` (Standard: `30` Tage). Über `AUTH_SECRET` bleiben Sessions auch über Container-Neustarts hinweg gültig.
  * **iOS-Kurzbefehl / API-Clients:** Akzeptiert direkt den Header `Authorization: Basic <base64(user:pass)>` ohne Cookie-Verwaltung.
  * **Vorab-Prüfung:** Unautorisierte Requests werden in der Auth-Middleware noch vor dem Lesen des Request-Bodies und vor Pandoc mit `401 Unauthorized` (API/POST) bzw. `303` Redirect auf `/login` (Browser-GET) abgewiesen.
  * **Ausnahme:** `GET /health` bleibt für Container-Healthchecks stets ohne Authentifizierung erreichbar.
  * Passwort- und Signaturprüfungen nutzen konstante Vergleichszeit (`hmac.compare_digest`).
* **Non-Root Container:** Der Prozess im Container läuft unter einem dedizierten Non-Root-User (`appuser`, UID 1000). Das Verzeichnis `/app/archives` muss für diesen User beschreibbar sein.
* **Upload-Limit:** Harte Begrenzung im Backend (`25 MB`) zur Vermeidung von OOM-Abstürzen.
* **Path-Traversal-Schutz:** Beim Abruf von `/archives/{filename}` wird `Path(filename).name` erzwungen und geprüft, ob der aufgelöste Pfad innerhalb von `ARCHIVE_DIR` liegt.
* **Zusätzlicher Schutz (Optional):** Ergänzend kann im vorgelagerten Reverse Proxy (nginx/Traefik) ein Rate-Limit gegen Request-Flooding aktiviert werden.

---

## 6. Deployment mit Coolify

### 6.1 Dockerfile-Spezifikation
* Multi-Stage-Build:
  * Stage 1: `pandoc/minimal:3` (liefert das statische Pandoc-Binary inkl. eingebetteter Daten-Dateien für `--sandbox` + `epub3`).
  * Stage 2: `python:3.12-slim` (vorkompilierte Wheels für `lxml` ohne Compiler-Toolchain).
* Systempakete: `curl` (für Healthcheck).
* Port: `8000` (Start via `uvicorn app:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips "*"`).

### 6.2 Coolify-optimierte `docker-compose.yml`
Coolify erkennt automatisch `SERVICE_FQDN_*`-Variablen für das automatische Routing & SSL (Let's Encrypt) über Traefik und bindet benannte Volumes persistent ein. Es werden bewusst **keine** Host-Ports (`ports:`) in `docker-compose.yml` gebunden, um Port-Konflikte auf dem Coolify-Host zu vermeiden.

```yaml
services:
  ao3-epub:
    build:
      context: .
      dockerfile: Dockerfile
    restart: unless-stopped
    environment:
      - SERVICE_FQDN_AO3_EPUB_8000
      - ARCHIVE_DIR=${ARCHIVE_DIR:-/app/archives}
      - MAX_UPLOAD_MB=${MAX_UPLOAD_MB:-25}
      - PANDOC_TIMEOUT_SECONDS=${PANDOC_TIMEOUT_SECONDS:-60}
      - LOG_LEVEL=${LOG_LEVEL:-INFO}
      - AUTH_USERS=${AUTH_USERS:-}
      - AUTH_SECRET=${AUTH_SECRET:-}
      - AUTH_COOKIE_DAYS=${AUTH_COOKIE_DAYS:-30}
      - TZ=${TZ:-Europe/Vienna}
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
3. In den Coolify-Umgebungsvariablen `AUTH_USERS` (z. B. `user:pass`) und ein zufälliges `AUTH_SECRET` setzen, um den Zugriff zu schützen.
4. Coolify legt das benannte Volume `archives` automatisch persistent auf dem Host an; es bleibt über Redeployments hinweg erhalten.

---

## 7. Client-Integration (iOS-Kurzbefehl)

Für den 1-Tap-Workflow auf dem iPhone/iPad (ausführliche Schritt-für-Schritt-Anleitung siehe `README.md`):
1. **Trigger:** Im Share-Sheet anzeigen für Typ **Dateien** (bzw. Safari-Downloads).
2. **Aktion 1:** *Inhalte von URL abrufen*
   * URL: `https://<deine-domain>/convert`
   * Methode: `POST`
   * Header (falls `AUTH_USERS` gesetzt): Schlüssel `Authorization` → Wert `Basic <base64(user:pass)>`
   * Anfragetext: `Formular`
   * Schlüssel: `file` → Typ: `Datei` → Wert: `Kurzbefehlseingabe`
3. **Aktion 2:** *Datei öffnen* (Standard-App: **Bücher**) bzw. *In Bücher öffnen* (Eingabe: Ergebnis aus Aktion 1)
