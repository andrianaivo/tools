# AO3 HTML-to-EPUB3 Converter

A lightweight, self-hosted web application that converts HTML stories downloaded from Archive of Our Own (AO3) into cleanly formatted **EPUB3** books with chapters, a Table of Contents, and proper metadata — tailored for **Apple Books** on iPhone and iPad.

Every converted EPUB is stored permanently in a persistent `archives` volume so you can re-download books on other devices anytime.

---

## Features

- **Clean EPUB3 output for Apple Books:** Extracts title, author(s), and language (BCP 47) from AO3 HTML, splits chapters on `<h2>` headings (`-f html-native_divs --split-level=2 --toc`), and runs Pandoc with `--sandbox` to block external network/image fetches.
- **Persistent archive:** Atomically saves every converted EPUB as `<Title> - <Author>.epub` (with `_YYYYMMDD-HHMMSS` collision suffixes so updated works never overwrite older versions).
- **Mobile-friendly Web UI:** Upload `.html`/`.htm` files directly from mobile Safari and download previously archived EPUBs.
- **1-Tap iOS Shortcut support:** `POST /convert` returns the `.epub` directly (`application/epub+zip`) and supports HTTP Basic Auth.
- **Optional built-in authentication:** Protect the service via `AUTH_USERS` with persistent signed `HttpOnly` cookies in browsers and `Authorization: Basic` for the iOS Shortcut (leave `AUTH_USERS` unset to disable authentication).
- **Coolify-ready Docker setup:** Slim multi-stage image (`pandoc/minimal:3` + `python:3.12-slim`), non-root container user (`appuser`, UID 1000), and `/health` endpoint.

---

## Endpoints

| Method & Path | Auth Required | Purpose |
|---|---|---|
| `GET /` | Yes (when enabled) | Mobile-friendly HTML upload UI and list of archived EPUBs |
| `POST /convert` | Yes (when enabled) | Accepts `multipart/form-data` field `file`, returns EPUB3 |
| `GET /archives/{filename}` | Yes (when enabled) | Downloads an archived EPUB (path-traversal protected) |
| `GET /login`, `POST /login` | Public | Browser login form setting a signed persistent session cookie |
| `POST /logout` | Public | Clears the session cookie |
| `GET /health` | Public | Health check returning `200 OK` + `{"status": "ok"}` |

---

## Configuration (Environment Variables)

| Variable | Default | Description |
|---|---|---|
| `ARCHIVE_DIR` | `/app/archives` | Directory where converted EPUBs are archived |
| `MAX_UPLOAD_MB` | `25` | Hard upload size limit in MiB (`413` if exceeded) |
| `PANDOC_TIMEOUT_SECONDS` | `60` | Subprocess timeout for Pandoc conversion |
| `AUTH_USERS` | *(empty)* | Comma-separated `user:password` list (e.g. `alice:secret1,bob:secret2`). Leave empty to disable authentication. |
| `AUTH_SECRET` | *(ephemeral)* | Secret key for HMAC-SHA256 session cookies. Set a fixed random value (`python3 -c "import secrets; print(secrets.token_hex(32))"`) so logins persist across restarts. |
| `AUTH_COOKIE_DAYS` | `30` | Session cookie lifetime in days |
| `LOG_LEVEL` | `INFO` | Python logging level |
| `TZ` | `Europe/Vienna` | Timezone used for archive timestamps and UI display |

---

## Deployment

### Option 1: Coolify (Production)

1. Create a new **Docker Compose** resource pointing to this Git repository.
2. Assign your domain in Coolify (mapped automatically to `SERVICE_FQDN_AO3_EPUB_8000`).
3. Configure environment variables in Coolify:
   - `AUTH_USERS=youruser:your-strong-password`
   - `AUTH_SECRET=<64-hex-char-random-secret>`
   - `TZ=Europe/Vienna` (optional)
4. Deploy. Coolify uses `docker-compose.yml` without binding fixed host ports and creates the persistent `archives` volume automatically.

### Option 2: Local Development with Docker Compose

1. Copy `.env.example` to `.env` and adjust values (`HOST_PORT`, `AUTH_USERS`, `AUTH_SECRET`):
   ```bash
   cp .env.example .env
   ```
2. Start (or rebuild) the service:
   ```bash
   docker compose up -d --build
   ```
   `.env` sets `COMPOSE_FILE=docker-compose.yml:docker-compose.dev.yml`, publishing container port `8000` on `HOST_PORT` (default `19020`).
3. Verify the health check:
   ```bash
   curl http://127.0.0.1:19020/health
   ```

---

## iPhone / iPad Guide: From AO3 in Safari to Apple Books

You can use either the **1-Tap iOS Shortcut** (fastest for daily reading) or the **Safari Web UI**.

> Action names below show **English** first and (*German iOS*) in parentheses.

### Part 1: Prepare Your Basic Auth Token (if `AUTH_USERS` is enabled)

Skip this step if you left `AUTH_USERS` empty.

Encode your `username:password` pair as Base64 (replace with your own credentials):

```bash
printf 'youruser:yourpassword' | base64
```

Example output: `eW91cnVzZXI6eW91cnBhc3N3b3Jk`

Your HTTP header value will be:
```text
Basic eW91cnVzZXI6eW91cnBhc3N3b3Jk
```

*(Alternatively, you can compute this dynamically inside the Shortcut using the **Text** and **Base64 Encode** actions with Line Breaks set to **None**.)*

---

### Part 2: Create the iOS Shortcut (One-Time Setup)

1. Open the **Shortcuts** (*Kurzbefehle*) app on your iPhone or iPad and tap **+** (top right) to create a new shortcut.
2. Tap the shortcut name at the top → **Rename** (*Umbenennen*) → enter `AO3 to Apple Books`.
3. Tap the **Info (i)** button at the bottom → enable **Show in Share Sheet** (*Im Share-Sheet anzeigen*) → tap **Done** (*Fertig*).
4. At the top of the shortcut editor, tap **Any** (*Beliebig*) in *"Receive Any input from Share Sheet"* (*Beliebig-Eingabe vom Share-Sheet empfangen*):
   - Tap **Clear** (*Auswahl aufheben*) and enable **Files** (*Dateien*).
   - Tap **Done** (*Fertig*).
5. Add **Action 1 — Upload & Convert**:
   - Search for and add **Get Contents of URL** (*Inhalte von URL abrufen*).
   - Set **URL** to: `https://<your-domain>/convert`
   - Tap the small arrow (`>`) to expand options:
     - **Method** (*Methode*): `POST`
     - **Headers** (*Header*) *(only if `AUTH_USERS` is enabled)*:
       - Tap **Add new header** (*Neuen Header hinzufügen*)
       - **Key** (*Schlüssel*): `Authorization`
       - **Text** (*Wert*): `Basic <your-base64-token>`
     - **Request Body** (*Anfragetext*): `Form` (*Formular*)
     - Tap **Add new field** (*Neues Feld hinzufügen*) → select **File** (*Datei*):
       - **Key** (*Schlüssel*): `file`
       - Tap **Choose Variable** (*Variable wählen*) → select **Shortcut Input** (*Kurzbefehlseingabe*)
6. Add **Action 2 — Open in Apple Books**:
   - Search for and add **Open File** (*Datei öffnen*) (on some iOS versions named **Open in Books** / *In Bücher öffnen*).
   - Input should automatically connect to **Contents of URL** (*Inhalte von URL*).
   - If using **Open File** (*Datei öffnen*), tap **Default App** (*Standard-App*) and select **Books** (*Bücher*).
7. Tap **Done** (*Fertig*).

---

### Part 3: Daily Workflow (Starting from AO3 in Safari)

1. Open any work on **Archive of Our Own (AO3)** in **Safari**.
2. Tap the **Download** button at the top right of the story page.
3. Choose **HTML** from the dropdown menu.
4. When Safari asks *"Do you want to download …?"*, tap **Download** (*Laden*).
5. Tap the **Downloads icon** (blue downward arrow `↓` in Safari's address bar) → tap **Downloads** → tap the downloaded `.html` file to preview it *(or locate it in the **Files** / Dateien app under Downloads)*.
6. Tap the **Share** (*Teilen*) button (square with upward arrow) and select **AO3 to Apple Books**.
   - On the very first run, iOS will ask for permission to send the file to your server — tap **Always Allow** (*Immer erlauben*).
7. After a moment, **Apple Books** opens automatically and imports your formatted EPUB3 (with title, author, language, and chapters). A backup copy is now also saved in the server's archive.

### Alternative: Using the Safari Web UI (Without a Shortcut)

1. Follow steps 1–4 above to download the `.html` file from AO3 in Safari.
2. Open `https://<your-domain>/` in Safari and sign in (your browser stays signed in via a persistent cookie).
3. Tap **Choose File** (*Datei auswählen*) → **Choose File** (*Dateien auswählen*) → pick the downloaded `.html` file from **Downloads**.
4. Tap **Convert to EPUB** → tap **Download** (*Laden*) → open the downloaded `.epub` from Safari's Downloads icon to import it into **Apple Books**.

---

## Running Tests

Run the full unit and end-to-end test suite inside a temporary container without stopping the running dev instance:

```bash
docker compose run --rm --no-deps -v ./tests:/app/tests:ro ao3-epub python -m unittest discover -s /app/tests -v
```
